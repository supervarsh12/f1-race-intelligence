from datetime import timedelta
from threading import BoundedSemaphore

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from fastf1.exceptions import DataNotLoadedError

from app.main import app
from app.routers import races as races_router
from app.services import fastf1_service


client = TestClient(app)


def test_list_races_returns_schedule(monkeypatch) -> None:
    schedule = pd.DataFrame(
        [
            {
                "RoundNumber": 1,
                "EventName": "Bahrain Grand Prix",
                "Location": "Sakhir",
                "Country": "Bahrain",
                "EventDate": pd.Timestamp("2023-03-05"),
                "EventFormat": "conventional",
            }
        ]
    )
    monkeypatch.setattr(fastf1_service.fastf1, "get_event_schedule", lambda *args, **kwargs: schedule)

    response = client.get("/races/2023")

    assert response.status_code == 200
    assert response.json() == {
        "year": 2023,
        "races": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "location": "Sakhir",
                "country": "Bahrain",
                "date": "2023-03-05T00:00:00",
                "format": "conventional",
            }
        ],
    }


def test_race_summary_includes_required_json_sections(monkeypatch) -> None:
    schedule = pd.DataFrame(
        [
            {
                "RoundNumber": 1,
                "EventName": "Bahrain Grand Prix",
                "Location": "Sakhir",
                "Country": "Bahrain",
                "EventDate": pd.Timestamp("2023-03-05"),
            }
        ]
    )
    laps = pd.DataFrame(
        [
            {
                "Driver": "VER",
                "LapNumber": 1,
                "LapTime": timedelta(seconds=90),
                "Stint": 1,
                "Compound": "SOFT",
                "TyreLife": 1,
                "FreshTyre": True,
                "PitInTime": timedelta(seconds=60),
                "PitOutTime": pd.NaT,
            },
            {
                "Driver": "VER",
                "LapNumber": 2,
                "LapTime": timedelta(seconds=91),
                "Stint": 1,
                "Compound": "SOFT",
                "TyreLife": 2,
                "FreshTyre": True,
                "PitInTime": pd.NaT,
                "PitOutTime": timedelta(seconds=65),
            },
        ]
    )
    results = pd.DataFrame(
        [
            {
                "DriverNumber": "1",
                "Abbreviation": "VER",
                "FullName": "Max Verstappen",
                "TeamName": "Red Bull Racing",
                "Position": 1,
            }
        ]
    )
    weather = pd.DataFrame(
        [{"Time": timedelta(seconds=0), "AirTemp": 28.0, "Rainfall": False}]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results
            self.laps = laps
            self.weather_data = weather

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": True,
                "telemetry": False,
                "weather": True,
                "messages": False,
            }

    monkeypatch.setattr(fastf1_service.fastf1, "get_event_schedule", lambda *args, **kwargs: schedule)
    monkeypatch.setattr(fastf1_service.fastf1, "get_session", lambda *args: FakeSession())

    response = client.get("/races/2023/1/summary")

    assert response.status_code == 200
    data = response.json()
    assert set(data) >= {
        "drivers",
        "laps",
        "results",
        "pit_stops",
        "tyre_stints",
        "weather",
        "warnings",
    }
    assert data["drivers"][0]["Abbreviation"] == "VER"
    assert data["laps"][0]["LapTime"] == 90.0
    assert data["results"][0]["Position"] == 1
    assert data["tyre_stints"][0]["lap_count"] == 2
    assert data["weather"][0]["Rainfall"] is False
    assert data["pit_stops"][0]["duration_seconds"] == 5.0


def test_unknown_round_returns_clear_not_found_error(monkeypatch) -> None:
    monkeypatch.setattr(
        races_router,
        "get_race_summary",
        lambda *_: (_ for _ in ()).throw(
            fastf1_service.RaceNotFoundError("Race round 99 was not found for 2023.")
        ),
    )

    response = client.get("/races/2023/99/summary")

    assert response.status_code == 404
    assert response.json() == {"detail": "Race round 99 was not found for 2023."}


def test_empty_season_returns_clear_not_found_error(monkeypatch) -> None:
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: pd.DataFrame(),
    )

    response = client.get("/races/2023")

    assert response.status_code == 404
    assert response.json() == {"detail": "No races were found for 2023."}


