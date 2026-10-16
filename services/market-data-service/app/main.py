import asyncio
import logging
import time

from trading_shared.config import get_settings
from trading_shared.db.session import init_db
from trading_shared.service_factory import create_service_app, register_ready_health

from app.api.routes.market import router as market_router
from app.engine.stream_manager import StreamManager, StreamStartError

logger = logging.getLogger(__name__)
settings = get_settings()

app = create_service_app("market-data-service", "Live and historical market data for NSE/BSE")
register_ready_health(app, "market-data-service", redis_required=True)
app.include_router(market_router)


def wait_for_db(retries: int = 20, delay_seconds: int = 2) -> None:
    for attempt in range(1, retries + 1):
        try:
            init_db()
            return
        except Exception:
            if attempt == retries:
                raise
            time.sleep(delay_seconds)


@app.on_event("startup")
async def on_startup() -> None:
    wait_for_db()
    asyncio.create_task(_auto_start_stream())


async def _auto_start_stream() -> None:
    """Reconnect market stream only when the user left it ON (desired=true).

    Default is OFF — Live Market Engine is opt-in from the Overview toggle.
    Also restarts when active broker changes or FO strike window drifts.
    """
    await asyncio.sleep(5)
    manager = StreamManager.get()
    while True:
        try:
            if not manager.is_desired():
                status = manager.status()
                if status.get("connected"):
                    await manager.stop()
                    # stop() clears desired — restore OFF explicitly
                    manager.set_desired(False)
            else:
                from trading_shared.market.scrip_master import REDIS_STREAM_RESTART_KEY

                peek_restart = manager.redis_raw.get(REDIS_STREAM_RESTART_KEY) in (
                    "1",
                    "true",
                    "yes",
                )
                restart = peek_restart or manager.needs_broker_restart()
                connected = manager.status().get("connected")
                if restart or not connected:
                    status = await manager.start()
                    logger.info(
                        "Market stream reconnect: connected=%s ticks=%s broker=%s restart=%s",
                        status.get("connected"),
                        status.get("ticks_received"),
                        status.get("broker"),
                        restart,
                    )
        except StreamStartError as exc:
            logger.warning("Market stream not started: %s", exc)
        except Exception:
            logger.exception("Failed to manage market stream")
        await asyncio.sleep(15)
