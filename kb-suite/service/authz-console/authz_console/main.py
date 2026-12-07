"""ASGI entry point for uvicorn."""

from .app import create_app

app = create_app()
