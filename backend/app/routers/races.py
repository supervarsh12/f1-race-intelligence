import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from threading import BoundedSemaphore
from typing import TypeVar

from fastapi import APIRouter, HTTPException, Path, Query

from app.services.fastf1_service import (
    FastF1DataError,
    RaceNotFoundError,
    get_race_comparison,
    get_race_drivers,
    get_race_overtakes,
    get_race_qualifying,
    get_race_results,
    get_race_summary,
    get_race_strategy,
    get_race_weather,
    get_race_tyres,
    list_races,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/races", tags=["races"])
LOAD_TIMEOUT_SECONDS = 120
MAX_CONCURRENT_LOADS = 2
_LOAD_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_LOADS)
_LOAD_SLOTS = BoundedSemaphore(MAX_CONCURRENT_LOADS)

T = TypeVar("T")


async def _run_loader(loader: Callable[..., T], *args: object) -> T:
    load_slots = _LOAD_SLOTS
    if not load_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="FastF1 is handling the maximum number of data loads; try again shortly.",
        )

    try:
        future = _LOAD_EXECUTOR.submit(loader, *args)
    except RuntimeError as exc:
        load_slots.release()
        logger.exception("FastF1 worker pool is unavailable")
        raise HTTPException(
            status_code=503,
            detail="FastF1 data loading is temporarily unavailable; try again shortly.",
        ) from exc
    future.add_done_callback(lambda _, slots=load_slots: slots.release())

    try:
        return await asyncio.wait_for(
            asyncio.shield(asyncio.wrap_future(future)),
            timeout=LOAD_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        logger.warning("FastF1 data load timed out after %s seconds", LOAD_TIMEOUT_SECONDS)
        raise HTTPException(
            status_code=504,
            detail=f"FastF1 data load exceeded {LOAD_TIMEOUT_SECONDS} seconds; try again later.",
        ) from exc
    except RaceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FastF1DataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/{year}")
async def get_races(year: int = Path(..., ge=2018, le=2100)):
    return await _run_loader(list_races, year)


@router.get("/{year}/{round_number}/summary")
async def get_race(year: int = Path(..., ge=2018, le=2100), round_number: int = Path(..., ge=1)):
    return await _run_loader(get_race_summary, year, round_number)


@router.get("/{year}/{round_number}/drivers")
async def race_drivers(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_drivers, year, round_number)


@router.get("/{year}/{round_number}/results")
async def race_results(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_results, year, round_number)


@router.get("/{year}/{round_number}/qualifying")
async def race_qualifying(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_qualifying, year, round_number)


@router.get("/{year}/{round_number}/weather")
async def race_weather(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_weather, year, round_number)


@router.get("/{year}/{round_number}/tyres")
async def race_tyres(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_tyres, year, round_number)


@router.get("/{year}/{round_number}/overtakes")
async def race_overtakes(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_overtakes, year, round_number)


@router.get("/{year}/{round_number}/compare")
async def compare_race(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
    driver1: str = Query(..., min_length=2, max_length=3),
    driver2: str = Query(..., min_length=2, max_length=3),
):
    if driver1.strip().upper() == driver2.strip().upper():
        raise HTTPException(status_code=422, detail="Choose two different drivers to compare.")
    return await _run_loader(
        get_race_comparison,
        year,
        round_number,
        driver1,
        driver2,
    )


@router.get("/{year}/{round_number}/strategy")
async def race_strategy(
    year: int = Path(..., ge=2018, le=2100),
    round_number: int = Path(..., ge=1),
):
    return await _run_loader(get_race_strategy, year, round_number)
