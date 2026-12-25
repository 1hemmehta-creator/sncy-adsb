# sncy-adsb
Sun Country (SY / SCX) flight legs from the adsb.lol open ADS-B archive (globe_history daily releases).
Each Actions job streams a day's split tar straight into Python `tarfile` (never written to disk), keeps the traces of the 50 SY passenger tails in `ref/tails.csv`, and cuts them into legs (`sylegs.py`).
Airports: nearest OurAirports IATA airport, on-field (<3 km) first, then large/medium scheduled within 15 km, then any IATA within 10 km. A leg that starts or ends mid-air (tracking gap) is flagged in `gap_flag` and its airport is left blank.
Output: `data/sun_country_flights_YYYY-MM.csv`, `data/unresolved.csv`, `data/run_log.csv`, `data/run_summary.json`.
