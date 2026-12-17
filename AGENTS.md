# gitops

Keep changes within this repository. For a nested clone or linked worktree,
look up the parent directories for `herdr/autopilot.conf`. If found, read
the workspace's `AGENTS.md` beside the `herdr` directory for shared rules.
In a standalone clone, follow the local guidance and flag any missing
workspace dependency.

What runs in the Kubernetes cluster, as manifests ArgoCD applies.

- `bootstrap/prod/` — what the root `Application` syncs; the `argocd` role in
  `infrastructure` writes that root. It holds the `AppProject`s and the
  `platform` ApplicationSet, which turns every directory under `platform/`
  into an `Application` of its name, in the `platform` project.
- `platform/<component>/` — one Kustomize component per shared service: a
  `kustomization.yaml` whose `helmCharts` inflate 1..n charts, each pinned by
  version with its `values*.yaml`; `resources` for what the charts do not bring
  (its `Namespace`, with its Pod Security and Gateway labels, and its
  NetworkPolicies); `patches` for tweaks. Adding a component is adding its
  directory. Its Application's destination namespace is the directory's name:
  Argo CD puts there what a chart leaves without one, because Kustomize's
  `namespace` field does not reach what `helmCharts` inflates. A component
  holding data or CRDs sets `Prune=false` through `commonAnnotations`, unless
  it generates something with a hashed name: then on each resource that holds
  data, in its own manifest, as an application does.
