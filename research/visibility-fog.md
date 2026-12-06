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
