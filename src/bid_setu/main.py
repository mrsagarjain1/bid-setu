"""ASGI entrypoint for `uvicorn bid_setu.main:app`."""

from bid_setu.app import create_app

app = create_app()
