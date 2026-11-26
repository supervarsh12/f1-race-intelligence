import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import fastf1
import pandas as pd
from fastf1.exceptions import DataNotLoadedError
from dotenv import load_dotenv

import os
from pathlib import Path
import fastf1

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "fastf1_cache"
CACHE_DIR.mkdir(exist_ok=True)
fastf1.Cache.enable_cache(str(CACHE_DIR))

logger = logging.getLogger(__name__)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(REPOSITORY_ROOT / ".env")
CACHE_DIR = REPOSITORY_ROOT / "fastf1_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
fastf1.Cache.configure(cache_dir=str(CACHE_DIR))


class RaceNotFoundError(Exception):
    pass


class FastF1DataError(Exception):
    pass


def _json_value(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (pd.Timedelta, timedelta)):
        return value.total_seconds()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    if pd.isna(value):
        return None
    return value


def _records(frame: pd.DataFrame | None) -> list[dict[str, Any]]:
    if frame is None or frame.empty:
        return []
    return [
        {str(key): _json_value(value) for key, value in row.items()}
        for row in frame.to_dict(orient="records")
    ]


def _load_schedule(year: int) -> pd.DataFrame:
    try:
        schedule = fastf1.get_event_schedule(year, include_testing=False)
    except Exception as exc:
        logger.exception("FastF1 could not load the %s season schedule", year)
        raise FastF1DataError(
            f"FastF1 could not load the {year} season schedule; try again later."
        ) from exc

    return pd.DataFrame(schedule)


def list_races(year: int) -> dict[str, Any]:
    schedule = _load_schedule(year)
    races = []
    for _, event in schedule.iterrows():
        round_number = _json_value(event.get("RoundNumber"))
        if round_number is None or round_number == 0:
            continue
        races.append(
            {
                "round": round_number,
                "name": _json_value(event.get("EventName")),
                "location": _json_value(event.get("Location")),
                "country": _json_value(event.get("Country")),
                "date": _json_value(event.get("EventDate")),
                "format": _json_value(event.get("EventFormat")),
            }
        )

    if not races:
        raise RaceNotFoundError(f"No races were found for {year}.")
    return {"year": year, "races": races}


def _first_value(frame: pd.DataFrame, column: str) -> Any:
    if column not in frame.columns:
        return None
    values = frame[column].dropna()
    return values.iloc[0] if not values.empty else None


def _session_frame(session: Any, attribute: str) -> pd.DataFrame:
    try:
        frame = getattr(session, attribute, None)
    except DataNotLoadedError:
        logger.warning("FastF1 did not load session %s data", attribute)
        return pd.DataFrame()
    return frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()


def _tyre_stints(laps: pd.DataFrame) -> list[dict[str, Any]]:
    required = {"Driver", "Stint", "LapNumber"}
    if laps.empty or not required.issubset(laps.columns):
        return []

    stints = []
    valid_laps = laps.dropna(subset=["Driver", "Stint"])
    for (driver, stint_number), stint_laps in valid_laps.groupby(
        ["Driver", "Stint"], sort=True
    ):
        stints.append(
            {
                "driver": _json_value(driver),
                "stint": _json_value(stint_number),
                "compound": _json_value(_first_value(stint_laps, "Compound")),
                "start_lap": _json_value(stint_laps["LapNumber"].min()),
                "end_lap": _json_value(stint_laps["LapNumber"].max()),
                "lap_count": int(len(stint_laps)),
                "start_tyre_life": _json_value(_first_value(stint_laps, "TyreLife")),
                "fresh_tyre": _json_value(_first_value(stint_laps, "FreshTyre")),
            }
        )
    return stints


def _pit_stops(laps: pd.DataFrame) -> list[dict[str, Any]]:
    required = {"Driver", "LapNumber", "PitInTime"}
    if laps.empty or not required.issubset(laps.columns):
        return []

    stops = []
    pit_in_laps = laps.loc[laps["PitInTime"].notna()]
    for _, lap in pit_in_laps.iterrows():
        driver = lap["Driver"]
        lap_number = lap["LapNumber"]
        next_laps = laps.loc[
            (laps["Driver"] == driver) & (laps["LapNumber"] == lap_number + 1)
        ]
        pit_out_time = (
            _first_value(next_laps, "PitOutTime")
            if "PitOutTime" in next_laps.columns
            else None
        )
        pit_in_time = lap["PitInTime"]
        duration_seconds = None
        if pit_out_time is not None and pd.notna(pit_out_time):
            duration_seconds = _json_value(pit_out_time - pit_in_time)

        stops.append(
            {
                "driver": _json_value(driver),
                "lap": _json_value(lap_number),
                "pit_in_time": _json_value(pit_in_time),
                "pit_out_time": _json_value(pit_out_time),
                "duration_seconds": duration_seconds,
            }
        )
    return stops


def get_race_summary(year: int, round_number: int) -> dict[str, Any]:
    schedule = _load_schedule(year)
    if "RoundNumber" not in schedule.columns:
        raise FastF1DataError(f"FastF1 returned an invalid schedule for {year}.")

    matching_events = schedule.loc[schedule["RoundNumber"] == round_number]
    if matching_events.empty:
        raise RaceNotFoundError(f"Race round {round_number} was not found for {year}.")
    event = matching_events.iloc[0]

    try:
        session = fastf1.get_session(year, round_number, "R")
        session.load(laps=True, telemetry=False, weather=True, messages=False)
    except Exception as exc:
        logger.exception("FastF1 could not load race round %s for %s", round_number, year)
        raise FastF1DataError(
            f"FastF1 could not load race round {round_number} for {year}; try again later."
        ) from exc

    results = _session_frame(session, "results")
    laps = _session_frame(session, "laps")
    weather = _session_frame(session, "weather_data")
    result_records = _records(results)
    lap_records = _records(laps)
    weather_records = _records(weather)
    if not lap_records:
        raise FastF1DataError(
            f"FastF1 lap data is unavailable for race round {round_number} in {year}; "
            "try again later."
        )

    driver_fields = (
        "DriverNumber",
        "Abbreviation",
        "FullName",
        "TeamName",
        "TeamColor",
        "CountryCode",
    )
    drivers = [
        {key: record[key] for key in driver_fields if key in record}
        for record in result_records
    ]
    pit_stops = _pit_stops(laps)
    tyre_stints = _tyre_stints(laps)

    warnings = []
    for label, data in (
        ("driver results", result_records),
        ("tyre stint", tyre_stints),
        ("weather", weather_records),
    ):
        if not data:
            warnings.append(f"No {label} data was available for this race.")
    if "PitInTime" not in laps.columns:
        warnings.append("Pit stop data was unavailable for this race.")

    return {
        "year": year,
        "round": round_number,
        "race": _json_value(event.get("EventName")),
        "location": _json_value(event.get("Location")),
        "country": _json_value(event.get("Country")),
        "date": _json_value(event.get("EventDate")),
        "drivers": drivers,
        "laps": lap_records,
        "results": result_records,
        "pit_stops": pit_stops,
        "tyre_stints": tyre_stints,
        "weather": weather_records,
        "warnings": warnings,
    }
