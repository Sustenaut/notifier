"""`notifier run`: one run, as the CronJob makes every two minutes.

Its settings are the environment:

| Variable | What |
|---|---|
| `NOTIFIER_ROUTES` | where signals go (routes.py) |
| `NOTIFIER_GOOGLE_CREDENTIAL_FILE` | the Google credential's file: in the cluster, k8s/google-credential.yaml's external_account credential (notifier-reader through Workload Identity, no key); a key's file works too |
| `NOTIFIER_SLACK_TOKEN` | the Sustenaut bot's token |
| `NOTIFIER_STORAGE_URL` | storage's address, for what has been posted and the call log |
| `NOTIFIER_SITE` | where signals' pages are (optional; observability.sustenaut.eu) |
| `CALL_LOG_METRIC_SECONDS` | set, each run writes its heartbeat metric once (optional; integrations' heartbeat.py) |
| `CALL_LOG_METRIC_CREDENTIAL_FILE` | the Google credential's file for that metric (k8s/heartbeat-credential.yaml) |

It exits 1 when a post or the state's write failed, so the CronJob's history shows
it, and 2 when a setting is missing or wrong.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from notifier import routes as routing

# The variable that names Google's credential file (its path, never a value).
GOOGLE_FILE = "NOTIFIER_GOOGLE_CREDENTIAL_FILE"
SLACK = "NOTIFIER_SLACK_TOKEN"
STORAGE = "NOTIFIER_STORAGE_URL"
SITE = "NOTIFIER_SITE"
# The project its call records belong to, as integrations' INGEST_DATASETS names it.
REPO = "notifier"
DATASET = "calls_notifier"
# Its sender's name in those records: one name, not the pod's, so each run's report
# is the same sender's and sender_silent can watch it.
SENDER = "notifier"
# The pod's projected service-account token for storage.
TOKEN_FILE = "/var/run/secrets/storage.sustenaut.eu/token"


def main(argv: list[str] | None = None, *, transport: Any = None, storage_token: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="notifier", description="Posts observability's signals to Slack.")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run", help="post what opened and ended since the last run")
    p.add_argument("--now", help="the moment to run at, ISO 8601 (for trying it out)")
    commands.add_parser("routes", help="check NOTIFIER_ROUTES and print where each kind of signal goes")
    p = commands.add_parser("fake-sender", help="report as made-up senders, for tests (fake.py)")
    p.add_argument("--senders", type=int, default=1, help="how many: 1 is the steady sender e2e")
    p.add_argument("--calls", type=int, default=0, help="made-up calls each sender reports per cycle")
    p.add_argument("--minutes", type=int, default=0, help="report again every two minutes, for this long")
    args = parser.parse_args(argv)
    if args.command == "fake-sender":
        return fake_sender(args, transport, storage_token)
    try:
        routes = routing.parse(os.environ.get(routing.VARIABLE, ""))
    except ValueError as error:
        print(f"notifier: {error}", file=sys.stderr)
        return 2
    if args.command == "routes":
        print(describe(routes))
        return 0
    try:
        return run(args.now, routes, transport, storage_token)
    except ValueError as error:
        print(f"notifier: {error}", file=sys.stderr)
        return 2


def describe(routes: routing.Routes) -> str:
    lines = [f"default\t{routes.default.channel if routes.default else '(none)'}\tfrom {routes.min_severity}"]
    for part, found in (("rule", routes.rules), ("subject", routes.subjects)):
        lines += [f"{part} {name}\t{r.channel}\tfrom {r.min_severity}" for name, r in sorted(found.items())]
    return "\n".join(lines)


def run(when: str | None, routes: routing.Routes, transport: Any,  # pragma: no cover - the pod's wiring
        storage_token: Any) -> int:
    from integrations.calls import Caller, IntegrationError, Network  # noqa: PLC0415 - the run's dependencies
    from integrations.clients.slack import SlackPost  # noqa: PLC0415
    from integrations.clients.storage import Storage  # noqa: PLC0415
    from observability import links  # noqa: PLC0415
    from observability.bigquery import Warehouse  # noqa: PLC0415
    from observability.cli import credential  # noqa: PLC0415

    from notifier import notify, state  # noqa: PLC0415

    now = datetime.fromisoformat(when) if when else datetime.now(timezone.utc)
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    url = os.environ.get(STORAGE, "")
    slack_token = os.environ.get(SLACK, "")
    if not url or not slack_token:
        raise ValueError(f"set {STORAGE} and {SLACK}")
    try:
        credentials = credential(os.environ.get(GOOGLE_FILE, ""))
    except ValueError as error:
        # observability's words name its own variable: the notifier's is said instead.
        raise ValueError(str(error).replace("OBSERVABILITY_GOOGLE_CREDENTIAL_FILE", GOOGLE_FILE)) from None
    token_file = None if storage_token else Path(TOKEN_FILE)
    transport = transport or Network()
    sink = call_log(url, transport, storage_token, token_file)
    beat(sink)
    caller = Caller(REPO, "notifier", transport=transport, sink=sink)
    site = os.environ.get(SITE, links.SITE)
    store = state.StorageStore(Storage(caller, state.TENANT, base_url=url, token=storage_token,
                                       token_file=token_file))
    slack = SlackPost(caller, lambda: slack_token)
    try:
        outcome = notify.run(Warehouse(caller, credentials).query, slack.post, store, routes, now,
                             lambda s: links.signal_url(s.rule_id, s.subject, s.started_at, site))
    except IntegrationError as error:
        print(f"notifier: nothing more was posted: {error}", file=sys.stderr)
        return 1
    finally:
        if sink is not None:
            sink.flush()
    for channel, text in outcome.posted:
        print(f"posted to {channel}: {text.splitlines()[0]} {link_of(text)}")
    for why in outcome.failed:
        print(f"notifier: not posted, tried again next run: {why}", file=sys.stderr)
    if outcome.seeded:
        print("notifier: first run: what is open now is remembered, not posted", file=sys.stderr)
    return 1 if outcome.failed else 0


def link_of(text: str) -> str:
    """A post's link, from its last line, `<url|What's behind it>`."""
    last = text.splitlines()[-1]
    return last[1:].split("|", 1)[0] if last.startswith("<") and "|" in last else ""


def fake_sender(args: argparse.Namespace, transport: Any, storage_token: Any) -> int:
    from notifier import fake  # noqa: PLC0415

    url = os.environ.get(STORAGE, "")
    if not url:
        print(f"notifier: set {STORAGE}", file=sys.stderr)
        return 2

    def make(name: str):  # noqa: ANN202 - a StorageSink
        sink = call_log(url, transport, storage_token, None if storage_token else Path(TOKEN_FILE), sender=name)
        # Only the steady sender is watched: the load's made-up ones leave no heartbeat.
        if name == fake.STEADY:
            beat(sink)
        return sink

    try:
        lines = fake.run(make, REPO, args.senders, args.calls, args.minutes)
    except ValueError as error:
        print(f"notifier: {error}", file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    return 0


def call_log(url: str, transport: Any, storage_token: Any,  # pragma: no cover - the pod's wiring
             token_file: Path | None, sender: str = SENDER):  # noqa: ANN201
    """Calls and reports, to the notifier's buffer in storage, as every sender's are."""
    from integrations.calls import Network  # noqa: PLC0415
    from integrations.storage_sink import StorageSink  # noqa: PLC0415

    def token() -> str:
        if storage_token:
            return storage_token()
        return token_file.read_text(encoding="utf-8").strip()

    return StorageSink({REPO: DATASET}, transport=transport or Network(), token=token, base_url=url,
                       sender=sender, start=False)


def beat(sink: Any) -> None:
    """The run's heartbeat, if it has one (CALL_LOG_METRIC_SECONDS): once, as the run starts.
    The library's own thread beats only in a process that stays. A beat that doesn't go is
    said in the log, never raised."""
    if sink.metric is not None:
        sink.metric.beat()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
