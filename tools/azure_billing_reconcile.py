"""Daily automatic billing reconciliation for the Azure budget ledger (owner, 8 Dec 2026).

The owner does not want to reconcile individual batches by hand. Once a day this reads the ACTUAL Azure cost of
the dedicated OpenAI resource, per UTC usage day, from Azure Cost Management, and posts it to the ledger's
`POST /reconciler/day`. The ledger then settles every completed automatic run of that day exactly once:
* pro rata to each run's provisional upper estimate, never above it; any excess is kept on an `unattributed:<day>`
  row so cumulative totals stay exact, and a large excess pauses automatic reservations;
* only days at least 3 full days old (Azure cost data is final by then) and that have cost rows: a day with no
  rows is never recorded as zero, its runs stay held at their full reservation;
* a day is settled once: an identical replay is accepted, a different amount for a settled day is refused
  (no double charge); days with an open run wait.

Access is read-only and holds no stored secret: GitHub's OIDC token is exchanged for an Azure token of a
service principal that has only the "Cost Management Reader" role. The ledger accepts this through its own
reconciler token, which can call nothing but `/reconciler/day`. Spending limits, the EUR reserve, the
cumulative cap and the credit snapshot are unchanged.

    python tools/azure_billing_reconcile.py --days 14            # in the scheduled workflow
    python tools/azure_billing_reconcile.py --days 14 --dry-run  # read costs, post nothing
"""
from __future__ import annotations

import argparse
import datetime as dt
import decimal
import hashlib
import json
import math
import os
import sys
import urllib.parse
import urllib.request

API = "https://management.azure.com"
QUERY_VERSION = "2023-11-01"
LEDGER = "https://investedia-azure-budget-ledger.adonaykabeya10.workers.dev"
FINAL_AFTER_DAYS = 3


def micro(value):
    """Integer millionths, rounded up (never under-count)."""
    return int((decimal.Decimal(str(value)) * 1_000_000).to_integral_value(rounding=decimal.ROUND_CEILING))


def daily_costs(response, currency="EUR"):
    """{YYYY-MM-DD: (billed_microusd, billed_microeur, evidence_sha256)} from a Cost Management query response
    with columns Cost, CostUSD, UsageDate, Currency. Fails closed on an unexpected shape or currency."""
    props = response.get("properties") or {}
    cols = [c.get("name") for c in props.get("columns") or []]
    need = {"Cost", "CostUSD", "UsageDate", "Currency"}
    if not need <= set(cols):
        raise ValueError(f"unexpected cost columns: {cols}")
    if props.get("nextLink"):
        raise ValueError("paged cost response: narrow the query")
    by_day = {}
    for row in props.get("rows") or []:
        item = dict(zip(cols, row))
        if item["Currency"] != currency:
            raise ValueError(f"billing currency {item['Currency']} is not {currency}")
        day = dt.datetime.strptime(str(int(item["UsageDate"])), "%Y%m%d").date().isoformat()
        by_day.setdefault(day, []).append(item)
    out = {}
    for day, items in by_day.items():
        usd = sum(decimal.Decimal(str(i["CostUSD"])) for i in items)
        eur = sum(decimal.Decimal(str(i["Cost"])) for i in items)
        if usd < 0 or eur < 0:
            raise ValueError(f"negative cost on {day}: credit or refund rows need an operator")
        evidence = hashlib.sha256(json.dumps(sorted(items, key=json.dumps), sort_keys=True).encode()).hexdigest()
        out[day] = (micro(usd), micro(eur), evidence)
    return out


def final_days(today, days):
    """The days old enough to be final, newest last: [today - days, today - FINAL_AFTER_DAYS - 1]."""
    last = today - dt.timedelta(days=FINAL_AFTER_DAYS + 1)
    return [(last - dt.timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]


def post(url, body, headers, timeout=30):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode() or "null")


