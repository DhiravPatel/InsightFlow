# InsightFlow golden-corpus evaluation

Packs rst, rtl · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-11-26T16:44:37+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 72.2% (384/532) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 70.8% (368/520) | (ACC-T02 is a Tier 1 target) |
| ACC-T03 diagnostic quality, L6 why_change | 82.3% (56/68) | >= 0.85 |
| L6: injected anomaly member ranked first | 29.4% (20/68) | (fixture signal) |
| ACC-T04 projection honesty, L7 on_track | 87.5% (14/16) | 1.0 |
| ACC-T05 hybrid correctness, L8 policy_breach | 100.0% (16/16) | >= 0.90 |
| ACC-T10 citation precision (hand-labelled doc questions) | 81.5% (22/27); first citation correct 16/17 answered | >= 0.98 |
| Out-of-ACL document citations (ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold calibration) | 0/476 | <= 0.005 |
| ACC-T07 clarification precision | 47.1% (8/17) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 75.0% (6/8) | >= 0.98 |
| ACC-T09 route accuracy | 78.4% (502/640) | >= 0.97 |
| ACC-T11 claim coverage | 8989/8989 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| IR slot accuracy (all scored slots) | 44.8% (242/540) |  |
| Chart shape accuracy | 60.8% (389/640) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 640; skipped (no concrete phrasing or value): 25. Queries executed: 859. Wall time per phrasing p50 8.33 ms, p95 23.78 ms.

Calibration: ECE out-of-fold 0.0256; answers with a calibrated band 476/476; high-band answers 223.

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| L1 | 67.5% (104/154) | 72.1% (111/154) | 72.1% (111/154) |
| L2 | 64.1% (100/156) | 66.7% (104/156) | 66.7% (104/156) |
| L3 | 67.6% (50/74) | 70.3% (52/74) | 70.3% (52/74) |
| L4 | 86.5% (64/74) | 89.2% (66/74) | 89.2% (66/74) |
| L5 | 89.2% (66/74) | 91.9% (68/74) | 91.9% (68/74) |
| L6 | 82.3% (56/68) | 92.7% (63/68) | 88.2% (60/68) |
| L7 | 87.5% (14/16) | 100.0% (16/16) | 87.5% (14/16) |
| L8 | 100.0% (16/16) | 100.0% (16/16) | 100.0% (16/16) |

## By domain

| Domain | Correct | Route | Status |
|---|---|---|---|
| rst | 71.7% (235/328) | 72.9% (239/328) | 72.9% (239/328) |
| rtl | 77.2% (241/312) | 84.3% (263/312) | 82.7% (258/312) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 66.7% (8/12) | 66.7% (8/12) | 66.7% (8/12) |
| founder | 85.4% (82/96) | 92.7% (89/96) | 88.5% (85/96) |
| frontline | 85.0% (34/40) | 87.5% (35/40) | 87.5% (35/40) |
| manager | 65.4% (140/214) | 69.6% (149/214) | 69.6% (149/214) |
| team_lead | 69.0% (116/168) | 71.4% (120/168) | 71.4% (120/168) |
| vp | 87.3% (96/110) | 91.8% (101/110) | 90.9% (100/110) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 74.7% (245/328) | 80.8% (265/328) | 79.9% (262/328) |
| hinglish | 74.0% (231/312) | 76.0% (237/312) | 75.3% (235/312) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| agentic | 86.0% (86/100) | 95.0% (95/100) | 90.0% (90/100) |
| clarify | 66.7% (8/12) | 66.7% (8/12) | 66.7% (8/12) |
| semantic | 72.3% (376/520) | 75.6% (393/520) | 75.6% (393/520) |

## Packs

| Pack | Version | Golden metric tests | Certified | Blocked |
|---|---|---|---|---|
| rst | 0.1.0 | 63/63 | 21 | 0 |
| rtl | 0.1.0 | 57/57 | 19 | 0 |
