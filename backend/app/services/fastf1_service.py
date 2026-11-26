import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import fastf1
import pandas as pd
from fastf1.exceptions import DataNotLoadedError
from dotenv import load_dotenv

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


def _result_name(record: dict[str, Any]) -> str | None:
    name = record.get("FullName")
    if name is not None:
        return str(name)
    name_parts = [
        value
        for value in (record.get("FirstName"), record.get("LastName"))
        if value
    ]
    return " ".join(name_parts) or None


def _result_position(record: dict[str, Any]) -> int | float | None:
    position = record.get("Position")
    if position is None:
        position = record.get("ClassifiedPosition")
    if isinstance(position, str):
        return int(position) if position.isdigit() else None
    if isinstance(position, float) and position.is_integer():
        return int(position)
    return position


def _result_time_seconds(record: dict[str, Any]) -> float | int | None:
    value = record.get("Time")
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return pd.to_timedelta(value).total_seconds()
        except (TypeError, ValueError):
            return None
    return value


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


def _load_race_session(
    year: int,
    round_number: int,
    *,
    laps: bool,
    weather: bool,
    session_identifier: str = "R",
) -> tuple[pd.Series, Any]:
    schedule = _load_schedule(year)
    if "RoundNumber" not in schedule.columns:
        raise FastF1DataError(f"FastF1 returned an invalid schedule for {year}.")

    matching_events = schedule.loc[schedule["RoundNumber"] == round_number]
    if matching_events.empty:
        raise RaceNotFoundError(f"Race round {round_number} was not found for {year}.")
    event = matching_events.iloc[0]

    try:
        session = fastf1.get_session(year, round_number, session_identifier)
        session.load(
            laps=laps,
            telemetry=False,
            weather=weather,
            messages=False,
        )
    except Exception as exc:
        logger.exception("FastF1 could not load race round %s for %s", round_number, year)
        raise FastF1DataError(
            f"FastF1 could not load race round {round_number} for {year}; try again later."
        ) from exc
    return event, session


def get_race_drivers(year: int, round_number: int) -> list[dict[str, Any]]:
    _, session = _load_race_session(
        year,
        round_number,
        laps=False,
        weather=False,
    )
    results = _session_frame(session, "results")
    if results.empty:
        raise FastF1DataError(
            f"FastF1 driver results are unavailable for race round {round_number} "
            f"in {year}; try again later."
        )

    drivers = []
    for record in _records(results):
        drivers.append(
            {
                "code": record.get("Abbreviation"),
                "name": _result_name(record),
                "team": record.get("TeamName"),
                "position": _result_position(record),
            }
        )
    return drivers


def get_race_results(year: int, round_number: int) -> list[dict[str, Any]]:
    _, session = _load_race_session(
        year,
        round_number,
        laps=False,
        weather=False,
    )
    results = _session_frame(session, "results")
    if results.empty:
        raise FastF1DataError(
            f"FastF1 race classification is unavailable for race round {round_number} "
            f"in {year}; try again later."
        )

    return [
        {
            "position": _result_position(record),
            "driver_code": record.get("Abbreviation"),
            "name": _result_name(record),
            "team": record.get("TeamName"),
            "laps_completed": _result_position({"Position": record.get("Laps")}),
            "total_time_seconds": _result_time_seconds(record),
            "status": record.get("Status"),
        }
        for record in _records(results)
    ]


def get_race_qualifying(year: int, round_number: int) -> list[dict[str, Any]]:
    _, session = _load_race_session(
        year,
        round_number,
        laps=False,
        weather=False,
        session_identifier="Q",
    )
    results = _session_frame(session, "results")
    if results.empty:
        raise FastF1DataError(
            f"FastF1 qualifying classification is unavailable for race round "
            f"{round_number} in {year}; try again later."
        )

    return [
        {
            "position": _result_position(record),
            "driver_code": record.get("Abbreviation"),
            "name": _result_name(record),
            "team": record.get("TeamName"),
            "q1_time_seconds": _result_time_seconds({"Time": record.get("Q1")}),
            "q2_time_seconds": _result_time_seconds({"Time": record.get("Q2")}),
            "q3_time_seconds": _result_time_seconds({"Time": record.get("Q3")}),
        }
        for record in _records(results)
    ]


