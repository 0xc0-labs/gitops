import os
import sys
import time

import httpx

API = os.environ["API_URL"]
TENANT = "default"
PULL_REQUESTS = (21, 22)
POLL_SECONDS = 15
DEADLINE_SECONDS = 45 * 60
ENDED = {"completed", "failed", "cancelled", "terminated", "timed_out"}


def show(what, response):
    # The answer as it came, never the request: its headers carry the token.
    print(f"{what}: {response.status_code} {response.text}", flush=True)


def prove(client, number):
    path = (
        f"{API}/v1/apps/factory/projects/playground/repos/playground"
        f"/pull-requests/{number}/run"
    )
    started = client.post(path, params={"tenant": TENANT})
    show(f"#{number} POST", started)
    if started.status_code not in (200, 202):
        return f"#{number}: POST answered {started.status_code}"

    deadline = time.monotonic() + DEADLINE_SECONDS
    while True:
        answer = client.get(path, params={"tenant": TENANT})
        show(f"#{number} GET", answer)
        if answer.status_code != 200:
            return f"#{number}: GET answered {answer.status_code}"
        try:
            run = answer.json()
        except ValueError:
            return f"#{number}: GET answered no JSON"
        status = run.get("status")
        if status != "running":
            break
        if time.monotonic() >= deadline:
            return f"#{number}: still running after {DEADLINE_SECONDS // 60} minutes"
        time.sleep(POLL_SECONDS)

    if status != "completed":
        kind = "ended" if status in ENDED else "answered status"
        return f"#{number}: run {kind} {status!r}"
    if (run.get("result") or {}).get("conclusion") is None:
        return f"#{number}: completed with no conclusion"
    print(f"#{number}: completed, conclusion {run['result']['conclusion']!r}", flush=True)
    return None


failures = []
with httpx.Client(
    timeout=30,
    headers={"Authorization": f"Bearer {os.environ['SERVICE_TOKEN']}"},
) as client:
    for number in PULL_REQUESTS:
        try:
            failure = prove(client, number)
        except httpx.HTTPError as error:
            failure = f"#{number}: {type(error).__name__}: {error}"
        print(failure or f"#{number}: ok", flush=True)
        if failure:
            failures.append(failure)

for failure in failures:
    print(f"FAILED {failure}", flush=True)
sys.exit(1 if failures else 0)