def test_missing_lap_data_returns_clear_gateway_error(monkeypatch) -> None:
    schedule = pd.DataFrame(
        [
            {
                "RoundNumber": 1,
                "EventName": "Bahrain Grand Prix",
                "Location": "Sakhir",
                "Country": "Bahrain",
                "EventDate": pd.Timestamp("2023-03-05"),
            }
        ]
    )

    class IncompleteSession:
        results = pd.DataFrame()

        def load(self, **kwargs) -> None:
            pass

        @property
        def laps(self):
            raise DataNotLoadedError("Lap data is unavailable")

        @property
        def weather_data(self):
            raise DataNotLoadedError("Weather data is unavailable")

    monkeypatch.setattr(fastf1_service.fastf1, "get_event_schedule", lambda *args, **kwargs: schedule)
    monkeypatch.setattr(fastf1_service.fastf1, "get_session", lambda *args: IncompleteSession())

    response = client.get("/races/2023/1/summary")

    assert response.status_code == 502
    assert response.json() == {
        "detail": (
            "FastF1 lap data is unavailable for race round 1 in 2023; try again later."
        )
    }


def test_missing_weather_is_returned_as_warning(monkeypatch) -> None:
    schedule = pd.DataFrame(
        [
            {
                "RoundNumber": 1,
                "EventName": "Bahrain Grand Prix",
                "Location": "Sakhir",
                "Country": "Bahrain",
                "EventDate": pd.Timestamp("2023-03-05"),
            }
        ]
    )

    class PartialSession:
        results = pd.DataFrame([{"Abbreviation": "VER"}])
        laps = pd.DataFrame(
            [
                {
                    "Driver": "VER",
                    "LapNumber": 1,
                    "Stint": 1,
                    "Compound": "SOFT",
                    "PitInTime": pd.NaT,
                }
            ]
        )

        def load(self, **kwargs) -> None:
            pass

        @property
        def weather_data(self):
            raise DataNotLoadedError("Weather data is unavailable")

    monkeypatch.setattr(fastf1_service.fastf1, "get_event_schedule", lambda *args, **kwargs: schedule)
    monkeypatch.setattr(fastf1_service.fastf1, "get_session", lambda *args: PartialSession())

    response = client.get("/races/2023/1/summary")

    assert response.status_code == 200
    assert response.json()["weather"] == []
    assert any("weather data" in warning for warning in response.json()["warnings"])