def get_race_weather(year: int, round_number: int) -> dict[str, Any]:
    event, session = _load_race_session(
        year,
        round_number,
        laps=False,
        weather=True,
    )
    weather = _session_frame(session, "weather_data")
    fields = {
        "time_seconds": "Time",
        "air_temperature_c": "AirTemp",
        "track_temperature_c": "TrackTemp",
        "humidity_percent": "Humidity",
        "rainfall": "Rainfall",
    }

    warnings = []
    records = []
    if weather.empty:
        warnings.append(
            f"Weather data is unavailable for race round {round_number} in {year}."
        )
    else:
        missing_fields = [
            source for source in fields.values() if source not in weather.columns
        ]
        warnings.extend(
            f"Weather field {field} was unavailable for this race."
            for field in missing_fields
        )
        for _, sample in weather.iterrows():
            records.append(
                {
                    output: _json_value(sample.get(source))
                    for output, source in fields.items()
                }
            )

    return {
        "year": year,
        "round": round_number,
        "race": _json_value(event.get("EventName")),
        "weather": records,
        "warnings": warnings,
    }


def get_race_tyres(year: int, round_number: int) -> dict[str, Any]:
    event, session = _load_race_session(
        year,
        round_number,
        laps=True,
        weather=False,
    )
    results = _session_frame(session, "results")
    laps = _session_frame(session, "laps")
    warnings = []

    driver_codes = []
    if "Abbreviation" in results.columns:
        driver_codes.extend(
            results["Abbreviation"].dropna().astype(str).str.upper().tolist()
        )
    if "Driver" in laps.columns:
        driver_codes.extend(laps["Driver"].dropna().astype(str).str.upper().tolist())
    driver_codes = list(dict.fromkeys(code for code in driver_codes if code))

    if laps.empty:
        warnings.append(
            f"Tyre and lap data is unavailable for race round {round_number} in {year}."
        )
    else:
        for column, message in (
            ("Driver", "Driver identifiers were unavailable in lap data."),
            ("Compound", "Tyre compound data was unavailable for this race."),
            ("Stint", "Tyre stint numbers were unavailable for this race."),
            ("LapNumber", "Lap numbers were unavailable for stint lengths."),
        ):
            if column not in laps.columns:
                warnings.append(message)

    all_stints = _tyre_stints(laps)
    drivers = []
    for driver in driver_codes:
        driver_laps = (
            laps.loc[laps["Driver"].astype(str).str.upper() == driver]
            if "Driver" in laps.columns
            else pd.DataFrame()
        )
        compound_usage = []
        if {"Driver", "Compound"}.issubset(driver_laps.columns):
            valid_compounds = driver_laps.dropna(subset=["Compound"])
            for compound, compound_laps in valid_compounds.groupby(
                "Compound", sort=True
            ):
                compound_usage.append(
                    {
                        "compound": _json_value(compound),
                        "lap_count": int(len(compound_laps)),
                        "stint_count": (
                            int(compound_laps["Stint"].nunique())
                            if "Stint" in compound_laps.columns
                            else None
                        ),
                    }
                )

        stints = []
        for stint in all_stints:
            if str(stint["driver"]).upper() != driver:
                continue
            stint_record = dict(stint)
            stint_record["stint_length_laps"] = stint_record["lap_count"]
            stints.append(stint_record)

        driver_warnings = []
        if driver_laps.empty:
            driver_warnings.append(f"No lap data was available for driver {driver}.")
        if not compound_usage:
            driver_warnings.append(f"No tyre compound data was available for driver {driver}.")
        if not stints:
            driver_warnings.append(f"No tyre stint breakdown was available for driver {driver}.")
        warnings.extend(driver_warnings)
        drivers.append(
            {
                "driver": driver,
                "compound_usage": compound_usage,
                "stints": stints,
                "warnings": driver_warnings,
            }
        )

    if not driver_codes:
        warnings.append("Driver identifiers were unavailable for this race.")

    return {
        "year": year,
        "round": round_number,
        "race": _json_value(event.get("EventName")),
        "drivers": drivers,
        "warnings": list(dict.fromkeys(warnings)),
    }


