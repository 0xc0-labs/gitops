# Linkerd

The platform's service mesh (workspace#349, operator decision 2026-12-06):
mutual TLS between meshed pods, and the proxies' metrics. This directory
deploys its control plane and its CNI plugin. No application namespace is
meshed from here: each one opts in from its own manifests.

| Piece | Where | Notes |
|---|---|---|
| `linkerd-crds`, `linkerd-control-plane` | namespace `linkerd`, `restricted` | identity, destination (with the policy controller) and the proxy injector, one replica each |
| `linkerd2-cni` | namespace `linkerd-cni`, `privileged` | a DaemonSet on every node, the sandbox node included |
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
- Renovate may propose a new tag. **Nobody merges it automatically**: it is
  read (the release notes of the edge release), tried on staging (a meshed
  staging namespace, once one exists) and merged by hand, with the digests
  bumped in the same PR. This repo holds no Renovate configuration to mark
  the package, so the rule is kept here and in review.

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
  proxy's network validator fails it; Kubernetes restarts it once the plugin is
  there.
- **Native sidecar.** The proxy is an init container with `restartPolicy:
  Always` (2.20's default), so a Job or CronJob pod ends when its main
  container does.
- **`platform/admission-policies`.** The two policies look at a pod's
  `nodeSelector` and affinity in namespaces labelled `0xc0.cc/pool: apps`; the
  injector adds neither, so an injected pod passes as before. `linkerd` and
  `linkerd-cni` carry no pool label and their pods set no selector.

## Meshed namespaces

A namespace is meshed by `linkerd.io/inject: enabled` on its Namespace
manifest, in the application's own repo directory, together with the rules
below. A namespace that denies by default admits:

- **Egress** to the control plane in `linkerd`: TCP 8080 (identity), 8086
  (destination) and 8090 (policy), on pods labelled
  `linkerd.io/control-plane-component`.
- **Ingress** from Prometheus (`monitoring`, `app.kubernetes.io/name:
  prometheus`) to the proxy's admin port, TCP 4191.
- **Ingress between meshed pods** on the application's port as before, and on
  TCP 4143, the proxy's inbound port, when a client reaches a server over
  mutual TLS.

The control plane's side is `network-policy.yaml` here: it admits the three
ports from any namespace and the proxies' and controllers' metrics ports from
Prometheus.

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
