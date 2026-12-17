# Azure credit vs Gemini: how many historical articles can still be written

Prepared 17 Dec 2026. Every figure is marked **verified** (read from a system today) or **estimate**. Recompute with
`python3 tools/backfill_capacity.py --credit-eur <portal balance> --credit-verified --usd-available <ledger available_microusd / 1e6>`,
and add `--pilot-report report.json` once the four-call pilot has run.

## Azure: what the resource has (verified, probe run 50181449325)

Read-only metadata from `.github/workflows/azure-capacity-probe.yml` (no completion call):

| deployment | model | scale type | status |
|---|---|---|---|
| gpt-4.1-mini | gpt-4.1-mini | standard | succeeded |
| gpt-4.1-nano | gpt-4.1-nano | standard | succeeded |
| text-embedding-3-large | text-embedding-3-large | standard | succeeded |

- Region (`x-ms-region`): **Germany West Central**. The older data-plane API reports no SKU, capacity or model version; the portal shows whether a deployment is Global or Data Zone.
- The models list (492 base models) shows `gpt-4.1-nano-2025-04-14` and `gpt-4.1-mini-2025-04-14` with inference retirement 14 Apr 2027 (Unix 1807660800).
- List prices from the public Azure Retail Prices API, Germany West Central, USD per 1M tokens:

| model | Global input | Global output | Data Zone input | Data Zone output | cached input (Global) |
|---|---|---|---|---|---|
| gpt-4.1-nano | 0.10 | 0.40 | 0.11 | 0.44 | 0.025 |
| gpt-4.1-mini | 0.40 | 1.60 | 0.44 | 1.76 | 0.10 |

  The EUR price list (`currencyCode=EUR`) rounds to four decimals per 1,000 tokens (nano €0.10 / €0.40, mini €0.40 / €1.50–1.60 per 1M), so it is too coarse for small amounts; the tools convert USD at the ledger's bound of €1.00 per $1 instead.

## Azure: tokens per article (verified, measured)

From the public report annotations of the 133 usage-confirmed `historical-v3` runs on 8 Dec 2026 (`gpt-4.1-nano`, prompts v3.3–v3.8): **7,611 calls, 5,936,874 input and 1,030,262 output tokens**, i.e. **780 input and 135 output tokens per article**, **6,581 accepted by the automatic checks (86.5%)**. Measured cost: $1.006 at Global and $1.106 at Data Zone prices, about **$0.00015 per accepted article**. Run 48084630425/1 alone (10 articles) gave 776 / 116 per article.

The four-call pilot writes longer drafts (3–5 paragraphs, up to 1,000 output tokens). Until it runs, its size is an **estimate** of about 900 input and 450 output tokens.

## Azure: money available (mostly not verifiable from a session)

| limit | figure | status |
|---|---|---|
| Credit balance | **unknown today.** The last cited figure is €59.22 on 1 Dec (owner attestation, `workers/azure-budget-ledger/README.md`, section 2); spend since then is not verified | **unverified**: the owner reads the current balance in the Azure portal |
| €5 reserve | always kept by the ledger | verified (code) |
| Ledger cumulative cap | $5.50 for all billed and held spend together | verified (code) |
| Already used against the cap | 8 Dec batch ≤ $1.11 (Data Zone), run 48084630425 ≤ $0.0021, earlier pilot ≤ $0.10, Stage 1 ≤ $0.01, 3 Dec comparisons (not visible here) | **estimate** |
| USD still available after reconciliation | about **$4.28 or less** | **estimate**; `/admin/status` `available_microusd` gives the real figure |

The examples below use **€58 as an unverified placeholder** (the 1 Dec figure minus the 8 Dec batch), pending the owner's portal balance. With any balance above about €9.30 the euro side allows more than the remaining USD cap, so the **$5.50 ledger cap is the binding limit**, not the credit; below that the credit binds and the tool says so. More capacity than below needs an owner decision to raise the cap in the Worker code.

## Azure: article capacity (estimate until the balance and ledger status are read)

`backfill_capacity.py --credit-eur 58 --usd-available 4.28 --acceptance-rate 0.865` (credit and USD figures are placeholders; measured 780 / 135 tokens per article):

| model | price | cost per article | articles | passing the checks |
|---|---|---|---|---|
| gpt-4.1-nano | Global | $0.000132 | 32,387 | 28,014 |
| gpt-4.1-nano | Data Zone | $0.000145 | 29,443 | 25,468 |
| gpt-4.1-mini | Global | $0.000529 | 8,096 | 7,003 |
| gpt-4.1-mini | Data Zone | $0.000581 | 7,360 | 6,366 |

With pilot-style longer drafts (estimate 900 / 450 tokens): nano 14,410–15,851 articles, mini 3,602–3,962 articles.

## Gemini: what the key has (verified, probe run 50181449325)

`GET v1beta/models` with the repository key lists 73 models. The text models the news robot can pick from include `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`, `gemini-3.5-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-flash-latest`, `gemini-flash-lite-latest`, `gemini-2.5-flash`, `gemini-2.5-flash-lite` and `gemini-2.5-pro`, each with a **1,048,576-token input and 65,536-token output limit**. The API does not return the key's rate limits (requests per minute or per day) or its billing tier: those are in Google AI Studio → Usage and limits (**owner check**).

## Gemini: what the news robot already uses (verified from Actions)

- `priority-news.yml` (cron every 30 min) and `broad-news.yml` (every 2 h) make **one** Gemini `generateContent` call per run (`pick_stories` in `update_globe_news.py`) plus one free model-list call; a 429 or 404 moves to the next model, a 503 is retried once.
- 14–17 Dec: **19 runs, all successful** (10 priority, 9 broad; 1–5 per robot per day, far below the 60 a day the timers request). A successful run with candidates needs a working Gemini answer, so there was no lasting quota failure. The logs do not print 429s on success, so short-lived 429s cannot be counted.
- The planned maximum is about **60 calls a day** (48 priority + 12 broad), the default of `--robot-calls-per-day`.
- The other "Gemini" backfills are not using Gemini at all: every `regional-backfill` and `gdelt-backfill` dispatch from 13 to 17 Dec selected an Anthropic writer and stopped on **HTTP 401 (invalid key)** before writing anything (`.github/workflows/gemini-usage-evidence.yml`, run 50182273558). No spend, but no articles either.

## Comparison

| | Azure (credit) | Gemini (key) |
|---|---|---|
| Limit | money: $5.50 ledger cap, about $4.28 left (estimate) | requests per day of the key's tier (unknown here) |
| Articles | ≈ 29,000–32,000 nano or 7,400–8,100 mini, one-off | (daily limit − about 60 robot calls) × articles per call, every day |
| Cost per article | $0.00013–0.00058 | $0 on the free tier; paid tier unknown |
| Spend control | ledger reservation before every run | none needed on the free tier |
| Measured quality | 86.5% pass the automatic checks (nano, 8 Dec) | not measured for historical drafts |

Once the owner reads the Gemini daily limit, run `backfill_capacity.py --gemini-requests-per-day <limit>`; for example, a limit of 1,000 requests a day with one article per call leaves about 940 articles a day, which would pass the Azure nano total within about a month at no cost. If the key is on a paid tier, its price has to be compared the same way.
