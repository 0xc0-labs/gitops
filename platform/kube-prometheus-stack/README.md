# kube-prometheus-stack

Prometheus and Grafana in the `monitoring` namespace. Grafana is the one view
of the cluster: metrics from Prometheus, logs from Loki (`platform/loki`),
traces from Tempo (`platform/tempo`), and the alerts (workspace#290).

## What runs

| What | How |
|---|---|
| Prometheus | One replica, 30 days of retention (`retentionSize` 16 GB, under the 20 Gi Longhorn volume), a scrape every minute. Selects every ServiceMonitor, PodMonitor, Probe and PrometheusRule in the cluster, not only the chart's. Requests 200m / 1.5 Gi, memory limit 3 Gi |
| OTLP | Prometheus's OTLP receiver is on. The collectors' gateway (`opentelemetry-collector`) sends it the metrics it receives over OTLP, the applications'. The collectors scrape nothing: Prometheus scrapes the ServiceMonitors itself |
| Alertmanager | Off: alerting is Grafana's (Alert rules, below) |
| Grafana | `https://grafana.int.0xc0.cc`, WARP only; the chart's default dashboards and ours (Dashboards, below); Prometheus, Loki and Tempo (`platform/loki`, `platform/tempo`) as data sources, Tempo and Loki linked by trace ID; no persistence. The `grafana` container requests 384Mi and is limited to 1Gi |
| node-exporter, kube-state-metrics | As the chart ships them. node-exporter tolerates the `apps` and `sandbox` pool taints, so every node reports. kube-state-metrics also exports each `HTTPRoute`'s hosts and the labels of the Namespaces ([What Prometheus knows](#what-prometheus-knows-of-a-route-and-of-an-application)) |
| The operator | No admission webhooks |

The CRDs are `prometheus-operator-crds`': the chart's own are off, so each CRD
has one owner. Keep that component on the operator's version.

## Alert rules

Alerting is Grafana Alerting's, not Alertmanager's (operator, 2026-11-25: «no
se podría usar mejor grafana alerts? me gustan más»): one place for rules,
silences and destinations, with rules over Loki as well as Prometheus. Alertmanager
is off and Prometheus has none to send to.

| Where | What |
|---|---|
| `alerting-rules.yaml` | The Grafana-managed rules, in the folder `Platform`, group `platform`, evaluated every minute. Provisioned from git as a values file of the chart, so an edit made in the UI is lost on a restart |
| The chart's default `PrometheusRule`s | Kept, and evaluated by Prometheus. Grafana lists them read only, as data-source-managed rules: the cluster's state, not something to edit here. Those about Alertmanager, and `Watchdog` and `InfoInhibitor`, are off |

Each Grafana rule is a query (`A`), the last value of each series (`B`) and a
threshold (`C`), with a `summary` and a `runbook_url`. A comment above it says
which default rule or which component's metric its expression comes from. They
cover a volume above 80% of its bytes or inodes, a node `NotReady`, a pod
restarting or OOMKilled, a Vault pod sealed, a certificate an hour past its renewal time or not Ready, or cert-manager's metrics gone,
a degraded Longhorn volume, etcd without a leader or a member down, a node's
root filesystem above 85%, a Deployment or StatefulSet short of replicas, a
target down, the collectors failing to export, and, as the example of a log
rule, error lines per namespace in Loki.
A second group, `cloudflare`, in the same folder, watches the edge's 5xx share
and the tunnel connectors ([Cloudflare](#cloudflare)).

To add one, copy a rule in `alerting-rules.yaml` with a new `uid`. The file goes
through Helm's `tpl`, so write no pair of braces in it. Grafana stores a
query's model and the annotations as written, so write a `$` once there; in a
title, a label and a group's name or folder it expands `$NAME` from its
environment, so a literal `$` is `$$` there.

- `noDataState` is `OK` on every rule: a series that does not exist is not an
  alert. A metric that never arrives (Vault's, cert-manager's, Longhorn's) is
  caught by `Prometheus target down`, if its target exists.
- The collectors' metrics reach Prometheus through a `ServiceMonitor` in
  `opentelemetry` (`platform/opentelemetry-collector`).
- Not covered: the PBS Storage Box's usage. No metric for it reaches
  Prometheus.

### Where alerts go

Nowhere yet. The notification policy is Grafana's default and no contact point
exists, so alerts show in Grafana (`Alerting`, `Alert rules`) and reach nobody
until a contact point is chosen (workspace#290). Contact points carry secrets:
they come from Vault, as a later change.

## Grafana

Reached over WARP at `https://grafana.int.0xc0.cc`, on the Gateway's `internal`
listener. Its admin login is the operator's secret, written as [`vault`'s
README, Writing or rotating a secret][vault-write] says:

| Vault | Keys | Read by |
|---|---|---|
| `platform/grafana/admin` | `admin_user`, `admin_password` | Grafana, through the Secret `grafana-admin` |
| `platform/grafana/oidc` | `client_id`, `client_secret` | Grafana, through the Secret `grafana-oidc` and the variables `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`, which `auth.generic_oauth` expands |
| `platform/grafana/cloudflare` | `api_token` | Grafana, through the Secret `cloudflare-api` and the variable `CLOUDFLARE_API_TOKEN`, which the data source `cloudflare` expands (Cloudflare, below) |

People sign in with Cloudflare Access (`auth.generic_oauth`, callback
`https://grafana.int.0xc0.cc/login/generic_oauth`), as `Admin`. Admission is
Cloudflare's: its application for Grafana admits only the GitHub team
`0xc0-labs/admins` and the operator's emails, so every user Grafana sees is an
administrator. The role comes from the configuration on every login, since
Grafana's database does not outlive its pod. The local admin login stays as
break-glass, for when Cloudflare fails.

Until the admin secret is written, Grafana's pod waits for the Secret and the rest runs.
Vault Secrets Operator restarts Grafana when the secret changes. Dashboards
and data sources come from git: an edit made in the UI is lost on a restart.

## Dashboards

Every dashboard is provisioned from git and read-only in the UI. The chart's
defaults cover the Kubernetes ones; the rest are JSON files in
`dashboards/<folder>/`, each turned by `kustomization.yaml` into a ConfigMap
labelled `grafana_dashboard: "1"` with a `grafana_folder` annotation, which
Grafana's sidecar loads into that folder: `Kubernetes`, `Platform`,
`Applications`, `Traces`, `Hetzner`. `Estate` is the exception: Grafana's home dashboard,
mounted as a file (`values.yaml`). The component's `Prune=false` reaches the
ConfigMaps: deleting a dashboard's entry leaves its ConfigMap to delete by
hand.

To add one, put its JSON in `dashboards/<folder>/<name>.json` with a stable
`uid`, `"id": null` and its data sources as `{"type": "prometheus", "uid":
"prometheus"}` (`loki`, `tempo` likewise), then add a `configMapGenerator`
entry beside the others with its folder. One ConfigMap per dashboard: Argo CD's
last-applied annotation caps one near 256 KiB.

Every request figure on the Traefik panels (counts, rates, shares by status,
availability and latency quantiles) selects `protocol="http"`. Traefik
records a websocket's or a stream's whole lifetime as the duration of its
request, so a page that keeps a socket open made p95 read the histogram's
top bucket (10 s) over requests that took milliseconds, and counted the
socket as a request. The Apps board's `Connections` card counts the rest
(`protocol!="http"`) and reads — for an application with none. Figures from
traces, the edge's analytics and the browsers' measurements are untouched.

The Apps and Web vitals boards find the applications by themselves (#826):
their selectors and what hangs from them (environment, signal names, whether
the site carries RUM) read `application:namespace:info` and
`traefik_service:route:info` ([What Prometheus
knows](#what-prometheus-knows-of-a-route-and-of-an-application)), so a new
application whose Namespace declares `0xc0.cc/application` and
`0xc0.cc/environment` appears with its panels working and no change to a
board. The Apps board's Edge row finds the application's Cloudflare zone the
same way: the zone's tag is the account's, which no metric of the cluster
carries, so the hidden variable `edge` asks the `cloudflare` data source for
the account's zones and keeps those whose name is, or is a parent domain of, a
public host of the application (`application:route_host:info`, read by the
hidden variable `hosts`). No board holds a list of zones. On Web vitals, the
`signal` variable lists the service names Loki holds for the selected
applications' signals (`signal_names`, the hidden variable `signals`), so an
application and its components, such as a site and its CMS's admin, read
together with All or apart.

### The boards

| Board | `uid` | For |
|---|---|---|
| Estate | `home` | The estate on one screen: a health score, the KPI strip, the map of pools and nodes, traffic from entrypoint to service, the edge, golden signals per public site, the tools behind WARP, memory by pool, the log pulse and the latest errors, pool capacity, and changes |
| Apps | `apps` | One application, chosen with `app`: header, availability against its SLO, web vitals, traffic, top pages and devices, the site at the edge, two releases compared, latency, errors and pods |
| Matchmark | `matchmark` | Its API, the factory worker and Temporal, and its tasks while they run |
| Web vitals | `applications-rum` | Real-user web vitals across the sites, from Faro |
| Traces / Overall, Traces / By service | `traces-overall`, `traces-by-service` | Spans, latency and the service map, for every service or one |
| Argo CD, Traefik, Vault, Longhorn, CrowdSec, Kubernetes / Events | `argocd`, `traefik`, `vault`, `longhorn`, `crowdsec`, `kubernetes-events` | The platform, each trimmed to what this estate uses; the `Platform` menu lists them by the tag `platform` |
| Right-sizing | `rightsizing` | What every workload asks for against what it used over the range (7 days by default): idle reservation, the pools, asked against used per workload, the memory reservation by namespace, and the containers closest to trouble with the change to make. In `Platform`, and linked from Estate's Pool capacity |
| Cloudflare | `cloudflare` | The edge, every zone, over the range (24 hours by default): requests, edge 5xx, cache hits, threats blocked and connectors up; requests by zone and by status class; countries; WAF events by rule and action; each connector's connections, requests and errors. In `Platform`, and linked from Estate's Edge ([Cloudflare](#the-boards-1)) |
| Hetzner auction | `hetzner-auction` | Hetzner's server auction as a market, as the auction watcher records it, over the range (90 days by default) and for the selection the filters make: prices, activity, how the market splits, how long offers last, the live and recent offers and the kinds. In `Hetzner`, apart from every other board ([Hetzner auction](#hetzner-auction)) |

#### Right-sizing

A workload is a Deployment, StatefulSet or DaemonSet; each container counts
at its largest across the workload's pods. Jobs, CronJobs and static pods
(RKE2's control plane) are left out of every block but Pools, which counts
every running and pending pod. Used is the 95th percentile of the 5-minute
CPU rate, and the maximum of the memory working set, over the range.

| State | When |
|---|---|
| idle | used under 30 % of the request |
| fits | 30 to 100 % |
| short | over 100 % of the request |
| near limit | a container's memory maximum over 80 % of its limit; wins over the others |
| unset | no request |

The suggested change: request at p95 × 1.2, memory limit at the maximum ×
1.5, rounded up to 10m and 16 MiB. The `Based on` card says how much of the
range Prometheus holds, so a short history is not read as a full week, and
until the history fills the range, each chart of At the edge starts at its
first sample.

Names drop the namespace beside them and the chart release they repeat:
`rke2-coredns-rke2-coredns-autoscaler` in `kube-system` reads
`coredns-autoscaler`. The tooltip gives the full name.

The memory treemap folds what is too small to read: inside a namespace, the
workloads under 8 % of its memory become one "N others" tile, and the
namespaces under 2 % of the total one "other namespaces" group. A folded
tile's state is its members' together, unless one is near its limit. The
panel lays the treemap out itself, on a `custom` series, rather than with
ECharts' `treemap`, which draws its tiles opaque and gives a label no measure
of its tile: a name shows whole, broken only after a hyphen, or not at all.

Every query runs once, in the strip of cards; the other blocks read its
frames through the `-- Dashboard --` data source, and each query carries a
`q` label that names it for the panels' code.

### Design

One look across every board, a control room (operator, 2026-11-25).

- **Palette.** Grafana's dark ground, every panel transparent over it. Where a
  block draws its own surface: `#10151C`, inner `#0D1218` / `#131A23`, lines
  `#1F2733`. Text `#E7ECF3`, secondary `#C9D2DE`, labels `#8D99AB`.
- **Status.** ok `#34D399`, warning `#FBBF24`, critical `#FB7185`, and always
  with a word or a sign beside the colour (`● ready`, `▲ higher`).
- **Series.** blue `#60A5FA` for traffic, requests and CPU; amber `#F59E0B`
  for latency and memory; violet `#C4B5FD` and cyan `#7DD3FC` for the rest.
  Pools: infra cyan, apps amber, sandbox violet.
- **Type.** Grafana's Inter. The Business Text blocks set numbers, names and
  versions in Roboto Mono, labels small, uppercase and letter-spaced, and
  headings in Space Grotesk where the browser has it. Grafana's own panels
  take no font setting.
- **Stats.** Each board opens on one strip of cards, 3 rows tall, drawn by
  Business Charts: the label, the value in Roboto Mono with its unit, coloured
  by its threshold, and one small line under it (per hour, "of N", a share),
  short enough for the narrowest card at 1456 px and cut with an ellipsis
  past it. No change across the range. A thin line only under a continuous
  signal (requests), never an area, never under a ratio.
- **Low traffic.** What the estate serves is a few requests an hour, so a
  count is a total over the range (`increase(…[$__range])`) and a chart
  counts per hour, never per second. A percentile needs enough samples in
  its window (20 for a card, 10 for a point) or reads `—`. Rows and series
  without data are left out, and a gap stays a gap (`spanNulls` off, lines
  linear or stepped, never smoothed).
- **Names.** A Traefik backend is a short key server side, its Service as
  `<namespace>-<service>` or `rum-<site>` for a site's Faro route. Estate
  names a service by its host, read from the metrics ([What Prometheus knows
  of a route](#a-route)): a site's RUM rule is `RUM (<host>)`, and a service
  without a host keeps the name Traefik gives it. A board not yet moved to
  that keeps one list of readable names (`DISPLAY`): value mappings on a
  table, rename transformations on a chart, a lookup in Business Charts'
  code. A Tempo value comes back quoted: a rename takes the quotes off.
- **Public and WARP apart.** Estate's cards count `websecure` alone; what
  reaches the `internal` entrypoint has its own block.
- **Layout.** A KPI strip first, then the blocks that matter most, above the
  fold at 1512×800; sections are open rows, none collapsed.
- **Navigation.** The board links across the top, in this order on every
  board: Estate, Apps, Matchmark, Web vitals, Traces, Platform. A row of
  Golden signals opens the App board with its app.
- **Annotations**, on every board, off by default with their toggles at the
  top: `Argo CD syncs`, one point per sync, an increase of
  `argocd_app_sync_total`; `Releases`, one point where a new image tag of
  ours first appears in an application's namespace (`application:namespace:info`,
  [An application](#an-application)), from `kube_pod_container_info`, which is
  also how a promotion shows. Estate
  lists both in its Changes table. OpenTofu applies leave no metric.

### Sources

| What | Where it comes from |
|---|---|
| Node pools | `kube_node_labels{label_0xc0_cc_pool}`: kube-state-metrics exports the `0xc0.cc/pool` label (`metricLabelsAllowlist` in `values.yaml`) |
| Node hypervisor | `kube_node_labels{label_0xc0_cc_hypervisor}`: the `0xc0.cc/hypervisor` label, which `infrastructure`'s inventory sets on each node, exported the same way |
| Node CPU and memory | node-exporter, named by `node_uname_info`'s `nodename` |
| Workloads, requests and use | A pod's workload from `kube_pod_owner`, through `kube_replicaset_owner` for a Deployment; `kube_pod_container_resource_requests` and `…_limits`; cAdvisor's `container_cpu_usage_seconds_total`, `container_memory_working_set_bytes` and `container_cpu_cfs_*` (only where a CPU limit is set) |
| OOM kills | A change of `kube_pod_container_status_restarts_total` while `kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}` holds |
| Traffic, golden signals, availability | Traefik's `traefik_entrypoint_*` and `traefik_service_*`. Estate joins each service to its route's host and namespace (`traefik_service:route:info`); the other boards read a service as the part of `exported_service` after `-svc-`, and an application as the namespace after `httproute-` |
| Service maps, calls between services | The collectors' `servicegraph` connector (`traces_service_graph_*`). Peers known only by a pod IP, or `unknown`, are Traefik's backends that send no spans: the panels leave them out |
| Versions | The image tag in `kube_pod_container_info`'s `image_spec`, `service.version` on spans, `app_version` on Faro's lines |
| Web vitals, pages, devices, browser exceptions | Faro's lines in Loki: `kind` (structured metadata) tells them from the container logs; one vital per `type=web-vitals` line, `value_<vital>`; the orchestrator's probes (`app_environment=probe`) left out |
| Log levels | Loki's `detected_level`, set to lower case in the query |
| Vault tokens | `vault_token_count_by_auth` and `…_by_ttl`, periodic gauges, read through `last_over_time(…[15m])`. No audit device is enabled, so there is no audit panel |
| Longhorn | Each volume metric comes from several managers and its `node` is the reporter's: read once per volume (`max by (volume)`). Replicas per node from `longhorn_replica_info` |
| Matchmark's tasks | `matchmark.task` and `matchmark.attempt` spans, which exist only while tasks run: the panels say "no tasks in this range" otherwise, and `app` and `project` are free-text filters |

### Plugins

`grafana.plugins` in `values.yaml`, pinned, downloaded at each start:

| Plugin | For |
|---|---|
| Business Charts, `volkovlabs-echarts-panel` | Every board's strip of cards, the traffic sankey, the memory sunburst, the web vitals gauges, Apps' release comparison and slowest operations, which group by a label no stock panel can pivot on, and every block of Right-sizing |
| Business Text, `marcusolsson-dynamictext-panel` | The estate's health ring, drawn in CSS: its sanitizer strips `<svg>` |
| Infinity, `yesoreyeram-infinity-datasource` | The data sources `cloudflare` (Cloudflare, below) and `hetzner-auction` (Hetzner auction, below). Maintained by Grafana Labs; 4.1.8 supports Grafana 12.2.5 and later |

Estate's map is drawn by Business Charts from the data: the pools as bordered
groups side by side, each holding a fixed-width tile per node of
`kube_node_labels`, with CPU and memory from node-exporter and pods and Ready
from kube-state-metrics. A pool is the node label `0xc0.cc/pool`; its colour is
its place among the pools (the larger first), and its subtitle is its number of
nodes, and «tainted» when `kube_node_spec_taint` says so of every node in it.
Nothing in it names a node, a pool or a machine. The pools are drawn in one row,
wrapping when the panel is too narrow for it. When the nodes carry the label
`0xc0.cc/hypervisor` (set by `infrastructure`, exported through
`metricLabelsAllowlist`),
the map draws a box per hypervisor around its pools, with no change to the
board. No metric lists the machines outside the cluster, so none is drawn; the
tunnels' connectors, the only ones scraped, are in Edge.

## What Prometheus knows of a route and of an application

The one place a board's author reads before writing a name, a filter or a
join (operator, 2026-12-01): nothing in a dashboard is written by hand per
service, application, site, tool, node or machine. A board asks Prometheus for
the fact; where Prometheus cannot give it, the name stays as it arrives, or the
panel goes.

### A route

kube-state-metrics reads every `HTTPRoute` through its custom resource state
(`kube-state-metrics.customResourceState` in `values.yaml`). Its access is one
rule beyond the chart's list and watch of CRDs: `list` and `watch` on
`httproutes`, no Secret and no other resource.

| Series | Labels | What |
|---|---|---|
| `kube_httproute_hostname` | `namespace`, `route`, `host`, `public` | One series per hostname of each route |
| `kube_httproute_primary_hostname` | the same | The route's first hostname, one series per route that has one |

`public` is `"true"` on a route that carries `gateway.0xc0.cc/public` and
absent on one that does not.

Traefik names a service `httproute-<namespace>-<route>-gw-…`, and neither
that name nor its metrics carry the host. Two recording rules
(`recording-rules.yaml`) join the two sides, so no query does:

| Series | Labels | What |
|---|---|---|
| `traefik_service:name:info` | `exported_service`, `route_key`, `entrypoint`, `rum` | One series per Traefik service, with what its name says |
| `traefik_service:route:info` | the same, and `route_namespace`, `route`, `host`, `public` | One series per Traefik service, with its route's host |

Read a service's host by joining on Traefik's own name, from any
`traefik_service_*` series:

```promql
traefik_service_requests_total
  * on (exported_service) group_left (host, route_namespace, entrypoint, rum)
  traefik_service:route:info
```

- **The Traefik board** names a service by that join, with the host as its
  name and ` (RUM)` after it for a site's Faro route; a service with no host
  keeps the name Traefik gives it.
- **The key.** A namespace and a route name joined by a hyphen cannot be split
  apart, so the rule builds the same `httproute-<namespace>-<route>` on the
  route's side and joins there; no query splits a name.
- **Several hosts.** `host` is the route's first hostname, so a service has
  one host and the join cannot multiply series. The others are in
  `kube_httproute_hostname`, and `application:route_host:info` (below) lists
  every host of an application. Every route on Traefik's Gateway has one host
  today, a second one being its own route (`offby1-cc-www`, a redirect).
- **No host.** A route without hostnames inherits its listener's, which no
  metric says, so it has no series in either `kube_httproute_` metric. Three
  routes in `matchmark` (`claude`, `model-calls`, `tracker-mcp`) are such
  routes, but attach to Matchmark's own Gateway, not Traefik's: Traefik has no
  service for them. Were one on Traefik's, its service would stay in
  `traefik_service:route:info`, without `host`, `route_namespace` and
  `route`: a query that joins `host` finds it absent and leaves the name as it
  arrives.
- **RUM.** A site's browsers send their Faro lines through a rule of the
  site's own route whose backend is the collector's Service
  (`opentelemetry/otel-gateway`). `rum` is `"true"` on a Traefik service whose
  backend is that Service, whichever the site and whichever the rule's
  position in its route, and absent on every other: select it with
  `rum="true"`, leave it out with `rum!="true"`. The rule lives in
  `traefik_service:name:info`, once.
- **Entrypoint.** `entrypoint` is `websecure`, `internal` or `web`, read from
  the service's name.

### An application

An application is a namespace whose manifest carries `0xc0.cc/pool: apps`,
the label that places its pods (`platform/admission-policies`). What a board
needs of it comes from labels its Namespace declares, which kube-state-metrics
exports as `kube_namespace_labels` (`metricLabelsAllowlist` in `values.yaml`),
and from its routes:

| Fact | Where it comes from | Series |
|---|---|---|
| Which namespaces are applications | The Namespace's label `0xc0.cc/pool: apps`, already there | `application:namespace:info` |
| Its name, shared by its environments (`artistlabco-com` for both its namespaces) | The Namespace's label `0xc0.cc/application`, added to each application's Namespace manifest | `application` on `application:namespace:info` |
| Its environment, `prod` or `staging` | The Namespace's label `0xc0.cc/environment`, added the same way | `environment` on `application:namespace:info` |
| The names its browser signals and its traces carry | Each application's own settings (`OTEL_SERVICE_NAME`, Faro's app name, the collector's allowlist), which follow one rule: the application's name, or that name and a component after a hyphen (`artistlabco-com`, `artistlabco-com-cms`, `matchmark-api`) | `signal_names` on `application:namespace:info`, the regex of that rule: `service_name=~"<signal_names>"` |
| Its public hosts | Its routes' hostnames, those with `public="true"` | `application:route_host:info` |

`application:namespace:info` has the labels `namespace`, `application`,
`environment` and `signal_names`; `application:route_host:info` has
`namespace`, `application`, `environment`, `route`, `host` and `public`, one
series per hostname. `application` and `environment` are absent on a
namespace that does not declare them. A new application's Namespace declares
both, and names its signals by the rule.

What Prometheus does not know:

- A component that brings its own service name, and keeps it (RustFS and
  Temporal in `matchmark`), does not match `signal_names`. The rule describes
  the application's own signals.
- The Cloudflare zone of a host. It is the account's, not the cluster's: the
  zone's tag is in [Cloudflare](#what-the-zones-expose).
- `signal_names` is a rule, not a reading of the signals: an application that
  names its service otherwise is not found, and nothing here fails when one
  does.

## Cloudflare

Cloudflare's edge analytics, and the tunnel connectors' metrics, workspace#305.

### The data source

`cloudflare` (`values.yaml`, `additionalDataSources`) is the Infinity data
source pointed at Cloudflare's GraphQL API, `https://api.cloudflare.com/client/v4/graphql`,
with `api.cloudflare.com` as its only allowed host and a bearer token from
Vault (`platform/grafana/cloudflare`, key `api_token`; the operator writes it,
as the Grafana section says). The token is read-only: Account Analytics Read
on all accounts, Zone Read and Analytics Read on all zones. It reaches Grafana
as an environment variable, expanded into `secureJsonData` when Grafana reads
its provisioning at start, so it is in no ConfigMap.

It is not an exporter. The lablabs exporter, which this replaced, never
queries a Free zone (its `FREE_TIER` only skips them), and every zone is Free.
Asking the API from Grafana needs no Deployment, no scrape and no metrics
store, and a board reads the dataset it wants. The price is that nothing is
kept in Prometheus: history is what Cloudflare keeps.

### What the zones expose

| Dataset | Window |
|---|---|
| `httpRequestsAdaptiveGroups` (status, country, host, path, cache, …) | 30-day queries, 31 days of history, pages of 10,000 |
| `firewallEventsAdaptive` | 30-day queries, 31 days of history |
| `httpRequests1hGroups` | 3 days |
| `httpRequests1dGroups` | 1 year |

The datasets named Adaptive are sampled. `httpRequestsAdaptiveGroups` needs a
filter on `datetime_geq` and `datetime_lt`, in ISO 8601: Infinity fills them
from the dashboard's range with `${__timeFrom:date:iso}` and
`${__timeTo:date:iso}`. Queries go to `viewer.zones(filter: {zoneTag: …})`.

A board holds no list of zones. The hidden variable `zones` asks Cloudflare's
REST API for the account's zones (`GET /zones`, Zone Read, 50 to a page): a
zone's tag is its value, its name its text, and every GraphQL query filters
with `zoneTag_in: ${zones:json}`. GraphQL answers carry the tag alone, so the
Cloudflare board reads the same list in a query of its own (`Z`) and its
Business Charts code puts each zone's name on its rows; a tag with no name
stays a tag. A zone that is added shows up with no change to a board. A
zone's colour is its place among the zones' names, from a palette of eight
that then repeats.

### An example query

Requests by status for the zones the `zones` variable holds, over the dashboard's range. In a panel: data
source `cloudflare`, type GraphQL, method POST, parser Backend (JSONata),
format Table, root selector `data.viewer.zones.httpRequestsAdaptiveGroups`,
columns `dimensions.edgeResponseStatus` (number) and `count` (number):

```graphql
query {
  viewer {
    zones(filter: {zoneTag_in: ${zones:json}}) {
      httpRequestsAdaptiveGroups(
        limit: 100
        filter: {datetime_geq: "${__timeFrom:date:iso}", datetime_lt: "${__timeTo:date:iso}"}
      ) {
        count
        dimensions { edgeResponseStatus }
      }
    }
  }
}
```

### Quota

Cloudflare allows 300 GraphQL queries per 5 minutes per token, and every panel
query and every rule evaluation counts. A board that uses it refreshes no
faster than every 5 minutes: Estate, Apps and Cloudflare refresh every 5.

### The boards

Every Cloudflare query of a board asks for all the zones it needs at once
(`zoneTag_in: ${zones:json}`: the hidden variable `zones` lists the account's
zones from Cloudflare's own API, so a zone that is added needs no change
here), with one alias per dataset and filter, and its JSONata root
selector flattens the answer into one table: a row per group, its kind in `q`,
then `zone`, `t` (the hour or the event's time), `k`, `s`, `r` (a WAF event's
rule: its description, or its ID when Cloudflare gives none) and the count in
`n`. Each query also returns one marker row (`ok`, `okb`, `okc`), so an answer
without groups is an empty block rather than an error, and a block whose query
failed is left out. A refresh costs two queries on Estate, one on Apps (for an
app behind WARP too, which asks for no zone and gets none) and three on
Cloudflare, whose other blocks read the cards' frames through `-- Dashboard --`.

| Where | What, and from which dataset |
|---|---|
| Estate, Edge | Requests per hour at the edge (`httpRequestsAdaptiveGroups`, every zone) against Traefik's `websecure` entrypoint, the origin; the edge's 5xx share; the top countries; what the WAF blocked (`firewallEventsAdaptive`); and each tunnel's connectors, one dot each, from the job `cloudflared` |
| Estate, Sites up · 30 d | The share of requests over 30 days that the edge answered with a status under 500, for every zone (`httpRequests1dGroups`, unsampled), or Traefik's view of the public sites when that query returns nothing: the routes marked `public`, a site's RUM rule left out. Infinity's macros take no offset, so the first day comes from the hidden variable `edge_since` |
| Apps, Edge | The app's zone at the edge: requests, cache hits, 5xx and top countries, kept to the app's public hosts (the hidden variable `hosts`). The hidden variable `edge` gives the zone, its tag as the value and its name as the text, from Cloudflare's own list of zones, and repeats the row. An app behind WARP has none, but Grafana still draws a repeat over an empty variable once: its row, titled Edge alone by the hidden variable `edge_title`, holds one line that says it is reached over WARP only |
| Cloudflare | The cards, then requests by zone and by status class, countries and WAF events, every zone; the tunnels from Prometheus |

Past 96 hours, a point of a chart is the hourly mean of several hours, so a
long range stays legible. The Adaptive datasets hold 31 days and take 30-day
queries: a range past 30 days fails. A 5xx counts Cloudflare's own answers too
(52x, and 530 when a tunnel has no connector); a cache hit is `hit`, `stale`,
`updating` or `revalidated`, over every request; blocked is an event that
blocked the request or challenged it.

### The edge 5xx alert

`edge-5xx-above-5` is a Grafana-managed rule on a backend query to this data
source: one GraphQL query for every zone (`zoneTag_in`) that returns the total
and the 5xx counts over the last 10 minutes, and a JSONata root selector that
keeps the zones with at least 50 requests and returns each one's 5xx share,
labelled with the zone's tag as GraphQL answers it: a rule has no dashboard
variable, so it holds no map of names (the boards get them from `GET /zones`).
A threshold above 5% fires per zone. A zone without enough traffic returns no
row, which is not an alert (`noDataState: OK`). The selector wraps the mapping
in `[ … ]`: an empty JSONata result is an error for Infinity, while an empty
array is an empty frame, which is NoData and so OK.

### Tunnel connectors

Prometheus scrapes the four cloudflared connectors as the job `cloudflared`
(`ScrapeConfig` in `scrape-configs.yaml`), on port 20241, with the labels
`tunnel` (`public` or `admin`) and `host`:

| Tunnel | Hosts |
|---|---|
| `public` | `vm-lb-01` `10.10.4.11`, `vm-lb-02` `10.10.4.12` |
| `admin` | `vm-access-01` `10.10.0.10`, `vm-access-02` `10.10.0.20` |

`infrastructure` opens `--metrics` on the connectors and the firewall from
`platform`. `cloudflared_tunnel_ha_connections`,
`cloudflared_tunnel_total_requests`, `cloudflared_tunnel_request_errors` and
`cloudflared_tunnel_active_streams` come from there. A connector holds four
connections to the edge: the alert `tunnel-short-of-connections` fires below
four, or when its target is down. `up{job="cloudflared"}` should be 1 for the
four hosts.

## Hetzner auction

The auction watcher's record (`platform/auction-watch`), read where it is
rather than copied into Prometheus or Loki, which keep 30 days where the record
keeps 400.

### The data source

`hetzner-auction` (`values.yaml`, `additionalDataSources`) is the Infinity
data source pointed at the watcher's Service,
`http://auction-watch.auction-watch.svc.cluster.local:8080`, with that URL as
its only allowed host and no authentication: the watcher's NetworkPolicy
admits Grafana's pods alone, and nothing of the network or of Vault changes
for it. A query names a view by its path, `/views/<name>.csv`, read as CSV by
the backend parser, its columns typed in the query so an empty field is no
value rather than a zero. The views, what a row is and their columns, are
described in [`platform/auction-watch/README.md`, The views][auction-views].
A price is the feed's monthly price in EUR, without VAT.

It sets `ignoreStatusCodeCheck`: a status of 400 and over comes back as a
frame, not as an error, with the status and the body in the frame's meta
(`meta.custom.responseCodeFromServer` and `meta.custom.data`). As an error,
Infinity drops the body, and Business Charts draws nothing for a panel one of
whose queries failed, so a refused filter blanked the whole board. The board's
code counts a frame with such a status as a view that failed; the tables,
which have no code, show their empty text.

### The board

`Hetzner auction`, `dashboards/hetzner/auction.json`, in the folder
`Hetzner`. It stands apart from every other board (operator, 2026-11-28): it
carries no board links and none of the estate's annotations, and no other
board links to it, the `Platform` menu included (it has no `platform` tag). It
follows Design for its look; Navigation and Annotations do not apply.

Each view is asked once, in the strip of cards, as a query whose `refId` is
the view's name with underscores (`market_daily` for `market-daily`, and
`breakdown_<by>` for each of `breakdown`'s four); every other block reads
those frames through `-- Dashboard --` and finds a view by that name, and the
tables pick theirs with a `filterByRefId` transformation. A view that fails or
comes back empty leaves its block saying so. A day is a UTC day, and the
board's time zone is UTC. Nothing on it reads the watcher's rules: the board
shows the market, not the operator's limits.

#### The filters

Seven variables at the top, each of the whole board: sent to every view that
takes them, as the query parameters of
[`platform/auction-watch/README.md`, Filters][auction-filters], so each narrows
every block (the feed's age alone takes none). Each has a description, shown on
hovering its label, of what it keeps:

| Variable | Sent as | Values |
|---|---|---|
| RAM | `ram_gb` | several, from the view `filters`: shown `64 GB`, sent `64` |
| NVMe | `nvme` | Any, With, Without |
| Datacenter | `datacenter` | several, from the view `filters`: the prefix, `FSN` |
| CPU | `cpu` | text, part of the CPU's name: `Ryzen 5`, `i7-7700` |
| Max price (EUR) | `max_price_eur` | a number: `90` |
| GPU, ECC | `gpu`, `ecc` | Any, Yes, No |

A control that belongs to one block stays on it, not among these: a filter
up there that left most of the board as it was read as one that did nothing
(gitops#766). Recent offers asks for a fixed 7 days, live and gone, and
its State column is filtered in the table's own header.

One more variable comes last, `Tables order`, and its label says what it
reaches: the two offers tables alone, which is why it is up there and not on
one of them. A single choice, sent as `order` to `live` and `offers` and to
no other view ([`platform/auction-watch/README.md`, Order][auction-order]):
Default (sends nothing), Same server together (`server`), RAM, then price
(`ram`), Cheapest first (`price`). Grafana's table cannot order by several
fields (Grafana 13.3.2: a click on a header sorts by that column alone, and a
second header replaces the first rather than adding to it), so the view
orders the rows and the tables show them as they come, with no sort of their
own. A click on a header still sorts by that column, over whatever is chosen.

It goes in the URL, `/views/live.csv?$__combineValues(order=,,__comma,${order})`,
not among the parameters: Infinity sends a parameter whose value is empty as
`order=`, and a view refuses a parameter it does not take even empty, so
Default, the custom value `*`, has to send no `order` at all. Infinity applies
its macros to the URL too, and drops the bare `?` when it adds the
parameters. So Default is never refused, not even by a watcher that does not
know `order` yet.

The views take an empty value as no filter, so "All" and "Any" send one: a
several-value variable's All is `*`, which Infinity's
`$__combineValues(,,__comma,${ram:csv})` turns into an empty string, and a
single choice's Any is the custom value `*` passed the same way, and two RAM
sizes go joined by a comma (`64,128`). A text box goes as typed.

The two lists read `filters` into a plain column (`ram`, `dc`) and compute
`__value` and `__text` from it: an Infinity expression cannot name a column
that starts with `__`, and of two columns with the same selector only the last
survives.

A value a view refuses is a `400` whose body is one line naming the filter and
what it accepts (`cpu: 1 to 40 letters, digits, spaces, . + -; got '…'`). The
data source lets it through (The data source, above), so the strip gives its
whole width to that line, and every other chart says the same line in place of
its data. Every message a chart draws wraps at its panel's own width, never
past it; the two tables say the views refused a choice and that the strip
says which. A refused `order` is named as the tables order, not a filter,
and the strip's hint is to set it to Default. Where a frame reached a block
without its meta, the line is rebuilt from the variables' own values, worded
as the view words it, for the two filters a person types.

#### The blocks

| Block | What, and from which view |
|---|---|
| The strip | Live now and of how many kinds; the cheapest live, its CPU and RAM from `live` (the lowest price among its rows, whatever their order); the median live, and what offers went for in the last 7 days; how many appeared and went in the last 24 hours (`overview`), each against the last 7 UTC days (`market-daily`); how fast half of them go (`overview`); the feed's age, ok under 2 minutes, warning under 15, critical past that (`summary`). A card's small line is about its own number, and has a shorter wording that the card takes when it is narrow, as with Grafana's menu docked |
| Prices | Each day's median price of the offers that went, the 25th to 75th percentile band and the lowest (`market-daily`); the live offers by price band (`live`) |
| Activity | Offers that appeared and went each day, and how many were live at its end (`market-daily`) |
| How the market splits | By RAM, CPU (the ten with the most offers in the record, drawn the most gone in the last 30 days first), datacenter and storage: the live offers and their median price, and those that went in the last 30 days and theirs (`breakdown`) |
| How fast offers go | Half and three quarters gone within, by price band and by how far under the kind's usual price (`lifetimes`); an offer whose kind has none counts under "kind too rare to compare", whatever the tables compare it with |
| Live offers | The live offers in the order of Tables order, by Default the ones furthest under their usual price first, each opening the offer at Hetzner in a new tab (`live`) |
| Recent offers | The offers first seen in the last 7 days, live and gone, in the order of Tables order, by Default the newest first, and how long each was listed (`offers`, `days=7`); State is filtered in its header, Grafana's column filter |
| Kinds | The kinds with the most offers, read as servers: their usual price, how many offers, how many live and the cheapest of those (`kinds`) |

#### The two offers tables

They read alike: the same columns, in the same order, with the same names,
units, colours and mark, and differ only where the table does.

| Column | Live offers | Recent offers |
|---|---|---|
| State | no | first, filtered in its header |
| Offer, CPU, RAM, NVMe, SATA, HDD, Datacenter, Price | yes | yes |
| Usual | yes | no: no room with the menu docked |
| vs usual, then the mark `▲▼` | yes | yes |
| First seen | no | yes, month-day and time |
| Time listed | yes, in its largest unit | yes, in its largest unit |

**Usual** is the view's `baseline_eur`: what servers with the same CPU, RAM and
drives went for, the median of the last 90 days, or, when too few of those
went, what servers with the same CPU and RAM went for, whatever their drives
(the group's, [`platform/auction-watch/README.md`][auction-views]). **vs
usual** is the price against it, computed in the board from `price_eur` and
`baseline_eur`; both stay numbers, so a click on their header sorts them.

**The mark** says the comparison and what it is against: `▼▼` 20 % or more
under (the watcher's threshold for a bargain), `▼` under, `=` the same, `▲`
over, under in green; with `≈` before it when the usual price is the group's
(`≈▼▼`, `≈▼`, `≈=`, `≈▲`); empty when there is none. A value mapping reads its
own column alone, so the mark is one number that holds both: vs usual plus
1,000,000 when the price is the group's, from the view's `baseline_is_group`
(`1` or `0`), and its mappings are ranges around 0 and around 1,000,000. It is
a `reduceRow` sum over the two rather than a binary step: a binary step adds
no field when one of its fields is missing, and a sum skips it, so a view that
does not send `baseline_is_group` (a watcher not yet synced) gives the mark
without `≈`. The view's `baseline_basis` says the same in words, for a person.

**Widths**, measured in Grafana 13.3.2 in a 1512 px window: a full-width table
is 1382 px with the menu closed and 1062 px with it docked. A cell is 14 px
Inter with 6 px of padding each side and a 1 px border; a header is 500
weight, and a sorted header shows an 18 px arrow after its name. CPU is the
one column with no width, at least 160 px (`Intel Xeon Gold 5412U` whole),
and every other column fits its widest usual value and its header: `● live`
and State's funnel, `2794012`, `128 GB`, `3.84 TB`, `FSN1-DC17`, `1006 EUR`,
`−50.7 %`, `≈▼▼`, `11-29 21:00`, `18.9 mins`. Live offers fits every header
with its sort arrow too (1014 px with CPU's 160). Recent offers has 901 px
beside CPU, so only vs usual, First seen and Time listed keep room for the
arrow; the other headers are cut by it while that column is sorted. No column
is under 50 px, Grafana's least.

Each block says what its numbers leave out, in its description and, where it
matters, under the chart. Lifetimes count only the offers the pod itself saw
appear, since 2026-11-22: the older rows, the seed's, were sampled every five
minutes. The datacenter is known only for those offers too, so a selection by
datacenter starts on the first day it covers (`covers_from`), marked on the
prices alone. Today is drawn as today so far.

The charts are Business Charts, which reruns a panel's code only when its data
changes and only resizes the canvas when the panel does. Every block here lays
itself out in pixels, so each one watches its own size (a `ResizeObserver` on
the chart's element) and draws itself again at the new width.

## Control plane

RKE2 exposes the control plane's metrics on the node's address (the
`rke2_server` role in `infrastructure`), within `platform`:

| Job | Port | State |
|---|---|---|
| etcd | 2381, HTTP | scraped |
| kube-controller-manager | 10257, HTTPS, bearer token, no verification | scraped |
| kube-scheduler | 10259, HTTPS, bearer token, no verification | scraped |
| kube-proxy | 10249 | **off**: RKE2 binds it to `127.0.0.1`, and the zone firewall admits no such port between the nodes. Its rules are off too |

node-exporter listens on 9100 of each node, and every node's target is up
(infrastructure#325).

## Pod Security

The namespace is `privileged` because node-exporter needs the host network, PID
and paths. No container in it runs privileged.

## NetworkPolicies

The namespace denies ingress by default. Grafana takes ingress from Traefik
alone; Prometheus from Grafana, the operator and the collectors' gateway
(OTLP). In the
namespaces that limit ingress and carry a ServiceMonitor (`cert-manager`,
`crowdsec`, `external-dns`, `longhorn-system`, `traefik`,
`vault`, `vault-secrets-operator`), Prometheus's pods may reach the metrics
port.

## Storage

Prometheus's volume, 20 Gi on Longhorn, is in PBS's nightly backup of the RKE2
VMs. A block is a handful of files every two hours, so the volume stays small
in files. Grafana keeps nothing.

[vault-write]: https://github.com/0xc0-labs/vault/blob/main/README.md#writing-or-rotating-a-secret
[auction-views]: ../auction-watch/README.md#the-views
[auction-filters]: ../auction-watch/README.md#filters
[auction-order]: ../auction-watch/README.md#order
