# cauce

The Rust API of 0xc0-labs/cauce and its single-page front: one origin, in
one piece or two. Public, behind its own login, with no Cloudflare Access
application in front (operator decision, 2026-11-30; hosted provisionally).
Two instances, each an Argo CD application of its own. Staging runs the two
pieces, `cauce-api` and `cauce-web`; production is still the single piece, the
image `cauce`, until the operator's release moves it (workspace#337):

| | prod | staging |
|---|---|---|
| Application and namespace | `cauce`, from `prod/` | `cauce-staging`, from `staging/` |
| Address | `https://cauce.0xc0.cc`, public | `https://cauce-staging.0xc0.cc`, public, and `X-Robots-Tag: noindex, nofollow` |
| Pieces | one, `cauce` | two, `cauce-api` and `cauce-web` |
| Replicas | 1, with a PodDisruptionBudget | 1 of each, no PodDisruptionBudget |
| Vault | `apps/cauce/*` | `apps/cauce-staging/*` |
| Database | `cauce` | `cauce-staging` |

`base/` holds what every shape shares: the Vault secrets, the deny-by-default
and DNS NetworkPolicies and the route's rate limits and headers. `prod/` and
`staging/` add the namespace, the route, the pin and the flags. The database
and its role are named after the namespace (`PGDATABASE` and `PGUSER` read it),
and each Vault path starts with it: the overlay's `replacements` write it in.
Each piece has its own `OTEL_SERVICE_NAME`, and the environments are told apart
by `deployment.environment`.

### Shapes

A shape is a directory of `base/` that an overlay includes, the way `staging`
includes `zitadel`; a patch never deletes a base resource. `single` and `api`
are Kustomize components (`components:` in the overlay), not resources: each
patches the restart target of `cauce-database` (`base/vault-secrets.yaml`) to
the Deployment it runs, which a plain resource directory cannot reach.

| Directory | Holds | Included by |
|---|---|---|
| `base/single` | the single piece: Deployment and Service `cauce`, the migration hook, their policies | `prod` |
| `base/api` | `cauce-api`: Deployment and Service, the migration hook (from the same image), their policies | `staging` |
| `base/web` | `cauce-web`: Deployment and Service, its policies | `staging` |
| `base/broker` | `cauce-identity-broker`: Deployment and Service, its policies (Identity broker) | `staging` |

`CAUCE_DEMO`, in the `flags` ConfigMap of each overlay (outside `release`,
which the promoter's pin check reads), is `false` in prod, which starts with
the administrator alone, and `true` in staging, which holds the demo.

`CAUCE_FORCE_MFA`, in the same `flags`, is `true` in prod, written out, and
`false` in staging (operator decision, 2026-12-07): forced MFA is off there so
the orchestrator's users sign in by password alone (Orchestrator's users). The
API and the identity setup Job's first step read it from `flags`; the operator's
own account still asks for its code.

Each piece is a Deployment and a Service (80 to the port `http`, 8080); the
Job `cauce-migrate` runs from the API's image (from `cauce`'s, in the single
piece); prod has a PodDisruptionBudget; each overlay has an HTTPRoute and the
NetworkPolicies. The data is in the shared PostgreSQL (`platform/postgres`),
dumped nightly with the others (`postgres-dumps/<database>`); the application
has no volume of its own and writes nothing at run time (a 64Mi `emptyDir` at
`/tmp`).

## Two pieces

`cauce-api`, from `ghcr.io/0xc0-labs/cauce-api`, is the API's binary alone:
`serve`, `migrate` and `seed`. It serves no file. `cauce-web`, from
`ghcr.io/0xc0-labs/cauce-web`, is Caddy with the front's build: its files, the
application's page, `/config.json`, `/robots.txt`, its own `/healthz`, the
page's Content-Security-Policy and `X-Robots-Tag`. Both listen on 8080 and run
as `10001:10001`, with a read-only root filesystem and a `/tmp` `emptyDir`.

| | `cauce-api` | `cauce-web` |
|---|---|---|
| Replicas | 1, `Recreate` (One replica) | 1, rolling update with `maxUnavailable: 0` |
| Probes | readiness `/readyz`, liveness `/healthz` | both on its own `/healthz` |
| Reads | `release`, `flags`, the database, the collector | `release`, `flags`, `RUM_ENABLED`, the collector |
| Requests, limit | 50m and 64Mi, 128Mi | 10m and 32Mi, 96Mi |

The front's requests are an estimate for a static file server with a trace
exporter, not a measure: they are set from what it uses after a day, in a
follow-up. The API's are the single piece's.

`/config.json` is answered from the environment: the service name
(`OTEL_SERVICE_NAME`), `APP_VERSION` and `APP_ENVIRONMENT` from `release`,
`CAUCE_DEMO` from `flags`, and `RUM_ENABLED`. The front answers `rumEnabled`
and `demo` as `false` on any value but `true`; the API refuses to start on a
`CAUCE_DEMO` that is neither `true` nor `false`. Both read it from the one
ConfigMap `flags`, so the API's refusal still catches a bad value. What both
pieces must read alike goes in `flags` as well, for both at once.

### One origin

Both pieces answer on the one host of the overlay, routed by path
(`staging/httproute.yaml`), in this order:

| Match | To | Filters |
|---|---|---|
| `POST /rum/faro` | the collector's Faro receiver (8886) | cookies stripped, `rum-rate-limit` |
| `/api`, `/ws` | `cauce-api` | `security-headers`, `api-rate-limit` |
| `/healthz`, `/readyz`, exactly | `cauce-api` | `security-headers` |
| everything else | `cauce-web` | `security-headers` |

A `PathPrefix` matches by path element, so `/api` is the API's bare and with
anything under `/api/`, and `/apiary` is not: today a bare `/api` reached the
application through the catch-all. The two probes stay the API's from outside,
so `/healthz` and `/readyz` keep saying how the API is, not how the front is;
the front's own `/healthz` is for its pod's probes. The route does not rewrite
`Host`: the API checks that a state-changing request and a WebSocket come from
its own origin (`Origin` equal to `Host`), which one host for both pieces keeps
true.

`/ui/console` is the exception to the table, in staging: the identity
provider's mail links to `/ui/console?login_hint=<login name>`, and Traefik's
access log keeps the query in `RequestPath` with no setting to drop it alone.
`staging/ingressroute-console.yaml` is an IngressRoute for that path with its
router's access log off, to the same `cauce-web` with `security-headers`. When
`/login/sso/return` is built (design 12.2, point 7), it goes in that route's
match. To check after a sync: a request to `/ui/console?x=1` leaves no line in
the Traefik pods' logs, and one to another path still does.

### Order of a sync

| Wave | What |
|---|---|
| 0 | the namespace, the Secrets, the policies, the mesh's NetworkPolicies and authorizations (Mesh) |
| 1 | the migration hook (from `cauce-api`) |
| 2 | the Deployment `cauce-api` (production) |
| 3 | the Deployment `cauce-web` (production) |
| 4 to 7 | Zitadel's own pieces (Identity, Sync order), staging |
| 8 | the identity setup Job (Identity, Identity setup), staging |
| 9 | the Secrets of the provider's settings, `cauce-identity-provider` and the broker's `cauce-identity-broker`, and the Job that has VSO read them again, `cauce-identity-refresh` (Sign-in), staging |
| 10 | the Deployments `cauce-api` and `cauce-identity-broker` (staging) |
| 11 | the Deployment `cauce-web` (staging) |

The front never calls an API older than itself: a version's API is ready before
its front starts rolling.

