# cauce

The Rust API of 0xc0-labs/cauce, which serves its own single-page front: one
image, one origin. Public, behind its own login, with no Cloudflare Access
application in front (operator decision, 2026-11-30; hosted provisionally).
Two instances of the same image, each an Argo CD application of its own:

| | prod | staging |
|---|---|---|
| Application and namespace | `cauce`, from `prod/` | `cauce-staging`, from `staging/` |
| Address | `https://cauce.0xc0.cc`, public | `https://cauce-staging.0xc0.cc`, public, and `X-Robots-Tag: noindex, nofollow` |
| Replicas | 1, with a PodDisruptionBudget | 1, no PodDisruptionBudget |
| Vault | `apps/cauce/*` | `apps/cauce-staging/*` |
| Database | `cauce` | `cauce-staging` |

`base/` holds what both share: the Deployment, the migration Job, the Vault
secrets, the NetworkPolicies and the route's rate limits and headers. `prod/`
and `staging/` add the namespace, the route, the pin and the flags. The
database and its role are named after the namespace (`PGDATABASE` and
`PGUSER` read it), and each Vault path starts with it: the overlay's
`replacements` write it in. Both keep `OTEL_SERVICE_NAME=cauce`, told apart by
`deployment.environment`.

`CAUCE_DEMO`, in the `flags` ConfigMap of each overlay (outside `release`,
which the promoter's pin check reads), is `true` in both for now.

One Deployment `cauce` and its Service (80 to the port `http`, 8080), the
Job `cauce-migrate`, a PodDisruptionBudget in prod, an HTTPRoute and the
NetworkPolicies. The data is in the shared PostgreSQL (`platform/postgres`),
dumped nightly with the others (`postgres-dumps/<database>`); the application
has no volume of its own and writes nothing at run time (a 64Mi `emptyDir` at
`/tmp`).

## One replica

The API keeps live state in memory, so a second replica would be a second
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
| `<namespace>/database` | `password` | `cauce-database` (`base/vault-secrets.yaml`), into `PGPASSWORD` of the Deployment and the migration. Generated, hex. The role and database `<namespace>` on the shared PostgreSQL: `platform/postgres` sets it; the Deployment restarts when it changes |
| `<namespace>/demo-users` | `levantina`, `aceites`, `norvik`, `aurelia`, `meridian`, `pallas`, `admin` | `cauce-demo-users` (`base/vault-secrets.yaml`), into `cauce-demo-users-vault`, which the seed container of the migration Job takes. One password per login, each generated, hex; nothing restarts when one changes |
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

Staging starts as `v0.0.0` and an all-zero digest: until the first release
candidate its sync fails on the image. Never a version above that
candidate's: the candidate job refuses to move a pin backwards. Every signal
carries the version and the environment, from the `release` ConfigMap:
`OTEL_RESOURCE_ATTRIBUTES`.

The migrations and the seed run before each new version: `migrate.yaml` is a
sync hook in wave 1 (two steps of the same image, see Seed users), after the
namespace, the secrets and the policies (wave 0) and before the Deployment
(wave 2). Not Matchmark's -2 and -1: its namespace existed when its hook arrived, while here everything
arrives in one first sync, and a negative wave would apply the secrets into a
namespace that is not there yet. The hook is not a `PreSync` for the same
reason. It is deleted before each creation, so every sync runs it again, with
a 300 second deadline so that, on a first sync, its pod can wait for Vault
Secrets Operator to write the pull secret and the passwords. A failing
migration or seed fails the sync there, and the running pod keeps serving.

To roll back, revert the release's PR: the previous pin comes back, and with
it the previous digest. A migration that already ran is not undone.

The image is private, pulled with `ghcr-pull-vault`.

## Seed users

The application's seed users exist in production with the passwords Vault
holds. The Job `cauce-migrate` runs two steps of the same image, which has no
shell, so they are two containers: `migrate` as an init container, then
`seed` as the container. `seed` is idempotent: it creates the seed's rows
when missing and sets each user's password from the variable
`SEED_PASSWORD_<login>`, which it gets from `cauce-demo-users-vault` as an
`envFrom` with that prefix (the keys are the logins; the application matches
them without regard to case). It runs after the migrations, because it writes
to tables they make, and before the Deployment's new pods (wave 2), so a
version never serves without its users. A login with no variable is left
unable to log in, and the application logs it by login.

Rotating a user's password is a write to Vault (`vault`'s README, Writing or
rotating a secret: path `cauce/demo-users` in mount `apps`, the login as the
key) and a sync, since only the Job reads it. To hand one to a person, the
operator reads that one key, without printing the rest:

```sh
vault kv get -mount=apps -field=<login> cauce/demo-users
```

## Client address

The application limits failed logins per visitor address and reads it from
the header `CLIENT_ADDRESS_HEADER` names, here `Cf-Connecting-Ip`
(`base/deployment.yaml`). Cloudflare writes it at its edge over whatever the
visitor sent, and the pod takes traffic from Traefik alone. `X-Forwarded-For`
would not do: Traefik appends the load balancer's address there, the same for
every visitor, and unset the application would count them all as one.

