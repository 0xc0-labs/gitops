# artistlabco-com

The artist's site, the Node server of 0xc0-labs/artistlabco.com, and the
site's Strapi beside it (The CMS, below). It is a BFF: the browser reaches it
alone, and it calls its environment's Strapi at `CMS_URL`. Two environments,
each an Argo CD application of its own:

| | prod | staging |
|---|---|---|
| Application and namespace | `artistlabco-com` | `artistlabco-com-staging` |
| Address | `https://artistlabco.com`, public; `www.artistlabco.com` redirects there | `https://artistlabco-com-staging.int.0xc0.cc`, over WARP, and `https://staging.artistlabco.com`, public behind Cloudflare Access |
| CMS admin | `https://cms.artistlabco.com`, public behind Cloudflare Access | `https://cms-staging.artistlabco.com`, public behind Cloudflare Access |
| Replicas | front 2, with a PodDisruptionBudget; CMS 1 | front 1; CMS 1 |
| Vault | `apps/artistlabco-com/*` | `apps/artistlabco-com-staging/*` |

Staging's public name sits behind a Cloudflare Access application, created in
`infrastructure`: a visitor gets in with an email in a group the operator
manages in Cloudflare's dashboard (how:
[`modules/access-app`](https://github.com/0xc0-labs/infrastructure/tree/main/modules/access-app)).
Its route also sends `X-Robots-Tag: noindex, nofollow`, in case Access is ever
misconfigured.

`base/` holds what both share; `prod/` and `staging/` add the namespace, the
routes, the CMS URLs and their egress, and the pins. No volumes:
the front holds no data, and the CMS keeps its in the shared PostgreSQL
(nightly dump by `platform/postgres`, `postgres-dumps/<namespace>`) and R2.

## The CMS

Strapi 5, from `cms/` of 0xc0-labs/artistlabco.com: one Deployment and Service
`artistlabco-com-cms` in each namespace, service account `cms`, with its own
`app.kubernetes.io/name` so the front's Service, PDB and policies never select
it (`base/cms.yaml`).

- **One replica, `RollingUpdate` with `maxSurge: 1` and `maxUnavailable: 0`.**
  Strapi syncs its content-type schema to the database at start. With one
  replica and a surge of one only the new pod starts, so only it syncs, and
  the old one keeps serving until the new one's `/readyz` passes: a rollout
  leaves no gap. The cost: a release that removes or renames a field changes
  the table while the old pod still serves, and that pod can fail those
  requests for the seconds left until it stops.
  Prod's PDB is `maxUnavailable: 1`, since a `minAvailable` of 1 on one pod
  would block every node drain.
- **Probes.** `/healthz` for startup and liveness, which never touches the
  database; `/readyz` for readiness, which does.
- **Filesystem.** Read-only root, with `.tmp`, `.strapi` and `public/uploads`
  under `/app` as `emptyDir`. Media goes to R2, so nothing persists.
- **Resources.** Requests and limits are an estimate, not yet
  measured on staging.
- **Database.** `DATABASE_SSL=false`: the shared PostgreSQL serves no TLS; the
  traffic stays inside the cluster, under a NetworkPolicy that admits the
  CMS's pods alone. The role and the database are
  named after the namespace (`DATABASE_NAME`, `DATABASE_USERNAME`).
- **Proxies.** `PROXY_HOPS=2`: Cloudflare and Traefik, in front of the admin's
  public route.
- **Admin.** `cms.artistlabco.com` and `cms-staging.artistlabco.com`, public
  and behind Cloudflare Access (`infrastructure`). Without Access applied the
  admin would be open: do not sync the route before it. The front
  reads the API over the Service at `CMS_URL`, with `CMS_API_TOKEN`.
- **Vault identity.** The namespaces carry `vault.0xc0.cc/cms`, which admits
  the service account `cms` to the Kubernetes auth role `cms`
  ([`vault`](https://github.com/0xc0-labs/vault)): its projected token at
  `/var/run/secrets/vault/token` is how Strapi writes an integration's key to
  `apps/<namespace>/integrations/<name>`. It never reads one back to the admin.
- **The way out.** Default deny, and then: PostgreSQL, Vault, the collector,
  DNS, HTTPS to any public address (Stripe, Bunny, Discord, Resend and R2 have
  no range to name: an accepted risk, in the workspace's
  [`accepted-risks.md`](https://github.com/0xc0-labs/workspace/blob/main/docs/accepted-risks.md)), and, in prod,
  `mautic-artistlabco-com`. The way in: the gateway, and the front's pods.

## Before the first sync: the secrets

The operator writes them as [`vault`'s README, Writing or rotating a
secret][vault-write] says, each environment at its own path:

| Path | Key | Value |
|---|---|---|
| `apps/<namespace>/preview` | `secret` | generated: `openssl rand -base64 32`: read as `PREVIEW_SECRET` |
| `apps/<namespace>/database` | `password` | generated: `openssl rand -hex 24`, hex: no character a connection string or the role's SQL would need to escape. The CMS's PostgreSQL role, `DATABASE_PASSWORD`; `platform/postgres` reads it too, to create the role and the database |
| `apps/<namespace>/cms` | `APP_KEYS` | generated: four base64 keys joined by commas, no space: `{ openssl rand -base64 16 \| tr -d '\n'; for _ in 1 2 3; do printf ,; openssl rand -base64 16 \| tr -d '\n'; done; }`. Strapi splits the list on commas, and the first key signs |
| `apps/<namespace>/cms` | `ADMIN_JWT_SECRET`, `API_TOKEN_SALT`, `TRANSFER_TOKEN_SALT`, `JWT_SECRET` | generated, one each: `openssl rand -base64 16 \| tr -d '\n'`. Strapi's own, each named as its variable |
| `apps/<namespace>/cms` | `ENCRYPTION_KEY` | generated: `openssl rand -base64 32 \| tr -d '\n'`. It encrypts the API tokens' stored copy of their key (`API_TOKEN_SALT` hashes it) |
| `apps/<namespace>/cms` | `SUPERADMIN_EMAIL` | typed by the operator: the first super admin's login, stored in lowercase |
| `apps/<namespace>/cms` | `SUPERADMIN_PASSWORD` | generated, and always valid: `{ openssl rand -base64 24 \| tr -d '\n/+='; printf 'Aa1'; }`. The CMS refuses to start unless it has 8 characters or more, at most 72 bytes, a lowercase letter, an uppercase letter and a digit (`@0xc0-labs/strapi-plugin-admin-setup`): a bare `openssl rand -hex` has no uppercase letter. It only creates the first admin: once one exists, changing it here changes nothing |
| `apps/<namespace>/cms-client` | `api_token` | generated: `openssl rand -base64 32 \| tr -d '\n'`. The front's read-only Strapi API token: `CMS_API_TOKEN` for the front, `FRONT_API_TOKEN` for Strapi, which makes its token take this key at every start. Without it neither starts |

Each generator is piped into the `vault kv patch … <key>=-` of that README,
and a path with several keys is written with its `key=@<(…)` form. The
value never reaches a screen or a command line.

The image's pull token is `apps/shared/ghcr-pull`, since the package is
private: already there. Vault needs no change: its `apps` role admits any namespace labelled
`vault.0xc0.cc/apps`.

## Upgrades

The pin is each environment's `kustomization.yaml`, written by the promoter
in 0xc0-labs/artistlabco.com: staging follows every release candidate
(`vX.Y.Z-rc.N`), and a release, run by hand on what staging runs, changes
prod's, whose merge is prod's approval. Both start as `v0.0.0` and an
all-zero digest: until the first rc and the first release, their syncs fail on
the image.

```yaml
images:
  - name: ghcr.io/0xc0-labs/artistlabco.com
    newTag: v0.1.0
    digest: sha256:<64 hex>
configMapGenerator:
  - name: release
    literals:
      - APP_VERSION=v0.1.0
      - APP_ENVIRONMENT=prod
```

The CMS's image is pinned beside the front's, with the same `newTag` and
`APP_VERSION`: one version covers both, and the promoter rewrites both pins
(`.github`'s README, "A second image"). The digest decides what runs.

Every signal carries the version and the environment, from the `release`
ConfigMap: `OTEL_RESOURCE_ATTRIBUTES`. To roll back, revert the PR: the
previous pin comes back with its digest.

## Headers

Traefik sets the baseline on every entrypoint
(`platform/traefik/security-headers.yaml`) and each overlay's route adds the
app's own (`security-headers` in `httproute.yaml`: Permissions-Policy,
COOP/CORP). The app sets its Content-Security-Policy, and its `frame-ancestors`
alone decides who may frame the front: `X-Frame-Options` cannot name an origin,
so the front's routes do not send it, and Strapi's Preview, in a frame of the
admin, needs the front framed. The CMS's own route (`cms-security-headers`)
keeps `frameDeny`.

Preview's variables: `CMS_ADMIN_URL` on the front (the admin's origin, which
its `frame-ancestors` then allows; unset, it stays `'none'`), and `FRONT_URL`
and `PREVIEW_SECRET` on the CMS (the front's public URL, and the secret at
`apps/<namespace>/preview` that the front reads too). Both URLs are each
overlay's literals.

## RUM

`RUM_ENABLED=true` in the front's and the CMS's Deployments turns Faro on in
their pages. The intake is on each page's own origin, so the CSP keeps
`connect-src 'self'`: `POST /rum/faro` on every host of `httproute.yaml`
(the apex, `www`, `cms`, and in staging `staging`, `cms-staging` and the
internal host) goes to the OpenTelemetry gateway's Faro receiver
(`platform/opentelemetry-collector`, Faro), behind a `rum-rate-limit`
middleware: 1 request a second per visitor, burst 20. Any other method falls
through to the app.

## Meshed

Both namespaces carry `linkerd.io/inject: enabled`: every pod gets Linkerd's
proxy, and the traffic between the front and the CMS (and, in prod, from the CMS
to Mautic) is mutual TLS. Traefik is not meshed, so what it sends in arrives as
before. `base/mesh-network-policy.yaml` admits the proxies' calls to the control
plane and Prometheus's scrape; the CMS rules also admit TCP 4143, the proxy's
inbound port, and prod's `cms-egress-mautic` the same towards Mautic. Prod's
Deployments carry the annotation on the pod template (`prod/kustomization.yaml`),
so the sync that meshes the namespace rolls them. How it works: [`platform/linkerd`](../../platform/linkerd/README.md#meshed-namespaces).

## The way out

Default deny, and then: traces to the collector, DNS, the CMS's pods on
1337, and HTTPS to Cloudflare's ranges for `media.artistlabco.com`, which
prod's `next/image` fetches (`base/network-policy.yaml`, `egress-media`: the
ranges are Cloudflare's, so the platform allows no narrower rule).

[vault-write]: https://github.com/0xc0-labs/vault/blob/main/README.md#writing-or-rotating-a-secret
