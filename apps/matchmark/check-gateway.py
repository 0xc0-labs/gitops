"""Check rendered Matchmark resources offline. Never send a model request."""

import json
import subprocess
import sys


def check(condition, message):
    if not condition:
        raise SystemExit(message)


resources = {}
for line in subprocess.check_output(
    ["yq", "-o=json", "-I=0", ".", "-"], stdin=sys.stdin, text=True
).splitlines():
    obj = json.loads(line)
    if not obj or obj["kind"] == "CustomResourceDefinition":
        continue
    kind, name = obj["kind"], obj["metadata"]["name"]
    resources[kind, name] = obj.get("spec", {})
    if kind in {"Deployment", "StatefulSet", "Job", "ConfigMap"}:
        check("openai-vault" not in line, f"{name} references the provider key")
    if kind in {"ConfigMap", "Job"}:
        check("/v1/chat/completions" not in line, f"{name} embeds a model call")
    if kind == "Job":
        check(not name.startswith("gateway-proof-"), "live gateway proof enabled")

check(("HTTPRoute", "claude") not in resources, "subscription route enabled")
check(("Deployment", "stand-in-provider") not in resources, "stand-in deployed")
backend = resources["AgentgatewayBackend", "openai"]
path = "/v1/chat/completions"
check(backend["ai"]["provider"] == {
    "openai": {}, "host": "api.openai.com", "port": 443, "path": path
}, "unexpected provider or model override")
policies = backend["policies"]
check(policies["tls"] == {} and policies["ai"]["routes"] == {path: "Completions"},
      "unexpected transport or API")
secret = resources["VaultStaticSecret", "openai"]
check((secret["mount"], secret["path"]) == ("apps", "matchmark/openai"), "wrong Vault path")
check(policies["auth"] == {"secretRef": {"name": secret["destination"]["name"], "key": "api_key"}},
      "wrong provider authentication")

for name, target in [("model-calls", "openai"), ("gateway-warp", "gateway")]:
    rule, = resources["HTTPRoute", name]["rules"]
    ref, = rule["backendRefs"]
    check(ref["name"] == target and rule["matches"] == [
        {"method": "POST", "path": {"type": "Exact", "value": path}}
    ], f"unexpected route for {name}")

policy = resources["AgentgatewayPolicy", "agent-token"]
target, = policy["targetRefs"]
check((target["kind"], target["name"]) == ("HTTPRoute", "model-calls"), "unprotected route")
jwt = policy["traffic"]["jwtAuthentication"]
issuer, = jwt["providers"]
check(jwt["mode"] == "Strict" and jwt["preserveToken"] is False, "unsafe JWT policy")
check(issuer["issuer"] == "https://api.matchmark.int.0xc0.cc" and
      issuer["audiences"] == ["matchmark-gateway"], "wrong token scope")
auth = policy["traffic"]["authorization"]
check(auth["action"] == "Require" and set(auth["policy"]["matchExpressions"]) == {
    'has(jwt.tenant) && jwt.tenant == "default"',
    'has(jwt.model) && llm.requestModel == jwt.model',
}, "wrong tenant or model authorization")
print("Gateway manifest checks passed")
