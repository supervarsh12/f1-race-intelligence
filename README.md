# F1 Race Intelligence

FastAPI backend for comparing completed Formula 1 races with FastF1 data. Race data is cached locally in `fastf1_cache`.

## Backend

Install dependencies and run the API from the `backend` directory in Windows PowerShell:

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
.\.venv\Scripts\python.exe -m pytest tests -q
```

The first request for a race can take longer while FastF1 downloads and caches data. Loads time out with HTTP 504 after 120 seconds; at most two FastF1 loads run concurrently, and additional requests receive HTTP 503.

If FastF1 cannot access timing data anonymously, copy `.env.example` to `.env` and set `F1_USERNAME` and `F1_PASSWORD` to your F1 account credentials. The app reads `.env` locally; do not commit it. If required data is still unavailable, the summary endpoint returns HTTP 502 rather than empty race data.

## Race endpoints

- `GET /races/{year}` returns the season's scheduled races.
- `GET /races/{year}/{round}/summary` returns drivers, laps, results, pit stops, tyre stints, weather, and warnings for a race. For example, `/races/2023/1/summary` loads the 2023 Bahrain Grand Prix.
- `GET /races/{year}/{round}/drivers` returns each driver's code, name, team, and finishing position.
- `GET /races/{year}/{round}/results` returns the full race classification, including finishing position, driver code, name, team, laps completed, total time in seconds when available, and status.
- `GET /races/{year}/{round}/qualifying` returns the qualifying classification with driver position, code, name, team, and Q1/Q2/Q3 times in seconds when available.
- `GET /races/{year}/{round}/weather` returns session weather samples with timestamps, air and track temperatures in Celsius, humidity in percent, and rainfall when available. Missing weather or fields are reported in `warnings`.
- `GET /races/{year}/{round}/tyres` returns per-driver tyre compound usage and stint lengths in laps; unavailable data is reported in `warnings`.
- `GET /races/{year}/{round}/overtakes` returns lap-by-lap position changes with positions gained or lost. Estimated positions are marked in `warnings` when FastF1 does not provide timing positions.
- `GET /races/{year}/{round}/compare?driver1=VER&driver2=ALO` returns lap-by-lap times and gaps, position changes, each driver's tyre stints and pit stops, average lap time by stint, and fastest laps. Gap is driver2's cumulative lap time minus driver1's; positive means driver2 is behind. Position change is previous position minus current position, so positive means places gained. If FastF1 does not provide lap positions, positions are estimated from completed laps and cumulative lap times and marked in `warnings`.
- `GET /races/{year}/{round}/strategy` returns each driver's tyre stint breakdown, pit stop timing, and lap-by-lap pace with a three-lap rolling average.

Unavailable races return HTTP 404, FastF1 load failures return HTTP 502, and missing parts of an otherwise available session are listed in `warnings`.
