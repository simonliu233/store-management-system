"""Independent timer loops for report generation and local model inference."""
import asyncio
import logging
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy.exc import SQLAlchemyError

from .closing import available_stores, close_store
from .closing_ai import LocalAnalysis, analyse_next
from .db import now, transaction

LOG = logging.getLogger(__name__)


def close_due(app, instant=None):
    if instant is None:
        with transaction(app) as db:
            instant = now(db)
    total = 0
    for store in available_stores(app):
        try:
            total += close_store(app, store, instant)
        except (SQLAlchemyError, ZoneInfoNotFoundError) as exc:
            LOG.warning("A store's closing report could not be generated (%s). It will retry.", type(exc).__name__)
    return total


async def poll(stop, callback, interval):
    while not stop.is_set():
        try:
            await asyncio.to_thread(callback)
        except (SQLAlchemyError, ValueError, RuntimeError):
            LOG.warning("An operating report task could not run. It will retry.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


@asynccontextmanager
async def report_jobs(app):
    stop = asyncio.Event()
    tasks = [asyncio.create_task(poll(stop, lambda: close_due(app), 5))]
    try:
        model = LocalAnalysis.from_env()
    except ValueError:
        LOG.warning("The local analysis service address is invalid.")
    else:
        if model.model:
            tasks.append(asyncio.create_task(poll(stop, lambda: analyse_next(app, model), 5)))
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks)
