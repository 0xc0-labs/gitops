# Linkerd

The platform's service mesh (workspace#349, operator decision 2026-12-06):
mutual TLS between meshed pods, and the proxies' metrics. This directory
deploys its control plane and its CNI plugin. No application namespace is
meshed from here: each one opts in from its own manifests.

| Piece | Where | Notes |
|---|---|---|
| `linkerd-crds`, `linkerd-control-plane` | namespace `linkerd`, `restricted` | identity, destination (with the policy controller) and the proxy injector, three replicas each, one per `infra` node, with a PodDisruptionBudget (`maxUnavailable: 1`) |
| `linkerd2-cni` | namespace `linkerd-cni`, `privileged` | a DaemonSet on every node but the sandbox node (`0xc0.cc/pool: sandbox`), which keeps a plain Canal chain |
| trust anchor, identity issuer, webhook certificates | `certificates.yaml` | cert-manager and trust-manager (`platform/trust-manager`) |

## Channel and version

Open-source **edge releases** from `https://helm.linkerd.io/edge`, no Buoyant
account and no licence key (operator decision, 2026-12-06). The stable
channel, Buoyant Enterprise for Linkerd, needs a licence key to run, free
under 50 employees and without support
([FAQ](https://docs.buoyant.io/buoyant-enterprise-linkerd/latest/faq/),
[install guide](https://docs.buoyant.io/buoyant-enterprise-linkerd/latest/installation/install-guide/index.md)),
and the operator chose not to hold one.

Edge releases carry no promise of semantic stability, so a version moves only
by hand:

- The three charts and the images share one release. `kustomization.yaml`
  pins each chart (`2026.12.1` is `edge-26.12.1`) and the values files pin
  the images by tag and digest: the control plane's controller image, the
  proxy and the CNI plugin (`v1.7.1` goes with this release).
- **A bump is an issue, and it is done by hand.** The org runs no Renovate
  configuration, so nothing proposes a new tag: someone opens an issue for it,
  reads the edge release's notes, tries it on staging (`cauce-staging`,
  the first meshed namespace) and merges a PR that moves the charts and the
  three digests together.

## Certificates

Following Linkerd's own guides for cert-manager
([control plane](https://linkerd.io/2/tasks/automatically-rotating-control-plane-tls-credentials),
[webhooks](https://linkerd.io/2/tasks/automatically-rotating-webhook-tls-credentials))
and Buoyant's
[trust anchor guide](https://www.buoyant.io/blog/a-guide-to-linkerd-trust-anchor-rotation-with-cert-manager):

| Certificate | Lifetime | Renewed |
|---|---|---|
| trust anchor (`cert-manager/linkerd-trust-anchor`) | 10 years | by cert-manager, one year before it ends, **with the same key** |
| identity issuer (`linkerd/linkerd-identity-issuer`), signed by the anchor | 48 h | by cert-manager, 25 h before it ends; identity reloads the Secret by itself |
| webhooks (`linkerd-proxy-injector`, `-sp-validator`, `-policy-validator`) | 24 h | by cert-manager, 8 h before; cainjector updates the webhook's CA |

trust-manager publishes the anchor's certificate as the ConfigMap
`linkerd-identity-trust-roots` in `linkerd` (a `Bundle`), which the control
plane and the injected proxies read (`identity.externalCA`). The chart is told
no certificate, so a render never changes what is running.

**Rotating the trust anchor.** The renewal at year nine keeps the key and the
subject: what the old certificate signed still verifies, the Bundle carries
the new certificate, and meshed pods pick it up as they restart. Nothing to do
but roll the meshed workloads in the year before it ends.

A new *key* (a compromise, or a change of algorithm) is manual and in this
order: add a second Certificate for the new anchor and list both in the Bundle;
restart the control plane and every meshed workload so all of them trust both;
point the `linkerd-trust-anchor` ClusterIssuer at the new Secret and let the
identity issuer renew; drop the old anchor from the Bundle. Linkerd's
[manual rotation guide](https://linkerd.io/2/tasks/manually-rotating-control-plane-tls-credentials/)
has the same sequence.

## Pod security and the CNI plugin

The proxy's init container needs `NET_ADMIN`, which `restricted` refuses in
every application namespace. With `cniEnabled: true` the injector adds no init
container, and the plugin sets the redirect rules when the node's CNI creates
the pod's network.

- **Chaining on RKE2's Canal.** `rke2-canal` reads and writes
  `/etc/cni/net.d` and `/opt/cni/bin` on the host (its `cni-net-dir` and
  `cni-bin-dir` volumes), which are the chart's defaults. The plugin's
  DaemonSet copies its binary into the second and appends itself to the
  conflist Canal wrote in the first, after Canal's own entries, so Canal still
  creates the network and Linkerd only adds the rules. It watches the file, and
  appends again if Canal rewrites it (the MTU roll in `infrastructure`'s
  `rke2_server` does). `iptablesMode: nft` is Rocky Linux's.
- **A pod that starts before the plugin is on its node** gets no rules, and the
  proxy's network validator fails it for good: restarting the container does not
  redo the pod's network setup. The plugin's **repair controller**
  (`repairController.enabled` in `values-cni.yaml`, a container of the same
  DaemonSet) lists the pods on its node and deletes the ones whose
  `linkerd-network-validator` failed, so their controller recreates them with
  the redirect. It also covers a node restart: Canal rewrites its conflist and
  the plugin adds its entry a moment later
  ([chart values](https://github.com/linkerd/linkerd2/blob/main/charts/linkerd2-cni/values.yaml)).
- **Native sidecar.** The proxy is an init container with `restartPolicy:
  Always` (2.20's default), so a Job or CronJob pod ends when its main
  container does.
- **`platform/admission-policies`.** The two policies look at a pod's
  `nodeSelector` and affinity in namespaces labelled `0xc0.cc/pool: apps`; the
  injector adds neither, so an injected pod passes as before. `linkerd` and
  `linkerd-cni` carry no pool label; the control plane's node affinity names
  `infra`, not `apps`, which the guard allows there.

## High availability and resources

A meshed pod cannot start while identity or destination is down, so the control
plane follows the chart's HA values (`values-ha.yaml` of `linkerd-control-plane`):
three replicas, required anti-affinity on the hostname, and a PodDisruptionBudget
for each. Required node affinity keeps them on `infra`, the only pool without a
taint. One deliberate difference: `webhookFailurePolicy` stays `Ignore`, not the
HA values' `Fail`, because the injector's webhook covers every namespace but a
few and a failing one would stop pods cluster-wide.

Requests the control plane adds (containers with a request, proxies included,
three replicas each):

| Deployment | Per pod | Three pods |
|---|---|---|
| `linkerd-destination` | 300m, 120Mi | 900m, 360Mi |
| `linkerd-identity` | 200m, 30Mi | 600m, 90Mi |
| `linkerd-proxy-injector` | 200m, 70Mi | 600m, 210Mi |
| **Total** | | **2.1 CPU, 660Mi** |

The policy controller sets no request. Every injected proxy requests 10m CPU
and 20Mi, with a 250Mi memory limit and no CPU limit (`proxy.resources`). The
chart's HA default is 100m CPU, which about 35 meshed pods, most of them on the
two `apps` nodes (4 CPU each, 53-55% requested on 2026-12-06), would turn into
~3.5 CPU reserved for proxies that use 1-2m (measured on the control plane's own
proxies, 2026-12-07). The measured use is on the dashboard.

A namespace or a workload that needs more sets the chart's annotations on its
pod template (or on the Namespace, for every pod in it):
`config.linkerd.io/proxy-cpu-request`, `proxy-cpu-limit`,
`proxy-memory-request` and `proxy-memory-limit`.

## Rolling back the CNI plugin

If pods stop being created on a node after a sync (their sandbox fails in the
CNI step), the plugin is the first suspect: it sits in every pod's creation.

1. Stop the plugin: pause the `linkerd` Application's auto-sync, or Argo CD
   recreates what you delete, then delete the DaemonSet
   (`kubectl -n linkerd-cni delete ds linkerd-cni`) or just its pod on the
   node. On `SIGTERM` the `install-cni` container removes what it added: the
   installer's `Remove()` takes the plugin out of the node's CNI config and
   deletes its binary and kubeconfig
   ([`cni-install/main.go`](https://github.com/linkerd/linkerd2-proxy-init/blob/cni-plugin/v1.7.1/cni-install/main.go),
   [`internal/cni/remove.go`](https://github.com/linkerd/linkerd2-proxy-init/blob/cni-plugin/v1.7.1/internal/cni/remove.go),
   tag `cni-plugin/v1.7.1`). The chart's `preStop` hook gives it 15 seconds.
2. Check it, read-only, on the node: `/etc/cni/net.d/10-canal.conflist` lists
   Canal's plugins and no `linkerd-cni` entry, and `/opt/cni/bin/linkerd-cni`
   is gone. A `.conflist` that still names `linkerd-cni` means the cleanup did
   not run (a `SIGKILL`, a node that lost power): edit the file to remove that
   one plugin entry, as root, on that node; Canal reads it again for the next
   pod.
3. While the plugin runs, it watches the directory with inotify and inserts its
   entry again whenever the file changes
   ([`watch_fs.go`](https://github.com/linkerd/linkerd2-proxy-init/blob/cni-plugin/v1.7.1/internal/cni/watch_fs.go)),
   so an entry removed by hand is put back. Stop the DaemonSet first. Whether
   Canal rewrites its conflist on its own (it does when its pods restart, as in
   the MTU roll) matters only then: the plugin adds its entry again.

Pods already running keep the redirect rules they were created with; those
meshed pods lose them only when they restart.

With the plugin stopped, its repair controller stops too: a meshed pod created
meanwhile fails its validator and stays failed until the plugin is back and
deletes it, or you do.

## Meshed namespaces

A namespace is meshed by `linkerd.io/inject: enabled` on its Namespace
manifest, in the application's own repo directory, together with the rules
below. A namespace that denies by default admits:

- **Egress** to the control plane in `linkerd`: TCP 8080 (identity), 8086
  (destination) and 8090 (policy), on pods labelled
  `linkerd.io/control-plane-component`.
- **Ingress** from Prometheus (`monitoring`, `app.kubernetes.io/name:
  prometheus`) to the proxy's admin port, TCP 4191.
- **Ingress from a meshed peer** on the application's port as before, and on
  TCP 4143, the proxy's inbound port: a meshed client's proxy connects to a
  meshed pod on 4143, not on the application's port, and the pod's proxy
  forwards to the application. **Every rule that admits a meshed peer lists
  4143, Traefik's included**: Traefik is meshed, so its rule in each meshed
  namespace carries it. Without it, meshing Traefik drops that namespace's
  traffic: #1020 did, every meshed backend answered 504, and #1022 reverted
  it.

A namespace with default-deny egress whose sync hooks run before wave 0 needs
these policies, the control plane's egress above all, at a wave no later than
its first hook. Otherwise the hook's proxy never gets its identity and the
sync waits forever (Matchmark, 0xc0-labs/gitops#1004). `cauce-staging` has them
in wave 0, before its first hook, the migration at wave 1.

A namespace may also set `config.linkerd.io/default-inbound-policy: deny` on
its Namespace, with a `Server` for each port that must answer and an
`AuthorizationPolicy` by ServiceAccount (Linkerd's own probes keep passing
while a `Server` has no route). `cauce-staging` is the first
(`apps/cauce/README.md`, Mesh).

**Mesh a dependency in two steps, and never the one a sync gate calls.**
`cauce-staging`'s first change meshed its identity provider along with its
callers, and the sync failed at the Job that calls the provider
(0xc0-labs/gitops#1017, reverted by #1027); the cause was not kept. What the
incident teaches, whatever it was:

- The first step puts a server's proxy in front of it with
  `config.linkerd.io/default-inbound-policy: all-unauthenticated` and no
  `Server`, so it admits every caller, meshed or not, and the callers still
  reach it. Only then the `Server` and its policies.
- `audit` does not preview a policy that sits on routes: a route's
  authorizations come from the `AuthorizationPolicy`s that target that route
  alone, so a `Server` with routes denies in audit mode too. It previews only
  a port with no `Server`, or a `Server`'s own policies.
- A `Server` with routes gets **no probe route** from Linkerd (only one
  without routes does: `http_routes` in the policy controller's index): the
  probe paths are a route of their own, authorized for the kubelet's networks,
  or the pod's probes are refused and it restarts. An unmeshed scraper has no
  identity either, so its path is a route authorized by network.
- While a server is out of the mesh, a meshed caller that must not change
  skips the proxy for its port (`config.linkerd.io/skip-outbound-ports`): its
  bytes are what they were.
- **A Service port marked `kubernetes.io/h2c` (or `http`) makes every meshed
  caller's proxy skip protocol detection and expect that protocol from the
  application.** The policy controller maps `appProtocol` to the protocol and
  it wins over `opaque-ports`. A client of such a port must speak it, with
  prior knowledge for h2c, or its connection is reset: shown in the cluster
  against Cauce's Zitadel (`curl --http2-prior-knowledge` `200`, `--http1.1`
  and `wget` reset). It is the caller's side: whether the server is meshed
  does not matter, so it appears the day a caller leaves
  `skip-outbound-ports`. Changing the `appProtocol` is for a server that does
  not serve the protocol; for one that does, the clients change.
- **A protocol where the server speaks first, to an address outside the
  cluster's networks, waits the proxy's 10 seconds on every connection**,
  whatever the default opaque ports say: shown in the cluster on SMTP
  (port 587, listed in `opaquePorts` of `linkerd-config`) from Cauce's
  staging, where each mail's connection logged `Continuing after timeout:
  10s` in the caller's `linkerd-proxy` and the request that sent it took
  12 s. The caller skips the proxy for that port
  (`config.linkerd.io/skip-outbound-ports`); the mail server's addresses are
  public, outside `LINKERD2_PROXY_DESTINATION_PROFILE_NETWORKS`.
- A would-be refusal reads from the receiving proxy's
  `inbound_http_authz_deny_total` and `inbound_http_route_not_found_total`
  (requests), `inbound_tcp_authz_deny_total` (connections); a request let in
  shows in `request_total{direction="inbound"}` by `client_id` and `tls`
  (`tls="no_identity"` is a plain caller). Keep them before reverting: the
  pods and their logs go with a revert.

The control plane's side is `network-policy.yaml` here: it admits the three
ports from any namespace and the proxies' and controllers' metrics ports from
Prometheus.

## Traefik

The `traefik` namespace is meshed (`platform/traefik`) for what Traefik sends,
not for what it receives. Linkerd's
[ingress guide](https://linkerd.io/2-edge/tasks/using-ingress/) says Traefik
needs `linkerd.io/inject: ingress` because it connects to a pod's address,
and that every route then names its Service in an `l5d-dst-override` header,
which the ingress must also strip from clients, on every route, or it is an
open relay. Traefik here connects to a pod's address and no route carries
the header: Linkerd's outbound proxy resolves a meshed pod's address to its
identity, so the hop to a meshed backend is mutual TLS without `ingress` mode.
The hop goes to the pod's inbound proxy, so each meshed namespace admits
Traefik on 4143 (Meshed namespaces). A backend that needs the Service's own routes or policies adds
`traefik.io/service.nativelb: "true"` to its Service, so Traefik connects to
the Service's address, which is the guide's other form.

- **The entrypoints skip the proxy** (`config.linkerd.io/skip-inbound-ports:
  8000,8443,8444`). An inbound proxy connects to the application from the
  loopback address, so Traefik would see no client: `forwardedHeaders`, the
  CrowdSec bouncer and the NetworkPolicy's load balancer addresses all rely on
  the real one. Traefik terminates TLS there, so the proxy would only see
  opaque bytes. Metrics (9100) and probes pass through the proxy.
- **The annotation is per Service.** Moving all of them at once
  (`providers.kubernetesGateway.nativeLBByDefault`) is a decision for when more
  namespaces are meshed.

## Observability

`monitoring.yaml` holds two `PodMonitor`s: the control plane's admin
endpoints, and one that scrapes the `linkerd-admin` port of every pod carrying
a proxy, in any namespace, so meshing a namespace needs no change here.
Grafana's `Linkerd` dashboard, in the `Platform` folder
(`platform/kube-prometheus-stack/dashboards/platform/linkerd.json`), shows the
control plane's and the proxies' memory and CPU, and the latency the proxies
measure. Its namespaces come from the data. The proxies report the request's
whole time, the application's included, so the latency panel bounds the added
latency from above: compare a workload before and after it is meshed.
