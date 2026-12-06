# opentelemetry-collector

The cluster's collector, in the `opentelemetry` namespace (workspace#290). It
is named after no backend: the applications send OTLP to one address and never
know Loki, Tempo or Prometheus.

## The one entry point

```
otel-gateway.opentelemetry.svc.cluster.local   gRPC 4317, HTTP 4318
```

A sender's namespace needs an egress rule to the pods labelled
`app.kubernetes.io/instance: opentelemetry.otel-gateway`, and an entry in
`otlp-from-senders` (`network-policy.yaml`). `apps/` and `platform/traefik` send here.

The operator names the Service it creates `otel-gateway-collector`; the
`otel-gateway` Service in `gateway.yaml` carries the agreed name.

## What runs

Both are `OpenTelemetryCollector` resources of the operator
(`platform/opentelemetry-operator`), on the contrib distribution, pinned by
digest.

| What | How |
|---|---|
| `otel-agent` | A DaemonSet on every node, the tainted pools included. Reads `/var/log/pods` (`file_log`), parses the severity and the org's JSON log line with its `trace_id` (as the old agent did), adds the Kubernetes attributes and exports to Loki over OTLP |
| `otel-gateway` | One Deployment on the `infra` pool. OTLP in; traces to Tempo, metrics to Prometheus, logs and the Kubernetes events to Loki |

Pipelines:

| Pipeline | From | To |
|---|---|---|
| agent `logs` | `file_log/std` | Loki |
| gateway `traces` | OTLP | Tempo, and the `service_graph` and `span_metrics` connectors |
| gateway `metrics` | OTLP, `service_graph` | Prometheus (`/api/v1/otlp`) |
| gateway `metrics/spanmetrics` | `span_metrics` | Prometheus |
| gateway `logs` | OTLP | Loki |
| gateway `logs/k8s_events` | `k8s_objects/events` | Loki |
| gateway `logs/faro` | `faro` | Loki |
| gateway `traces/faro` | `faro` | Tempo, and the `span_metrics` connector |

The `span_metrics` connector turns every span into Prometheus series for the
dashboards' aggregate panels (#984): `traces_span_metrics_calls_total` and
`traces_span_metrics_duration_seconds_{bucket,count,sum}`, by `service_name`,
`service_version`, `http_response_status_code`, `span_name`, `span_kind` and
`status_code`, with buckets from 2 ms to 30 s. Every dimension multiplies the
series, so one that grows with user data stays out: Matchmark's `matchmark.app`
and `matchmark.project` are not dimensions, and its domain panels read Tempo.
The pod and image attributes of the resource are dropped first.

