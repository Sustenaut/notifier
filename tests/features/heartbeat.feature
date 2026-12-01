Feature: Each run's heartbeat metric

  The CronJobs' processes run once and exit, so the integrations library's heartbeat
  thread never runs in them: a run writes one point, after its posts and its report, so a
  Google that hangs delays neither, with CALL_LOG_METRIC_SECONDS set. Its labels are what release-state's SLA block names:
  project notifier, sender notifier or e2e. Here Google, storage and Slack are one
  fake transport.

  Background:
    Given a scratch directory
    And a file "credential.json" holding "{"type": "external_account", "audience": "a", "subject_token_type": "t", "token_url": "https://sts.googleapis.com/v1/token", "credential_source": {"file": "token"}, "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/heart@a-project.iam.gserviceaccount.com:generateAccessToken"}"
    And a file "token" holding "pod-token"
    And the environment sets "CALL_LOG_METRIC_CREDENTIAL_FILE" to "credential.json"
    And the environment sets "NOTIFIER_STORAGE_URL" to "https://storage.test"

  Scenario: The steady fake sender reports, then beats once
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to "120"
    When the command "fake-sender" is run
    Then it succeeds
    And the heartbeats written are:
      """
      [{"project": "notifier", "sender": "e2e", "instance": "e2e"}]
      """
    And the report went before the heartbeat

  Scenario: The load's made-up senders write no heartbeat, and ask Google for nothing
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to "120"
    When the command "fake-sender --senders 3" is run
    Then it succeeds
    And Google was asked nothing

  Scenario: The notifier's run beats once, after it read signals, which BigQuery refuses here, and its report
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to "120"
    And the environment sets "NOTIFIER_GOOGLE_CREDENTIAL_FILE" to "credential.json"
    And the environment sets "NOTIFIER_SLACK_TOKEN" to "xoxb-test"
    When the command "run" is run
    Then the exit code is 1
    And stderr mentions "nothing more was posted"
    And the heartbeats written are:
      """
      [{"project": "notifier", "sender": "notifier", "instance": "notifier"}]
      """
    And the heartbeat went after BigQuery was asked
    And the report went before the heartbeat

  Scenario: With the variable empty, as deploy.yml renders an unset one, nothing is written
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to ""
    When the command "fake-sender" is run
    Then it succeeds
    And Google was asked nothing

  Scenario: Unset, nothing is written
    Given the environment does not set "CALL_LOG_METRIC_SECONDS"
    When the command "fake-sender" is run
    Then it succeeds
    And Google was asked nothing

  Scenario Outline: A beat that doesn't go stops nothing
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to "120"
    And Google answers <status>
    When the command "fake-sender" is run
    Then it succeeds
    And stderr mentions "the heartbeat of e2e didn't go"
    And storage was sent the report

    Examples:
      | status |
      | 403    |
      | 404    |

  Scenario: A beat whose pod token isn't there stops nothing
    Given the environment sets "CALL_LOG_METRIC_SECONDS" to "120"
    And the file "token" is removed
    When the command "fake-sender" is run
    Then it succeeds
    And stderr mentions "the heartbeat of e2e didn't go"

  Scenario: pubrules.json's default is the code's, and deploy.yml renders the variable
    When I read the default of CALL_LOG_METRIC_SECONDS and what the code does without it
    Then the result is:
      """
      {"version": 2, "names": ["NOTIFIER_ROUTES", "CALL_LOG_METRIC_SECONDS"], "defaults": {"CALL_LOG_METRIC_SECONDS": null},
       "problems": [], "unset gives": null, "empty gives": null, "deploy.yml renders it": true}
      """

  Scenario Outline: Both CronJobs mount the heartbeat's own credential and the pod's token
    When I read what "<cronjob>" mounts for its heartbeat
    Then the result is:
      """
      {"account": "sustenaut-heartbeat@sustenaut.iam.gserviceaccount.com", "audiences agree": true,
       "credential file": "/etc/google-heartbeat/credential.json", "CALL_LOG_METRIC_CREDENTIAL_FILE": "/etc/google-heartbeat/credential.json",
       "token file": "/var/run/secrets/google/token", "credential reads": "/var/run/secrets/google/token",
       "reads the settings": true, "service account": "app"}
      """

    Examples:
      | cronjob     |
      | notifier    |
      | fake-sender |
