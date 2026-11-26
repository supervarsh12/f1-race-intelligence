# F1 Race Intelligence

FastAPI backend for comparing completed Formula 1 races with FastF1 data. Race data is cached locally in `fastf1_cache`.

## Backend

Install dependencies and run the API from the repository root in Windows PowerShell:

```powershell
python -m pip install -r backend\requirements-dev.txt
python -m uvicorn backend.app.main:app --reload
python -m pytest backend\tests -q
```

The first request for a race can take longer while FastF1 downloads and caches data. Loads time out with HTTP 504 after 120 seconds; at most two FastF1 loads run concurrently, and additional requests receive HTTP 503.

If FastF1 cannot access timing data anonymously, copy `.env.example` to `.env` and set `F1_USERNAME` and `F1_PASSWORD` to your F1 account credentials. The app reads `.env` locally; do not commit it. If required data is still unavailable, the summary endpoint returns HTTP 502 rather than empty race data.

## Race endpoints

- `GET /races/{year}` returns the season's scheduled races.
- `GET /races/{year}/{round}/summary` returns drivers, laps, results, pit stops, tyre stints, weather, and warnings for a race. For example, `/races/2023/1/summary` loads the 2023 Bahrain Grand Prix.

Unavailable races return HTTP 404, FastF1 load failures return HTTP 502, and missing parts of an otherwise available session are listed in `warnings`.
