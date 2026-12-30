# Vis

Vis forecasts how likely the next seven days' weather is to degrade operations at an airfield or port in each of
Watchfloor's conflict zones, and gives tonight's light there. It checks its forecasts against airfield weather reports
and publishes the scores, including the ones that show a forecast failing.

**Live site: https://vis.theintelligence.company** (from The Intelligence Company)

[![The Vis preview card, a table of daily weather likelihoods for a forecast point in Ukraine](site/og-card.png)](https://vis.theintelligence.company)

## How good the forecasts are

Vis stores each forecast when it is made and compares it with the airfield's own reports (METARs) once the day has
ended. The result to know first is a poor one. From 19 November to 29 December 2026, Vis's forecasts of visibility at or below
1,000 m scored worse than giving every day the average rate for those weeks. Their Brier skill score was -0.11 over
13,078 forecasts, where 0 matches that average rate. The 95% interval runs from -0.75 to +0.18, because low visibility
came on only 23 station-days. When Vis gave a chance of 80 to 95%, low visibility followed
16% of the time, in 82 forecasts at 3 stations on 25 station-days. Vis therefore never shows a visibility
forecast above Yellow. The [evaluation page](https://vis.theintelligence.company/visibility-evaluation) gives the counts by
station, the misses and the two repairs that were tested, and `python tools/eval_visibility.py` rebuilds its tables.

The current scores for every hazard are in [Measured skill](https://vis.theintelligence.company/#skill) on the site, and
the method is in [doctrine/method.md](doctrine/method.md). `python tools/verify.py score` recomputes them from
`history/verify/`, which holds the probability and the outcome of each scored forecast.

## How it works

- Forecast: NOAA GEFS (31 members) and ECMWF IFS (51 members) ensembles through the Open-Meteo Ensemble API;
  the share of members reaching each threshold is the probability, with its ICD 203 term, on a likelihood-by-impact
  stoplight. Thresholds are indicative: JP 3-59 publishes no numeric platform limits. Thunderstorms (CAPE with rain at
  the same model step) are on trial and shown at most Yellow; `python tools/tstorm_trial.py` gives the trial's evidence.
- Illumination: sun and moon computed (Meeus low-precision formulas), checked against the US Naval Observatory.
- Location detail (pop-up per point): hourly charts, METAR and TAF, normals, records and climate class, sunrise and
  sunset; built by `tools/locations.py` and `tools/climate.py`, kept per build and loadable into SQLite with
  `tools/history.py`. Contract: `docs/location-data.md`.
- Space weather outlook: what NOAA's 3-day forecast means at each point for HF radio, GPS, satellite links and
  night light, by written rules and each point's magnetic latitude (`tools/swx.py`, `tools/geomag.py`), read from
  Noisefloor's published record; with a daily forecast check kept in `history/swx/`.
- Method: `doctrine/method.md`. Run: `python tools/forecast.py`, then `python tools/build_site.py`.

- Weather map: live geostationary imagery (infrared, water vapour, air mass, GeoColor, dust, fog), IMERG
  precipitation, daily aerosol (smoke and haze), the VIIRS night band and gap-filled night lights (NASA Black
  Marble, daily), radar for the US and Canada, Meteosat rain rate, lightning and thunderstorm cells, drawn in the
  browser from NASA GIBS, EUMETSAT EUMETView, NOAA MRMS, NOAA nowCOAST (lightning strike density) and ECCC GeoMet tiles
  (layers resolved each build by `tools/wxmap.py`); plus the GFS jet stream and snow depth (`tools/gfs.py`) and North
  American smoke and US hail reports (`tools/wxobs.py`). The map loads when it is opened, not with the page.

Data: Open-Meteo (CC BY 4.0, free for non-commercial use), NOAA GEFS (public domain), ECMWF IFS ensemble (CC BY 4.0),
ERA5 (contains modified Copernicus Climate Change Service information), NOAA Aviation Weather Center (public domain).
Map imagery through NASA GIBS: NOAA GOES (public domain), JMA Himawari (JMA Public Data License 1.0, source cited),
NASA GPM IMERG, VIIRS aerosol and the VIIRS day/night band (NASA data, CC0). EUMETSAT EUMETView (CC BY 4.0). NOAA MRMS, GFS, SPC and HMS
(public domain). Environment and Climate Change Canada (Data Server End-use Licence). Outlines: Natural Earth (public
domain).
Space weather through Noisefloor's published record: NOAA Space Weather Prediction Center (public domain); modelled
scintillation nowcast: data provided by the European Space Agency (ESA) as part of its Space Safety Programme (S2P),
(c) ESA. Magnetic field model: IGRF-14 (IAGA), coefficients from NOAA NCEI.
Code: GNU AGPL-3.0 (`LICENSE`). Shared and third-party files keep their own licences, listed in `NOTICE`.

## AI assistance

The Intelligence Company builds and maintains this repository with AI coding agents (Anthropic's Claude Code).
Automated tests run on each pull request.
