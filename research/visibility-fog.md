# Why the visibility forecast misses fog and smog (6 Dec 2026)

Visibility has been on trial since 6 Dec 2026 and is shown at most Yellow. This note records why and what could fix it.

## What the scores say

- `data/verification.json`, 19 Nov to 5 Dec 2026, lead 1: Brier skill for visibility below 3 km is -0.145 (613
  observed events in 4,800 forecasts) and below 1 km is -0.21. A negative skill means always forecasting the
  sample's own base rate would have done better. For comparison, the low ceiling trial scores +0.53 over the same days.
- A fresh METAR pull from the Aviation Weather Center for 4 and 5 Dec 2026 agreed with Vis's own observed store
  wherever the 3-hourly sampling landed on the same report (temperatures within 1 C), so the miss is in the forecast,
  not in the scoring.

## The misses (4 and 5 Dec 2026)

| Point | Lowest METAR visibility | Forecast chance of amber (below 3 km) | Probable cause (not checked) |
|---|---|---|---|
| Islamabad OPIS | 998 m (4 Dec), 402 m (5 Dec) | 0% | Winter smog and radiation fog in the Potohar plain |
| Seoul Incheon RKSI | 1,400 m (5 Dec) | 0% | Haze or sea fog |
| Kigali HRYR | 306 m (4 Dec; 2,000 m at Vis's 3-hourly steps) | 0% | Early-morning valley fog |
| Vilnius EYVI | 2,205 m (2,800 m at Vis's steps) | 0% | Mist |
| Srinagar VISR | 145 m, 901 m | 100% (verified) | Valley fog |

Srinagar is the one point where the forecast saw it coming. Earlier reads (24 Nov) found the same pattern: events
nearly all on days the forecast gave almost no chance.

## Why GEFS misses these

These are explanations to test, not verified findings.

1. **Radiation fog forms below the model's resolution.** It needs a shallow, calm, saturated layer a few tens of
   metres deep under clear skies. GEFS runs at about 25 km, with its lowest level about 20 m up, so a valley or basin
   that fogs over (Kigali, Srinagar, Islamabad) rarely shows saturation in the model cell.
2. **The visibility field is diagnosed, not forecast.** NOAA's post-processor works out visibility from the
   model's hydrometeors (cloud water, rain, snow) near the surface, plus humidity. With no cloud water at the lowest
   level, it reports clear air.
3. **No aerosol.** GEFS carries no smoke, dust or pollution in its visibility, so smog (Islamabad, Lahore, Delhi in
   winter) and haze (Incheon) cannot appear.

## Candidate fixes

- **A fog rule from near-surface humidity and wind**, like the ceiling trial's rule from relative humidity at the
  lowest levels (`tools/gefs.py`): count a step as fog-prone when the 2 m dew-point depression is at most about 1 C
  and the 10 m wind is light (about 3 m/s or less), at night or near dawn. Open-Meteo's ensemble API offers 2 m
  relative humidity, dew point and 10 m wind for both GEFS and ECMWF (to check before building), so the rule
  would also bring in a second model and could, later, let visibility reach COP as a warning under method 1.1.
  It would need a backtest against `history/verify/observed.jsonl` before replacing anything, as the ceiling trial had.
- **Aerosol from CAMS.** Open-Meteo's air-quality API carries CAMS forecasts of PM2.5 and aerosol optical depth. It
  is one deterministic model, not an ensemble, so at most it could add a separate "haze likely" note, not a
  probability.
- **Keep scoring.** The cap changes only the colour shown. Amber and red probabilities are still stored in
  `history/verify/pairs.jsonl` and scored, so the trial can end once skill is above zero over a large enough sample.

## Points that cannot be scored

11 of 31 points have no METAR to score against, at both the Aviation Weather Center and NOAA's own file server
(checked 6 Dec 2026): UKBB and UKOO (last report Feb 2022), HSPN (2023), HSSS (2022), HHAS (2015), OYHD (2017), FZNA
(Jan 2025), OLBA (Mar 2026), ZKPY (Jul 2026), and OIKB and HDAM (Nov 2026). Both points of the Ukraine and Sudan
zones are among them. Each of these rows now says "Not scored" with the month of the station's last report.

## Backtest of a fog rule (6 Dec 2026): not built

Script and numbers: `research/visibility-fog/backtest.py` (`fetch`, then `score`), `results.json`, `model.json`.

**What was available.** Open-Meteo's ensemble API offers 2 m dew point, relative humidity and 10 m wind for both
GEFS (`ncep_gefs025`) and ECMWF (`ecmwf_ifs025`, read from the `ecmwf_ifs025_ensemble` set), but keeps only 3 to 4
past days (checked 6 Dec 2026: GEFS from 3 Dec, ECMWF from 2 Dec), and it has no visibility for ECMWF. Ensemble
members therefore cannot be backtested over 19 Nov to 5 Dec. Open-Meteo's Previous Runs API has the same variables
for GFS and ECMWF IFS deterministic forecasts at a lead of one day (`_previous_day1`), so those two models stand in.

**The rule.** A 3-hourly step is fog-prone when the 2 m dew-point depression is at most D and the 10 m wind at most W,
optionally only at night (local solar time 18:00 to 09:00); a day is an event on two consecutive fog-prone steps,
as in Vis's other hazards. D from 0.5 to 3 C and W from 2 to 6 m/s were tried. Scored against Vis's own observed
store (full UTC days, 19 Nov to 5 Dec 2026, the 18 points with METARs): 273 point-days, 34 below 3 km and 7 below 1 km.
27 of the 34 are at Srinagar (VISR, 16) and Islamabad (OPIS, 11). A second test runs the same rule on the METARs' own
temperature, dew point and wind ("perfect prog"), the most any model could get from this rule.

**Results (Brier skill against the sample base rate).**

| Forecast | Below 3 km | Below 1 km | Below 3 km, calibrated in sample |
|---|---|---|---|
| Current GEFS visibility, Vis's lead-1 probabilities (1,370 and 1,355 forecasts) | -0.156 | -0.167 | +0.025 |
| Rule D <= 1 C, W <= 3 m/s, GFS and ECMWF (p = share of the two flagging) | -0.73 | -3.18 | +0.012 |
| Same rule, best of all D and W tried, two models | -0.27 (D 0.5, W 2) | -1.0 | +0.028 (D 3, W 6) |
| Same rule on METAR inputs (perfect prog), best | -0.34 | -1.5 | +0.116 (D 2, W 3) |

"Calibrated in sample" replaces each distinct probability by the event rate among the forecasts that gave it: its
skill is the forecast's resolution, the most a recalibration could reach on this sample, and it flatters every row.

**What it says.**
- As a yes/no flag the rule over-forecasts badly: at D 1 C and W 3 m/s the two models agree on 12% of the events
  with 93% of their flags false. Near-saturated, calm air at 25 km resolution is common on days that stay clear.
- Even recalibrated, the model rule resolves no more than the current visibility field (+0.01 to +0.03 against
  +0.025), and less than it below 1 km (+0.01 against +0.095).
- With observed temperature, dew point and wind the rule still reaches only +0.12 after calibration, and catches 41%
  of events at 72% false: most low-visibility days here are smog at Islamabad and valley fog at Srinagar, which a
  point dew-point and wind test does not separate from the many saturated, calm nights that stay clear.
- So the rule is not built, and visibility stays on trial at Yellow. The sample is small (34 events, 7 below 1 km,
  mostly at two stations) and the deterministic models are a stand-in for the ensembles, so this does not rule out an
  ensemble version; it rules out expecting one to fix the trial.

**Still open.** Aerosol (CAMS PM2.5 and aerosol optical depth) for the smog cases, and a station-climatology or
persistence baseline for the two points that carry most events, are the remaining candidates.

## Baselines and CAMS aerosol (6 Dec 2026)

Script and numbers: `research/visibility-fog/baselines.py` (`fetch`, then `score`), `baselines.json`, `cams.json`.
Same 273 point-days as the fog-rule backtest. The current field here is Vis's lead-1 GEFS probability averaged over
the stored lead-1 forecasts for each point-day, so every row is scored on the same days. CAMS comes from Open-Meteo's
air-quality API (CAMS global, CC BY 4.0), whose past days are CAMS's own short-range forecasts stitched together:
near lead 0, kinder than the lead 1 the other rows use.

| Forecast (below 3 km, 34 events) | Brier skill | Hits / false alarms / misses at p >= 0.5 |
|---|---|---|
| Current GEFS visibility, lead 1 | -0.148 | 2 / 3 / 32 |
| Persistence, outcome two days earlier | +0.555 | 23 / 4 / 8 |
| Station climatology, other days of the sample | +0.654 | 27 / 5 / 6 |
| CAMS PM2.5 >= 55 ug/m3 on two consecutive 3-hourly steps | +0.496 | 25 / 6 / 9 |
| CAMS PM2.5 >= 75 ug/m3, same | +0.496 | 21 / 2 / 13 |
| CAMS aerosol optical depth >= 0.4, same | -0.041 | 10 / 7 / 24 |

Below 1 km (7 events) only persistence scores above zero (+0.32 two days back); every CAMS threshold is below zero.

**What it says.**
- The pooled skill is carried by two points. Srinagar (VISR) was below 3 km on all 16 scorable days and the current
  field's mean probability there was low (Brier 0.87 at that point alone); Islamabad (OPIS) was below 3 km on 11 of 16.
  A pooled base rate cannot know that, so anything that knows the station, climatology or persistence, wins easily.
  This is a Srinagar and Islamabad winter-haze result, not a general visibility forecast.
- On the other 16 points (241 point-days, 7 events) nothing scores above zero: current -0.36, CAMS PM2.5 >= 75 -0.03.
- Within Islamabad, CAMS separates the days: PM2.5 >= 100 ug/m3 on two consecutive steps flagged 9 of the 11 events
  with no false alarm (5 clear days unflagged). At Srinagar every day was an event, so there is nothing to separate.
- So aerosol is the missing ingredient for the smog points, as suspected above. The sample is 16 days at one
  discriminating station, CAMS is one deterministic model, and its past days are near lead 0, so it is not built yet.

**Candidate design for a later build (not adopted).** A "haze" term beside the GEFS visibility probability: when CAMS
PM2.5 is at or over about 75 to 100 ug/m3 on two consecutive steps, raise the visibility probability to the rate
observed on such days, recalibrated from the store. CAMS is one model, so under method 1.1 it could not make a COP
warning by itself, and it would stay behind the Yellow trial cap until it scores above zero at lead 1 on a larger
sample, including points outside South Asia.

## Haze term, re-scored on a larger sample (21 Dec 2026)

Script and numbers: `research/visibility-fog/haze.py` (`fetch`, then `score`), `haze.json`, `cams_haze.json`.
Full UTC days 20 Nov to 20 Dec 2026 (31 days, 19 points, 533 point-days below 3 km with 55 events). The haze term
flags a point-day when CAMS PM2.5 is at or over a threshold on two consecutive 3-hourly steps and raises the current
lead-1 GEFS probability to the event rate on flagged point-days of the other days (leave one day out). "Haze only"
replaces the current field: flagged and unflagged days each get their held-out event rate. Each set is calibrated on
its own points.

Open-Meteo's air-quality API accepts `pm2_5_previous_day1` but returned no values for any point, so CAMS is still
near lead 0 here, kinder than the lead 1 of the current field.

| Below 3 km, Brier skill on held-out days | All 19 points (55 events) | Without Srinagar and Islamabad (19 events) |
|---|---|---|
| Current GEFS visibility, lead 1 | -0.116 | -0.259 |
| Haze over current, PM2.5 >= 55 | +0.116 | -0.261 (22 flagged, 1 event) |
| Haze over current, PM2.5 >= 75 | +0.107 | -0.265 (9 flagged, 1 event) |
| Haze over current, PM2.5 >= 100 | +0.023 | -0.259 (none flagged) |
| Haze only, PM2.5 >= 75 | +0.184 | -0.014 |

Below 1 km (13 events) no threshold helps: haze over current stays at -0.49 pooled and -0.88 without the two points.

**What it says.**
- The pooled gain is again Srinagar and Islamabad. Away from them CAMS flagged 22 point-days at PM2.5 >= 55 and 21
  were clear, so the term adds false alarms and no hits.
- Islamabad still separates at a high threshold: PM2.5 >= 100 flagged 11 days, 10 of them events, but missed 6 of
  its 16 events. Srinagar no longer does (>= 100: 3 events and 7 clear days flagged); the first sample had no clear
  days there to test.
- **Not built.** The term scores above zero only where two stations' winter haze carries it, CAMS is one model, and
  its past days are near lead 0. A station-specific term for Islamabad would be calibrated on one season at one
  point. Worth revisiting if Open-Meteo starts serving CAMS previous runs, or with a second winter of METARs.
