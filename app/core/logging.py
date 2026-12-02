from __future__ import annotations

import logging


def configure_logging(level: str = "INFO") -> None:
    """Set up application logging.

    Handlers are only installed when the process has none yet (``basicConfig`` without ``force``): uvicorn
    configures just its own loggers, so under ``python -m app`` / uvicorn this installs the console handler,
    while a host that already configured logging (a test runner, another application embedding this one)
    keeps its handlers.
    """
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(level=numeric_level, format="%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
    logging.getLogger().setLevel(numeric_level)
    # Keep the HTTP client / driver chatter out of the application log.
    for noisy in ("httpx", "httpcore", "aiormq", "aio_pika", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
