"""ASGI entrypoint for authz-admin."""

from .app import create_app

app = create_app()