## Headers

Traefik sets the baseline on every entrypoint
(`platform/traefik/security-headers.yaml`: HSTS, nosniff, Referrer-Policy)
and this route adds its own (`security-headers` in `base/middlewares.yaml`: no
framing, Permissions-Policy, COOP/CORP); staging's adds `X-Robots-Tag:
noindex, nofollow`. The application sets its own Content-Security-Policy.

## Rate limit

`/api/` and `/ws` are limited per visitor (`Cf-Connecting-Ip`) by the
`api-rate-limit` middleware in `base/middlewares.yaml`: 10 requests a second on
average, burst 60. A visitor over it gets `429` from Traefik, before the
request reaches the pod. The front's pages and static files are not limited.

## RUM

`RUM_ENABLED=true` turns Faro on in the front, which names itself `cauce` and
posts to its own origin: `POST /rum/faro` on `cauce.0xc0.cc` goes to the
OpenTelemetry gateway's Faro receiver (`platform/opentelemetry-collector`,
Faro), behind the `rum-rate-limit` middleware (1 request a second per visitor,
burst 20). Any other method falls through to the application. The collector
admits the namespace as an OTLP sender, as a Faro route and as a
`service.name`; traces and metrics go over OTLP/HTTP to the gateway on 4318.

## Network

The namespace denies by default. The application's port 8080 is open to
Traefik's pods alone; its pods and the migration's reach DNS, PostgreSQL's
5432 and the collector's 4318, and nothing else; in staging, also Zitadel's
8080 (Identity).

```sh
kubectl -n cauce get pod -l app.kubernetes.io/name=cauce   # Ready
curl -i https://cauce.0xc0.cc/healthz                      # 200
```

## Identity

Staging, and only staging for now, runs its own Zitadel, the identity provider
the application's people sign in through (operator decision, 2026-12-04: one
instance per product and per environment). It is the recipe in
[`apps/cauce-zitadel`][recipe], included by `staging/kustomization.yaml` as a
resource, so it is part of the `cauce-staging` Application, in its namespace:
Zitadel, its Login UI (one replica each) and the database `cauce-id-staging`.
How it is built, its sync order, the first instance, the console path and the
in-cluster address are the recipe's README; what is this instance's is here.

| | |
|---|---|
| Address | `https://cauce-id-staging.0xc0.cc`, public: the sign-in pages and OpenID Connect only, `noindex` |
| Console | `https://cauce-id-staging.int.0xc0.cc/ui/console`, over WARP only, as `owner` |
| From the application's pods | `http://zitadel.cauce-staging.svc.cluster.local:8080`, `Host: cauce-id-staging.0xc0.cc` |
| Database | `cauce-id-staging`, its role of the same name, on the shared PostgreSQL |

The operator writes its secrets (`vault`'s README, Writing or rotating a
secret), all in mount `apps` under `cauce-staging/identity/`:

| Path | Key | Read by |
|---|---|---|
| `masterkey` | `masterkey` | `zitadel-masterkey` (`cauce-zitadel/base/vault-secrets.yaml`): 32 characters, read at every start |
| `database` | `password` | `zitadel-database`, and `platform/postgres` for the role's password; Zitadel restarts when it changes |
| `login-session` | `secret` | `zitadel-login-session`: signs the Login UI's cookie; the Login UI restarts when it changes |
| `owner` | `password`, `email` | `zitadel-owner`: the break-glass owner's password and the address a password reset goes to, read once, when the instance is first made |
| `smtp` | `api_key` | `zitadel-smtp`: a Resend key with "Sending access" only, restricted to `0xc0.cc`; read once, when the instance is first made |

Mail goes out through Resend from `cauce-staging@0xc0.cc` ("Cauce (staging)").

**The pin** is Zitadel's own, in `cauce-zitadel/overlays/staging/kustomization.yaml`
(`images:`: Zitadel, the Login UI and the two tool images, each by tag and
digest) and the chart's `version` in `cauce-zitadel/base/kustomization.yaml`,
not in this `staging/kustomization.yaml`, whose `images:` and `release` the
promoter reads. The operator moves it, by a PR of its own, staging first:
nothing promotes it.

**A rollback is a restore, never a downgrade.** Zitadel migrates its schema
forward at each start and does not undo it, so an older version cannot run on a
database a newer one has touched. To go back: scale Zitadel and the Login UI
to zero, restore the last dump of `cauce-id-staging` (`postgres-dumps/`, nightly),
and pin the version that dump was made with.

**The master key is the one thing a dump cannot restore.** The dump holds the
instance's encrypted data and not the key that opens it: it is in Vault only
(`cauce-staging/identity/masterkey`), and a restore with another key leaves an
instance that cannot decrypt its own keys. Vault is its only home.

The machine key `iam-admin` expires on 2027-12-04 (recipe's README, The first
instance).

[github-apps]: https://github.com/0xc0-labs/.github/blob/main/README.md#application-repos
[recipe]: ../cauce-zitadel/README.md
