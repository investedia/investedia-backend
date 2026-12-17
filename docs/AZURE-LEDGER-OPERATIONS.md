# Run the Azure reservation ledger on an existing host

For the authorized Cloudflare pilot, follow the [dedicated Worker runbook](../workers/azure-budget-ledger/README.md). Use one authoritative ledger for the pilot. The Python procedure below is the existing-host alternative.

Use an existing always-on Python 3.12 host with private persistent disk and an existing HTTPS reverse proxy. The static site and GitHub-hosted CI runners cannot hold this database between jobs. This procedure does not provision infrastructure or contact Azure.

1. Check out the reviewed ledger revision on the host. Create a private state directory for the service user. Use the Azure checklist to confirm the original subscription is eligible, verify its region and price sheet, and obtain a dated EUR conversion bound.
2. Run the operator commands below as the service user. USD and EUR values are integer millionths of their respective currencies. The code protects €5 automatically. Use the credit evidence expiry or conversion-bound expiry, whichever comes first.
3. Put distinct stream tokens in the host's existing secret store. Run the `serve` command with the existing service supervisor and restart policy. Keep it bound to loopback. Forward **GET /health** and **POST /reserve** from the existing HTTPS proxy to port 8791. Do not mount the SQLite directory in the proxy or expose operator commands. Set proxy timeouts and body limits consistent with the small reservation payload.
4. Verify `GET /health` returns 204 with fresh configuration, otherwise 503. Check a reservation and settlement on a separate fixture database before attaching the workflow. Configure the GitHub variables and secrets named in the checklist. Keep the pilot disabled until the HTTPS service and account evidence are verified.

```bash
ledger=/path/to/investedia-backend/tools/azure_budget_ledger.py
db=/private/service-state/investedia-budget.sqlite
umask 077
python3.12 "$ledger" --db "$db" initialize <approved-usd-micros>
python3.12 "$ledger" --db "$db" credit <net-eur-micros> <max-eur-per-usd-micros> <expiry> <reference>
python3.12 "$ledger" --db "$db" status
python3.12 "$ledger" --db "$db" serve --port 8791
```

The already authorized $0.10 generation-only Nano pilot remains checkpointed. When all gates pass, submit one run. A cancellation or unknown response leaves funds reserved. Settle only after verifying the actual EUR debit and reconciling the USD amount. Preserve the artifact and ledger information for review before requesting another reservation.

Use `backup <new-destination>` for a consistent SQLite copy, alongside the host's existing backup and retention policy. The destination must be new. Restore with the service stopped and reconcile outstanding activity against billing before bringing it online. Run one authoritative ledger against one database. Separate services with separate databases cannot enforce a shared reserve.

## Cloudflare hosting options

The repository already has a Workers container with a SQLite-backed Durable Object binding in `workers/news-trial/wrangler.toml`. That binding stores the coordination object's own state. The Python process and its SQLite file inside the container need independently verified persistent storage before they can enforce reservations across restarts. Keep the existing Python ledger on one persistent host for the pilot. Cloudflare can proxy the two HTTPS endpoints where the owner already controls the route. Disable caching for /health and /reserve, keep origin access restricted, and forward the stream authentication header.

A future native Worker can keep the ledger in one SQLite-backed Durable Object per billing scope. Migrate only after both currency caps, concurrency, retries, uncertain failures, expiration and operator reconciliation pass parity tests. Use one authoritative active ledger when switching hosts. KV and independent runner databases cannot serialize competing reservations. The current draft provisions no Cloudflare resources.

See [Cloudflare Durable Object storage](https://developers.cloudflare.com/durable-objects/api/sqlite-storage-api/) and [Cloudflare Containers limits](https://developers.cloudflare.com/containers/platform-details/limits/).

## Earlier company-backfill charges

Record the owner-reported approximately $0.20 as provisional for company-globe runs 46527916348 and 46530972632. Their workflow reports estimate generation cost from token usage. Their GitHub downloads and logs are currently inaccessible from the workspace. Reconcile the original account's usage export for the relevant deployment and UTC window, including any other jobs sharing that meter. Store the EUR debit and the source of the USD figure separately. If the debit is already reflected in the credit snapshot of the date recorded in its evidence, preserve it as historical activity and avoid deducting it from that snapshot again. If it is still pending, use a conservative lower EUR balance until Azure posts it.
