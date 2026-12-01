# InsightFlow golden-corpus evaluation

Packs crm, ecm, fin, hrp, inv, log, mfg, mkt, rst, rtl, sas, sup · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-12-01T16:24:06+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 94.4% (2433/2578) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 90.6% (2282/2518) | (ACC-T02 is a Tier 1 target) |
| ACC-T03 diagnostic quality, L6 why_change | 93.0% (292/314) | >= 0.85 |
| L6: injected anomaly member ranked first | 7.0% (22/314) | (fixture signal) |
| ACC-T04 projection honesty, L7 on_track | 100.0% (86/86) | 1.0 |
| ACC-T05 hybrid correctness, L8 policy_breach | 97.9% (94/96) | >= 0.90 |
| ACC-T10 citation precision (hand-labelled doc questions) | 98.8% (83/84); first citation correct 68/68 answered | >= 0.98 |
| Out-of-ACL document citations (ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold calibration) | not measurable out of fold: too few wrong answers to fit each fold (17 wrong of 2780 answered); in-sample (optimistic): 3/2304 | <= 0.005 |
| ACC-T07 clarification precision | 100.0% (58/58) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 100.0% (96/96) | >= 0.98 |
| ACC-T09 route accuracy | 95.7% (3032/3170) | >= 0.97 |
| ACC-T11 claim coverage | 52832/52832 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| ACC-M01 table SQL on certified-metric questions | 0 | 0 |
| ACC-M25 phrasing parity (paired cases, largest language gap) | 1585/1585 cases in every language; en 94.8% (1502/1585), hinglish 94.6% (1499/1585); gap 0.2 pts; repo-written phrasings 100.0% (96/96) | equal accuracy across phrasing |
| IR slot accuracy (all scored slots) | 51.6% (1381/2674) |  |
| Chart shape accuracy | 78.0% (2473/3170) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 3170; skipped (no concrete phrasing or value): 43. Queries executed: 4606. Wall time per phrasing p50 17.21 ms, p95 35.21 ms.

Calibration: ECE out-of-fold None; answers with a calibrated band 0/2780; high-band answers 0.

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 100.0% (96/96) | 100.0% (96/96) | 100.0% (96/96) |
| L1 | 92.5% (690/746) | 93.8% (700/746) | 93.8% (700/746) |
| L2 | 92.4% (728/788) | 92.4% (728/788) | 92.4% (728/788) |
| L3 | 94.8% (330/348) | 94.8% (330/348) | 94.8% (330/348) |
| L4 | 98.6% (343/348) | 98.9% (344/348) | 98.9% (344/348) |
| L5 | 98.3% (342/348) | 98.9% (344/348) | 98.9% (344/348) |
| L6 | 93.0% (292/314) | 98.7% (310/314) | 94.3% (296/314) |
| L7 | 100.0% (86/86) | 100.0% (86/86) | 100.0% (86/86) |
| L8 | 97.9% (94/96) | 97.9% (94/96) | 93.8% (90/96) |

## By domain

| Domain | Correct | Route | Status |
|---|---|---|---|
| crm | 95.7% (268/280) | 96.1% (269/280) | 95.4% (267/280) |
| ecm | 92.4% (290/314) | 92.7% (291/314) | 92.7% (291/314) |
| fin | 95.9% (278/290) | 96.9% (281/290) | 96.2% (279/290) |
| hrp | 95.5% (212/222) | 97.8% (217/222) | 97.8% (217/222) |
| inv | 97.1% (202/208) | 99.5% (207/208) | 98.6% (205/208) |
| log | 95.2% (198/208) | 95.7% (199/208) | 95.7% (199/208) |
| mfg | 93.4% (228/244) | 94.7% (231/244) | 93.8% (229/244) |
| mkt | 97.4% (220/226) | 97.8% (221/226) | 96.9% (219/226) |
| rst | 97.3% (327/336) | 97.3% (327/336) | 97.3% (327/336) |
| rtl | 94.7% (303/320) | 94.7% (303/320) | 94.7% (303/320) |
| sas | 96.5% (301/312) | 99.7% (311/312) | 97.1% (303/312) |
| sup | 82.9% (174/210) | 83.3% (175/210) | 83.3% (175/210) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 96.7% (58/60) | 96.7% (58/60) | 96.7% (58/60) |
| finance | 100.0% (8/8) | 100.0% (8/8) | 100.0% (8/8) |
| founder | 97.0% (487/502) | 99.2% (498/502) | 97.6% (490/502) |
| frontline | 98.0% (200/204) | 98.0% (200/204) | 98.0% (200/204) |
| manager | 92.2% (962/1044) | 93.1% (972/1044) | 92.7% (968/1044) |
| team_lead | 93.8% (756/806) | 93.8% (756/806) | 93.8% (756/806) |
| vp | 97.1% (530/546) | 98.9% (540/546) | 97.8% (534/546) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 94.8% (1502/1585) | 96.0% (1522/1585) | 95.5% (1513/1585) |
| hinglish | 94.6% (1499/1585) | 95.3% (1510/1585) | 94.7% (1501/1585) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 100.0% (96/96) | 100.0% (96/96) | 100.0% (96/96) |
| agentic | 95.2% (472/496) | 98.8% (490/496) | 95.2% (472/496) |
| clarify | 96.7% (58/60) | 96.7% (58/60) | 96.7% (58/60) |
| semantic | 94.3% (2375/2518) | 94.8% (2388/2518) | 94.8% (2388/2518) |

## Packs

| Pack | Version | Golden metric tests | Certified | Blocked |
|---|---|---|---|---|
| crm | 0.1.0 | 63/63 | 21 | 0 |
| ecm | 0.1.0 | 96/96 | 32 | 0 |
| fin | 0.1.0 | 60/60 | 20 | 0 |
| hrp | 0.1.0 | 57/57 | 19 | 0 |
| inv | 0.1.0 | 66/66 | 22 | 0 |
| log | 0.1.0 | 60/60 | 20 | 0 |
| mfg | 0.1.0 | 72/72 | 24 | 0 |
| mkt | 0.1.0 | 45/45 | 15 | 0 |
| rst | 0.1.0 | 111/111 | 35 | 0 |
| rtl | 0.1.0 | 84/84 | 28 | 0 |
| sas | 0.1.0 | 87/87 | 29 | 0 |
| sup | 0.1.0 | 48/48 | 16 | 0 |
