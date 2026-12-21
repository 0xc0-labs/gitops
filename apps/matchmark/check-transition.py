"""Check the Argo CD render for the v0.116.1 transition. Run with mise."""

import json
import re
import subprocess
import sys
from pathlib import Path


def yaml_documents(path):
    output = subprocess.check_output(
        ["yq", "-o=json", "-I=0", "-N", ".", str(path)], text=True
    )
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def index(path):
    return {
        (doc["kind"], doc["metadata"]["name"]): doc
        for doc in yaml_documents(path)
        if doc and doc["metadata"].get("namespace") == "matchmark"
    }


def pod(resource):
    return resource["spec"]["template"]["spec"]


def env(container):
    return {entry["name"]: entry for entry in container.get("env", [])}


def check(before, after):
    pins = {}
    kustomization = Path(__file__).parent / "prod/kustomization.yaml"
    for image in yaml_documents(kustomization)[0]["images"]:
        name = image["name"]
        if name.startswith("ghcr.io/0xc0-labs/matchmark-"):
            assert image["newTag"] == "v0.116.1", name
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"]), name
            pins[name.rsplit("matchmark-", 1)[1]] = (
                f"{name}:{image['newTag']}@{image['digest']}"
            )
    deployments = {
        name: after["Deployment", name]
        for name in ("api", "factory-worker", "intake-api", "stand-in-provider", "tracker-mcp")
    }
    assert pins.keys() == deployments.keys() | {"runner"}
    for name, deployment in deployments.items():
        assert pod(deployment)["containers"][0]["image"] == pins[name], name
    api = env(pod(deployments["api"])["containers"][0])
    worker = env(pod(deployments["factory-worker"])["containers"][0])
    intake = env(pod(deployments["intake-api"])["containers"][0])
    assert api["MATCHMARK_HARNESS"]["value"] == "pydantic_ai"
    assert "MATCHMARK_TEMPORAL_ADDRESS" not in api
    assert deployments["factory-worker"]["spec"]["replicas"] == 0
    assert "MATCHMARK_OUTSIDE_APP" not in worker
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in worker
    assert "MATCHMARK_RUNNER_SUBSCRIPTION" not in worker
    assert worker["MATCHMARK_RUNNER_IMAGE"]["value"] == pins["runner"]
    assert intake["MATCHMARK_INTAKE_API_CONNECTORS"]["value"] == ""
    base_api = env(pod(before["Deployment", "api"])["containers"][0])
    base_intake = pod(before["Deployment", "intake-api"])
    proposed_intake = pod(deployments["intake-api"])
    for name in ("MATCHMARK_SERVICE_TOKEN", "MATCHMARK_API_INTAKE_TOKEN_FILE"):
        assert api[name] == base_api[name], name
    assert intake["MATCHMARK_INTAKE_API_TOKEN_FILE"] == env(
        base_intake["containers"][0]
    )["MATCHMARK_INTAKE_API_TOKEN_FILE"]
    assert proposed_intake["volumes"] == base_intake["volumes"]
    assert proposed_intake["containers"][0]["volumeMounts"] == base_intake["containers"][0]["volumeMounts"]

    migrate = after["Job", "api-migrate"]
    annotations = migrate["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"
    assert annotations["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation"
    assert annotations["argocd.argoproj.io/sync-wave"] == "-1"
    assert pod(migrate)["containers"][0]["image"] == pins["api"]
    for name, release_image in (
        ("gateway-proof-v0.116.1-r3", "api"),
        ("tracker-mcp-proof-v0.116.1-r5", "api"),
        ("runner-sandbox-proof-v0.116.1-r4", "factory-worker"),
    ):
        assert ("Job", name) not in before
        assert pod(after["Job", name])["containers"][0]["image"] == pins[release_image]
    sandbox = pod(after["Job", "runner-sandbox-proof-v0.116.1-r4"])["containers"][0]
    assert env(sandbox)["MATCHMARK_RUNNER_IMAGE"]["value"] == pins["runner"]
    runner = "runner-proof-v0.116.1-r4"
    assert ("Job", runner) not in before
    assert pod(after["Job", runner])["initContainers"][0]["image"] == pins["runner"]
    for (kind, name), resource in after.items():
        if kind == "Job" and (kind, name) in before and name != "api-migrate":
            assert resource["spec"]["template"] == before[kind, name]["spec"]["template"], name

    route = after["HTTPRoute", "model-calls"]
    rules = route["spec"]["rules"]
    assert len(rules) == 2
    for rule, (path, name, protocol, route_type) in zip(rules, (
        ("/v1/chat/completions", "stand-in-chat", "openai", "Completions"),
        ("/v1/messages", "anthropic", "anthropic", "Messages"),
    )):
        assert rule["matches"] == [{"path": {"type": "Exact", "value": path}, "method": "POST"}]
        assert rule["backendRefs"] == [
            {"group": "agentgateway.dev", "kind": "AgentgatewayBackend", "name": name}
        ]
        backend = after["AgentgatewayBackend", name]
        provider = backend["spec"]["ai"]["provider"]
        assert provider[protocol] == {}
        assert provider["host"] == "stand-in-provider.matchmark.svc.cluster.local"
        assert provider["path"] == path
        assert backend["spec"]["policies"]["ai"]["routes"] == {path: route_type}
    assert after["AgentgatewayPolicy", "agent-token"] == before["AgentgatewayPolicy", "agent-token"]
    for key in (("HTTPRoute", "claude"), ("AgentgatewayBackend", "claude-subscription"),
                ("AgentgatewayPolicy", "claude-agent-token"), ("NetworkPolicy", "proxy-to-internet")):
        assert key not in after, key
    warp = after["HTTPRoute", "gateway-warp"]
    assert warp["spec"]["parentRefs"][0]["sectionName"] == "internal-matchmark"
    assert {match["path"]["value"] for rule in warp["spec"]["rules"] for match in rule["matches"]} == {
        "/v1/chat/completions", "/v1/messages"
    }

    for name, key in (
        ("proof-script", "proof.py"),
        ("runner-proof", "proof.py"),
        ("runner-proof", "sandbox-proof.py"),
        ("tracker-mcp-proof", "proof.py"),
    ):
        compile(after["ConfigMap", name]["data"][key], key, "exec")
    release = [doc for (kind, name), doc in after.items()
               if kind == "ConfigMap" and name.startswith("release-")]
    assert len(release) == 1 and release[0]["data"]["APP_VERSION"] == "v0.116.1"


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: python check-transition.py BASE_RENDER.yaml PROPOSED_RENDER.yaml")
    check(index(sys.argv[1]), index(sys.argv[2]))
    print("Matchmark v0.116.1 render checks passed")