**Where Zitadel is, the Deployments come last** (operator decision,
2026-12-05, reversing #898): the provider is a dependency of the application,
and the pieces read what the setup Job stores (Sign-in). So a sync whose
migration, instance or setup fails stops before the Deployments, and the pods
of the version before keep serving. Production, with no instance, keeps waves 2
and 3.

### What a rollout costs

`cauce-api`'s: a few seconds of `503` on the API's paths and the two probes,
while the old pod stops and the new one becomes ready (One replica). The
front's: none. The new pod is ready before the old one stops, so a visitor
loading a page or a file never meets a gap; an open WebSocket is the API's and
drops with it.

## One replica

The API (`cauce-api`, or `cauce` in the single piece) keeps live state in memory, so a second replica would be a second
state, and two pods must never overlap: the new one closes in the database
what the old one is still running. The Deployment is `strategy: Recreate`: a
rollout stops the old pod first, and the service answers 503 for the seconds
until the new one is ready. What was in flight in memory is lost, accepted for
a proof of concept. A version that never becomes ready leaves no pod serving
until its promotion is reverted. Do not merge a promotion while a demo is
being shown. The PodDisruptionBudget is `maxUnavailable: 1`: a `minAvailable`
of 1 on one pod would block every node drain.

## Before the first sync: the secrets

Written in Vault by the operator (`vault`'s README, Writing or rotating a
secret); nothing here holds a value. Each instance has its own, under its
namespace (`<namespace>` is `cauce` or `cauce-staging`):

| Path (mount `apps`) | Keys | Read by |
|---|---|---|
| `<namespace>/database` | `password` | `cauce-database` (`base/vault-secrets.yaml`), into `PGPASSWORD` of the Deployment and the migration. Generated, hex. The role and database `<namespace>` on the shared PostgreSQL: `platform/postgres` sets it; the Deployment (`cauce`, or `cauce-api` with two pieces) restarts when it changes |
| `<namespace>/demo-users` | `admin` | `cauce-demo-users` (`base/vault-secrets.yaml`), into `cauce-demo-users-vault`, whose `admin` key the seed container of the migration Job takes as `SEED_PASSWORD_ADMIN`. The administrator's password, generated, hex; nothing restarts when it changes. The path may still hold six more keys (`levantina`, `aceites`, `norvik`, `aurelia`, `meridian`, `pallas`): nothing reads them, since the application's seed ignores them from v0.20.0 and its other users have no password. The operator removes them from Vault when they choose to; the manifests work before and after |
| `shared/ghcr-pull` | `username`, `password` | `ghcr-pull`, the image pull (`ghcr-pull-vault`); every private image's namespace reads it |

The three are in wave 0, with the `vault-secrets` ServiceAccount and VaultAuth
(role `apps`, which admits the namespace by its label `vault.0xc0.cc/apps`),
since the migration hook (wave 1) needs them.

If the first pull is refused (`ImagePullBackOff`, denied), the cluster's pull
credential has no access yet to the private package `cauce`: the operator
grants it in the package's settings on GitHub.

## Upgrades

The pin is each overlay's `kustomization.yaml`, never `base/`. Staging's
follows every release candidate of 0xc0-labs/cauce (`vX.Y.Z-rc.N`), moved by
the promoter's PR
([`.github`'s README, Application repos][github-apps]); production's moves
only by the operator's `release`, run on what staging runs, and merging its PR
is prod's approval. Each PR moves the pin alone.

```yaml
images:
  - name: ghcr.io/0xc0-labs/cauce
    newTag: <tag>
    digest: sha256:<64 hex>
configMapGenerator:
  - name: release
    literals:
      - APP_VERSION=<tag>
      - APP_ENVIRONMENT=<prod or staging>
```

While the application moves to two pieces (0xc0-labs/workspace#337), each pin
holds three images, `cauce`, `cauce-api` and `cauce-web`, all at the overlay's
version, because the release carries the three. Staging uses `cauce-api` and
`cauce-web`; nothing there runs from `cauce`, and its entry stays only so the
pin keeps all three. Production uses `cauce` alone: its `cauce-api` and
`cauce-web` entries are placeholders until its own change moves it to two
pieces. Never a version above the candidate's: the candidate job refuses to
move a pin backwards. Every signal carries the version and the environment,
from the `release` ConfigMap: `OTEL_RESOURCE_ATTRIBUTES`.

The migrations and the seed run before each new version: `migrate.yaml` is a
sync hook in wave 1 (two steps of the API's image, see Seed users), after the
namespace, the secrets and the policies (wave 0) and before the Deployments
(waves 2 and 3). Not Matchmark's -2 and -1: its namespace existed when its hook arrived, while here everything
arrives in one first sync, and a negative wave would apply the secrets into a
namespace that is not there yet. The hook is not a `PreSync` for the same
reason. It is deleted before each creation, so every sync runs it again, with
a 300 second deadline so that, on a first sync, its pod can wait for Vault
Secrets Operator to write the pull secret and the passwords. A failing
migration or seed fails the sync there, and the running pod keeps serving.

To roll back, revert the release's PR: the previous pin comes back, and with
it the previous digest. A migration that already ran is not undone.

The images are private, pulled with `ghcr-pull-vault`.

## Emptying production's database

Production starts over with the administrator alone, as with `CAUCE_DEMO=false`
on a new database. The events table only admits appends, so emptying is a new
database, not a delete. Order against the flag: `CAUCE_DEMO=false` is set in
production before the release that reads it. Production runs v0.36.1, which
does not read the variable, so setting it changes nothing there but one
restart of the pod. These steps run when the operator's release brings to
production the first version that reads the flag, right after that
promotion's sync. Emptying before that release would have the old image seed
the demo again. The commands touch the database `cauce` alone.

1. A dump first, and wait for it to complete (it dumps every database; the
   file is `postgres-dumps/cauce/<date>.sql.gz` on the dumps volume):

   ```sh
   kubectl -n postgres create job --from=cronjob/postgres-dumps cauce-dump-before-empty
   kubectl -n postgres wait --for=condition=complete --timeout=300s job/cauce-dump-before-empty
   kubectl -n postgres logs job/cauce-dump-before-empty | grep 'dumped cauce$'
   ```

2. Drop and recreate the database with its owner, from the PostgreSQL pod
   over its local socket (no password on a command line). Not through
   `platform/postgres`' `postgres-databases` job: it is a `PostSync` hook of
   the `postgres` application, which would need a sync of every database
   there to run, and it does not drop anything. `FORCE` closes the
   application's open sessions. Nothing is paused: the pod stays up and
   answers errors until step 4 ends.

   ```sh
   kubectl -n postgres exec postgres-0 -c postgres -- \
     psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
       -c 'DROP DATABASE cauce WITH (FORCE)' \
       -c 'CREATE DATABASE cauce OWNER cauce ENCODING '"'"'UTF8'"'"''
   ```

3. Sync the application `cauce`, which runs the `Sync` hook (the migrations
   and the seed) though nothing is out of sync. The previous Job is deleted
   first, so the wait cannot return on its completed copy:

   ```sh
   kubectl -n cauce delete job/cauce-migrate --ignore-not-found
   kubectl -n argocd patch application cauce --type merge -p '{"operation":{"sync":{"prune":true}}}'
   until kubectl -n cauce get job/cauce-migrate >/dev/null 2>&1; do sleep 2; done
   kubectl -n cauce wait --for=condition=complete --timeout=300s job/cauce-migrate
   ```

4. Restart the Deployment, so the pod holds nothing in memory from the old
   database (its settings, its open auctions), and wait for the rollout:

   ```sh
   kubectl -n cauce rollout restart deployment/cauce
   kubectl -n cauce rollout status deployment/cauce --timeout=300s
   ```

   Production answers errors from step 2 to the end of this step: a few
   minutes, the time of the migration Job and one rollout.

5. Check the result:

   ```sh
   kubectl -n cauce logs job/cauce-migrate -c seed \
     | grep -oE '"cauce\.login":"[^"]*"|"cauce\.users":[0-9]+|"msg":"seeded( user)?"'
   kubectl -n cauce get pod -l app.kubernetes.io/name=cauce # Ready
   curl -i https://cauce.0xc0.cc/healthz                    # 200
   ```

   The first command prints the seed's records reduced to their login, user
   count and message, and nothing else (the seed logs logins, never a value).
   With `CAUCE_DEMO=false` on a new database, the only `seeded user` record
   is the one for `"cauce.login":"admin"`, and the last record, `seeded`,
   carries `"cauce.users":1`. Any other login means the demo was seeded.

   The administrator signs in at `https://cauce.0xc0.cc` with the password
   the operator wrote at `apps/cauce/demo-users`, key `admin`
   ([`vault`'s README, Writing or rotating a secret][vault-secret]). No
   command here reads a secret's value. Any demo login must be refused.

Do not roll production back to an image older than the release that carries
0xc0-labs/cauce#187 once a settings version has been written with it: that
release leaves the removed market columns of `admin_settings` empty, and an
older image reads them as required.

## Seed users

The administrator exists in production with the password Vault holds. The
Job `cauce-migrate` runs two steps of the API's image, which has no shell, so
they are two containers: `migrate` as an init container, then `seed` as the
container. `seed` is idempotent: it creates the seed's rows when missing and
sets the administrator's password alone, from `SEED_PASSWORD_ADMIN`, which it
gets from the `admin` key of `cauce-demo-users-vault`. The seed's other users
have no password by design: they are entered from the administrator's session
and nobody signs in as them, and the application logs each one it leaves so.
It runs after the migrations, because it writes to tables they make, and
before the Deployment's new pods (wave 2), so a version never serves without
its administrator.

Rotating the administrator's password is a write to Vault (`vault`'s README,
Writing or rotating a secret: path `cauce/demo-users` in mount `apps`, key
`admin`) and a sync, since only the Job reads it. To hand it to a person, the
operator reads that one key, without printing the rest:

```sh
vault kv get -mount=apps -field=admin cauce/demo-users
```

## Client address

The application limits failed logins per visitor address and reads it from
the header `CLIENT_ADDRESS_HEADER` names, here `Cf-Connecting-Ip`
(`base/api/deployment.yaml`, and the single piece's). Cloudflare writes it at its edge over whatever the
visitor sent, and the pod takes traffic from Traefik alone. `X-Forwarded-For`
would not do: Traefik appends the load balancer's address there, the same for
every visitor, and unset the application would count them all as one.

## Headers

Traefik sets the baseline on every entrypoint
(`platform/traefik/security-headers.yaml`: HSTS, nosniff, Referrer-Policy)
and this route adds its own (`security-headers` in `base/middlewares.yaml`: no
framing, Permissions-Policy, COOP/CORP); staging's adds `X-Robots-Tag:
noindex, nofollow`. The application sets its own Content-Security-Policy:
`cauce-web` for its pages.

## Rate limit

`/api` and `/ws` are limited per visitor (`Cf-Connecting-Ip`) by the
`api-rate-limit` middleware in `base/middlewares.yaml`: 10 requests a second on
average, burst 60. A visitor over it gets `429` from Traefik, before the
request reaches the pod. The front's pages and static files are not limited.

## RUM

`RUM_ENABLED=true` turns Faro on in the front, which names itself `cauce` in
the single piece and `cauce-web` in the two (from `/config.json`) and posts to
its own origin: `POST /rum/faro` on `cauce.0xc0.cc` goes to the
OpenTelemetry gateway's Faro receiver (`platform/opentelemetry-collector`,
Faro), behind the `rum-rate-limit` middleware (1 request a second per visitor,
burst 20). Any other method falls through to the application. The collector
admits the namespace as an OTLP sender, as a Faro route and each name as a
`service.name` (`cauce` and `cauce-web`); traces go over OTLP/HTTP to the
gateway on 4318, which needs no receiver of its own for `cauce-web`: its
exporter posts protobuf to `/v1/traces` there, continues the caller's
`traceparent` and carries the service name and the resource attributes.

`cauce-web` has no metrics endpoint of its own: what the platform asks for it
are the route's metrics (Traefik) and the pod's (kubelet), which Prometheus
already reads.

## Network

The namespace denies by default. Each piece's port 8080 is open to Traefik's
pods alone. The single piece's pods, `cauce-api`'s and the migration's reach
DNS, PostgreSQL's 5432 and the collector's 4318, and nothing else; in staging,
`cauce-api` also reaches Zitadel's 8080 (Identity) and the broker's 8081
(Identity broker), and the migration does not: it reads no `IDP_` variable. `cauce-web`
reaches DNS and the collector's 4318 only: not PostgreSQL, not the API. The
policies of `platform/postgres` that name Cauce's pods admit `cauce-api` too,
in `cauce-staging` alone, and production's own change adds it there. `cauce`
stays in them while production runs the single piece. `staging/zitadel`'s policies
name `cauce-api`, `cauce-identity-broker` and the identity setup Job alone. The identity setup Job's pods
(`cauce-identity-setup`) reach DNS, Zitadel's 8080, PostgreSQL's 5432, Vault's
8200 (`platform/vault` names them) and the collector's 4318, and nothing else
(Identity setup).

```sh
kubectl -n cauce get pod -l app.kubernetes.io/name=cauce   # Ready (prod)
curl -i https://cauce.0xc0.cc/healthz                      # 200
```

## Mesh

`cauce-staging` is meshed, its provider included (workspace#349): the Namespace carries `linkerd.io/inject: enabled`, and every pod has
Linkerd's proxy, Zitadel's and the identity setup Job's too. Traefik to the
front, the API and the console, the API and the broker and the setup Job to
Zitadel, and the API to the broker are mutual TLS. What Linkerd's proxies and
the control plane need from a namespace is in `platform/linkerd/README.md`
(Meshed namespaces); `staging/mesh` holds this namespace's side of it.
The mail of the API and of Zitadel skips the proxy on port 587
(`config.linkerd.io/skip-outbound-ports`): why, in `platform/linkerd/README.md`
(Meshed namespaces, the server that speaks first).

**Production is meshed too** (workspace#349), the single piece `cauce` and
its migration Job, and follows the same model, so both read alike:
`prod/namespace.yaml` carries `linkerd.io/inject: enabled` and
`config.linkerd.io/default-inbound-policy: deny`, and `prod/mesh` holds the
control plane's egress, Prometheus's ingress to the proxies' admin port and,
by `authorization.yaml`, a `Server` for `cauce`'s port that admits Traefik's
ServiceAccount (`traefik/traefik`) and nobody else. Traefik's hop is mutual
TLS; `http-from-traefik` (`base/single/network-policy.yaml`) admits TCP 4143
beside 8080. What differs from staging: one piece, so one `Server` and no
broker hop; no provider, so nothing is held out of the mesh. The policies are
at wave 0, before the migration at wave 1, so its proxy gets its identity.
The Deployment carries the injection annotation on its template, so the first
sync rolls it once: `Recreate` makes that a few seconds of 503.

**Reverting production alone.** Remove `linkerd.io/inject`, and
`config.linkerd.io/default-inbound-policy` with it, from `prod/namespace.yaml`
and the template annotation from `prod/kustomization.yaml`; the Deployment
rolls without the proxy. The rest can stay: the `Server`s and policies select
pods that have no proxy, and the extra NetworkPolicy ports open nothing a
plain pod listens on. A namespace's annotation is read when a pod is created,
so a pod that is already running keeps what it has.

**Check after the sync, in production.** The pod is 2/2, `cauce-migrate`
completes, `https://cauce.0xc0.cc/` answers as before, and
`sum by (client_id, tls) (rate(request_total{namespace="cauce", direction="inbound"}[5m]))`
shows Traefik's `client_id` with `tls="true"`. The refusal needs a caller the
NetworkPolicy lets in and the `Server` does not: a pod in the `traefik`
namespace, labelled as Traefik, under its `default` ServiceAccount (the image
is the one staging's setup Job pins, public, with `wget`). It must print
`403 Forbidden` from Linkerd, on a path that is not a probe, and
`inbound_http_authz_deny_total{namespace="cauce"}` rises by one. The readiness
probe that always fails keeps it out of Traefik's Service for as long as it
lives:

```
IMG=$(kubectl -n cauce-staging get job cauce-identity-setup -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="store")].image}')
kubectl -n traefik run mesh-check --rm -i --restart=Never --image="$IMG" --labels=app.kubernetes.io/name=traefik --overrides='{"spec":{"automountServiceAccountToken":false,"containers":[{"name":"mesh-check","image":"'"$IMG"'","command":["sh","-c","wget -S -O- -T 5 http://cauce.cauce/mesh-check 2>&1 | head -3"],"readinessProbe":{"exec":{"command":["false"]},"periodSeconds":5},"securityContext":{"allowPrivilegeEscalation":false,"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"},"capabilities":{"drop":["ALL"]}}}]}}'
```

**The provider is meshed in two steps** (#1029), each its own PR, each
checked after its sync before the next. A first change meshed it in one and
its sync failed: the identity setup Job's `issue` step reported
`provider_unreachable` at about 1.8 s, twice, and the change was reverted
(#1017, #1027). The pods and their logs were gone by the time anyone looked,
and the cause is **not shown**. What the code and the documentation do show:

- The proxy of a Job pod is a native sidecar, an init container that starts
  before `issue` (`platform/linkerd/README.md`), so the step was not ahead of
  its proxy.
- **h2c, shown in the cluster** (2026-12-07). The Service's port is
  `appProtocol: kubernetes.io/h2c` (the chart's). Linkerd's policy controller
  maps it to `Http2`, and it wins over `config.linkerd.io/opaque-ports`
  (edge-26.12.1, `policy-controller/core/src/outbound.rs`). A **caller's
  outbound proxy** therefore expects HTTP/2 from the application and resets
  HTTP/1.1. From a meshed test pod, with Zitadel still unmeshed, a call to
  `zitadel:8080/debug/healthz` answered `200` over
  `curl --http2-prior-knowledge`, and was reset (`Connection reset by peer`)
  over `curl --http1.1` and busybox `wget`; an unmeshed `wget` got `200`.
  That is #1017's failure: reqwest speaks HTTP/1.1 to an `http://` URL. It
  is the caller's side and does not depend on whether Zitadel is meshed;
  `skip-outbound-ports` was the only reason it was never seen.
  **Decision: the `appProtocol` stays**, because Traefik's Gateway provider
  accepts no other value for an HTTP/2 backend (Backend protocols). The fix
  is in the clients: cauce#355 made every client of `IDP_INTERNAL_URL` speak
  h2c with prior knowledge, and its release (`v0.37.0-rc.77`) runs in
  staging, so this change waits for nothing else.
- A policy that sits on routes is not previewed by `audit`. The controller
  builds a route's authorizations from the `AuthorizationPolicy`s that target
  that route alone (`route_client_authzs` in
  `policy-controller/k8s/index/src/inbound/index.rs`); what a `Server`'s
  `accessPolicy` or a pod's default policy adds goes on the server, which the
  proxy applies to the default route only, and the provider's `Server` had
  custom routes. So `default-inbound-policy: audit` would have let the
  provider pass while its routes still denied: it cannot be the first step.
- The proxy tells a refusal from a failure to forward by counters:
  `inbound_http_authz_deny_total` (an unauthorized request on a route) and
  `inbound_http_route_not_found_total` against a request that was let in and
  failed afterwards.

**Step 1, open (done).** Zitadel's pod got the proxy with
`config.linkerd.io/default-inbound-policy: all-unauthenticated` and **no
`Server`**, so it admitted every caller, meshed or not, and the callers lost
`skip-outbound-ports`. The NetworkPolicies open 4143 between the three callers,
Traefik and Zitadel (`staging/zitadel/network-policy.yaml`,
`staging/mesh/network-policy.yaml`). Checked after its sync (2026-12-07): the
setup Job completed meshed and Zitadel's inbound proxy showed
`identity-setup`, `cauce-identity-broker` and `traefik.traefik` with
`tls="true"`; the kubelet's probes and Prometheus's scrape showed as
`no_identity`, which is what the routes of step 2 have to admit.

**Step 2, policy (this state).** `staging/zitadel/authorization.yaml`: the
`Server` for Zitadel's port (`http2-server`, the chart's name), three routes
and their authorizations. A `Server` with routes gets no probe route from
Linkerd, so each kind of caller is a route, and a request that matches none is
refused:

| Route | Admits |
|---|---|
| `/debug/healthz`, `/debug/ready` | the kubelet: `10.10.4.0/24` (the node) and `10.42.0.0/16` (the pod network's gateway on it) |
| `/debug/metrics` | the pod network, because Prometheus is not meshed and has no identity; the NetworkPolicy `zitadel-ingress` narrows it to Prometheus and Traefik. A meshed pod that reaches 8080 can read the metrics and nothing else |
| every other path | `cauce-api`, `cauce-identity-broker`, `identity-setup` and `traefik/traefik`, by ServiceAccount |

The objects the `Server` points at are at wave 0 and the `Server` at wave 1, so
its first moment already admits the callers. The pod keeps
`all-unauthenticated` as the default of a port no `Server` lists: Zitadel
listens on 8080 alone, and removing the annotation would restart it.

**Reverting step 2.** Delete `staging/zitadel/authorization.yaml` and its line
in `staging/zitadel/kustomization.yaml`; Argo CD prunes the `Server` and the
pod goes back to the default policy with no restart. If the sync stalls, look
first at `inbound_http_authz_deny_total` and `inbound_http_route_not_found_total`
on Zitadel's proxy (`kubectl -n cauce-staging port-forward deploy/zitadel 4191`):
a caller denied there is missing from `zitadel-callers`; a probe path that the
pod answers with a restart loop is missing from `zitadel-probes`.

**Identity is the ServiceAccount.** The API and the broker used to share
`default`; each has its own now (`cauce-api`, `cauce-identity-broker`), and
the Jobs keep theirs (`identity-setup`). Traefik's is `traefik`, in its
namespace.

**What the policies admit.** The Namespace's default is `deny`
(`config.linkerd.io/default-inbound-policy`): a port that no `Server` lists
admits nobody. Each listed port admits the identities below and nothing else,
plain connections included (`staging/mesh/authorization.yaml`). The kubelet's
probes pass: with no route on a `Server`, Linkerd authorizes them by itself,
so the Deployments' probes need no rule. The Jobs listen on nothing.

| Port | Admits |
|---|---|
| `cauce-api` 8080, `cauce-web` 8080 | Traefik (`traefik/traefik`) |
| `cauce-identity-broker` 8081 | `cauce-api`'s ServiceAccount |
| every proxy's admin port | the pod network, which the NetworkPolicy `mesh-admin-from-prometheus` narrows to Prometheus's pods |

Zitadel's port has its own `Server` (Mesh, step 2).

**NetworkPolicies.** A meshed client connects to a meshed server on the
server's proxy, TCP 4143, so `staging/mesh/network-policy.yaml` opens that
port beside each port the pieces' policies already open, on both sides of each
meshed hop, and every pod's egress to the control plane (identity 8080,
destination 8086, policy 8090) and Prometheus's ingress to the proxies' admin
port (4191). The application ports stay open as before: what refuses a plain
connection to them is Linkerd's policy, not the NetworkPolicy.

**Traefik.** It is meshed for its outbound hops (`platform/traefik`, and
`platform/linkerd/README.md`, Traefik) and connects to each pod's address;
Linkerd resolves it to the pod's identity, so the hops to the front and the
API are mutual TLS without further annotations, as every other meshed
backend's.

**Check after the sync**, the broker's side, with no sign-in and no real
account. A pod under another ServiceAccount, labelled as the API so the
NetworkPolicies let it reach the broker, must be refused by the broker's
proxy and not by the network; the same pod's call to the front, which it
should not be able to make either, is the control. The image is the one the
setup Job's `store` step already pins, which has `wget`:

```
IMG=$(kubectl -n cauce-staging get job cauce-identity-setup -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="store")].image}')
kubectl -n cauce-staging run mesh-check --rm -i --restart=Never --image="$IMG" --labels=app.kubernetes.io/name=cauce-api --overrides='{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"mesh-check","image":"'"$IMG"'","command":["sh","-c","wget -S -O- -T 5 http://cauce-identity-broker:8081/mesh-check 2>&1 | head -3; wget -S -O- -T 5 http://cauce-web/ 2>&1 | head -3"],"readinessProbe":{"exec":{"command":["false"]},"periodSeconds":5},"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}'
```

Three details of the command matter. `command` goes inside the override's
container: an override's `containers` entry replaces the container `kubectl
run` builds, so a `--command` flag beside it is lost and the pod runs the
image's own entrypoint. The path is not a probe path: while a `Server` has no
route, Linkerd authorizes the probe paths (`/healthz` among them) for every
caller, so a call to one gets 200 and proves nothing. And the readiness probe
that always fails keeps the pod, labelled as the API, out of the `cauce-api`
Service's endpoints for as long as it lives, so Traefik never routes a real
request to it.

The first call must print `403 Forbidden`, Linkerd's refusal for the
ServiceAccount `default`; the API's own pods get the broker's application
answer on the same path instead. The second must fail with a network refusal
(a 504 or a timeout). Then
`inbound_http_authz_deny_total{namespace="cauce-staging",deployment="cauce-identity-broker"}`
rises by one, and
`sum by (deployment, client_id) (rate(request_total{namespace="cauce-staging",
direction="inbound", tls="true"}[5m]))` shows one `client_id` per row of the
table above. The call to Zitadel stays out of this check on purpose: it
exercises no account, and `identity-setup` (the application's own step) is
what calls it on every sync.

**Check after the sync, Zitadel's side.** A meshed pod under `default`,
labelled as the API so the NetworkPolicies let it reach Zitadel, calls a path
that is not a probe. The client speaks h2c with prior knowledge, as the
Service's `appProtocol` makes every meshed client's proxy expect
(`platform/linkerd/README.md`, Mesh a dependency in two steps); `wget` would be reset
before it got an answer. The image is `alpine/k8s`, the pin of
`staging/zitadel/kustomization.yaml`:

```
IMG=docker.io/alpine/k8s:1.36.4@sha256:358ddfc2d6ff3f00dd461dbd79aaa6d6738709f225b8da0945bb63bd4dbc304e
kubectl -n cauce-staging run mesh-check-zitadel --rm -i --restart=Never --image="$IMG" --labels=app.kubernetes.io/name=cauce-api --overrides='{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"mesh-check-zitadel","image":"'"$IMG"'","command":["sh","-c","curl -s -o /dev/null -w \"%{http_code}\\n\" --http2-prior-knowledge -m 5 http://zitadel:8080/.well-known/openid-configuration"],"readinessProbe":{"exec":{"command":["false"]},"periodSeconds":5},"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}'
```

The call must print `403`, Linkerd's refusal for the ServiceAccount
`default`, and
`inbound_http_authz_deny_total{namespace="cauce-staging",deployment="zitadel"}`
rises by one. (The probe paths admit the pod network, so they would answer
this pod: they are no test of the policy.) A listed caller needs no test of its own:
`identity-setup` calls Zitadel on every sync, and
`sum by (client_id, tls) (rate(request_total{namespace="cauce-staging",
deployment="zitadel", direction="inbound"}[5m]))` shows each of the four
identities with `tls="true"`. Prometheus's `up{job="zitadel"}` stays `1`.

## Identity

Staging, and only staging for now, runs its own Zitadel, the identity provider
the application's people sign in through (operator decision, 2026-12-04: one
instance per product and per environment). It is the recipe in
`base/zitadel`, included by `staging/zitadel` and that by
`staging/kustomization.yaml`, so it is part of the `cauce-staging`
Application, in its namespace: Zitadel (one replica) and the database
`cauce-id-staging`. It runs no Login UI: people sign in on Cauce's own pages,
which call Zitadel's API from `cauce-api`, and the console signs in on the
login built into Zitadel's binary. The sections under this one say how it is
built.

| | |
|---|---|
| Public address | none: the instance is not on the Internet (operator decision, 2026-12-05) |
| Its domain | `cauce-id-staging.int.0xc0.cc`, its `ExternalDomain`: a name of the WARP-only zone (The instance's domain) |
| Console | `https://cauce-id-staging.int.0xc0.cc/ui/console`, over WARP only, as `owner@cauce.cauce-id-staging.0xc0.cc`, the operator alone (The console) |
| From `cauce-api` | `http://zitadel.cauce-staging.svc.cluster.local:8080`, with `x-zitadel-instance-host: cauce-id-staging.int.0xc0.cc` and `x-zitadel-public-host: cauce-staging.0xc0.cc`, Cauce's origin, its issuer (From inside the cluster) |
| From the identity setup Job | the same Service, with `Host: cauce-id-staging.int.0xc0.cc`, the authority of its own `IDP_ISSUER` |
| Database | `cauce-id-staging`, its role of the same name, on the shared PostgreSQL |

The operator writes its secrets (`vault`'s README, Writing or rotating a
secret), all in mount `apps` under `cauce-staging/identity/`:

| Path | Key | Read by |
|---|---|---|
| `masterkey` | `masterkey` | `zitadel-masterkey` (`base/zitadel/vault-secrets.yaml`): 32 characters, read at every start |
| `database` | `password` | `zitadel-database`, and `platform/postgres` for the role's password; Zitadel restarts when it changes |
| `owner` | `password`, `email` | `zitadel-owner`: the break-glass owner's password and the address a password reset goes to, read once, when the instance is first made; the `email` must differ from the `administrator`'s ([why][cauce-readme]) |
| `smtp` | `api_key` | `zitadel-smtp`: a Resend key with "Sending access" only, restricted to `0xc0.cc`; read by the setup Job's first step on every deploy, so a new key reaches the instance at the next one, and by `cauce-api` (`CAUCE_SMTP_PASSWORD`), which sends its own mail with it; a new key restarts `cauce-api` (`rolloutRestartTargets`, patched in `staging/zitadel`), and the egress to TCP 587 is `cauce-api-smtp-egress` |
| `administrator` | `email` | `zitadel-administrator`: the first administrator's address, a person's, and never the `owner`'s: the setup stops before it makes the first administrator when another user of the instance holds it ([`IDP_FIRST_ADMINISTRATOR_EMAIL`][cauce-readme]); read by the setup Job's first step alone |
| `credentials` | `client_id`, `client_secret`, `login_key`, `panel_key`, `project_id` | written by the setup Job's second step, never by the operator; read by `cauce-identity-provider` (`base/zitadel/vault-secrets.yaml`), which gives `cauce-api` all but `login_key` (of the key it gives the id of its user), and by `cauce-identity-broker`, which gives the broker `login_key`, `panel_key` and `project_id`; `cauce-web` gets none of them (Sign-in, Identity broker) |

**Orchestrator's users** (staging only, workspace#360). The setup Job keeps two
users for the workspace's orchestrator, which drives the staging as a person
would: `orchestrator` in the staff organization, and `orchestrator-member` in
the organization «Pruebas del orquestador», with the verified emails
`orchestrator-admin@cauce.invalid` and `orchestrator-member@cauce.invalid`.
They sign in by password alone, which is why `CAUCE_FORCE_MFA` is `false`
here (The flags). The operator writes their passwords in mount `apps`, path
`cauce-staging/orchestrator` (outside `identity/`, which is the provider's):

| Path | Key | Read by |
|---|---|---|
| `orchestrator` | `admin_password`, `member_password` | `cauce-orchestrator` (`staging/zitadel/vault-secrets.yaml`), into `IDP_ORCHESTRATOR_ADMIN_PASSWORD` and `IDP_ORCHESTRATOR_MEMBER_PASSWORD` of the setup Job's first step alone, on every deploy; refreshed every hour, a change reaches the instance at the next deploy. No Deployment gets them: the API refuses them, and so would the broker |

The role `apps` reads `apps/data/<namespace>/*`, so it covers the path with no
change in `vault`.

Mail goes out through Resend from `cauce-staging@0xc0.cc` ("Cauce (staging)").
The person's authenticator app shows «Cauce (staging)» beside the account:
`otp_issuer` of the ConfigMap `zitadel-instance`, which `base/zitadel/values.yaml`
gives Zitadel as `ZITADEL_SYSTEMDEFAULTS_MULTIFACTORS_OTP_ISSUER`. Every
instance writes its own: production's, when it has one, is `otp_issuer=Cauce`.

**The pin** is Zitadel's own, in `staging/zitadel/kustomization.yaml`
(`images:`: Zitadel and the tool images, each by tag and digest) and the chart's `version` in `base/zitadel/kustomization.yaml`,
never in `staging/kustomization.yaml`, whose `images:` and `release` the
promoter reads. The operator moves it, by a PR of its own, staging first:
nothing promotes it.

**A rollback is a restore, never a downgrade.** Zitadel migrates its schema
forward at each start and does not undo it, so an older version cannot run on a
database a newer one has touched. To go back: scale Zitadel to zero, restore the last dump of `cauce-id-staging` (`postgres-dumps/`, nightly),
and pin the version that dump was made with.

**The master key is the one thing a dump cannot restore.** The dump holds the
instance's encrypted data and not the key that opens it: it is in Vault only
(`cauce-staging/identity/masterkey`), and a restore with another key leaves an
instance that cannot decrypt its own keys. Vault is its only home.

The machine key `iam-admin` expires on 2027-12-04 (The first instance, below).

**One path** (operator decision, 2026-12-04, recorded in the workspace's
[`docs/design/platform.md`][design-platform]): the provider's first-instance
settings are a seed with the minimum to start safely; the setup step keeps
everything else of the instance on every deploy; an instance is never made
again to change it. The seed is `base/zitadel/values.yaml`, the setup is
Identity setup, below.

### Layout

Nothing here is an Application of its own: `staging/kustomization.yaml` includes
`staging/zitadel` as a resource, so the instance lives in the application's
namespace and the application's Jobs can mount what it writes. The instance is
not an Application of its own because it would need its own namespace, and the
application's setup Job must mount the Secret the instance writes at its first
start.

```
base/zitadel/     the recipe every instance shares: the chart (helmCharts), its
                  values, and what the chart lacks
staging/zitadel/  staging's instance: the domain, the owner, the sender, the pins
```

`base/kustomization.yaml` does not include `base/zitadel`: production has no
instance yet, and an environment gets one only by including its own
`<env>/zitadel`. A kustomization cannot read a file outside its own directory,
so `base/zitadel/values.yaml` varies nothing: what differs per instance is the
ConfigMap `zitadel-instance` (`<env>/zitadel/kustomization.yaml`), which the
chart's `env` reads, and the `images:` pins. A new instance writes those, a
`namespace`, and the `replacements` that put its domain in the route and the
Jobs and its namespace in the Vault paths. It needs the application's `vault-secrets`
VaultAuth, `default-deny` and `dns` policies in that namespace.

### Why the chart is pinned where it is

The chart is `zitadel` 10.5.0, the latest stable (11.0.0 is still in beta),
and `staging/zitadel` pins Zitadel's image to v4.21.0, the product's current
stable release. The first instance was made with v4.19.2, the chart's appVersion: the
combination its authors released and tried together. v4.21.0 followed as a
change of its own, the first rehearsal of an upgrade. The chart did not need to
move: the notes from v4.19.2 to v4.21.0 rename or remove no key the recipe sets,
and `cmd/initialise` is identical in both, so the `init` that runs with no
superuser does not change. A chart upgrade is the `version` in
`base/zitadel/kustomization.yaml`, an image upgrade is `staging/zitadel`'s
`images:`, and the two move apart.

### Upgrading Zitadel

An upgrade is a PR of its own, in this order:

1. **The dump.** Right before the merge, a dump of `cauce-id-staging` that
   completes, since the schema only moves forward (A rollback is a restore,
   above):

   ```sh
   kubectl -n postgres create job --from=cronjob/postgres-dumps cauce-id-dump-before-upgrade
   kubectl -n postgres wait --for=condition=complete --timeout=300s job/cauce-id-dump-before-upgrade
   kubectl -n postgres logs job/cauce-id-dump-before-upgrade | grep 'dumped cauce-id-staging$'
   ```

2. **The pull request.** It reads the release notes from the running version to
   the one pinned and lists what changes for this instance: keys the recipe sets
   (the chart's `env` and `base/zitadel/values.yaml`), schema migrations, the
   login built into the binary (the console's), the setup phase's repeatable
   steps (`config_change` among them: The instance's domain) and the
   first-instance settings, and what the API the application calls changes or
   deprecates. It moves the image, tag and digest, and shows the diff of
   `kustomize build --enable-helm apps/cauce/staging` against `main`: only the
   image.
3. **The proofs.** Before the merge, that the new image holds what the recipe
   calls by name (`crane export <image> - | tar -t`: `app/zitadel`, with the
   same user and entrypoint as the running version). After the sync: `zitadel`
   ready on the new image, `zitadel-setup` completed, the identity setup Job's
   second run writing nothing, a sign-in on Cauce's own `/login`, the console
   answering over WARP, and no error in the pods' logs.

### The tool images

The binaries the pinned tool images hold were listed with `crane export
<image> - | tar -t`: `usr/bin/kubectl` in `alpine/k8s` (the chart's
`zitadel-machinekey` container and `cauce-identity-refresh` call `kubectl`),
and `usr/bin/wait4x` in `wait4x/wait4x`.

### Sync order

Argo CD hooks, not Helm's: Argo CD turns a Helm hook into a `PreSync`, which
would run before the namespace's Secrets exist, so `base/zitadel/values.yaml` clears every
Helm hook annotation and `base/zitadel/kustomization.yaml` makes the Jobs Sync hooks:

| Wave | What |
|---|---|
| 0 | the Secrets of Vault, the policies, the ServiceAccounts |
| 1 | the application's migration hook (Order of a sync) |
| 4 | `zitadel-init` |
| 5 | `zitadel-setup`: the first instance once, the instance's domain when it changes (The instance's domain), and the machine key into a Secret |
| 6 | the Deployment `zitadel` |
| 7 | the route `zitadel-internal` |
| 8 | `cauce-identity-setup`: the application's setup (Identity setup) |
| 9 | the application's Secret of the provider, and the Job that has VSO read it again (Sign-in) |
| 10, 11 | the application's two Deployments (Sign-in) |

The instance's pieces come after the application's migration (1) and before its
Deployments (10 and 11): a broken one (a Job that fails, a route that does not
resolve) stops the later waves, so the application's new version is not rolled
and the pods of the one before keep serving, while Zitadel is fixed. Until
2026-12-05 the order was the other way (#898: the instance was an addition
under trial, and its failure never held the application's release
candidates); it was reversed when the provider became required.

Each Job is deleted before its creation (`BeforeHookCreation`), so every sync
runs them again; every one is idempotent. The chart's cleanup Job, a Helm
post-delete hook, is off: Argo CD never deletes a release.

### Backend protocols

Traefik's Gateway provider (v3.7.13, `pkg/provider/kubernetes/gateway/httproute.go`)
accepts no application protocol on a port but `http`, `https`,
`kubernetes.io/h2c`, `kubernetes.io/ws` and `kubernetes.io/wss`, and a
backend with another leaves its route `ResolvedRefs False`
(`UnsupportedProtocol`). The chart 10.5.0 gives `zitadel`'s port
`kubernetes.io/h2c`, which is accepted and stays: the API serves gRPC and
HTTP/2 over cleartext.

### The database

`platform/postgres` makes the role and the database `cauce-id-staging`, owned
by the role, from the same Vault password the instance reads
(`<namespace>/identity/database`, key `password`). Zitadel's `init` is made to
run as that role: its Admin connection is the User's, and `ExistingDatabase`
names the database, so it creates neither user nor database and needs no
superuser. This rests on reading Zitadel's source, `cmd/initialise`
(identical in v4.19.2 and v4.21.0); it was not run against a database (see
the pull request).

The `init` Job can run before that database exists: both change in one merge,
in two Applications. The Job waits up to five minutes for the connection and
fails after that; a new sync runs it again.

### The first instance

The first start makes the instance from the configuration, once:

- A human `owner`, in the organization `cauce`, with the password from Vault
  and no change asked of it: the break-glass account. Its email is
  the `email` key of the same Vault path as the password, so no repository
  holds a person's address; a password reset goes to it.
- A machine user `iam-admin` ("Bootstrap") with a key, written by the setup
  Job to the Secret `iam-admin` (key `iam-admin.json`). It expires, on
  2027-12-04 (`ExpirationDate` in `values.yaml`): after that date the
  application's setup step fails to sign, and a new key is made in the
  console and put in the same Secret. No pod of this recipe mounts it; the
  application's setup Job does, under the ServiceAccount `identity-setup`.
- Sign-in by invitation: no self-registration, no public organizations
  (`LoginPolicy.AllowRegister: false` and
  `Restrictions.DisallowPublicOrgRegistration: true`). These two are the only
  settings of the instance's defaults in the seed: they must hold from the
  first second, and the setup checks them again on every deploy.

That is all the seed holds. All of it is read once: after the first start the
instance keeps it in its database, so a change to the owner's password in
Vault changes nothing; the console changes it. Everything else of the
instance, the mail included, is the setup's (Identity setup), which keeps it
on every deploy.

**Why the mail is not in the seed.** Zitadel `v4.21.0` reads the first
instance's SMTP credentials from `SMTPConfiguration.SMTP.PlainAuth`
(`internal/notification/channels/smtp/config.go`; `internal/command/instance.go`,
`setupSMTPSettings`), and the flat `SMTP.User` and `SMTP.Password` that the
release's `cmd/defaults.yaml` documents are mapped by nothing, so an instance
made with them stores its mail provider with no password: the console's
"Test your SMTP settings" answers `input value cannot be nil (CRYPT-mNsQwe)`.
Staging's instance was made that way. A nested key that `defaults.yaml` does
not declare is also not overridable by an environment variable, so a seed
could not carry the password without declaring it empty first. The setup sets
the provider through the API, which is one path for a new instance and for
this one, whose provider the setup's first run repairs.

Zitadel sends from `cauce-staging@0xc0.cc`, itself on `0xc0.cc` because the
domain's DMARC is strict (`adkim=s`, `aspf=s`).

### Identity setup

`base/zitadel/identity-setup.yaml`: the Job `cauce-identity-setup`, a Sync hook
of wave 8, under the ServiceAccount `identity-setup`. It configures what is the
application's in the instance, and keeps it: the project, its roles and its
application, the staff organization and its first administrator, the sign-in
rules and the mail provider with its credentials. It never deletes what it did
not make. The application's code does not know Vault: its step writes the
credentials it issues to a file, and a step that is not the application's
stores them. Three steps, in order, each only if the one before succeeded:

| Step | Container | Does |
|---|---|---|
| 1 `issue` | `cauce-api`, `identity-setup` | finds what exists, makes what is missing, changes only what differs; when it issues credentials, writes one JSON object of five texts to a file in memory, for its user alone |
| 2 `store` | Vault's own client (the version and digest Vault runs) | logs in with the ServiceAccount's token and puts the file at `apps`, `<namespace>/identity/credentials`; with no file it says so and ends well |
| 3 `confirm` | `cauce-api`, `identity-setup --confirm-credentials` | removes the service user's other keys and marks the credentials as stored; with nothing issued, it does nothing |

The three run as the same user (`10001`) and share one directory in memory,
`IDP_CREDENTIALS_FILE`. **Who holds what:**

| | `issue` | `store` | `confirm` |
|---|---|---|---|
| The bootstrap key (Secret `iam-admin`) | yes | no | yes |
| The ServiceAccount's token for Vault (audience `vault`) | no | yes | no |
| The database's password, the mail's key, the administrator's address | yes | no | no |

The pod mounts no token of the Kubernetes API. The role `<namespace>-identity-setup`
(the `vault` repository) admits that ServiceAccount, with a token of five
minutes and `create` and `update` on `apps/data/<namespace>/identity/credentials`
and nothing that reads. The pieces' variables come from that path (Sign-in).

**The hook.** Wave 8: after the application's migration (1), which creates
the tables the first administrator's rows go into, and after the instance's
Deployments (6) and routes (7), since the setup calls the provider's API; and
before the application's Deployments (10 and 11), the API of which reads what it stores
(Sign-in). So its failure fails the sync before they roll: the new version is
not deployed and the pods of the one before keep serving (operator decision,
2026-12-05, reversing #898). It never runs two at once: an Application runs one sync at a
time, `BeforeHookCreation` removes the last Job before the next, and
`backoffLimit: 0` leaves no second pod of the same run, which matters because
the first administrator's two rows are written in one statement that leaves a
user behind if two runs race. `activeDeadlineSeconds: 600` ends a run that
hangs, and fails the sync there.

**Reading its result.** The Job's logs, one container at a time:

```sh
kubectl -n cauce-staging logs job/cauce-identity-setup -c issue
```

Step 1 says, for each object, one of `identity.setup.found`,
`identity.setup.created`, `identity.setup.changed` or
`identity.setup.left_alone`, and ends with `identity.setup.finished` and its
counts. A failure ends it with `identity.provisioning.incomplete` and the step
it reached; a bad variable ends it with exit code 2, naming it. Step 2 prints
`identity.store.done` or `identity.store.nothing`, and never a value. Step 3
says it confirmed, or that there was nothing to confirm.

**Changing something.** A setting of the instance is a value in this repository
(the ConfigMap `zitadel-instance`, the Job's variables) or in Vault (`smtp`'s
key, `administrator`'s address), and a deploy: the next sync runs the setup,
which changes only what differs. The console is not where a setting that the
setup keeps is changed: the next run puts it back.

The first run also repairs staging's mail provider, which was made with no
credentials (The first instance, above).

### Sign-in

What `cauce-api` reads of the provider, all from one Secret,
`cauce-identity-provider-vault`, which the `VaultStaticSecret`
`cauce-identity-provider` (`base/zitadel/vault-secrets.yaml`) makes from
`apps`, `<namespace>/identity/credentials`. Staging's `kustomization.yaml`
adds the reference, so an environment without Zitadel (production) renders
exactly as before.

| Variable | Value | `cauce-api` |
|---|---|---|
| `IDP_ISSUER` | Cauce's own origin, `https://` and the host of its route (`staging/httproute.yaml`) | yes |
| `IDP_INSTANCE_HOST` | the instance's own domain, `zitadel-instance`'s `external_domain` (its `ExternalDomain`) | yes |
| `IDP_INTERNAL_URL` | `http://zitadel.<namespace>.svc.cluster.local:8080`: the server makes no TLS connection, it calls the Service with the instance's host in `x-zitadel-instance-host` (From inside the cluster) | yes |
| `IDP_CLIENT_ID`, `IDP_CLIENT_SECRET` | `client_id`, `client_secret` | yes |
| `IDP_PROJECT_ID` | `project_id`: the project whose roles claim is read | yes |
| `IDP_LOGIN_USER_ID` | the `userId` of `login_key`'s file: the id of the service user `cauce-login`, no secret | yes |
| `IDP_PANEL_KEY` | `panel_key`: the text of `cauce-panel`'s key file, for the administration's people screens | yes |
| `IDP_BROKER_URL` | `http://cauce-identity-broker:8081`: the broker's Service, in the Deployment's own `env` (`staging/kustomization.yaml`) | yes |

The setup Job's own `IDP_ISSUER` is not this one: it is the instance's own
address, `https://` and its domain (The instance's domain), because its
bootstrap key's token is made for the instance. The overlay writes both from
`external_domain`, so they move together.

`cauce-api` holds no login key: the broker does (Identity broker).

**`cauce-web` is given one variable of it, `IDP_ISSUER`, and none of the
Secret.** It draws the application's own sign-in pages (`/login`,
`/login/second-factor`, `/login/enrolment`, `/invitation`) only while it is
given `IDP_ISSUER` (cauce's README: whether it is set, never its value). Its
value is the same origin as the API's, taken from the route by the same
replacement, so the host is typed nowhere twice. `/config.json` answers
`"signIn":{"provider":true}`. Without it the login is the old form, the
break-glass account's. Production has no instance and is not given it.

`panel_key` reaches `cauce-api` as `IDP_PANEL_KEY`: the administration's
people screens call the provider with `cauce-panel`'s credential (cauce's
`docs/design/identity.md` 7.2 and 8.3; the marginal risk is stated in 4.6).
The broker's Secret carries it too, unread yet (Identity broker). `cauce-web` is given nothing of this
Secret, so it never holds the client's secret nor the login key; so
`rolloutRestartTargets` names `cauce-api` alone.

**Required, never optional** (operator decision, 2026-12-05: "Zitadel es una
dependencia necesaria; si no funciona, Cauce tampoco"). `cauce-api`
references the Secret with no `optional`: with it missing, the pod does not
start and Kubernetes says which Secret is missing
(`CreateContainerConfigError`). It does not run here with the provider quietly
off. A key missing in Vault's path would not be a missing key but an empty
variable, which `serve` refuses (it stops on a partial set: the issuer, the
client id and the client secret, all or none). The two addresses are in the
Secret and not in a ConfigMap so the seven come from one place.

**What guarantees the Secret is there when the API starts.** The order of the
sync (Order of a sync), not luck:

1. The migration (wave 1), then the instance (4 to 7), then the setup Job
   (wave 8), which stores `credentials` in its second step and ends only
   after the third.
2. Only then the `VaultStaticSecret` `cauce-identity-provider` (wave 9): in a
   new environment its first read happens after the Job has written the path.
   It is made at wave 9 and not wave 0 on purpose: a read of a path that did
   not exist fails (`empty response from Vault`) and VSO retries with an
   exponential backoff that starts at 5 s, multiplies by 1.5, caps at 60 s
   with 50 % jitter and never gives up (`main.go` of VSO 1.6.0, the pinned
   one: `--backoff-initial-interval`, `--backoff-max-interval`,
   `--backoff-max-elapsed-time=0`). Made at wave 0, the Secret would have
   waited for the minutes a first sync takes and be at the cap when the Job
   finished; made at 9, the first attempt succeeds.
3. At the same wave, `cauce-identity-refresh` has VSO read the path again
   (Picking the credentials up).
4. Then the Deployments (10 and 11).

The worst case is a first read that fails for another reason (Vault
unavailable for a moment): one backoff step, 90 s at the most (the 60 s cap
with its jitter), after which the Secret exists. Meanwhile the API's pod is
scheduled and its container waits in `CreateContainerConfigError`; kubelet
retries on its own and starts it when the Secret appears. Nothing is lost,
and nothing serves with the provider off. With the Job failed, the sync
never reaches wave 9: the pods of the version before keep serving.

An environment that already has `credentials` (staging, version 1 since
2026-12-04) makes the Secret in the first sync that adds it, in seconds.

**Picking the credentials up.** VSO (1.6.0) rolls a Deployment only when a
Secret it has already synced changes: its controller computes
`doRolloutRestart` as "this resource's `status.secretMAC` is not empty", and
that MAC is set by the first successful sync ("doRolloutRestart only if this
is not the first time this secret has been synced",
`controllers/vaultstaticsecret_controller.go`). So the first creation of the
Secret restarts nothing, and needs not to: the Deployments are applied after
it, and start with it (a sync that adds the references changes their pod
templates, which rolls them once). After that, a rotation
(`identity-setup --rotate-credentials` writes new values to the same path)
changes the Secret and `rolloutRestartTargets` restarts `cauce-api`, as the
database's password does: VSO polls Vault, so within the `refreshAfter` of an
hour at most. `cauce-api` restarts with `Recreate`, a few seconds of 503.

**After a run of the setup Job that issued them again.** The hour is too long
there. The Job stores new credentials at wave 8 and the API starts at wave 10,
and nothing tells VSO that the path changed: on 2026-12-05 the Job stored at
13:38:58Z, `cauce-api` started at 13:39:09Z with the copy from before, and
the server held a client secret the provider no longer accepted until the next
refresh. With the login key in the same copy, that window would stop every
sign-in. So `cauce-identity-refresh` (`base/zitadel/identity-refresh.yaml`), a
sync hook of wave 9, closes it:

- VSO 1.6.0 reconciles a `VaultStaticSecret` as soon as its generation, its
  annotations or its labels change (`controllers/predicates.go`,
  `syncableSecretPredicate`: `GenerationChangedPredicate`, `annotationChangedPredicate`
  and `labelChangedPredicate`), and a reconcile reads Vault. The Job sets the
  annotation `0xc0.cc/refresh-requested` on `cauce-identity-provider` to its
  own pod's name, new at each run, and waits until the object's `SecretSynced`
  condition is `True` with a time other than the one it read before the
  request. VSO writes that condition at the end of each reconcile, after the
  Secret and after any rollout restart. The Job compares the condition with
  itself and never with a clock: the time is the operator pod's, on another
  node. On a timeout its line says the time waited past and the last one seen.
- The reconcile does what the hourly one does: with the same data nothing
  happens (`doSync` is false), with new data it writes the Secret and restarts
  `cauce-api` through `rolloutRestartTargets`. The Job needs to know nothing
  of what the setup did, and a sync that issued nothing costs one read.
- If the object does not exist yet (a new environment), the Job leaves: the
  first read, at wave 9, is the fresh one. If VSO has not read it within two
  minutes, the Job fails and so does the sync, before the Deployment rolls:
  the pod of the version before keeps serving.
- Its ServiceAccount `identity-refresh` can `get` and `patch` that one
  `VaultStaticSecret` and nothing else, and the pod holds none of the
  application's secrets. The annotation is not in this repository: Argo CD
  leaves an annotation it did not set alone.

Considered and not used: `syncConfig.instantUpdates`, which subscribes to
Vault's events and reconciles when the path is written, because the `apps` role
has no `sys/events/subscribe` and it would give every application a way to
watch every other's writes, and because an event, unlike a hook, is not in the
sync's order; and a shorter `refreshAfter`, which narrows the window and does
not close it.

**What it does not tie.** Nothing here makes a piece's readiness depend on
Zitadel: the probes are the same. With the instance down, the application's
pods stay ready and keep serving the sessions they hold; only a new sign-in
fails, and that is the application's to say.

### Identity broker

`cauce-identity-broker` holds the login client's key (operator decision,
2026-12-06, decision 10 of Cauce's `docs/design/identity.md`, option B): the
key in the Internet-facing API's pod could make an owner of the provider
(0xc0-labs/cauce#244). It is the API's image, `cauce-api`, running
`identity-broker`, so the `images:` entry of `staging/kustomization.yaml` pins
both and the promoter moves them together. One replica, wave 10, with a
ClusterIP Service on 8081 and no route: nothing public, and Traefik does not
reach it.

What it reads, from the Secret `cauce-identity-broker-vault`
(`VaultStaticSecret` `cauce-identity-broker`, the same `credentials` path):

| Variable | Value |
|---|---|
| `IDP_LOGIN_KEY` | `login_key`: the login client's key. In this Secret alone |
| `IDP_ISSUER`, `IDP_INSTANCE_HOST`, `IDP_INTERNAL_URL` | the same values as the API's (Sign-in); no client id or client secret |
| `IDP_PANEL_KEY` | `panel_key`: the text of `cauce-panel`'s key file, as the API's |
| `IDP_PROJECT_ID` | `project_id`, as the API's |
| `BROKER_LISTEN_ADDR` | `0.0.0.0:8081`, in the Deployment |
| `OTEL_*` | the API's, with `OTEL_SERVICE_NAME=cauce-identity-broker` |

The broker's current release reads neither `IDP_PANEL_KEY` nor `IDP_PROJECT_ID`:
they wait in its Secret for the release that moves the administration behind
the broker (0xc0-labs/cauce#548), after which `cauce-api` loses its own
`IDP_PANEL_KEY`. Until then the API still holds it, and a change to the Secret
restarts the broker's one replica.

Network: ingress from `cauce-api`'s pods on 8081 alone (`base/broker`);
egress to Zitadel's 8080 (`staging/zitadel`, which names it), the collector's
4318 and DNS, and nothing else; Zitadel's ingress admits it.

The API is given `IDP_BROKER_URL` and `IDP_LOGIN_USER_ID` and loses
`IDP_LOGIN_KEY` in the same change: it refuses to start with both a broker and
a key. `cauce-identity-refresh` has VSO read both Secrets again before the
Deployments.

Seen after a sync, never with a value: a sign-in works, and `IDP_LOGIN_KEY` is
not among the API pod's variable names. The broker refuses every sign-in (503)
if Zitadel refuses it `ListUserMemberships`: that call is proven on staging
alone, and a sign-in answering 503 is a revert, with the broker's log line.

### The master key

Zitadel encrypts what it stores (keys, secrets) with the master key of Vault
(`<namespace>/identity/masterkey`), read at every start. A dump of the
database restores everything but this key: without it the restored instance
cannot decrypt. It is the one thing to keep apart. The key is 32 characters
and is never rotated: a new key does not re-encrypt the old data.

### The instance's domain

The instance's own domain, its `ExternalDomain` (`external_domain` of the
ConfigMap `zitadel-instance`), is `cauce-id-staging.int.0xc0.cc`, a name of the
WARP-only zone: external-dns never publishes under `int.0xc0.cc`, and no route
of the instance carries the `public` annotation. `ExternalSecure` stays on and
`ExternalPort` at 443: the issuer is `https` whatever the scheme of the call.
The instance is not on the Internet (operator decision, 2026-12-05: the form is
Cauce's, and Zitadel only checks).

Until gitops#971 the domain was `cauce-id-staging.0xc0.cc`, public, with a
route for the Login UI and OpenID Connect. It was moved the one way an instance
changes (One path, above): by running the setup phase again with the new
`ExternalDomain`, never by making the instance anew. What the setup phase of
Zitadel v4.21.0 does then, read in its source (`cmd/setup/config_change.go`,
`ChangeSystemConfig` in `internal/command/instance.go`,
`internal/command/system_model.go`, `internal/command/instance_domain.go`):

- Its repeatable step `config_change` compares the `ExternalDomain`,
  `ExternalPort` and `ExternalSecure` of its last run with the configured ones,
  and runs only when one differs.
- It adds the new name as a domain of the instance (not a generated one), adds
  the generated domain again under the new name (its label, then
  `.cauce-id-staging.int.0xc0.cc`), and appends to the console's application
  the redirect and post-logout URIs of the new name.
- It removes nothing and sets no primary domain: the old name stays in the
  instance's list of domains, still its primary, and the console keeps the old
  URIs beside the new. `RemoveInstanceDomain` can remove the old name (it
  refuses only a generated domain); nothing here does. No route reaches the
  instance by it, and inside the namespace only `cauce-api` and the setup Job
  may call the Service.
- A name that is a trusted domain can also become an instance domain: the two
  lists keep separate unique constraints (`instance_domain`, global, and
  `trusted_domain`, per instance), and `cauce-id-staging.int.0xc0.cc` was the
  trusted domain the console used before.

What the first instance stored with the old name keeps it: the login names
end in `@cauce.cauce-id-staging.0xc0.cc` (the organization's domain, made from
its name and the first `ExternalDomain`), a stored value and not a DNS name.

### The console

The operator signs in to the console over WARP, at
`https://cauce-id-staging.int.0xc0.cc/ui/console`, as
`owner@cauce.cauce-id-staging.0xc0.cc` with the password from Vault, on the
login built into Zitadel's binary: the instance's feature `LoginV2.Required`
is off, and Cauce's setup step keeps it so. The login name is the full one: the
domain part is the organization's, made from the first `ExternalDomain` (the
last paragraph of The instance's domain), and `owner` alone is not found. Its
redirect URIs for this name are the ones the setup phase added when the domain
moved (The instance's domain).

**Who enters, and who does not.** Only a user of the instance's own
organization, `cauce`: the owner. A person of Cauce, staff or a customer's,
who tries gets «El inicio de sesión no es posible. La organización del usuario
debe tener el acceso concedido para el proyecto» (`APP-m92d`), from the project
check the setup keeps on the console's own project (the rule is in Cauce's
[`docs/design/identity.md`][cauce-identity]). The built-in login also reuses
the last account the browser signed in with, and an attempt after one with a
person's account fails without asking for a name: the operator opens a private
window, or chooses another account.

**The owner's second factor.** What the owner holds depends on what it
registered, and the account is not reset from Cauce: its broker refuses every
user of the instance's own organization, the owner included, so «reset the
second factor» does not work on it by design (Cauce's `docs/design/identity.md`,
the broker).

- A WebAuthn credential, a device or one kept in a password manager, belongs to
  the name it was registered under. It stops working when the instance's name
  moves: the device registered while the name was `cauce-id-staging.0xc0.cc`
  made the built-in login fail before asking for it
  (`Errors.User.WebAuthN.BeginLoginFailed`), and the owner could not reach the
  console to change anything (2026-12-09, gitops#1127).
- An authenticator app, a TOTP, does not depend on the name, so it is the one to
  register.

As of 2026-12-09 the owner holds a WebAuthn credential kept in a password
manager, registered under the current name, and no authenticator app: it stops
working if the name moves again.

**Removing the owner's second factor**, when it is lost or stops working. It is
a procedure the operator decides each time, not a step of the setup. Only the
bootstrap machine key can do it: the Secret `iam-admin`, key `iam-admin.json`,
which the setup Job alone mounts (Identity setup, *Who holds what*), and which is
not in Vault. No script is kept here: these
are the calls, as `cauce identity-setup` makes them.

1. Reach the instance's Service, HTTP/2 without TLS, through a port-forward
   (`kubectl -n cauce-staging port-forward svc/zitadel 8080:8080`). Every
   request carries `x-zitadel-instance-host: cauce-id-staging.int.0xc0.cc`, the
   instance's domain.
2. Get a token with the key's JWT assertion, the key read from the Secret with
   `kubectl` straight into the process that signs it, never written to a file
   and never printed: audience
   `https://cauce-id-staging.int.0xc0.cc`, scope
   `openid urn:zitadel:iam:org:project:id:zitadel:aud`.
3. See what the owner holds: `ListAuthenticationMethodTypes` and
   `ListPasskeys` (`POST /zitadel.user.v2.UserService/<Method>`, a JSON body
   `{ "userId": … }`), and v1's `POST /management/v1/users/{id}/auth_factors/_search`.
   The user id comes from `ListUsers`.
4. Remove each one: `RemoveU2F` (`u2fId`), `RemovePasskey` (`passkeyId`) or
   `RemoveTOTP`, on the same service.

Staging's login policy forces no second factor (`CAUCE_FORCE_MFA=false`), so
after the removal the owner enters with the password alone and registers one
again at the prompt. Until then the account has the password alone, on a route
that exists over WARP only.

The owner's address was changed by hand to the first administrator's with
`+owner`, which the rule in the secrets' table above requires of the two
addresses ([Cauce's README][cauce-readme]): Vault's `identity/owner`, key
`email`, is read once, when the instance is first made, so it no longer says
what the instance holds.

The route `zitadel-internal` (`base/zitadel/routes.yaml`, on the `internal`
listener, no `public` annotation) answers that name with one rule, to Zitadel,
and sets two headers to it: `X-Zitadel-Instance-Host`, so the instance is found
by its domain, and `X-Zitadel-Public-Host`, so the console and the discovery
document name it as their issuer and the person stays on it. With the name the
instance's own domain they say what `Host` says; they stay so the route does
not depend on what Traefik forwards. Zitadel's
[advisory GHSA-pfrf-9r5f-73f5][zitadel-advisory] names
`x-zitadel-instance-host` as the header a proxy sets to pick the instance, and
the public host header was checked against the Service, through a
port-forward, while the name was a trusted domain (gitops#902).

Traefik's pods serve the `internal` entrypoint and the public `websecure` one
alike, and a NetworkPolicy sees the pod, not the entrypoint: the policy that
admits Traefik to Zitadel's 8080 cannot tell them apart. What keeps the
instance off the Internet is that its one route is on the `internal` listener,
with a name external-dns never publishes.

[zitadel-advisory]: https://osv.dev/vulnerability/GHSA-pfrf-9r5f-73f5
[cauce-identity]: https://github.com/0xc0-labs/cauce/blob/main/docs/design/identity.md
[cauce-readme]: https://github.com/0xc0-labs/cauce/blob/main/README.md

### From inside the cluster

`cauce-api` calls the API at `http://zitadel.<namespace>.svc.cluster.local:8080`
(HTTP/2 cleartext, as the Service's `appProtocol` says) with
`x-zitadel-instance-host`, the instance's domain (`IDP_INSTANCE_HOST`), and
`x-zitadel-public-host`, Cauce's origin, the host of its `IDP_ISSUER`: the
instance is chosen by the first, and the issuer is Cauce's, a trusted domain of
the instance that the setup step keeps. The setup Job calls the same Service
with `Host` the instance's domain, the host of its own `IDP_ISSUER`: its
bootstrap key's assertion is made for that issuer. Only those two may connect:
`staging/zitadel`'s `cauce-to-zitadel` and `zitadel-from-cauce` name them, and
a Job of the application that calls Zitadel carries the label
`app.kubernetes.io/name: cauce-identity-setup`. Zitadel's pods also admit
Traefik (The console) and Prometheus's scrape of `/debug/metrics`
(`base/zitadel/network-policy.yaml`).

### Observability

- Traces by OTLP/HTTP to `otel-gateway.opentelemetry.svc.cluster.local:4318`,
  from Zitadel (`Instrumentation.Trace`).
- Metrics: the chart's ServiceMonitor, Zitadel's `/debug/metrics`; Prometheus
  reaches it through the policies.
- Logs: JSON lines on stderr, which the node agent reads. They are Zitadel's
  own `slog` JSON, `time`, `level`, `msg` and the attributes of the event,
  not the OpenTelemetry line shape of the org's applications: in Loki read
  them with `| json`, and take the level from `level`.
- Not here: RUM, which is for an application's own front.

### Resources

Set from a measure of staging at rest: Prometheus, 2026-12-04 to 2026-12-07
(about three days, `cauce-staging`, `container=~"zitadel.*"`), no restart and
no OOM in the window. Nobody signs in through it yet, so the headroom is
what stands in for sign-ins.

| Container | Measured | Requested | Limit |
|---|---|---|---|
| `zitadel` memory | median 157Mi, p99 177Mi, max 187Mi | 192Mi | 384Mi |
| `zitadel` CPU | median 16m, p99 32m, max 37m (5m rate) | 30m | none |
| `zitadel-init`, `zitadel-setup` memory (the setup Job runs the projections) | 27 to 29Mi at peak | 32Mi | 512Mi (unchanged) |
| `zitadel-init`, `zitadel-setup` CPU | 0.07 to 0.27 CPU seconds per run, over 12 runs | 10m | none |

- The memory limit is twice the max for Zitadel. The Jobs keep 512Mi: the
  27 to 29Mi comes from re-runs with nothing to migrate, and an upgrade makes
  the setup Job migrate and run the projections over the whole event store,
  which was not measured. A hook killed by OOM fails the hook and blocks every
  sync of the namespace, and a limit reserves nothing on the node. Each concurrent sign-in hashes a
  password with 19Mi of argon2id memory (`values.yaml`), so Zitadel's 197Mi
  above the max holds about ten at once.
- The requests sit near the median to p99, not at the max: a request is what
  the scheduler reserves, and staging is idle.
- No CPU limit, as before. There is no Login UI in staging, so none to size.
- Measure again once sign-ins run (cauce#339); until then these are figures
  for an idle instance.

[design-platform]: https://github.com/0xc0-labs/workspace/blob/main/docs/design/platform.md
[github-apps]: https://github.com/0xc0-labs/.github/blob/main/README.md#application-repos
[vault-secret]: https://github.com/0xc0-labs/vault/blob/main/README.md#writing-or-rotating-a-secret
