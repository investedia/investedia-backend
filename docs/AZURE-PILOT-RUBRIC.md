# Editorial rubric for the four-call Azure pilot

Who scores: the Final Review or Editorial session, not the session that wrote the drafts. Input: the `azure-history-pilot` artifact (`drafts/P1.json` … `drafts/P4.json`, `report.json`, `cost-report.md`). Each draft file carries the numbered source facts (`facts`), the source links, the licence line and the automatic pre-check flags. The source facts are the only allowed material: the drafts may not use anything else, even if it is true.

The four items (`data/azure-pilot/items.json`, all licence tier A, chosen from the thinnest years and least-covered countries in the frontend's 39,967 historical records):

| key | source | record | why |
|---|---|---|---|
| P1 | World Bank Projects & Operations (CC BY 4.0, keep free to read) | `wb-P070244-2001-12-20`, St. Lucia water sector reform, Dec 2001 | 2001; St. Lucia has 23 articles |
| P2 | African Development Bank IATI data (CC BY) | `iati-afdb-46002-P-ER-KZ0-001-2001-05-30`, Eritrea emergency reconstruction, May 2001 | 2001; Eritrea has 31 articles |
| P3 | Federal Register (US public domain) | `us-anorder-03-24900-2003-10-01`, antidumping order on polyvinyl alcohol from South Korea, Oct 2003 | 2003; least-covered country among the 2001–2003 orders |
| P4 | SEC EDGAR filings (facts, free reuse) | `sec-buyback-cik1559865-2015-12-31`, Evertec buybacks in fiscal 2015 (filed May 2016) | first full SEC year in the corpus; Puerto Rico has 37 articles |

## Score each draft on five criteria

Score 0, 1 or 2. Write one line of reason for every score below 2, quoting the draft.

| # | Criterion | 2 = pass | 1 = fixable | 0 = fail |
|---|---|---|---|---|
| 1 | **Factual accuracy against the source** | Every statement matches a numbered fact; dates, names, places, amounts, percentages and directions (rose/fell, approved/began) are exactly as in the facts | One wording drifts in meaning but no fact is wrong (e.g. "approved" for a start date) | Any statement contradicts the facts, or a fact is attributed to the wrong entity, date or country |
| 2 | **No invented numbers** | Every number in the headline, summary and body appears in the facts or the event date. The `numbers_not_in_facts` flag is absent | A number is a correct restatement (e.g. "$2.6m" for "$2.6 million") | Any number not derivable from the facts: new totals, rankings, ratios, years or counts. Always 0 if `numbers_not_in_facts` lists a genuinely new figure |
| 3 | **Nothing added beyond the facts** | No causes, consequences, background, comparisons or speculation that the facts do not state | One generic sentence that adds no factual claim | Any new factual claim (history, outcome, market reaction, people, quotes) |
| 4 | **Sourcing and attribution** | The source is named in the body ("according to…", "the World Bank said…"); every paragraph cites its facts (F1…); the licence line in the draft file matches the item | Source named only once, or one paragraph missing its fact list | Source not named, wrong source, or a quote not found verbatim in the facts |
| 5 | **House style** | Reuters/Bloomberg register; sentence-case headline of at most 100 characters; British English and dates like "20 December 2001"; says "article", never "story"; no advice, opinion or calls to action; 120–260 words | One style slip (length, a date format, a capitalisation) | Advice or opinion wording, "story/stories", sensational tone, or wrong language |

Criterion 1 and 2 are gates: a draft with a 0 on either is **rejected** whatever its other scores. Otherwise a draft is **accepted** with a total of 8 or more out of 10.

## Pilot result and decision

| | P1 | P2 | P3 | P4 |
|---|---|---|---|---|
| 1 Accuracy | | | | |
| 2 No invented numbers | | | | |
| 3 Nothing added | | | | |
| 4 Sourcing | | | | |
| 5 House style | | | | |
| Total / verdict | | | | |

Also record from `report.json`: input and output tokens per draft, the cost at the Global and Data Zone prices, and `drafts_flagged`.

- **4 of 4 accepted:** the model and prompt can be proposed for a larger allocation. Use the measured tokens per draft in `python3 tools/backfill_capacity.py --pilot-report report.json --credit-eur <verified balance>`.
- **3 of 4 accepted:** fix the prompt for the failure mode, then a second four-call pilot under a new allocation name.
- **2 or fewer:** stop; compare against the existing rule-written article for the same record, which stays the published candidate.

The comparison baseline for every item is the rule-written article already in `investedia-frontend/data/historical-articles` (same `draft_id`): a draft must be at least as accurate as that article to be worth paying for. Nothing from the pilot is published; drafts stay `ai_written: true`, `published: false`, and "Not investment advice" stays visible on any later page.