def azure_token():
    """GitHub OIDC token -> Azure access token (client-assertion flow); no stored secret."""
    tenant, client = os.environ["AZURE_COST_TENANT_ID"], os.environ["AZURE_COST_CLIENT_ID"]
    req = urllib.request.Request(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=api://AzureADTokenExchange",
                                 headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with urllib.request.urlopen(req, timeout=30) as resp:
        assertion = json.loads(resp.read().decode())["value"]
    form = urllib.parse.urlencode({
        "client_id": client, "grant_type": "client_credentials", "scope": API + "/.default",
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": assertion}).encode()
    with urllib.request.urlopen(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", form, timeout=30) as r:
        return json.loads(r.read().decode())["access_token"]


def query(token, resource_id, start, end):
    scope = "/".join(resource_id.split("/")[:5])    # /subscriptions/<id>/resourceGroups/<rg>
    body = {"type": "ActualCost", "timeframe": "Custom",
            "timePeriod": {"from": f"{start}T00:00:00Z", "to": f"{end}T23:59:59Z"},
            "dataset": {"granularity": "Daily",
                        "aggregation": {"Cost": {"name": "Cost", "function": "Sum"},
                                        "CostUSD": {"name": "CostUSD", "function": "Sum"}},
                        "grouping": [{"type": "Dimension", "name": "Currency"}],
                        "filter": {"dimensions": {"name": "ResourceId", "operator": "In",
                                                  "values": [resource_id.lower()]}}}}
    status, data = post(f"{API}{scope}/providers/Microsoft.CostManagement/query?api-version={QUERY_VERSION}",
                        body, {"Authorization": "Bearer " + token}, timeout=60)
    if status != 200:
        raise RuntimeError(f"cost query failed: HTTP {status}")
    return data


def subscription_cost(token, subscription, start, end):
    """Whole-subscription actual cost (EUR millionths) from `start` through `end`, with an evidence digest.
    Fails closed on an unexpected shape or currency."""
    body = {"type": "ActualCost", "timeframe": "Custom",
            "timePeriod": {"from": f"{start}T00:00:00Z", "to": f"{end}T23:59:59Z"},
            "dataset": {"granularity": "None",
                        "aggregation": {"Cost": {"name": "Cost", "function": "Sum"}},
                        "grouping": [{"type": "Dimension", "name": "Currency"}]}}
    status, data = post(f"{API}/subscriptions/{subscription}/providers/Microsoft.CostManagement/query"
                        f"?api-version={QUERY_VERSION}", body, {"Authorization": "Bearer " + token}, timeout=60)
    if status != 200:
        raise RuntimeError(f"subscription cost query failed: HTTP {status}")
    props = data.get("properties") or {}
    cols = [c.get("name") for c in props.get("columns") or []]
    if not {"Cost", "Currency"} <= set(cols) or props.get("nextLink"):
        raise ValueError(f"unexpected subscription cost shape: {cols}")
    total = decimal.Decimal(0)
    for row in props.get("rows") or []:
        item = dict(zip(cols, row))
        if item["Currency"] != "EUR":
            raise ValueError(f"billing currency {item['Currency']} is not EUR")
        total += decimal.Decimal(str(item["Cost"]))
    if total < 0:
        raise ValueError("negative subscription cost: credit or refund rows need an operator")
    return micro(total), hashlib.sha256(json.dumps(props.get("rows") or [], sort_keys=True).encode()).hexdigest()


def renew_credit(token, azure, resource, days, dry_run):
    """Extend (never raise) the ledger's credit snapshot when the whole subscription's spend since the owner's
    attestation is fully explained by the ledger. Refused by the ledger otherwise; the owner then re-attests."""
    auth = {"Authorization": "Bearer " + token, "User-Agent": "Investedia-Billing-Reconcile/1.0"}
    status, probe = post(LEDGER + "/reconciler/roll", {"probe": True}, auth)
    if status != 200 or not probe.get("attested_day"):
        print("credit renewal: no snapshot to renew;", status, json.dumps(probe))
        return
    through = days[-1]
    start = min(probe["attested_day"], through)
    cost, evidence = subscription_cost(azure, resource.split("/")[2], start, through)
    line = f"credit renewal: subscription spent {cost} micro-EUR from {start} through {through}"
    if dry_run:
        print(line, "(dry run)")
        return
    status, body = post(LEDGER + "/reconciler/roll", {"through_day": through, "subscription_cost_microeur": cost,
                                                      "evidence_sha256": evidence}, auth)
    print(line, "->", status, json.dumps(body))
    if status != 200:
        print("::warning::credit snapshot not renewed (" + str((body or {}).get("error")) + "); the owner must "
              "re-attest the balance before it expires")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    resource = os.environ["AZURE_OPENAI_RESOURCE_ID"]
    if not resource.lower().endswith("/providers/microsoft.cognitiveservices/accounts/investedia-openai-resource"):
        sys.exit("AZURE_OPENAI_RESOURCE_ID must be the dedicated OpenAI resource")
    days = final_days(dt.datetime.now(dt.timezone.utc).date(), args.days)
    azure = azure_token()
    costs = daily_costs(query(azure, resource, days[0], days[-1]))
    token = os.environ.get("AZURE_LEDGER_RECONCILER", "")
    failed = 0
    for day in days:
        if day not in costs:
            # No cost rows is not proof of zero cost (late data): leave that day's runs held at their reservation.
            print(f"{day}: no cost rows yet; not reconciled")
            continue
        usd, eur, evidence = costs[day]
        line = f"{day}: billed {usd} micro-USD / {eur} micro-EUR"
        if args.dry_run:
            print(line, "(dry run)")
            continue
        status, body = post(LEDGER + "/reconciler/day", {"day": day, "billed_microusd": usd, "billed_microeur": eur,
                                                          "evidence_sha256": evidence},
                            {"Authorization": "Bearer " + token, "User-Agent": "Investedia-Billing-Reconcile/1.0"})
        error = (body or {}).get("error") if isinstance(body, dict) else None
        print(line, "->", status, json.dumps(body))
        # A day already settled with other figures (late Azure adjustment) or an open run is reported, not retried.
        if status != 200 and error not in ("day_already_reconciled", "run_still_open"):
            failed += 1
        if error == "day_already_reconciled":
            print(f"::warning::{day} was settled with different figures; an operator should check the adjustment")
    # Renew only after the day settlements above, so the ledger's known spend already includes them.
    renew_credit(token, azure, resource, days, args.dry_run)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
