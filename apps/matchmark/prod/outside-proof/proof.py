import json
import os
import sys
import time
import urllib.error
import urllib.request

TENANT = "default"
PULL_REQUESTS = (21, 22)
POLL_SECONDS = 15
FIRST_VERDICT_SECONDS = 45 * 60
# More than three of the follower's looks, which come every two minutes:
# failed_looks only tells working looks from failing ones after some.
SECOND_READ_AFTER_SECONDS = 7 * 60
UNREAD_SECONDS = 2 * 60
TIMEOUT_SECONDS = 30


class Run:
    def __init__(self, api, number):
        self.number = number
        self.url = (
            f"{api}/v1/apps/factory/projects/playground/repos/playground"
            f"/pull-requests/{number}/run?tenant={TENANT}"
        )
        self.document = None
        self.failure = None
        self.unread_since = None


def call(method, url, token):
    request = urllib.request.Request(
        url, method=method, headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected -- the URL is the manifest's fixed API_URL plus a path this script builds
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def show(what, status, text):
    # The answer as it came, never the request: its headers carry the token.
    print(f"{what}: {status} {text}", flush=True)


def start(run, token):
    try:
        status, text = call("POST", run.url, token)
    except (urllib.error.URLError, OSError) as error:
        run.failure = f"POST got no answer ({error})"
        return
    show(f"#{run.number} POST", status, text)
    if status not in (200, 202):
        run.failure = f"POST answered {status}"


def look(run, token):
    """One GET. True once the run's document was read, None to read it
    again, and run.failure set when it cannot be."""
    try:
        status, text = call("GET", run.url, token)
    except (urllib.error.URLError, OSError) as error:
        # The API can roll during a release (#1175).
        print(f"#{run.number} GET: no answer ({error})", flush=True)
        return unread(run, "the API did not answer")
    show(f"#{run.number} GET", status, text)
    if status >= 500:
        return unread(run, f"GET answered {status}")
    if status != 200:
        run.failure = f"GET answered {status}"
        return None
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    if not isinstance(document, dict):
        run.failure = "GET answered no JSON object"
        return None
    run.document = document
    if (
        document.get("status") == "running"
        and document.get("step") == "following"
        and not isinstance(document.get("state"), dict)
    ):
        # state_unavailable: the run's query got no answer within three
        # seconds. Only a following run has a state the exit needs.
        return unread(run, "its state was never read")
    run.unread_since = None
    return True


def unread(run, why):
    now = time.monotonic()
    if run.unread_since is None:
        run.unread_since = now
    elif now - run.unread_since >= UNREAD_SECONDS:
        run.failure = f"{why} within {UNREAD_SECONDS // 60} minutes"
    return None


def first_verdict(run):
    document = run.document
    return document.get("status") != "running" or (
        document.get("step") == "following"
        and isinstance(document.get("state"), dict)
    )


def read_until(runs, token, done, deadline):
    pending = [run for run in runs if not run.failure]
    while True:
        for run in pending:
            look(run, token)
        pending = [
            run
            for run in pending
            if not run.failure
            and not (run.unread_since is None and run.document and done(run))
        ]
        if not pending:
            return
        if deadline is not None and time.monotonic() >= deadline:
            for run in pending:
                run.failure = (
                    f"no first verdict after {FIRST_VERDICT_SECONDS // 60} minutes"
                )
            return
        time.sleep(POLL_SECONDS)


def judge(run):
    document = run.document
    if document.get("status") != "running":
        return f"run ended {document.get('status')!r}"
    if document.get("step") != "following":
        return f"run is at step {document.get('step')!r}, not following"
    state = document["state"]
    if state.get("failed_looks") != 0:
        return f"{state.get('failed_looks')} failed looks"
    if state.get("conclusion") is None:
        return "its state has a null conclusion"
    return None


def main():
    api = os.environ["API_URL"]
    token = os.environ["SERVICE_TOKEN"]
    runs = [Run(api, number) for number in PULL_REQUESTS]

    for run in runs:
        start(run, token)

    read_until(
        runs, token, first_verdict, time.monotonic() + FIRST_VERDICT_SECONDS
    )
    for run in runs:
        if not run.failure and run.document.get("status") != "running":
            run.failure = f"run ended {run.document.get('status')!r}"
        if not run.failure:
            print(f"#{run.number}: first verdict read", flush=True)
        run.document = None

    if any(not run.failure for run in runs):
        print(
            f"second read in {SECOND_READ_AFTER_SECONDS // 60} minutes", flush=True
        )
        time.sleep(SECOND_READ_AFTER_SECONDS)
        read_until(runs, token, lambda run: True, None)

    for run in runs:
        if not run.failure:
            run.failure = judge(run)
        if run.failure:
            continue
        state = run.document["state"]
        print(
            f"#{run.number}: ok, following, head {state.get('head_sha')}, "
            f"conclusion {state.get('conclusion')!r}",
            flush=True,
        )

    failures = [run for run in runs if run.failure]
    for run in failures:
        print(f"FAILED #{run.number}: {run.failure}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
