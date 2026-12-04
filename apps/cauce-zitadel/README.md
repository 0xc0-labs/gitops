# cauce-zitadel

The recipe for one Zitadel instance beside an application: the vendor's chart,
its sign-in container (Login V2), their database, Secrets, routes and policies.
No Application of its own deploys it: an application's environment includes an
overlay as a resource, so the instance lives in that application's namespace
and the application's Jobs can mount what it writes. Today one overlay,
`overlays/staging`, included by `apps/cauce/staging`; that instance's address,
secrets, pin and rollback are in [`apps/cauce`'s README][cauce-identity].

Why a directory of its own and not `apps/cauce/base`: the instance is one
product's, and its production copy, or another product's, is an overlay later,
with no copy of the recipe. Why not an Application of its own: it would need
its own namespace, and the application's setup Job must mount the Secret the
instance writes at its first start.

```
base/        the chart (helmCharts), its values, and what the chart lacks
overlays/
  staging/   the namespace, the domain, the owner, the sender, the pins
```

A kustomization cannot read a file outside its own directory, so `values.yaml`
varies nothing: what differs per instance is the ConfigMap `zitadel-instance`
(`overlays/<env>/kustomization.yaml`), which the chart's `env` reads, and the
`images:` pins. A new overlay writes those, a `namespace`, and the
`replacements` that put its domains in the routes and its namespace in the
Vault paths. It needs the application's `vault-secrets` VaultAuth,
`default-deny` and `dns` policies in that namespace.

## Why the chart is pinned where it is

The chart is `zitadel` 10.5.0, the latest stable (11.0.0 is still in beta),
and the overlay pins both images to v4.19.2, its appVersion: the first
instance is made by the combination the chart's authors released and tried
together. v4.21.0 is the product's current stable release and comes next, as
a change of its own on staging, which is also the first rehearsal of an
upgrade. A chart upgrade is the `version` in `base/kustomization.yaml`, an
image upgrade is the overlay's `images:`, and the two move apart.

## Which image makes the login key

`zitadel-login-key` has two containers because no one image has both tools:
`alpine/k8s` brings `kubectl` and no `openssl` (it failed with `openssl: not
found`, #900), and `alpine/openssl` brings `openssl` and no `kubectl`. The init
container `make-key` (`alpine/openssl`) writes the pair into an `emptyDir`;
`login-key` (`alpine/k8s`) stores it as the Secret, unless it exists. The
binaries each pinned image holds were listed with `crane export <image> - |
tar -t`: `usr/bin/openssl` in `alpine/openssl`, `usr/bin/kubectl` in
`alpine/k8s` (the chart's `zitadel-machinekey` container calls `kubectl`), and
`usr/bin/wait4x` in `wait4x/wait4x`.

## Sync order

Argo CD hooks, not Helm's: Argo CD turns a Helm hook into a `PreSync`, which
would run before the namespace's Secrets exist, so `values.yaml` clears every
Helm hook annotation and `base/kustomization.yaml` makes the Jobs Sync hooks:

| Wave | What |
|---|---|
| 0 | the Secrets of Vault, the policies, the ServiceAccounts |
| 1, 2 | the application's own: its migration hook and its Deployment |
| 3 | `zitadel-login-key` and `zitadel-init` |
| 4 | `zitadel-setup`: the first instance, and the machine key into a Secret |
| 5 | the Deployments `zitadel` and `zitadel-login` |
| 6 | the routes `zitadel` and `zitadel-internal` |

The instance's pieces come after the application's, so a broken one (a Job
that fails, a route that does not resolve) stops the instance's later waves
and never the application's migration and Deployment: it keeps taking its
release candidates while Zitadel is fixed (#898).

Each Job is deleted before its creation (`BeforeHookCreation`), so every sync
runs them again; all three are idempotent. The chart's cleanup Job, a Helm
post-delete hook, is off: Argo CD never deletes a release.

## Backend protocols

Traefik's Gateway provider (v3.7.13, `pkg/provider/kubernetes/gateway/httproute.go`)
accepts no application protocol on a port but `http`, `https`,
`kubernetes.io/h2c`, `kubernetes.io/ws` and `kubernetes.io/wss`, and a
backend with another leaves its route `ResolvedRefs False`
(`UnsupportedProtocol`). The chart 10.5.0 gives `zitadel-login` the
`kubernetes.io/http` that Kubernetes defines but Traefik refuses, so
`values.yaml` sets `login.service.appProtocol: http`. `zitadel`'s
`kubernetes.io/h2c` is accepted and stays: the API serves gRPC and HTTP/2
over cleartext.

## The database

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

## The first instance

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
- Sign-in by invitation: no self-registration, no public organizations.
- SMTP through Resend, `smtp.resend.com:587` with STARTTLS, user `resend`,
  the sender and its name from the ConfigMap, the key from Vault.

All of it is read once. After the first start the instance keeps it in its
database, so a change to the owner's password, the SMTP key or the sender in
Vault or in this repository changes nothing: it is changed in the console, or
the instance is made again.

Zitadel sends from `cauce-staging@0xc0.cc`, itself on `0xc0.cc` because the
domain's DMARC is strict (`adkim=s`, `aspf=s`).

## The master key

Zitadel encrypts what it stores (keys, secrets) with the master key of Vault
(`<namespace>/identity/masterkey`), read at every start. A dump of the
database restores everything but this key: without it the restored instance
cannot decrypt. It is the one thing to keep apart. The key is 32 characters
and is never rotated: a new key does not re-encrypt the old data.

## The public route

`routes.yaml`'s `zitadel` route, on `websecure-0xc0-cc` with
`gateway.0xc0.cc/public: "true"`, forwards only:

| Path | To |
|---|---|
| `/ui/v2/login` | the Login UI |
| `/.well-known/`, `/oauth/v2/`, `/oidc/v1/`, `/assets/v1/` | Zitadel: OpenID Connect and the branding the Login UI loads |

Everything else, `/ui/console`, `/management`, `/admin`, `/v2` and the gRPC
services included, has no rule, and Traefik answers 404. The route sends
`X-Robots-Tag: noindex, nofollow` and no framing (`zitadel-headers`), and is
rate-limited by `Cf-Connecting-Ip` (`zitadel-rate-limit`), 20 a second with a
burst of 100: one page of the Login UI loads a few dozen files. Zitadel sets
its own Content-Security-Policy; Traefik adds HSTS and the rest.

## The console

The operator signs in to the console over WARP, at
`https://cauce-id-staging.int.0xc0.cc/ui/console`, as `owner` with the
password from Vault.

Zitadel serves an instance by the host of the request. The internal route
(`zitadel-internal`, on the `internal` listener, no `public` annotation)
answers `cauce-id-staging.int.0xc0.cc`, which is a trusted domain of the
instance (`FirstInstance.TrustedDomains`, from `internal_domain`), and sets
`X-Zitadel-Instance-Host` to the instance's own domain so the instance is
found. This is the second-trusted-host way, not the same name on the internal
gateway: the public name resolves to the public tunnel.

Not proven: that the console's sign-in completes through that host. The
console is an OpenID Connect application of the instance, and its redirect
URIs are those the instance made for its own domains; if the trusted domain
is not among them the sign-in ends in a redirect error. The first sign-in is
the operator's. If it fails there, the fix is a redirect URI on the console
application or the same name on the internal gateway, in a follow-up.

## From inside the cluster

An application's pods call the API at
`http://zitadel.<namespace>.svc.cluster.local:8080` (HTTP/2 cleartext, as the
Service's `appProtocol` says) with `Host: <external domain>`
(`cauce-id-staging.0xc0.cc`): the instance is chosen by that host, and
the issuer in the tokens is the public address. The Login UI does exactly
that (`CUSTOM_REQUEST_HEADERS` in its configuration); `X-Zitadel-Instance-Host`
and `X-Zitadel-Public-Host` with the same value do the same where a client
cannot set `Host`. Only the application's pods may connect: the overlay's
`cauce-to-zitadel` and `zitadel-from-cauce` name them, and a Job of the
application that calls Zitadel carries the label
`app.kubernetes.io/name: cauce-identity-setup`.

## Observability

- Traces by OTLP/HTTP to `otel-gateway.opentelemetry.svc.cluster.local:4318`,
  from Zitadel (`Instrumentation.Trace`).
- Metrics: the chart's two ServiceMonitors, Zitadel's `/debug/metrics` and the
  Login UI's `/metrics`; Prometheus reaches both through the policies.
- Logs: JSON lines on stderr, which the node agent reads. They are Zitadel's
  own `slog` JSON, `time`, `level`, `msg` and the attributes of the event,
  not the OpenTelemetry line shape of the org's applications: in Loki read
  them with `| json`, and take the level from `level`. The Login UI writes
  Next.js's lines, which are not JSON.
- Not here: RUM, which is for an application's own front.

## Resources

An estimate, not a measure. Zitadel 100m and 256Mi requested, 512Mi limit;
its init and setup Jobs 50m and 128Mi, 512Mi limit (the setup Job runs the
projections); the Login UI 50m and 128Mi, 256Mi limit. No CPU limit. They are set from what the instance uses once it runs, in a
follow-up: nothing could be measured before the first sync.

[cauce-identity]: ../cauce/README.md#identity
