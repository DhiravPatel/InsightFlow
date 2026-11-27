# InsightFlow golden-corpus evaluation

Packs rst, rtl · seed 42 · size tiny · profile zero_cost · models disabled · generated 2026-11-27T06:19:16+00:00

The corpus (Part XVII) was also used while fixing defects in this milestone, so these
numbers are development-set results, not a held-out measurement.

## Headline (measured)

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 95.1% (506/532) | >= 0.70 (release), >= 0.80 (GA) |
| Result match, L1-L5 executable cases | 93.5% (486/520) | (ACC-T02 is a Tier 1 target) |
| ACC-T03 diagnostic quality, L6 why_change | 100.0% (68/68) | >= 0.85 |
| L6: injected anomaly member ranked first | 32.4% (22/68) | (fixture signal) |
| ACC-T04 projection honesty, L7 on_track | 100.0% (16/16) | 1.0 |
| ACC-T05 hybrid correctness, L8 policy_breach | 100.0% (16/16) | >= 0.90 |
| ACC-T10 citation precision (hand-labelled doc questions) | 81.5% (22/27); first citation correct 16/17 answered | >= 0.98 |
| Out-of-ACL document citations (ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold calibration) | not measurable: no answer could be calibrated (too few wrong answers to fit) | <= 0.005 |
| ACC-T07 clarification precision | 85.7% (12/14) | >= 0.80 |
| ACC-T08 abstention recall, L0 | 75.0% (6/8) | >= 0.98 |
| ACC-T09 route accuracy | 95.6% (612/640) | >= 0.97 |
| ACC-T11 claim coverage | 11372/11372 | 1.0 |
| ACC-T12 scope violations (row level) | 0 | 0 |
| IR slot accuracy (all scored slots) | 51.8% (280/540) |  |
| Chart shape accuracy | 73.8% (472/640) |  |
| Paid calls | 0 | 0 (EV-07) |

Phrasings scored: 640; skipped (no concrete phrasing or value): 25. Queries executed: 1036. Wall time per phrasing p50 17.98 ms, p95 51.11 ms.

Calibration: ECE out-of-fold None; answers with a calibrated band 0/587; high-band answers 0.

## By level

| Level | Correct | Route | Status |
|---|---|---|---|
| L0 | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| L1 | 94.8% (146/154) | 94.8% (146/154) | 94.8% (146/154) |
| L2 | 91.0% (142/156) | 91.0% (142/156) | 91.0% (142/156) |
| L3 | 94.6% (70/74) | 94.6% (70/74) | 94.6% (70/74) |
| L4 | 100.0% (74/74) | 100.0% (74/74) | 100.0% (74/74) |
| L5 | 100.0% (74/74) | 100.0% (74/74) | 100.0% (74/74) |
| L6 | 100.0% (68/68) | 100.0% (68/68) | 100.0% (68/68) |
| L7 | 100.0% (16/16) | 100.0% (16/16) | 100.0% (16/16) |
| L8 | 100.0% (16/16) | 100.0% (16/16) | 100.0% (16/16) |

## By domain

| Domain | Correct | Route | Status |
|---|---|---|---|
| rst | 97.0% (318/328) | 97.0% (318/328) | 97.0% (318/328) |
| rtl | 94.2% (294/312) | 94.2% (294/312) | 94.2% (294/312) |

## By persona

| Persona | Correct | Route | Status |
|---|---|---|---|
| analyst | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) |
| founder | 97.9% (94/96) | 97.9% (94/96) | 97.9% (94/96) |
| frontline | 100.0% (40/40) | 100.0% (40/40) | 100.0% (40/40) |
| manager | 93.5% (200/214) | 93.5% (200/214) | 93.5% (200/214) |
| team_lead | 92.9% (156/168) | 92.9% (156/168) | 92.9% (156/168) |
| vp | 100.0% (110/110) | 100.0% (110/110) | 100.0% (110/110) |

## By language

| Language | Correct | Route | Status |
|---|---|---|---|
| en | 95.7% (314/328) | 95.7% (314/328) | 95.7% (314/328) |
| hinglish | 95.5% (298/312) | 95.5% (298/312) | 95.5% (298/312) |

## By expected route

| Expected route | Correct | Route | Status |
|---|---|---|---|
| abstain | 75.0% (6/8) | 75.0% (6/8) | 75.0% (6/8) |
| agentic | 100.0% (100/100) | 100.0% (100/100) | 100.0% (100/100) |
| clarify | 100.0% (12/12) | 100.0% (12/12) | 100.0% (12/12) |
| semantic | 95.0% (494/520) | 95.0% (494/520) | 95.0% (494/520) |

## Packs

| Pack | Version | Golden metric tests | Certified | Blocked |
|---|---|---|---|---|
| rst | 0.1.0 | 87/87 | 27 | 0 |
| rtl | 0.1.0 | 84/84 | 28 | 0 |
