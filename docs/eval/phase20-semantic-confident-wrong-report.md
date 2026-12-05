# InsightFlow golden-corpus evaluation

Packs crm, ecm, fin, hrp, inv, log, mfg, mkt, rst, rtl, sas, sup · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-12-04T12:02:49+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.
This is the M30 calibration study (`make eval-calibration`, 2026-12-04). Every measure
below comes from the primary run (seed 42, tiny), except ACC-T06 and calibration. Those pool
the primary run with fixture variants 7:tiny, 1009:tiny and 42:small (11,230 answers), measured
out of fold: 5 folds grouped by case id (ADR-062). The variants share the pack generators, so
they are more fixtures, not independent data.

M30 fixed the cases the M29 study listed (ADR-064), so 0 confident-wrong here is a
development-set result: 4 of the 20 were engine defects, 8 were self-contradictory spec cases
corrected by errata.yaml, and 8 are still wrong but now calibrate to the medium band.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 95.5% (2462/2578) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 91.7% (2309/2518) | (ACC-T02 is a Tier 1 target) |
| ACC-T03 diagnostic quality, L6 why_change | 93.0% (292/314) | >= 0.85 |
| L6: injected anomaly member ranked first | 6.4% (20/314) | (fixture signal) |
| ACC-T04 projection honesty, L7 on_track | 100.0% (86/86) | 1.0 |
| ACC-T05 hybrid correctness, L8 policy_breach | 100.0% (96/96) | >= 0.90 |
| ACC-T10 citation precision (hand-labelled doc questions) | 98.8% (84/85); first citation correct 69/69 answered | >= 0.98 |
| Out-of-ACL document citations (ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold calibration) | 0/11230 (0.00%, 95% CI 0.00-0.03%); 11230 calibrated, 10688 high-band, high-band precision 100.0% (95% CI 100.0-100.0%); 5-fold by case; pooled over 4 fixture variants | <= 0.005 |
| ACC-T07 clarification precision | 100.0% (60/60) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 100.0% (96/96) | >= 0.98 |
| ACC-T09 route accuracy | 96.7% (3066/3170) | >= 0.97 |
| ACC-T11 claim coverage | 53140/53140 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| ACC-M01 table SQL on certified-metric questions | 0 | 0 |
| ACC-M25 phrasing parity (paired cases, largest language gap) | 1585/1585 cases in every language; en 95.8% (1518/1585), hinglish 95.5% (1514/1585); gap 0.2 pts; repo-written phrasings 100.0% (96/96) | equal accuracy across phrasing |
| IF-SYS-030 follow-up conversations (last answer = standalone equivalent) | 100.0% (40/40) (en 100.0% (26/26), hinglish 100.0% (14/14)) |  |
| IR slot accuracy (all scored slots) | 52.6% (1407/2674) |  |
| Chart shape accuracy | 78.8% (2497/3170) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 3170; skipped (no concrete phrasing or value): 43. Queries executed: 4670. Wall time per phrasing p50 36.66 ms, p95 80.29 ms.

Spec errata applied (self-contradictory spec cases, ADR-064): 5 cases, GC-HRP-0044, GC-INV-0013, GC-INV-0074, GC-SAS-0014, GC-SAS-0078.

Calibration: ECE out-of-fold 0.0001; answers with a calibrated band 11230/11230; high-band answers 10688.

| Route (out of fold) | Answered | Wrong | Calibrated | High band | Confident-wrong |
|---|---|---|---|---|---|
| agentic | 1910 | 18 | 1910 | 1892 | 0 (95% CI 0.00-0.20%) |
| semantic | 9320 | 46 | 9320 | 8796 | 0 (95% CI 0.00-0.04%) |

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 100.0% (96/96) | 100.0% (96/96) | 100.0% (96/96) |
| L1 | 93.6% (698/746) | 94.9% (708/746) | 94.9% (708/746) |
| L2 | 93.4% (736/788) | 93.4% (736/788) | 93.4% (736/788) |
| L3 | 96.0% (334/348) | 96.0% (334/348) | 96.0% (334/348) |
| L4 | 99.7% (347/348) | 100.0% (348/348) | 100.0% (348/348) |
| L5 | 99.7% (347/348) | 100.0% (348/348) | 100.0% (348/348) |
| L6 | 93.0% (292/314) | 100.0% (314/314) | 94.3% (296/314) |
| L7 | 100.0% (86/86) | 100.0% (86/86) | 100.0% (86/86) |
| L8 | 100.0% (96/96) | 100.0% (96/96) | 95.8% (92/96) |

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
| sas | 96.8% (302/312) | 99.7% (311/312) | 97.1% (303/312) |
| sup | 97.1% (204/210) | 99.5% (209/210) | 97.6% (205/210) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 100.0% (60/60) | 100.0% (60/60) | 100.0% (60/60) |
| finance | 100.0% (8/8) | 100.0% (8/8) | 100.0% (8/8) |
| founder | 97.6% (490/502) | 100.0% (502/502) | 98.0% (492/502) |
| frontline | 99.0% (202/204) | 99.0% (202/204) | 99.0% (202/204) |
| manager | 93.3% (974/1044) | 94.2% (984/1044) | 93.9% (980/1044) |
| team_lead | 94.8% (764/806) | 94.8% (764/806) | 94.8% (764/806) |
| vp | 97.8% (534/546) | 100.0% (546/546) | 98.5% (538/546) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 95.8% (1518/1585) | 97.1% (1539/1585) | 96.4% (1528/1585) |
| hinglish | 95.5% (1514/1585) | 96.3% (1527/1585) | 95.7% (1516/1585) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 100.0% (96/96) | 100.0% (96/96) | 100.0% (96/96) |
| agentic | 95.6% (474/496) | 100.0% (496/496) | 95.6% (474/496) |
| clarify | 100.0% (60/60) | 100.0% (60/60) | 100.0% (60/60) |
| semantic | 95.4% (2402/2518) | 95.9% (2414/2518) | 95.9% (2414/2518) |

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
| sup | 0.1.0 | 54/54 | 18 | 0 |