def test_slow_load_returns_gateway_timeout(monkeypatch) -> None:
    import time

    monkeypatch.setattr(races_router, "LOAD_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(races_router, "list_races", lambda _: time.sleep(0.1))

    response = client.get("/races/2023")

    assert response.status_code == 504
    assert "exceeded 0.01 seconds" in response.json()["detail"]


def test_excess_loads_are_rejected(monkeypatch) -> None:
    load_slots = BoundedSemaphore(races_router.MAX_CONCURRENT_LOADS)
    monkeypatch.setattr(races_router, "_LOAD_SLOTS", load_slots)
    assert load_slots.acquire(blocking=False)
    assert load_slots.acquire(blocking=False)
    try:
        response = client.get("/races/2023")
    finally:
        load_slots.release()
        load_slots.release()

    assert response.status_code == 503


def test_driver_comparison_returns_laps_and_derived_metrics(monkeypatch) -> None:
    summary = {
        "year": 2023,
        "round": 1,
        "race": "Bahrain Grand Prix",
        "results": [{"Abbreviation": "VER"}, {"Abbreviation": "ALO"}],
        "laps": [
            {
                "Driver": "VER",
                "LapNumber": 1,
                "LapTime": 90.0,
                "Position": None,
                "Stint": 1,
                "Compound": "SOFT",
            },
            {
                "Driver": "VER",
                "LapNumber": 2,
                "LapTime": 95.0,
                "Position": None,
                "Stint": 2,
                "Compound": "MEDIUM",
            },
            {
                "Driver": "ALO",
                "LapNumber": 1,
                "LapTime": 92.0,
                "Position": None,
                "Stint": 1,
                "Compound": "SOFT",
            },
            {
                "Driver": "ALO",
                "LapNumber": 2,
                "LapTime": 91.0,
                "Position": None,
                "Stint": 1,
                "Compound": "SOFT",
            },
        ],
        "tyre_stints": [
            {"driver": "VER", "stint": 1, "compound": "SOFT"},
            {"driver": "VER", "stint": 2, "compound": "MEDIUM"},
            {"driver": "ALO", "stint": 1, "compound": "SOFT"},
        ],
        "pit_stops": [
            {"driver": "VER", "lap": 1, "duration_seconds": 22.0},
            {"driver": "ALO", "lap": 1, "duration_seconds": 23.0},
        ],
        "warnings": [],
    }
    monkeypatch.setattr(fastf1_service, "get_race_summary", lambda *_: summary)

    response = client.get("/races/2023/1/compare?driver1=ver&driver2=ALO")

    assert response.status_code == 200
    data = response.json()
    assert data["driver1"] == "VER"
    assert data["driver2"] == "ALO"
    assert data["position_source"] == "cumulative_lap_times_estimate"
    assert data["lap_by_lap"][0]["gap_seconds_driver2_to_driver1"] == 2.0
    assert data["lap_by_lap"][1]["gap_seconds_driver2_to_driver1"] == -2.0
    assert data["lap_by_lap"][1]["drivers"]["VER"]["position_change"] == -1
    assert data["lap_by_lap"][1]["drivers"]["ALO"]["position_change"] == 1
    assert data["tyre_stints"] == summary["tyre_stints"]
    assert data["pit_stops"] == summary["pit_stops"]
    assert data["average_pace_per_stint"][0]["average_lap_time_seconds"] == 91.5
    assert any("estimated" in warning for warning in data["warnings"])
    assert data["fastest_laps"] == {
        "VER": {"lap": 1, "lap_time_seconds": 90.0},
        "ALO": {"lap": 2, "lap_time_seconds": 91.0},
    }


def test_comparison_rejects_same_driver(monkeypatch) -> None:
    monkeypatch.setattr(
        races_router,
        "get_race_comparison",
        lambda *_: pytest.fail("comparison service should not be called"),
    )

    response = client.get("/races/2023/1/compare?driver1=VER&driver2=ver")

    assert response.status_code == 422
    assert response.json() == {"detail": "Choose two different drivers to compare."}


def test_comparison_reports_unavailable_driver(monkeypatch) -> None:
    summary = {
        "year": 2023,
        "round": 1,
        "race": "Bahrain Grand Prix",
        "results": [{"Abbreviation": "VER"}],
        "laps": [
            {"Driver": "VER", "LapNumber": 1, "LapTime": 90.0, "Stint": 1}
        ],
        "tyre_stints": [],
        "pit_stops": [],
        "warnings": [],
    }
    monkeypatch.setattr(fastf1_service, "get_race_summary", lambda *_: summary)

    response = client.get("/races/2023/1/compare?driver1=VER&driver2=ALO")

    assert response.status_code == 404
    assert response.json() == {
        "detail": "Driver ALO was not found in race round 1 in 2023."
    }


def test_race_strategy_returns_stints_pit_timing_and_pace_trend(monkeypatch) -> None:
    summary = {
        "year": 2023,
        "round": 1,
        "race": "Bahrain Grand Prix",
        "results": [{"Abbreviation": "VER"}, {"Abbreviation": "ALO"}],
        "laps": [
            {
                "Driver": "VER",
                "LapNumber": 1,
                "LapTime": 90.0,
                "Stint": 1,
                "Compound": "SOFT",
            },
            {
                "Driver": "VER",
                "LapNumber": 2,
                "LapTime": 92.0,
                "Stint": 1,
                "Compound": "SOFT",
            },
            {
                "Driver": "VER",
                "LapNumber": 3,
                "LapTime": 94.0,
                "Stint": 2,
                "Compound": "MEDIUM",
            },
            {
                "Driver": "ALO",
                "LapNumber": 1,
                "LapTime": 91.0,
                "Stint": 1,
                "Compound": "MEDIUM",
            },
        ],
        "tyre_stints": [
            {
                "driver": "VER",
                "stint": 1,
                "compound": "SOFT",
                "start_lap": 1,
                "end_lap": 2,
                "lap_count": 2,
            },
            {
                "driver": "VER",
                "stint": 2,
                "compound": "MEDIUM",
                "start_lap": 3,
                "end_lap": 3,
                "lap_count": 1,
            },
            {
                "driver": "ALO",
                "stint": 1,
                "compound": "MEDIUM",
                "start_lap": 1,
                "end_lap": 1,
                "lap_count": 1,
            },
        ],
        "pit_stops": [
            {"driver": "VER", "lap": 2, "duration_seconds": 22.5},
        ],
        "warnings": [],
    }
    monkeypatch.setattr(fastf1_service, "get_race_summary", lambda *_: summary)

    response = client.get("/races/2023/1/strategy")

    assert response.status_code == 200
    data = response.json()
    assert [entry["driver"] for entry in data["drivers"]] == ["VER", "ALO"]
    verstappen = data["drivers"][0]
    assert verstappen["tyre_stints"][0]["average_lap_time_seconds"] == 91.0
    assert verstappen["tyre_stints"][0]["valid_lap_count"] == 2
    assert verstappen["pit_stops"] == summary["pit_stops"]
    assert verstappen["pace_trend"] == [
        {
            "lap": 1,
            "lap_time_seconds": 90.0,
            "rolling_average_3_laps_seconds": 90.0,
        },
        {
            "lap": 2,
            "lap_time_seconds": 92.0,
            "rolling_average_3_laps_seconds": 91.0,
        },
        {
            "lap": 3,
            "lap_time_seconds": 94.0,
            "rolling_average_3_laps_seconds": 92.0,
        },
    ]


def test_race_strategy_warns_for_missing_stint_and_pit_data(monkeypatch) -> None:
    summary = {
        "year": 2023,
        "round": 1,
        "race": "Bahrain Grand Prix",
        "results": [{"Abbreviation": "VER"}, {"Abbreviation": "ALO"}],
        "laps": [
            {"Driver": "VER", "LapNumber": 1, "LapTime": 90.0},
        ],
        "tyre_stints": [],
        "pit_stops": [],
        "warnings": [],
    }
    monkeypatch.setattr(fastf1_service, "get_race_summary", lambda *_: summary)

    response = client.get("/races/2023/1/strategy")

    assert response.status_code == 200
    data = response.json()
    assert data["drivers"][0]["tyre_stints"] == []
    assert data["drivers"][0]["pit_stops"] == []
    assert data["drivers"][1]["pace_trend"] == []
    assert any("Pit stop timing data was unavailable" in item for item in data["warnings"])
    assert any("No lap timing data was available for driver ALO" in item for item in data["warnings"])


def test_race_drivers_returns_code_name_team_and_finish_position(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [
            {
                "Abbreviation": "VER",
                "FullName": "Max Verstappen",
                "TeamName": "Red Bull Racing",
                "Position": 1.0,
            },
            {
                "Abbreviation": "ALO",
                "FirstName": "Fernando",
                "LastName": "Alonso",
                "TeamName": "Aston Martin",
                "Position": None,
                "ClassifiedPosition": "R",
            },
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": False,
                "telemetry": False,
                "weather": False,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/drivers")

    assert response.status_code == 200
    assert response.json() == [
        {
            "code": "VER",
            "name": "Max Verstappen",
            "team": "Red Bull Racing",
            "position": 1,
        },
        {
            "code": "ALO",
            "name": "Fernando Alonso",
            "team": "Aston Martin",
            "position": None,
        },
    ]


def test_race_drivers_reports_unavailable_results(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])

    class IncompleteSession:
        def load(self, **kwargs) -> None:
            pass

        @property
        def results(self):
            raise DataNotLoadedError("Driver results are unavailable")

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: IncompleteSession(),
    )

    response = client.get("/races/2023/1/drivers")

    assert response.status_code == 502
    assert response.json() == {
        "detail": (
            "FastF1 driver results are unavailable for race round 1 in 2023; "
            "try again later."
        )
    }


def test_race_results_returns_full_classification(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [
            {
                "Position": 1.0,
                "ClassifiedPosition": "1",
                "Abbreviation": "VER",
                "FullName": "Max Verstappen",
                "TeamName": "Red Bull Racing",
                "Laps": 57,
                "Time": timedelta(hours=1, minutes=30, seconds=15),
                "Status": "Finished",
            },
            {
                "Position": None,
                "ClassifiedPosition": "R",
                "Abbreviation": "ALO",
                "FirstName": "Fernando",
                "LastName": "Alonso",
                "TeamName": "Aston Martin",
                "Laps": 42,
                "Time": pd.NaT,
                "Status": "Retired",
            },
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": False,
                "telemetry": False,
                "weather": False,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/results")

    assert response.status_code == 200
    assert response.json() == [
        {
            "position": 1,
            "driver_code": "VER",
            "name": "Max Verstappen",
            "team": "Red Bull Racing",
            "laps_completed": 57,
            "total_time_seconds": 5415.0,
            "status": "Finished",
        },
        {
            "position": None,
            "driver_code": "ALO",
            "name": "Fernando Alonso",
            "team": "Aston Martin",
            "laps_completed": 42,
            "total_time_seconds": None,
            "status": "Retired",
        },
    ]


def test_race_results_reports_unavailable_classification(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])

    class IncompleteSession:
        def load(self, **kwargs) -> None:
            pass

        @property
        def results(self):
            raise DataNotLoadedError("Race classification is unavailable")

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: IncompleteSession(),
    )

    response = client.get("/races/2023/1/results")

    assert response.status_code == 502
    assert response.json() == {
        "detail": (
            "FastF1 race classification is unavailable for race round 1 in 2023; "
            "try again later."
        )
    }


def test_race_qualifying_returns_classification_and_session_times(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [
            {
                "Position": 1.0,
                "Abbreviation": "VER",
                "FullName": "Max Verstappen",
                "TeamName": "Red Bull Racing",
                "Q1": timedelta(seconds=80, milliseconds=123),
                "Q2": timedelta(seconds=79, milliseconds=500),
                "Q3": timedelta(seconds=78, milliseconds=900),
            },
            {
                "Position": 2.0,
                "Abbreviation": "ALO",
                "FullName": "Fernando Alonso",
                "TeamName": "Aston Martin",
                "Q1": timedelta(seconds=81),
                "Q2": pd.NaT,
                "Q3": pd.NaT,
            },
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": False,
                "telemetry": False,
                "weather": False,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda year, round_number, identifier: (
            FakeSession() if identifier == "Q" else pytest.fail("expected qualifying session")
        ),
    )

    response = client.get("/races/2023/1/qualifying")

    assert response.status_code == 200
    assert response.json() == [
        {
            "position": 1,
            "driver_code": "VER",
            "name": "Max Verstappen",
            "team": "Red Bull Racing",
            "q1_time_seconds": 80.123,
            "q2_time_seconds": 79.5,
            "q3_time_seconds": 78.9,
        },
        {
            "position": 2,
            "driver_code": "ALO",
            "name": "Fernando Alonso",
            "team": "Aston Martin",
            "q1_time_seconds": 81.0,
            "q2_time_seconds": None,
            "q3_time_seconds": None,
        },
    ]


def test_race_qualifying_reports_unavailable_classification(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])

    class IncompleteSession:
        def load(self, **kwargs) -> None:
            pass

        @property
        def results(self):
            raise DataNotLoadedError("Qualifying classification is unavailable")

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: IncompleteSession(),
    )

    response = client.get("/races/2023/1/qualifying")

    assert response.status_code == 502
    assert response.json() == {
        "detail": (
            "FastF1 qualifying classification is unavailable for race round "
            "1 in 2023; try again later."
        )
    }


