"""uvicorn entry point: ``uvicorn consumer_adapter.main:app``."""

from __future__ import annotations

import logging

from .app import create_app

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)  # NOSONAR(S4792) service log format, no secrets
app = create_app()
