"""Steps for a run's heartbeat metric: the commands, with Google, storage and Slack one
fake transport, and the files that wire it in the cluster."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest
import yaml
from integrations.calls import Request, Response
from integrations.heartbeat import SECONDS_VARIABLE, seconds_from
from pubrules.variables import block_problems
from pytest_bdd import given, parsers, scenarios, then, when

from notifier import cli

scenarios("../features/heartbeat.feature")

ROOT = Path(__file__).resolve().parents[2]


class Services:
    """Google's token, Monitoring and (refused) BigQuery calls, and storage, which takes every file."""

    def __init__(self) -> None:
        self.sent: list[Request] = []
        self.google = 200

    def send(self, request: Request, timeout: float) -> Response:
        self.sent.append(request)
        if "googleapis.com" not in request.url:
            return Response(200, b"{}")
        if "bigquery" in request.url:
            return Response(403, b"{}")
        return Response(self.google, b'{"access_token": "federated", "accessToken": "access"}')

    def urls(self, part: str) -> list[int]:
        return [n for n, request in enumerate(self.sent) if part in request.url]


@pytest.fixture
def services() -> Services:
    return Services()


@given(parsers.parse("Google answers {status:d}"))
def google_answers(services: Services, status: int) -> None:
    services.google = status


@given(parsers.parse('the file "{name}" is removed'))
def removed(name: str) -> None:
    Path(name).unlink()


@when(parsers.parse('the command "{args}" is run'))
def command(ctx, services: Services, args: str) -> None:
    ctx.attempt(lambda: sys.exit(cli.main(shlex.split(args), transport=services, storage_token=lambda: "t")))


@then("the heartbeats written are:")
def heartbeats(services: Services, docstring: str) -> None:
    series = [s for n in services.urls("monitoring.googleapis.com") for s in json.loads(services.sent[n].body)["timeSeries"]]
    assert {s["metric"]["type"] for s in series} == {"custom.googleapis.com/sustenaut/heartbeat"}
    assert [s["metric"]["labels"] for s in series] == json.loads(docstring)


@then("Google was asked nothing")
def google_unasked(services: Services) -> None:
    assert services.sent and not services.urls("googleapis.com"), services.sent


@then("storage was sent the report")
def storage_sent(services: Services) -> None:
    assert services.urls("https://storage.test/"), services.sent


@then("the report went before the heartbeat")
def report_first(services: Services) -> None:
    # Any request for the beat, its token's first: none may come before the report is stored.
    beat = [n for n in services.urls("googleapis.com") if b"token-exchange" in (services.sent[n].body or b"")][-1]
    assert services.urls("https://storage.test/")[-1] < beat, [r.url for r in services.sent]


@then("the heartbeat went after BigQuery was asked")
def after_bigquery(services: Services) -> None:
    assert services.urls("bigquery.googleapis.com")[-1] < services.urls("monitoring.googleapis.com")[0]


@when("I read the default of CALL_LOG_METRIC_SECONDS and what the code does without it")
def read_default(ctx) -> None:
    def facts() -> dict:
        block = json.loads((ROOT / "pubrules.json").read_text(encoding="utf-8"))["variables"]
        deploy = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        return {"version": block["version"], "names": block["names"], "defaults": block["defaults"],
                "problems": block_problems(block), "unset gives": seconds_from({}),
                "empty gives": seconds_from({SECONDS_VARIABLE: ""}),
                "deploy.yml renders it": f'"{SECONDS_VARIABLE}=$(var {SECONDS_VARIABLE})"' in deploy}
    ctx.attempt(facts)


def read_yaml(name: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((ROOT / "k8s" / name).read_text(encoding="utf-8")) if d]


@when(parsers.parse('I read what "{cronjob}" mounts for its heartbeat'))
def read_mounts(ctx, cronjob: str) -> None:
    def facts() -> dict:
        (configmap,) = read_yaml("heartbeat-credential.yaml")
        credential = json.loads(configmap["data"]["credential.json"])
        (job,) = [d for d in read_yaml(f"{cronjob}.yaml") if d["kind"] == "CronJob"]
        spec = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        (container,) = spec["containers"]
        volumes = {v["name"]: v for v in spec["volumes"]}
        token = volumes["google-token"]["projected"]["sources"][0]["serviceAccountToken"]
        (mount,) = [m["mountPath"] for m in container["volumeMounts"]
                    if volumes[m["name"]].get("configMap", {}).get("name") == configmap["metadata"]["name"]]
        (tokens,) = [m["mountPath"] for m in container["volumeMounts"] if m["name"] == "google-token"]
        env = {e["name"]: e for e in container["env"]}
        from_settings = [s["configMapRef"]["name"] for s in container.get("envFrom", [])]
        key = env.get(SECONDS_VARIABLE, {}).get("valueFrom", {}).get("configMapKeyRef", {})
        return {"account": credential["service_account_impersonation_url"].rsplit("/", 1)[-1].split(":")[0],
                "audiences agree": token["audience"] == credential["audience"],
                "credential file": f"{mount}/credential.json",
                "CALL_LOG_METRIC_CREDENTIAL_FILE": env["CALL_LOG_METRIC_CREDENTIAL_FILE"]["value"],
                "token file": f"{tokens}/{token['path']}", "credential reads": credential["credential_source"]["file"],
                "reads the settings": "notifier-settings" in from_settings
                or key == {"name": "notifier-settings", "key": SECONDS_VARIABLE},
                "service account": spec["serviceAccountName"]}
    ctx.attempt(facts)
