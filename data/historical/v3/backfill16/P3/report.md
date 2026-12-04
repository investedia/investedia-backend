# Backfill16 P3 (2022-2024) report

Screened 586 candidates ({'bis-policy': 480, 'wb-projects': 106}); kept 529; dropped 57 ({'archive': 57}). Review-confidence: 15.

By year: {'2022': 246, '2023': 173, '2024': 110}  
Archive articles before, by year: {'2022': 8597, '2023': 9970, '2024': 13450}  
By region: {'af': 61, 'asia': 85, 'eu': 203, 'latam': 102, 'me': 36, 'na': 24, 'oc': 18}  
By source: {'bis-policy': 423, 'wb-projects': 106}  
By topic: {'policy-rate-change': 423, 'wb-approval-digital': 11, 'wb-approval-energy': 29, 'wb-approval-major-financing': 16, 'wb-approval-transport': 30, 'wb-approval-water': 20}  

Links: {'globe': 529, 'indicator': 423} (company 0, facility 0)

## Sources
- wb-projects: CC BY 4.0 (World Bank Data Catalog 'World Bank Projects & Operations', Terms of Use for Datasets)
- bis-policy: as recorded by P1 adapter (authoritative)

## Azure-ready queue (rule-built placeholders only)
- v3-batch-0500: 100 events
- v3-batch-0501: 100 events
- v3-batch-0502: 100 events
- v3-batch-0503: 100 events
- v3-batch-0504: 100 events
- v3-batch-0505: 29 events

## Remaining gaps
- World Bank search API index ends 2024-12-20: no 2025/2026 approvals available (files written empty)
- 2024: 41 of 344 WB projects carry zero/missing commitments in the API (skipped as missing, e.g. Amaravati, Zambia DPF)
- No facility links: no distinctive facility name in globe/projects*.json or data/projects matched WB project names exactly
- Alternative infra sources blocked by proxy: ppi.worldbank.org, IFC disclosures, financesone.worldbank.org, adb.org; api.eia.gov 403
- SEC EDGAR and Federal Register 2022-2024 candidates still to be merged when P2/P4 push