def get_race_overtakes(year: int, round_number: int) -> dict[str, Any]:
    event, session = _load_race_session(
        year,
        round_number,
        laps=True,
        weather=False,
    )
    laps = _session_frame(session, "laps")
    results = _records(_session_frame(session, "results"))
    warnings = []
    required = {"Driver", "LapNumber"}
    if laps.empty or not required.issubset(laps.columns):
        return {
            "year": year,
            "round": round_number,
            "race": _json_value(event.get("EventName")),
            "position_source": "unavailable",
            "overtakes": [],
            "warnings": ["Lap and position data is unavailable for this race."],
        }

    laps = laps.loc[laps["Driver"].notna()].copy()
    laps["Driver"] = laps["Driver"].astype(str).str.upper()
    laps["LapNumber"] = pd.to_numeric(laps["LapNumber"], errors="coerce")
    laps = laps.loc[laps["LapNumber"].notna()].copy()
    if laps.empty:
        warnings.append("Valid lap numbers were unavailable; no position changes were derived.")
        return {
            "year": year,
            "round": round_number,
            "race": _json_value(event.get("EventName")),
            "position_source": "unavailable",
            "overtakes": [],
            "warnings": warnings,
        }
    laps.sort_values(["Driver", "LapNumber"], inplace=True)

    if "Position" in laps.columns:
        laps["Position"] = pd.to_numeric(laps["Position"], errors="coerce")
    has_timing_positions = (
        "Position" in laps.columns and laps["Position"].notna().any()
    )
    has_lap_times = "LapTime" in laps.columns
    if has_lap_times:
        laps["LapTimeSeconds"] = pd.to_numeric(laps["LapTime"], errors="coerce")
        timed_laps = laps.loc[
            laps["LapTimeSeconds"].notna() & (laps["LapTimeSeconds"] > 0)
        ].copy()
        timed_laps.sort_values(["Driver", "LapNumber"], inplace=True)
        timed_laps["CumulativeTimeSeconds"] = timed_laps.groupby("Driver")[
            "LapTimeSeconds"
        ].cumsum()
    else:
        timed_laps = pd.DataFrame()

    if not has_timing_positions and timed_laps.empty:
        return {
            "year": year,
            "round": round_number,
            "race": _json_value(event.get("EventName")),
            "position_source": "unavailable",
            "overtakes": [],
            "warnings": [
                "Lap times and timing positions were unavailable; no position changes were derived."
            ],
        }

    grid_positions = {}
    for result in results:
        driver = result.get("Abbreviation")
        grid_position = _result_position({"Position": result.get("GridPosition")})
        if driver and isinstance(grid_position, (int, float)) and grid_position > 0:
            grid_positions[str(driver).upper()] = int(grid_position)

    position_source = "FastF1" if has_timing_positions else "lap_time_estimate"
    previous_positions: dict[str, int] = dict(grid_positions)
    estimated_positions_used = False
    missing_positions = False
    overtakes = []

    for lap_number in sorted(laps["LapNumber"].unique()):
        race_state = laps.loc[laps["LapNumber"] <= lap_number]
        latest_laps = race_state.groupby("Driver", sort=False).tail(1)
        estimated_positions = {}
        if not timed_laps.empty:
            latest_timed_laps = timed_laps.loc[
                timed_laps["LapNumber"] <= lap_number
            ].groupby("Driver", sort=False).tail(1)
            ranked_laps = latest_timed_laps.sort_values(
                ["LapNumber", "CumulativeTimeSeconds"],
                ascending=[False, True],
            )
            estimated_positions = {
                str(row["Driver"]): position
                for position, (_, row) in enumerate(ranked_laps.iterrows(), start=1)
            }

        for _, lap in latest_laps.iterrows():
            driver = str(lap["Driver"])
            actual_position = (
                lap["Position"]
                if "Position" in lap.index and pd.notna(lap["Position"])
                else None
            )
            if actual_position is not None:
                position = int(actual_position)
            else:
                position = estimated_positions.get(driver)
                if position is not None and has_timing_positions:
                    estimated_positions_used = True
            if position is None:
                missing_positions = True
                continue

            previous_position = previous_positions.get(driver)
            if previous_position is not None and previous_position != position:
                overtakes.append(
                    {
                        "lap": int(lap_number),
                        "driver": driver,
                        "from_position": previous_position,
                        "to_position": position,
                        "positions_gained": max(previous_position - position, 0),
                        "positions_lost": max(position - previous_position, 0),
                    }
                )
            previous_positions[driver] = position

    if estimated_positions_used:
        position_source = "mixed"
    if position_source == "lap_time_estimate":
        warnings.append(
            "Positions were estimated from completed laps and cumulative lap times."
        )
    elif position_source == "mixed":
        warnings.append(
            "Some positions were estimated from completed laps and cumulative lap times."
        )
    if missing_positions:
        warnings.append(
            "Some lap positions were unavailable; those position changes were omitted."
        )

    return {
        "year": year,
        "round": round_number,
        "race": _json_value(event.get("EventName")),
        "position_source": position_source,
        "overtakes": overtakes,
        "warnings": warnings,
    }