def test_race_weather_returns_available_session_fields(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    weather = pd.DataFrame(
        [
            {
                "Time": timedelta(seconds=0),
                "AirTemp": 25.4,
                "TrackTemp": 31.2,
                "Humidity": 45.0,
                "Rainfall": False,
            },
            {
                "Time": timedelta(seconds=60),
                "AirTemp": 25.6,
                "TrackTemp": 31.5,
                "Humidity": 46.0,
                "Rainfall": True,
            },
        ]
    )

    class FakeSession:
        weather_data = weather

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": False,
                "telemetry": False,
                "weather": True,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/weather")

    assert response.status_code == 200
    data = response.json()
    assert data["race"] == "Bahrain Grand Prix"
    assert data["weather"] == [
        {
            "time_seconds": 0.0,
            "air_temperature_c": 25.4,
            "track_temperature_c": 31.2,
            "humidity_percent": 45.0,
            "rainfall": False,
        },
        {
            "time_seconds": 60.0,
            "air_temperature_c": 25.6,
            "track_temperature_c": 31.5,
            "humidity_percent": 46.0,
            "rainfall": True,
        },
    ]
    assert data["warnings"] == []


def test_race_weather_reports_unavailable_data(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])

    class IncompleteSession:
        def load(self, **kwargs) -> None:
            pass

        @property
        def weather_data(self):
            raise DataNotLoadedError("Weather is unavailable")

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: IncompleteSession(),
    )

    response = client.get("/races/2023/1/weather")

    assert response.status_code == 200
    assert response.json()["weather"] == []
    assert response.json()["warnings"] == [
        "Weather data is unavailable for race round 1 in 2023."
    ]