The agent keeps how far it read each file in `/var/lib/otelcol` on the node
(`file_storage`), and its exporter queue too. A restart goes on from there;
without it, the agent read every file again and Loki rejected the old lines as
"too far behind". With no offset (a node's first run) it starts at the end.

## How the agent names a record

Loki indexes `service.name` as `service_name`, and a record without one
arrives as `unknown_service`. The agent sets it by one rule, for every pod:

1. The pod's `app.kubernetes.io/name` label, which `k8s_attributes` copies.
2. Failing that, the container's name (`k8s.container.name`), by
   `transform/service_name`.

The container name comes from the log file's own path
(`/var/log/pods/<namespace>_<pod>_<uid or hash>/<container>/`), which always
has it, so it needs no label and no list: RKE2's static pods, which carry no
`app.kubernetes.io/name`, arrive as `kube-apiserver`, `kube-controller-manager`
and so on. The directory's third part is a 36-character uid for an ordinary
pod and the manifest's 32-character hash for a static one; the path also gives
the namespace and the pod, so a static pod's line has them in Loki.
`k8s.pod.uid` is set only from a uid: the hash is not one the API knows, and
as an association key it would be wrong. A pod with the label keeps its name,
since the rule only fills a missing one. A pod with several containers and no
label gets one name per container, which tells a sidecar's lines from the main
container's.

The gateway does not apply it: it has no container name to take. Its records
come from a sender's SDK, which names itself, or from the Kubernetes events,
which belong to no container and are named as the next section says.

## How the gateway names an event

The `k8s_objects/events` receiver (`events.k8s.io`, `watch`) turns each event
into a log record whose body is `{type, object}`: `type` is the watch's
(`ADDED`, `MODIFIED`, `DELETED`) and `object` the event itself. Nothing names
it, so Loki showed `unknown_service`, with no level. In
`logs/k8s_events`, `transform/k8s_event` and `groupbyattrs/service_name` run
after `k8s_attributes`:

1. **Name.** `service.name` is `object.reportingController`, and for an event
   written through the older API, which has none, `object.deprecatedSource.component`.
   It comes from the event: no list of components. An event with neither is
   left as it arrives.
2. **One name per record.** Loki makes its `service_name` label from the
   resource, and the receiver groups the events of a namespace under one
   resource (`unstructuredListToLogData`), so two reporters' events of one
   namespace would share a name. `transform/k8s_event` therefore sets
   `service.name` as an attribute of the record, and `groupbyattrs` with
   `keys: [service.name]` re-associates each record to a resource that carries
   it, as its README describes. The records without it stay where they were.
   Watch mode hands over one event at a time, so today the grouping is the
   same as the receiver's; the rule holds if that changes.
3. **Level.** `object.type` `Warning` is `WARN` (`SEVERITY_NUMBER_WARN`) and
   `Normal` is `INFO` (`SEVERITY_NUMBER_INFO`), OpenTelemetry's numbers and
   texts, which Loki shows as the level.
4. **Line.** `object.metadata.managedFields` is deleted from the body: it is
   the API's record of who set each field, and nothing in this repository
   reads it.

Read for the collector this cluster runs (contrib 0.160.0, `v0.160.0` of
`opentelemetry-collector-contrib`): `receiver/k8sobjectsreceiver`
(`unstructured_to_logdata.go`), `processor/groupbyattrsprocessor` (README) and
the transform processor's OTTL functions (`pkg/ottl/ottlfuncs`: `set`,
`delete_key`, `IsMap`, `IsString`). No session can run the collector here, so
the proof is Grafana's, after the sync, over the last hour:
`{service_name="unknown_service"}` is empty; `{k8s_resource_name="events"}`
shows several `service_name`s and both levels; a line has no `managedFields`;
and the gateway's log has no error after its start.

## Faro

The sites' browsers send RUM with Grafana's Faro SDK, as JSON, to the contrib
distribution's `faro` receiver (alpha; the OTLP of a browser is not used). The
receiver listens on `8886` of `otel-gateway`, on any path, and takes `POST`
with `Content-Type: application/json` alone; its body is limited to 1 MiB
(`max_request_body_size`). It has no token: the rate limit and CrowdSec are
the protection.

```
browser -> POST https://<site>/rum/faro -> Traefik (CrowdSec, rate limit) -> otel-gateway:8886
```

Each site's routes carry the rule (`apps/*/*/httproute.yaml`): `POST` on the
prefix `/rum/faro`, rewritten to `/`, with that namespace's `rum-rate-limit`
middleware, to `otel-gateway` in this namespace. `reference-grant.yaml` admits
the sites' namespaces to it, and `faro-from-traefik` admits Traefik to the port.
The CORS and the preflight never come into play: the intake is same-origin.
POST responses are not cached by Cloudflare, so nothing is set for it.

The rule has a `RequestHeaderModifier` that removes `Cookie` and
`Authorization`: a same-origin `fetch` sends the site's cookies by default, and
a member's session cookie would otherwise reach the gateway with every batch.

To add Faro to a new application, copy this rule into each of its routes
(its apex, `www`, any other host that serves the page):

```yaml
- matches:
    - path: {type: PathPrefix, value: /rum/faro}
      method: POST
  filters:
    - type: URLRewrite
      urlRewrite:
        path: {type: ReplacePrefixMatch, replacePrefixMatch: /}
    - type: RequestHeaderModifier
      requestHeaderModifier:
        remove: [Cookie, Authorization]
    - type: ExtensionRef
      extensionRef: {group: traefik.io, kind: Middleware, name: rum-rate-limit}
  backendRefs:
    - {name: otel-gateway, namespace: opentelemetry, port: 8886}
```

Then: the `rum-rate-limit` Middleware in the application's `httproute.yaml`
(a staging host reached by a public name uses `rum-rate-limit-public`, as
`apps/artistlabco-com/staging` does), the namespace's entry in
`reference-grant.yaml`, and the site's `service.name` in `filter/faro_apps`.
The `NetworkPolicy` needs nothing: Traefik makes the request to the gateway,
not the application.

One rule per site, rather than one central RUM host: the request stays
same-origin, so no CSP `connect-src` or CORS change is needed and ad blockers
see a first-party path, not a known third-party host. The receiver, and the
filter that decides which `service.name` it accepts, are already one.