- `apps/<application>/` — the applications, the same pattern under the
  `apps` ApplicationSet and its narrower `AppProject`: namespaced resources
  only, and their own Namespace. An application is one folder with one
  directory per environment, each its own `Application`: `prod/` is
  `<application>`, in the namespace of that name; `staging/`, when it has
  one, is `<application>-staging`, in its own. What both share goes in
  `base/`. A piece an environment adds to the application, such as Cauce's
  Zitadel, is a subdirectory that no Application deploys: the recipe in
  `base/<piece>/`, and each environment's own in `<env>/<piece>/`, which
  the environment includes as a resource, so it lives in the application's
  namespace (`apps/cauce/staging/zitadel`). Today: offby1-cc (the offby1.cc landing page), in prod alone, and
  artistlabco-com (the artist's site), in prod and staging, and cauce (a proof of concept), in prod and staging. Mautic is deployed once per site: `base/`, then a
  directory per site, `mautic-<site>` in the namespace of that name. An
  application sets `Prune=false` on what holds data alone, its Namespace and
  its volumes, each in its own manifest, never through `commonAnnotations`:
  that reaches its generated ConfigMaps too, and every change would leave the
  old one behind.
- An application's Namespace manifest also declares `0xc0.cc/application`
  (its name, shared by its environments) and `0xc0.cc/environment` (`prod` or
  `staging`): Prometheus reads them, so no dashboard lists applications
  ([`platform/kube-prometheus-stack/README.md`][prometheus-knows]).
- Placement is by node pool (`0xc0.cc/pool`). An application's Namespace
  manifest carries the label `0xc0.cc/pool: apps`, and the policies in
  [`platform/admission-policies/`][admission-policies] place its pods on
  `apps` and reject one that leaves the pool; a pod that asks for the `gvisor`
  RuntimeClass is skipped by both, and the class places it on `sandbox`.
  `platform/` sets no placement of its own, except the per-node agents'
  tolerations.
- ArgoCD itself is installed and upgraded by RKE2's helm-controller, never
  from here.

Operator decision, 2026-09-29: an ApplicationSet over Kustomize
components, instead of hand-written `Application`s with inline values.

ArgoCD syncs `bootstrap/prod/`, and through it `platform/` and `apps/`, from
`main` (the workspace's [`docs/design/delivery.md`][design-delivery]).

## What goes where

One RKE2 cluster, in the `platform` zone, holds every shared service and
application:

- **Shared services**: ArgoCD, Vault, Prometheus, Loki and Tempo with Grafana
  (metrics, logs, traces), and the data services: one shared MariaDB and one
  shared PostgreSQL.
- **Applications**.

They are separated by namespace and NetworkPolicy. Traffic enters through the
HAProxy load balancer in front of the cluster (layer 4), and the ingress,
Traefik, carries the WAF: CrowdSec's bouncer.

The network is decided by `../infrastructure/environments/prod/terraform.tfvars`
(`zones`, `vms`, `transit`) and explained in `../infrastructure/docs/zones.md`.

## Hard rules

The workspace's `AGENTS.md` holds the rules of every repo; these are this
repo's own.

- **Images pinned by digest.** Never `latest`, never a tag alone.
- **TLS ends at Traefik**, with a Let's Encrypt wildcard per domain from
  cert-manager (`platform/traefik/certificates.yaml`), on the HTTPS listeners
  of the Gateway. Routes attach to those, never to `web`, which only
  redirects. Adding a domain: its Certificate, its two listeners (`*.d` and
  `d`), and its zone in the Cloudflare token.
- **A name is public only by annotation**: external-dns publishes the
  HTTPRoutes marked `gateway.0xc0.cc/public: "true"`, and only in the domains
  of its `domainFilters` (the zones in the public tunnel's Cloudflare account,
  also listed in infrastructure's `public_domains`). A portal never carries
  it.
- **Two paths in**, separated by network. Public and WARP traffic reaches the
  public VIP (`10.10.4.10`) and `websecure`. The WARP-only path reaches the
  internal VIP (`10.10.4.9`) and Traefik's `internal` entrypoint, which the
  public tunnel never targets. An internal service attaches to the Gateway's
  `internal` listener (`sectionName: internal`) with a `*.int.0xc0.cc` name,
  its namespace labelled `gateway.0xc0.cc/internal: "true"`, and never
  carries the `public` annotation. A name under `matchmark.int.0xc0.cc`
  attaches to `sectionName: internal-matchmark` instead: `*.int.0xc0.cc`
  covers one label, so those names have a wildcard of their own.
  external-dns never publishes under `int.0xc0.cc`. A `*.int.0xc0.cc` name never goes on a `websecure` route
  either: the public `*.0xc0.cc` listener would accept it. The internal path
  has no WAF: CrowdSec's bouncer is on `websecure` only.
- **The WAF lives at the ingress**: CrowdSec's bouncer on Traefik's
  entrypoint. Do not duplicate it in a service. Behind Cloudflare, the client
  is `CF-Connecting-IP`, trusted only from `platform`.
- **Security headers in two layers**. Traefik sets the baseline on
  every entrypoint (`platform/traefik/security-headers.yaml`: HSTS with
  subdomains, nosniff, Referrer-Policy); an application never repeats it.
  What depends on the application (framing, Permissions-Policy, COOP/CORP)
  goes in a headers Middleware on its own route, and the CSP comes from the
  application itself.
- **Every namespace denies by default** and opens only what it needs, with
  NetworkPolicies. Data services accept connections and initiate none.
- **Every persistent volume declares its backup** in a comment: destination
  and frequency. Without that, the service is not deployed.
- **Secrets reach the cluster through Vault Secrets Operator.** What RKE2
  and ArgoCD boot with (the RKE2 token, ArgoCD's admin password) Ansible
  reads from Vault in `infrastructure`. A component gets the rest through its
  own `VaultAuth` (Kubernetes auth, role named after its namespace, defined
  in the `vault` repo) and a `VaultStaticSecret` or `VaultDynamicSecret` per
  secret. It reads only `platform/<namespace>/*` (an application,
  `apps/<namespace>/*`), and the `shared/<name>` secrets its policy grants by
  name. Paths are kebab-case, keys inside snake_case.
- **Portals** (Grafana, ArgoCD) are internal: reached only over WARP, never
  published (operator decision, 2026-09-29). **Vault, the Kubernetes API and
  other admin interfaces are never published** either.

## Promotion

How an application is promoted, and why: the workspace's
[`docs/design/delivery.md`][design-delivery], Application delivery. Here, an
application with delivery (`offby1-cc`, `artistlabco-com` and `cauce` today, their READMEs)
is pinned in each environment's `kustomization.yaml`: its `images:` entry,
tag and digest, and `APP_VERSION` in the `release` ConfigMap. `pin / check` fails when
`APP_VERSION` is not the tag, and when a bot's PR changes any line but a pin.
One without delivery deploys the digest from `main` straight to prod.

## Before opening a PR

For changes touching exposure or NetworkPolicies, check against the hard
rules above:

- Only a route meant to be public carries `gateway.0xc0.cc/public: "true"`,
  in a domain of external-dns's `domainFilters`. A portal, Vault, the
  Kubernetes API or another admin interface never does.
- A public route attaches to an HTTPS listener of `websecure`, never `web`.
  An internal one attaches to `sectionName: internal` with a
  `*.int.0xc0.cc` name, in a namespace labelled
  `gateway.0xc0.cc/internal: "true"`, without the `public` annotation (a
  `*.matchmark.int.0xc0.cc` name: `sectionName: internal-matchmark`); that
  name never goes on a `websecure` route.
- The namespace denies by default and its NetworkPolicies open only what it
  needs. A data service accepts connections and initiates none.

Render every component you touch exactly as Argo CD does, and validate what
comes out, with the tools in `mise.toml` (CI runs the same on every PR):

```
kustomize build --enable-helm platform/<component> \
  | kubeconform -strict -ignore-missing-schemas -kubernetes-version 1.36.0 -summary
```

An application renders the same way, one environment at a time:
`apps/<application>/prod`, `apps/<application>/staging`, and Mautic's
per-site directories, `apps/mautic/<site>`. A piece such as
`apps/cauce/staging/zitadel` renders through its environment. CI renders
exactly the set ArgoCD deploys: `platform/*`, `apps/*/prod`,
`apps/*/staging` and `apps/mautic/*` (`.github/workflows/validate.yml`).

`kustomize` downloads the charts into `platform/<component>/charts/`, which
git ignores: nothing is vendored.

[design-delivery]: https://github.com/0xc0-labs/workspace/blob/main/docs/design/delivery.md
[admission-policies]: platform/admission-policies/README.md
[prometheus-knows]: platform/kube-prometheus-stack/README.md#what-prometheus-knows-of-a-route-and-of-an-application