def test_race_weather_marks_missing_fields_as_null(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    weather = pd.DataFrame(
        [{"Time": timedelta(seconds=30), "AirTemp": 24.0, "TrackTemp": 30.0}]
    )

    class PartialSession:
        weather_data = weather

        def load(self, **kwargs) -> None:
            pass

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: PartialSession(),
    )

    response = client.get("/races/2023/1/weather")

    assert response.status_code == 200
    data = response.json()
    assert data["weather"] == [
        {
            "time_seconds": 30.0,
            "air_temperature_c": 24.0,
            "track_temperature_c": 30.0,
            "humidity_percent": None,
            "rainfall": None,
        }
    ]
    assert data["warnings"] == [
        "Weather field Humidity was unavailable for this race.",
        "Weather field Rainfall was unavailable for this race.",
    ]


def test_race_tyres_returns_compound_usage_and_stint_lengths(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [{"Abbreviation": "VER"}, {"Abbreviation": "ALO"}]
    )
    laps = pd.DataFrame(
        [
            {
                "Driver": "VER",
                "LapNumber": 1,
                "Stint": 1,
                "Compound": "SOFT",
                "TyreLife": 1,
                "FreshTyre": True,
            },
            {
                "Driver": "VER",
                "LapNumber": 2,
                "Stint": 1,
                "Compound": "SOFT",
                "TyreLife": 2,
                "FreshTyre": True,
            },
            {
                "Driver": "VER",
                "LapNumber": 3,
                "Stint": 2,
                "Compound": "MEDIUM",
                "TyreLife": 1,
                "FreshTyre": True,
            },
            {
                "Driver": "ALO",
                "LapNumber": 1,
                "Stint": 1,
                "Compound": "HARD",
                "TyreLife": 1,
                "FreshTyre": True,
            },
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results
            self.laps = laps

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": True,
                "telemetry": False,
                "weather": False,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/tyres")

    assert response.status_code == 200
    data = response.json()
    verstappen = data["drivers"][0]
    assert verstappen["driver"] == "VER"
    usage_by_compound = {
        entry["compound"]: entry for entry in verstappen["compound_usage"]
    }
    assert usage_by_compound["SOFT"] == {
        "compound": "SOFT",
        "lap_count": 2,
        "stint_count": 1,
    }
    assert usage_by_compound["MEDIUM"] == {
        "compound": "MEDIUM",
        "lap_count": 1,
        "stint_count": 1,
    }
    assert [stint["stint_length_laps"] for stint in verstappen["stints"]] == [2, 1]
    assert data["drivers"][1]["compound_usage"][0]["compound"] == "HARD"
    assert data["warnings"] == []


def test_race_tyres_warns_when_tyre_fields_are_missing(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame([{"Abbreviation": "VER"}])
    laps = pd.DataFrame([{"Driver": "VER", "LapNumber": 1, "LapTime": 90.0}])

    class PartialSession:
        def __init__(self) -> None:
            self.results = results
            self.laps = laps

        def load(self, **kwargs) -> None:
            pass

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: PartialSession(),
    )

    response = client.get("/races/2023/1/tyres")

    assert response.status_code == 200
    data = response.json()
    assert data["drivers"][0]["compound_usage"] == []
    assert data["drivers"][0]["stints"] == []
    assert "Tyre compound data was unavailable for this race." in data["warnings"]
    assert "Tyre stint numbers were unavailable for this race." in data["warnings"]
    assert any("No tyre stint breakdown" in item for item in data["warnings"])


def test_race_overtakes_reports_position_gains_and_losses(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [
            {"Abbreviation": "VER", "GridPosition": 2},
            {"Abbreviation": "ALO", "GridPosition": 1},
        ]
    )
    laps = pd.DataFrame(
        [
            {"Driver": "VER", "LapNumber": 1, "Position": 1},
            {"Driver": "ALO", "LapNumber": 1, "Position": 2},
            {"Driver": "VER", "LapNumber": 2, "Position": 2},
            {"Driver": "ALO", "LapNumber": 2, "Position": 1},
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results
            self.laps = laps

        def load(self, **kwargs) -> None:
            assert kwargs == {
                "laps": True,
                "telemetry": False,
                "weather": False,
                "messages": False,
            }

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/overtakes")

    assert response.status_code == 200
    data = response.json()
    assert data["position_source"] == "FastF1"
    assert data["overtakes"] == [
        {
            "lap": 1,
            "driver": "ALO",
            "from_position": 1,
            "to_position": 2,
            "positions_gained": 0,
            "positions_lost": 1,
        },
        {
            "lap": 1,
            "driver": "VER",
            "from_position": 2,
            "to_position": 1,
            "positions_gained": 1,
            "positions_lost": 0,
        },
        {
            "lap": 2,
            "driver": "ALO",
            "from_position": 2,
            "to_position": 1,
            "positions_gained": 1,
            "positions_lost": 0,
        },
        {
            "lap": 2,
            "driver": "VER",
            "from_position": 1,
            "to_position": 2,
            "positions_gained": 0,
            "positions_lost": 1,
        },
    ]


def test_race_overtakes_estimates_positions_when_needed(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])
    results = pd.DataFrame(
        [
            {"Abbreviation": "VER", "GridPosition": 1},
            {"Abbreviation": "ALO", "GridPosition": 2},
        ]
    )
    laps = pd.DataFrame(
        [
            {"Driver": "VER", "LapNumber": 1, "LapTime": timedelta(seconds=90)},
            {"Driver": "ALO", "LapNumber": 1, "LapTime": timedelta(seconds=91)},
            {"Driver": "VER", "LapNumber": 2, "LapTime": timedelta(seconds=93)},
            {"Driver": "ALO", "LapNumber": 2, "LapTime": timedelta(seconds=90)},
        ]
    )

    class FakeSession:
        def __init__(self) -> None:
            self.results = results
            self.laps = laps

        def load(self, **kwargs) -> None:
            pass

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: FakeSession(),
    )

    response = client.get("/races/2023/1/overtakes")

    assert response.status_code == 200
    data = response.json()
    assert data["position_source"] == "lap_time_estimate"
    assert data["overtakes"] == [
        {
            "lap": 2,
            "driver": "ALO",
            "from_position": 2,
            "to_position": 1,
            "positions_gained": 1,
            "positions_lost": 0,
        },
        {
            "lap": 2,
            "driver": "VER",
            "from_position": 1,
            "to_position": 2,
            "positions_gained": 0,
            "positions_lost": 1,
        },
    ]
    assert any("estimated" in warning for warning in data["warnings"])


def test_race_overtakes_returns_warning_when_laps_are_missing(monkeypatch) -> None:
    schedule = pd.DataFrame([{"RoundNumber": 1, "EventName": "Bahrain Grand Prix"}])

    class IncompleteSession:
        results = pd.DataFrame()

        def load(self, **kwargs) -> None:
            pass

        @property
        def laps(self):
            raise DataNotLoadedError("Lap data is unavailable")

    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_event_schedule",
        lambda *args, **kwargs: schedule,
    )
    monkeypatch.setattr(
        fastf1_service.fastf1,
        "get_session",
        lambda *args: IncompleteSession(),
    )

    response = client.get("/races/2023/1/overtakes")

    assert response.status_code == 200
    assert response.json()["position_source"] == "unavailable"
    assert response.json()["overtakes"] == []
    assert response.json()["warnings"] == [
        "Lap and position data is unavailable for this race."
    ]
