# InsightFlow golden-corpus evaluation

Packs crm, ecm, fin, hrp, inv, log, mfg, mkt, rst, rtl, sas, sup · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-11-27T08:58:34+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 93.4% (2364/2530) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 91.9% (2269/2470) | (ACC-T02 is a Tier 1 target) |
| ACC-T03 diagnostic quality, L6 why_change | 92.7% (291/314) | >= 0.85 |
| L6: injected anomaly member ranked first | 7.0% (22/314) | (fixture signal) |
| ACC-T04 projection honesty, L7 on_track | 100.0% (86/86) | 1.0 |
| ACC-T05 hybrid correctness, L8 policy_breach | 96.9% (93/96) | >= 0.90 |
| ACC-T10 citation precision (hand-labelled doc questions) | 82.0% (64/78); first citation correct 47/48 answered | >= 0.98 |
| Out-of-ACL document citations (ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold calibration) | 10/2770 | <= 0.005 |
| ACC-T07 clarification precision | 85.3% (58/68) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 89.6% (43/48) | >= 0.98 |
| ACC-T09 route accuracy | 95.1% (2923/3074) | >= 0.97 |
| ACC-T11 claim coverage | 52671/52671 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| IR slot accuracy (all scored slots) | 51.3% (1322/2578) |  |
| Chart shape accuracy | 78.8% (2421/3074) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 3074; skipped (no concrete phrasing or value): 139. Queries executed: 4582. Wall time per phrasing p50 16.64 ms, p95 36.8 ms.

Calibration: ECE out-of-fold 0.0002; answers with a calibrated band 2295/2770; high-band answers 2190.

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 89.6% (43/48) | 89.6% (43/48) | 89.6% (43/48) |
| L1 | 92.2% (688/746) | 93.8% (700/746) | 93.8% (700/746) |
| L2 | 89.7% (664/740) | 90.8% (672/740) | 90.8% (672/740) |
| L3 | 94.5% (329/348) | 94.8% (330/348) | 94.8% (330/348) |
| L4 | 98.3% (342/348) | 98.9% (344/348) | 98.9% (344/348) |
| L5 | 98.0% (341/348) | 98.9% (344/348) | 98.9% (344/348) |
| L6 | 92.7% (291/314) | 98.7% (310/314) | 94.0% (295/314) |
| L7 | 100.0% (86/86) | 100.0% (86/86) | 100.0% (86/86) |
| L8 | 96.9% (93/96) | 97.9% (94/96) | 93.8% (90/96) |

## By domain

| Domain | Correct | Route | Status |
|---|---|---|---|
| crm | 95.2% (259/272) | 96.0% (261/272) | 95.2% (259/272) |
| ecm | 91.5% (280/306) | 92.2% (282/306) | 92.2% (282/306) |
| fin | 92.2% (260/282) | 96.5% (272/282) | 95.4% (269/282) |
| hrp | 93.9% (201/214) | 96.7% (207/214) | 96.7% (207/214) |
| inv | 95.5% (191/200) | 98.0% (196/200) | 97.0% (194/200) |
| log | 94.5% (189/200) | 95.5% (191/200) | 95.5% (191/200) |
| mfg | 92.8% (219/236) | 94.5% (223/236) | 93.6% (221/236) |
| mkt | 95.9% (209/218) | 96.3% (210/218) | 95.4% (208/218) |
| rst | 97.0% (318/328) | 97.0% (318/328) | 97.0% (318/328) |
| rtl | 94.2% (294/312) | 94.2% (294/312) | 94.2% (294/312) |
| sas | 96.0% (292/304) | 99.3% (302/304) | 96.7% (294/304) |
| sup | 81.7% (165/202) | 82.7% (167/202) | 82.7% (167/202) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 96.7% (58/60) | 96.7% (58/60) | 96.7% (58/60) |
| finance | 87.5% (7/8) | 100.0% (8/8) | 100.0% (8/8) |
| founder | 95.6% (434/454) | 98.0% (445/454) | 96.3% (437/454) |
| frontline | 92.2% (177/192) | 95.8% (184/192) | 95.8% (184/192) |
| manager | 91.5% (944/1032) | 92.6% (956/1032) | 92.2% (952/1032) |
| team_lead | 93.5% (742/794) | 93.7% (744/794) | 93.7% (744/794) |
| vp | 96.4% (515/534) | 98.9% (528/534) | 97.6% (521/534) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 93.8% (1487/1585) | 95.5% (1513/1585) | 94.9% (1504/1585) |
| hinglish | 93.3% (1390/1489) | 94.7% (1410/1489) | 94.0% (1400/1489) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 89.6% (43/48) | 89.6% (43/48) | 89.6% (43/48) |
| agentic | 94.8% (470/496) | 98.8% (490/496) | 95.0% (471/496) |
| clarify | 96.7% (58/60) | 96.7% (58/60) | 96.7% (58/60) |
| semantic | 93.4% (2306/2470) | 94.4% (2332/2470) | 94.4% (2332/2470) |

## Packs

| Pack | Version | Golden metric tests | Certified | Blocked |
|---|---|---|---|---|
| crm | 0.1.0 | 63/63 | 21 | 0 |
| ecm | 0.1.0 | 96/96 | 32 | 0 |
| fin | 0.1.0 | 54/54 | 18 | 0 |
| hrp | 0.1.0 | 57/57 | 19 | 0 |
| inv | 0.1.0 | 66/66 | 22 | 0 |
| log | 0.1.0 | 60/60 | 20 | 0 |
| mfg | 0.1.0 | 72/72 | 24 | 0 |
| mkt | 0.1.0 | 45/45 | 15 | 0 |
| rst | 0.1.0 | 87/87 | 27 | 0 |
| rtl | 0.1.0 | 84/84 | 28 | 0 |
| sas | 0.1.0 | 87/87 | 29 | 0 |
| sup | 0.1.0 | 48/48 | 16 | 0 |
