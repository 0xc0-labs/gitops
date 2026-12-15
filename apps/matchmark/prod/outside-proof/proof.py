import json
import os
import sys
import time
import urllib.error
import urllib.request

API = os.environ["API_URL"]
TOKEN = os.environ["SERVICE_TOKEN"]
TENANT = "default"
PULL_REQUESTS = (21, 22)
POLL_SECONDS = 15
DEADLINE_SECONDS = 45 * 60
TIMEOUT_SECONDS = 30
ENDED = {"completed", "failed", "cancelled", "terminated", "timed_out"}


def call(method, url):
    request = urllib.request.Request(
        url, method=method, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected -- the URL is the manifest's fixed API_URL plus a path this script builds
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def show(what, status, text):
    # The answer as it came, never the request: its headers carry the token.
    print(f"{what}: {status} {text}", flush=True)


def prove(number):
    url = (
        f"{API}/v1/apps/factory/projects/playground/repos/playground"
        f"/pull-requests/{number}/run?tenant={TENANT}"
    )
    status, text = call("POST", url)
    show(f"#{number} POST", status, text)
    if status not in (200, 202):
        return f"#{number}: POST answered {status}"

    deadline = time.monotonic() + DEADLINE_SECONDS
    while True:
        # The API can roll during a release: a read that cannot connect or
        # answers 5xx is tried again, within the same deadline (#1175).
        try:
            status, text = call("GET", url)
        except (urllib.error.URLError, OSError) as error:
            print(f"#{number} GET: no answer ({error}), tried again", flush=True)
            status, text = None, None
        else:
            show(f"#{number} GET", status, text)

        if status == 200:
            try:
                run = json.loads(text)
            except ValueError:
                return f"#{number}: GET answered no JSON"
            if run.get("status") != "running":
                break
        elif status is not None and status < 500:
            return f"#{number}: GET answered {status}"

        if time.monotonic() >= deadline:
            return f"#{number}: still running after {DEADLINE_SECONDS // 60} minutes"
        time.sleep(POLL_SECONDS)

    if run.get("status") != "completed":
        kind = "ended" if run.get("status") in ENDED else "answered status"
        return f"#{number}: run {kind} {run.get('status')!r}"
    conclusion = (run.get("result") or {}).get("conclusion")
    if conclusion is None:
        return f"#{number}: completed with no conclusion"
    print(f"#{number}: completed, conclusion {conclusion!r}", flush=True)
    return None


failures = []
for number in PULL_REQUESTS:
    try:
        failure = prove(number)
    except (urllib.error.URLError, OSError) as error:
        failure = f"#{number}: POST got no answer ({error})"
    print(failure or f"#{number}: ok", flush=True)
    if failure:
        failures.append(failure)

for failure in failures:
    print(f"FAILED {failure}", flush=True)
sys.exit(1 if failures else 0)
