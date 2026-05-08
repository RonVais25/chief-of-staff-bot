"""Entry point: python -m assistant.main"""
from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from assistant.config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="ok", status=200)


async def run_health_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", settings.HEALTH_CHECK_PORT)
    await site.start()
    logger.info("Health check listening on :%s/health", settings.HEALTH_CHECK_PORT)
    return runner


async def main() -> None:
    from assistant.storage.db import init_db
    from assistant.telegram_bot import build_application

    await init_db()
    logger.info("Database initialised")

    health_runner = await run_health_server()

    app = build_application()
    logger.info("Starting Telegram bot…")

    try:
        await app.initialize()
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True)
        # Keep running until interrupted
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        await health_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
