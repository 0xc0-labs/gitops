# Matchmark staging

Open [Grafito](https://matchmark-staging.int.0xc0.cc/) over WARP. The
`matchmark-staging` Application uses the restricted `apps` project. Traefik's
internal HTTPS listener sends browser traffic to Grafito and sends Faro POSTs
to the shared collector with cookies and authorization headers removed.
`GET /events` uses Traefik's streaming response handling.

Each Grafito replica calls its own API on `127.0.0.1:8000`. Linkerd denies
inbound proxy traffic to that port. The console sends its Work token on
server-side GETs for `default/demo/factory` only. The API checks that same
scope and accepts the token on the Work read endpoints alone. The guarded
database seed supplies the `DEMO` tracker scope and one synthetic request.
The API uses the default Vault Transit signer with no token mount, grant or
network access to Vault. Only VSO authenticates to Vault.

## First sync

1. Confirm the shared `postgres` Application has synced and its
   `postgres-matchmark-staging-database` PostSync hook succeeded. It creates the
   `matchmark-staging` database and its owner role from the database password.
   The database denies `PUBLIC` connections. The role has no grants on
   production tables. The server is shared, so the existing databases
   retain their own connection and object permissions.
2. Confirm `opentelemetry-collector` has synced. It admits the staging pod's
   OTLP traffic and the staging route's Faro reference.
3. Check `matchmark-staging` in Argo CD. The Namespace precedes VSO, the
   release ConfigMap and the policies. At wave -1 the hook runs migrations
   and then seeds the synthetic request. A failed hook prevents the new pods
   from rolling out. AppSet retries also cover an initial race with the
   shared PostgreSQL provisioner.
4. Over WARP, open Grafito and confirm it shows the synthetic request in
   `DEMO`. Inspect the browser's `/events` request for a `ready` event
   and a heartbeat. Confirm the collector receives staging telemetry for
   `matchmark-console` and `matchmark-api`. Check the VSO status in Argo CD
   if a secret is missing, and use the secret procedure linked from the
   [Vault runbook](https://github.com/0xc0-labs/vault#writing-or-rotating-a-secret).

The bootstrap release label `v0.0.0-bootstrap.928f335` is local metadata.
All seven digests resolve to the published `sha-928f335` images of Matchmark
commit `928f335b6900954146c08103e3acec841f619aea`. The six backend digests
also match `v0.119.0`. Kubernetes pulls by digest. The first release
candidate replaces the seven tag and digest pairs plus `APP_VERSION`. Five
backend pins have no workload in this environment.

## Rollback

For a compatible image rollback, revert only the staging pin commit. Check
the target version's compatibility with the current staging schema before
syncing. The hook applies migrations in the forward direction. If a
migration cannot be reversed by changing the image, use the staging database
dump and keep the shared PostgreSQL service and other databases in place.

To withdraw the bootstrap deployment, first keep the staging Application
and Namespace in Git and remove the route, Service and workloads from its
Kustomization. Wait for Argo CD to prune the route and workloads. Then
revert the bootstrap PR. The ApplicationSet preserves managed resources
when it deletes an Application. The staging database and backups remain
available for recovery. The PostgreSQL dump job retains logical dumps for
seven days. Production's pins and promotion path remain independent.