def get_race_summary(year: int, round_number: int) -> dict[str, Any]:
    event, session = _load_race_session(
        year,
        round_number,
        laps=True,
        weather=True,
    )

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


def get_race_comparison(
    year: int, round_number: int, driver1: str, driver2: str
) -> dict[str, Any]:
    driver1 = driver1.strip().upper()
    driver2 = driver2.strip().upper()
    if driver1 == driver2:
        raise FastF1DataError("Choose two different drivers to compare.")

    summary = get_race_summary(year, round_number)
    laps = pd.DataFrame(summary["laps"])
    required = {"Driver", "LapNumber", "LapTime"}
    if not required.issubset(laps.columns):
        raise FastF1DataError(
            f"Lap timing data is incomplete for race round {round_number} in {year}."
        )

    results = pd.DataFrame(summary["results"])
    available_drivers = set()
    if "Abbreviation" in results.columns:
        available_drivers = set(results["Abbreviation"].dropna().astype(str).str.upper())
    for driver in (driver1, driver2):
        if driver not in available_drivers:
            raise RaceNotFoundError(
                f"Driver {driver} was not found in race round {round_number} in {year}."
            )

    laps = laps.copy()
    laps["Driver"] = laps["Driver"].astype(str).str.upper()
    laps["LapNumber"] = pd.to_numeric(laps["LapNumber"], errors="coerce")
    laps["LapTimeSeconds"] = pd.to_numeric(laps["LapTime"], errors="coerce")
    valid_laps = laps.loc[
        laps["LapNumber"].notna()
        & laps["LapTimeSeconds"].notna()
        & (laps["LapTimeSeconds"] > 0)
    ].copy()
    if valid_laps.empty:
        raise FastF1DataError(
            f"No valid lap times were available for race round {round_number} in {year}."
        )

    valid_laps["LapNumber"] = valid_laps["LapNumber"].astype(int)
    valid_laps.sort_values(["Driver", "LapNumber"], inplace=True)
    valid_laps["CumulativeTimeSeconds"] = valid_laps.groupby("Driver")[
        "LapTimeSeconds"
    ].cumsum()

    if "Position" in valid_laps.columns:
        valid_laps["Position"] = pd.to_numeric(valid_laps["Position"], errors="coerce")
    has_timing_positions = (
        "Position" in valid_laps.columns and valid_laps["Position"].notna().any()
    )
    position_source = "FastF1" if has_timing_positions else "cumulative_lap_times_estimate"

    lap_numbers = sorted(
        valid_laps.loc[valid_laps["Driver"].isin([driver1, driver2]), "LapNumber"]
        .dropna()
        .unique()
        .astype(int)
        .tolist()
    )
    lap_comparisons = []
    previous_positions: dict[str, int | None] = {driver1: None, driver2: None}
    used_estimated_position = False

    for lap_number in lap_numbers:
        race_state = valid_laps.loc[valid_laps["LapNumber"] <= lap_number]
        latest_laps = race_state.groupby("Driver", sort=False).tail(1).copy()

        ranked = latest_laps.sort_values(
            ["LapNumber", "CumulativeTimeSeconds"],
            ascending=[False, True],
        )
        estimated_positions = {
            str(row["Driver"]): position
            for position, (_, row) in enumerate(ranked.iterrows(), start=1)
        }

        current_lap: dict[str, dict[str, Any]] = {}
        for driver in (driver1, driver2):
            driver_laps = valid_laps.loc[
                (valid_laps["Driver"] == driver)
                & (valid_laps["LapNumber"] == lap_number)
            ]
            driver_lap = driver_laps.iloc[0] if not driver_laps.empty else None
            latest = latest_laps.loc[latest_laps["Driver"] == driver]
            latest = latest.iloc[0] if not latest.empty else None
            actual_position = (
                latest["Position"]
                if latest is not None and "Position" in latest.index
                else None
            )
            if actual_position is not None and pd.notna(actual_position):
                position = int(actual_position)
            else:
                position = estimated_positions.get(driver)
                if has_timing_positions and latest is not None:
                    used_estimated_position = True
            previous = previous_positions[driver]
            current_lap[driver] = {
                "lap_time_seconds": (
                    _json_value(driver_lap["LapTimeSeconds"])
                    if driver_lap is not None
                    else None
                ),
                "position": position,
                "position_change": (
                    previous - position
                    if previous is not None and position is not None
                    else None
                ),
                "completed_laps": (
                    int(latest["LapNumber"]) if latest is not None else 0
                ),
                "cumulative_time_seconds": (
                    _json_value(latest["CumulativeTimeSeconds"])
                    if latest is not None
                    else None
                ),
            }
            if position is not None:
                previous_positions[driver] = position

        if used_estimated_position:
            position_source = "mixed"

        driver1_time = current_lap[driver1]["cumulative_time_seconds"]
        driver2_time = current_lap[driver2]["cumulative_time_seconds"]
        gap = (
            round(driver2_time - driver1_time, 3)
            if driver1_time is not None and driver2_time is not None
            else None
        )
        lap_comparisons.append(
            {
                "lap": lap_number,
                "drivers": current_lap,
                "gap_seconds_driver2_to_driver1": gap,
            }
        )

    selected_laps = valid_laps.loc[valid_laps["Driver"].isin([driver1, driver2])]
    average_pace = []
    if "Stint" in selected_laps.columns:
        valid_stints = selected_laps.dropna(subset=["Stint"])
        for (driver, stint), stint_laps in valid_stints.groupby(
            ["Driver", "Stint"], sort=True
        ):
            entry: dict[str, Any] = {
                "driver": _json_value(driver),
                "stint": _json_value(stint),
                "average_lap_time_seconds": round(
                    float(stint_laps["LapTimeSeconds"].mean()), 3
                ),
                "lap_count": int(len(stint_laps)),
            }
            if "Compound" in stint_laps.columns:
                entry["compound"] = _json_value(_first_value(stint_laps, "Compound"))
            average_pace.append(entry)

    fastest_laps = {}
    for driver in (driver1, driver2):
        driver_laps = selected_laps.loc[selected_laps["Driver"] == driver]
        if driver_laps.empty:
            fastest_laps[driver] = None
            continue
        fastest = driver_laps.loc[driver_laps["LapTimeSeconds"].idxmin()]
        fastest_laps[driver] = {
            "lap": int(fastest["LapNumber"]),
            "lap_time_seconds": _json_value(fastest["LapTimeSeconds"]),
        }

    all_stints = summary["tyre_stints"]
    all_pit_stops = summary["pit_stops"]
    warnings = list(summary["warnings"])
    if position_source != "FastF1":
        warnings.append(
            "Lap positions are estimated from completed laps and cumulative lap times."
        )
    if len(average_pace) == 0:
        warnings.append("Average pace by tyre stint was unavailable.")
    drivers_with_laps = set(selected_laps["Driver"])
    for driver in (driver1, driver2):
        if driver not in drivers_with_laps:
            warnings.append(f"No lap timing data was available for driver {driver}.")
    if any(fastest_laps[driver] is None for driver in (driver1, driver2)):
        warnings.append("A fastest lap was unavailable for one or both drivers.")

    return {
        "year": year,
        "round": round_number,
        "race": summary["race"],
        "driver1": driver1,
        "driver2": driver2,
        "position_source": position_source,
        "lap_by_lap": lap_comparisons,
        "tyre_stints": [
            stint for stint in all_stints if stint["driver"] in (driver1, driver2)
        ],
        "pit_stops": [
            stop for stop in all_pit_stops if stop["driver"] in (driver1, driver2)
        ],
        "average_pace_per_stint": average_pace,
        "fastest_laps": fastest_laps,
        "warnings": warnings,
    }


