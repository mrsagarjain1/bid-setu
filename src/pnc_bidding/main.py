"""ASGI entrypoint for `uvicorn pnc_bidding.main:app`."""

from pnc_bidding.app import create_app

app = create_app()
