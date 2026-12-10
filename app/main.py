"""Entrypoint: run every configured bot and the dashboard in one asyncio loop."""
import asyncio
import logging

import uvicorn

from . import config
from .manager import BotManager
from .web import create_app

log = logging.getLogger("larpbot")


async def main() -> None:
    logging.basicConfig(level=config.LOG_LEVEL,
                        format="%(asctime)s %(levelname)-7s %(bot)s%(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(config.BotNameFilter())
    manager = BotManager(config.DATA_DIR)
    if not config.DASHBOARD_PASSWORD:
        log.warning("DASHBOARD_PASSWORD is not set. Anyone who can reach the dashboard can see and "
                    "control your bots. Set it in .env.")
    app = create_app(manager)
    server = uvicorn.Server(uvicorn.Config(app, host=config.DASHBOARD_HOST,
                                           port=config.DASHBOARD_PORT, log_level="warning"))
    log.info("LarpBot dashboard on http://%s:%s with %d bot(s) (data in %s)", config.DASHBOARD_HOST,
             config.DASHBOARD_PORT, len(manager.bots), config.DATA_DIR)
    await manager.start_all()
    try:
        await server.serve()  # returns on SIGINT / SIGTERM
    finally:
        await manager.stop_all()


if __name__ == "__main__":
    asyncio.run(main())