def get_race_strategy(year: int, round_number: int) -> dict[str, Any]:
    summary = get_race_summary(year, round_number)
    laps = pd.DataFrame(summary["laps"])
    if "Driver" not in laps.columns:
        raise FastF1DataError(
            f"Driver lap data is incomplete for race round {round_number} in {year}."
        )

    laps = laps.copy()
    laps["Driver"] = laps["Driver"].astype(str).str.upper()
    if "LapNumber" in laps.columns:
        laps["LapNumber"] = pd.to_numeric(laps["LapNumber"], errors="coerce")
    if "LapTime" in laps.columns:
        laps["LapTimeSeconds"] = pd.to_numeric(laps["LapTime"], errors="coerce")
    else:
        laps["LapTimeSeconds"] = float("nan")

    results = pd.DataFrame(summary["results"])
    if "Abbreviation" in results.columns:
        drivers = list(dict.fromkeys(
            results["Abbreviation"].dropna().astype(str).str.upper().tolist()
        ))
    else:
        drivers = []
    if not drivers:
        drivers = sorted(laps["Driver"].dropna().unique().tolist())

    stints_by_driver: dict[str, list[dict[str, Any]]] = {}
    for stint in summary.get("tyre_stints", []):
        driver = str(stint.get("driver", "")).upper()
        stint_entry = dict(stint)
        stint_entry["driver"] = driver
        stints_by_driver.setdefault(driver, []).append(stint_entry)

    stops_by_driver: dict[str, list[dict[str, Any]]] = {}
    for stop in summary.get("pit_stops", []):
        driver = str(stop.get("driver", "")).upper()
        stop_entry = dict(stop)
        stop_entry["driver"] = driver
        stops_by_driver.setdefault(driver, []).append(stop_entry)

    warnings = list(summary["warnings"])
    strategies = []
    for driver in drivers:
        driver_laps = laps.loc[laps["Driver"] == driver].copy()
        driver_warnings = []

        if driver_laps.empty:
            driver_warnings.append(f"No lap timing data was available for driver {driver}.")

        stints = stints_by_driver.get(driver, [])
        if "Stint" in driver_laps.columns and not driver_laps.empty:
            driver_laps["Stint"] = pd.to_numeric(
                driver_laps["Stint"], errors="coerce"
            )
            for stint in stints:
                matching_laps = driver_laps.loc[
                    driver_laps["Stint"] == pd.to_numeric(
                        stint["stint"], errors="coerce"
                    )
                ]
                valid_times = matching_laps.loc[
                    matching_laps["LapTimeSeconds"].notna()
                    & (matching_laps["LapTimeSeconds"] > 0),
                    "LapTimeSeconds",
                ]
                stint["average_lap_time_seconds"] = (
                    round(float(valid_times.mean()), 3)
                    if not valid_times.empty
                    else None
                )
                stint["valid_lap_count"] = int(len(valid_times))
        elif stints:
            driver_warnings.append(
                f"Tyre stint lap timing data was unavailable for driver {driver}."
            )

        pit_stops = stops_by_driver.get(driver, [])
        if "PitInTime" not in laps.columns:
            driver_warnings.append(
                f"Pit stop timing data was unavailable for driver {driver}."
            )

        pace_trend = []
        if "LapNumber" in driver_laps.columns:
            driver_laps.sort_values("LapNumber", inplace=True)
            valid_lap_numbers = driver_laps["LapNumber"].notna()
            trend_laps = driver_laps.loc[valid_lap_numbers].copy()
            rolling_average = trend_laps["LapTimeSeconds"].rolling(
                window=3, min_periods=1
            ).mean()
            for (_, lap), average in zip(trend_laps.iterrows(), rolling_average):
                lap_time = lap["LapTimeSeconds"]
                pace_trend.append(
                    {
                        "lap": int(lap["LapNumber"]),
                        "lap_time_seconds": (
                            round(float(lap_time), 3)
                            if pd.notna(lap_time) and lap_time > 0
                            else None
                        ),
                        "rolling_average_3_laps_seconds": (
                            round(float(average), 3)
                            if pd.notna(average)
                            else None
                        ),
                    }
                )
        else:
            driver_warnings.append(
                f"Lap numbers were unavailable for the pace trend of driver {driver}."
            )

        if not stints:
            driver_warnings.append(f"No tyre stint data was available for driver {driver}.")

        warnings.extend(driver_warnings)
        strategies.append(
            {
                "driver": driver,
                "tyre_stints": stints,
                "pit_stops": pit_stops,
                "pace_trend": pace_trend,
                "warnings": driver_warnings,
            }
        )

    return {
        "year": year,
        "round": round_number,
        "race": summary["race"],
        "drivers": strategies,
        "warnings": list(dict.fromkeys(warnings)),
    }