The `logs/faro` and `traces/faro` pipelines have no `k8s_attributes`: the
connection is Traefik's, and the processor would stamp the browser's records
with Traefik's pod. A record's `service.name` is the app name the site's SDK
sets, which Loki indexes as `service_name`; its `kind` (`log`, `exception`,
`measurement`, `event`) is structured metadata, and the rest of Faro's meta
(page, session, browser) is in the logfmt body. The dashboard `Applications /
RUM` (`platform/kube-prometheus-stack`) reads them.

Faro's intake can be written to by anyone, and `service.name` comes from the
payload, so the `filter/faro_apps` processor drops every record or span whose
`service.name` is not `offby1-cc`, `artistlabco-com`, `artistlabco-com-cms`,
`cauce` or `cauce-web` (the names the backends already use; staging shares
`artistlabco-com` and is told apart by `deployment.environment`; Cauce's front
names itself `cauce-web` from its `/config.json` once it runs as a piece of
its own, and `cauce` stays for the single piece). A new site's name is added
there. Loki turns only `service.name`, `k8s.namespace.name` and
`k8s.pod.name` into labels (`platform/loki`, `ignore_defaults`), so a payload
field never becomes one: everything else of Faro's is structured metadata or
the logfmt body.

## The event name in Loki

The org's log line carries `event_name`, which `transform/otel_log` sets as
the record's EventName (`log.event_name`), as the data model has it: the
`event.name` attribute is deprecated. Loki 3.6.20 stores the trace id, span id
and flags of a record as structured metadata, but not its EventName, so a
record's name could not be read or filtered. No release has it
(grafana/loki#19349, which would add it under the key `event_name`, and its
issue #19260, were open on 2026-12-01).

So the agent also keeps the name as the log attribute `event_name`, which Loki
stores as structured metadata: `{service_name="<app>"} | event_name="<name>"`.
It is a bridge: when a Loki release stores the EventName, remove that
statement and the duplicate goes with it. The record keeps its EventName, and
a record without a name is unchanged.

## No scraping here

Prometheus (`platform/kube-prometheus-stack`) scrapes the ServiceMonitors,
and its node-exporter, kube-state-metrics and the kubelet cover what
`hostmetrics`, `kubeletstats` and the target allocator did. A collector that
scraped too would duplicate every series.

The metrics the applications push reach Prometheus with the resource
attributes `service.name`, `service.namespace`, `k8s.namespace.name`,
`k8s.pod.name` and `deployment.environment` as labels
(`prometheus.prometheusSpec.otlp.promoteResourceAttributes`). The SDKs send
cumulative temporality, which Prometheus expects: an application that sends
delta needs Prometheus's delta-to-cumulative conversion on.

## Checking that it exports

The collectors' own metrics are scraped (`servicemonitor.yaml`). In Grafana,
Explore, `Prometheus`:

```
sum by (exporter, pod) (rate(otelcol_exporter_send_failed_log_records_total[5m]))
sum by (exporter, pod) (rate(otelcol_exporter_send_failed_spans_total[5m]))
sum by (exporter, pod) (rate(otelcol_exporter_send_failed_metric_points_total[5m]))
```

Any value above zero names the exporter (`otlp_http/loki`, `otlp_grpc/tempo`,
`otlp_http/prometheus`) that fails; `kubectl -n opentelemetry logs
deployment/otel-gateway-collector` says why. `otelcol_exporter_queue_size`
against `otelcol_exporter_queue_capacity` shows a backend that is slow.

## Network

The namespace denies ingress and egress by default. The collectors reach DNS,
the Kubernetes API (the three RKE2 servers, since Canal translates a Service
address first), Loki on 3100 and, the gateway only, Tempo on 4317 and
Prometheus on 9090. Traefik reaches the gateway's Faro port, 8886. Loki, Tempo and Prometheus admit `opentelemetry`.

## Matchmark's usage record

The `logs/matchmark_usage` pipeline takes the log records of the OTLP receiver,
keeps those with `gen_ai.usage.input_tokens` or `gen_ai.usage.output_tokens`
and posts them to Matchmark's API (`http://api.matchmark.svc.cluster.local/otlp`),
which writes a row each into `usage_ledger` (`apps/matchmark/README.md`, The
usage record). The logs pipeline to Loki takes the same records too, so each
model call's access log is also in Loki.
