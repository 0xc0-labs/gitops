# cauce

The Rust API of 0xc0-labs/cauce, which serves its own single-page front: one
image, one origin. Public at `https://cauce.0xc0.cc`, behind its own login,
with no Cloudflare Access application in front (operator decision,
2026-11-30; hosted provisionally). Its namespace is `cauce`, from `prod/`.

One Deployment `cauce` and its Service (80 to the port `http`, 8080), the
Job `cauce-migrate`, a PodDisruptionBudget, an HTTPRoute and the
NetworkPolicies. The data is in the shared PostgreSQL, database and role
`cauce` (`platform/postgres`), dumped nightly with the others
(`postgres-dumps/<database>`); the application has no volume of its own and
writes nothing at run time (a 64Mi `emptyDir` at `/tmp`).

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
secret); nothing here holds a value:

| Path (mount `apps`) | Keys | Read by |
|---|---|---|
| `cauce/database` | `password` | `cauce-database` (`vault-secrets.yaml`), into `PGPASSWORD` of the Deployment and the migration. Generated, hex. The role `cauce` on the shared PostgreSQL: `platform/postgres` sets it; the Deployment restarts when it changes |
| `cauce/demo-users` | `levantina`, `aceites`, `norvik`, `aurelia`, `meridian`, `pallas`, `admin` | `cauce-demo-users` (`vault-secrets.yaml`), into `cauce-demo-users-vault`, which the seed container of the migration Job takes. One password per login, each generated, hex; nothing restarts when one changes |
| `shared/ghcr-pull` | `username`, `password` | `ghcr-pull`, the image pull (`ghcr-pull-vault`); every private image's namespace reads it |

The three are in wave 0, with the `vault-secrets` ServiceAccount and VaultAuth
(role `apps`, which admits the namespace by its label `vault.0xc0.cc/apps`),
since the migration hook (wave 1) needs them.

If the first pull is refused (`ImagePullBackOff`, denied), the cluster's pull
credential has no access yet to the private package `cauce`: the operator
grants it in the package's settings on GitHub.

## Upgrades

Every merge to 0xc0-labs/cauce's `main` is a release, with no staging
([`.github`'s README, Application repos][github-apps]). Its PR here moves the
pin alone, in `prod/kustomization.yaml`, and merging it is prod's approval.

```yaml
images:
  - name: ghcr.io/0xc0-labs/cauce
    newTag: <tag>
    digest: sha256:<64 hex>
configMapGenerator:
  - name: release
    literals:
      - APP_VERSION=<tag>
      - APP_ENVIRONMENT=prod
```

Until the application's first release, the pin is the `sha-<7>` tag its image
job publishes. Every signal carries the version and the environment, from the
`release` ConfigMap: `OTEL_RESOURCE_ATTRIBUTES`.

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
(`prod/deployment.yaml`). Cloudflare writes it at its edge over whatever the
visitor sent, and the pod takes traffic from Traefik alone. `X-Forwarded-For`
would not do: Traefik appends the load balancer's address there, the same for
every visitor, and unset the application would count them all as one.

## Headers

Traefik sets the baseline on every entrypoint
(`platform/traefik/security-headers.yaml`: HSTS, nosniff, Referrer-Policy)
and this route adds its own (`security-headers` in `prod/httproute.yaml`: no
framing, Permissions-Policy, COOP/CORP). The application sets its own
Content-Security-Policy.

## Rate limit

`/api/` and `/ws` are limited per visitor (`Cf-Connecting-Ip`) by the
`api-rate-limit` middleware in `prod/httproute.yaml`: 10 requests a second on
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
5432 and the collector's 4318, and nothing else.

```sh
kubectl -n cauce get pod -l app.kubernetes.io/name=cauce   # Ready
curl -i https://cauce.0xc0.cc/healthz                      # 200
```

[github-apps]: https://github.com/0xc0-labs/.github/blob/main/README.md#application-repos
