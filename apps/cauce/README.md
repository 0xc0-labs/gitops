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
which the promoter's pin check reads), is `false` in prod, which starts with
the administrator alone, and `true` in staging, which holds the demo.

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

## Emptying production's database

Production starts over with the administrator alone, as with `CAUCE_DEMO=false`
on a new database. The events table only admits appends, so emptying is a new
database, not a delete. Order against the flag: the PR that sets
`CAUCE_DEMO=false` merges first, and these steps run right after its sync.
The reverse would run `CAUCE_DEMO=true` against an empty database, and the
seed would write the demo again. The commands touch the database `cauce`
alone.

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
5432 and the collector's 4318, and nothing else.

```sh
kubectl -n cauce get pod -l app.kubernetes.io/name=cauce   # Ready
curl -i https://cauce.0xc0.cc/healthz                      # 200
```

[github-apps]: https://github.com/0xc0-labs/.github/blob/main/README.md#application-repos
[vault-secret]: https://github.com/0xc0-labs/vault/blob/main/README.md#writing-or-rotating-a-secret
