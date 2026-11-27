# InsightFlow golden-corpus evaluation

Packs rst, rtl · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-11-26T13:16:59+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 72.2% (384/532) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 70.8% (368/520) | (ACC-T02 is a Tier 1 target) |
| ACC-T06 confident-wrong (out-of-fold calibration) | 0/386 | <= 0.005 |
| ACC-T07 clarification precision | 47.1% (8/17) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 75.0% (6/8) | >= 0.98 |
| ACC-T09 route accuracy | 78.4% (502/640) | >= 0.97 |
| ACC-T11 claim coverage | 5253/5253 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| IR slot accuracy (all scored slots) | 44.8% (242/540) |  |
| Chart shape accuracy | 47.3% (303/640) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 640; skipped (no concrete phrasing or value): 25. Queries executed: 657. Wall time per phrasing p50 6.92 ms, p95 20.23 ms.

Calibration: ECE out-of-fold 0.0335; answers with a calibrated band 386/386; high-band answers 223.

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| L1 | 67.5% (104/154) | 72.1% (111/154) | 72.1% (111/154) |
| L2 | 64.1% (100/156) | 66.7% (104/156) | 66.7% (104/156) |
| L3 | 67.6% (50/74) | 70.3% (52/74) | 70.3% (52/74) |
| L4 | 86.5% (64/74) | 89.2% (66/74) | 89.2% (66/74) |
| L5 | 89.2% (66/74) | 91.9% (68/74) | 91.9% (68/74) |
| L6 | 0.0% (0/68) | 92.7% (63/68) | 0.0% (0/68) |
| L7 | 0.0% (0/16) | 100.0% (16/16) | 0.0% (0/16) |
| L8 | 0.0% (0/16) | 100.0% (16/16) | 0.0% (0/16) |

## By domain

| Domain | Correct | Route | Status |
|---|---|---|---|
| rst | 58.2% (191/328) | 72.9% (239/328) | 58.8% (193/328) |
| rtl | 63.8% (199/312) | 84.3% (263/312) | 68.6% (214/312) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 66.7% (8/12) | 66.7% (8/12) | 66.7% (8/12) |
| founder | 39.6% (38/96) | 92.7% (89/96) | 40.6% (39/96) |
| frontline | 85.0% (34/40) | 87.5% (35/40) | 87.5% (35/40) |
| manager | 57.9% (124/214) | 69.6% (149/214) | 62.2% (133/214) |
| team_lead | 69.0% (116/168) | 71.4% (120/168) | 71.4% (120/168) |
| vp | 63.6% (70/110) | 91.8% (101/110) | 65.5% (72/110) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 61.6% (202/328) | 80.8% (265/328) | 66.2% (217/328) |
| hinglish | 60.3% (188/312) | 76.0% (237/312) | 60.9% (190/312) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| agentic | 0.0% (0/100) | 95.0% (95/100) | 0.0% (0/100) |
| clarify | 66.7% (8/12) | 66.7% (8/12) | 66.7% (8/12) |
| semantic | 72.3% (376/520) | 75.6% (393/520) | 75.6% (393/520) |

## Packs

| Pack | Version | Golden metric tests | Certified | Blocked |
|---|---|---|---|---|
| rst | 0.1.0 | 63/63 | 21 | 0 |
| rtl | 0.1.0 | 57/57 | 19 | 0 |
