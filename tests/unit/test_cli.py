"""Command line behaviour that needs no database."""

from __future__ import annotations

import sys

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from bid_setu import cli


def test_ingest_needs_to_be_told_which_tenders(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["bid-setu-ingest"])
    with pytest.raises(SystemExit) as raised:
        cli.run_ingest()
    assert raised.value.code == 2
    assert "--tender-id, --limit N or --all" in capsys.readouterr().err


def test_ingest_help_lists_every_option(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["bid-setu-ingest", "--help"])
    with pytest.raises(SystemExit) as raised:
        cli.run_ingest()
    assert raised.value.code == 0
    text = capsys.readouterr().out
    for option in ("--tender-id", "--limit", "--all", "--force", "--no-brief", "--wait-index"):
        assert option in text


def test_scrape_help_has_the_new_ingest_options(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["bid-setu-scrape", "--help"])
    with pytest.raises(SystemExit):
        cli.run_scrape()
    text = capsys.readouterr().out
    assert "--ingest" in text and "--ingest-limit" in text and "--no-brief" in text


def test_a_database_that_cannot_be_reached_gives_a_plain_message(capsys):
    async def broken() -> int:
        raise ServerSelectionTimeoutError("SSL handshake failed: TLSV1_ALERT_INTERNAL_ERROR")

    assert cli._run(broken()) == 3
    err = capsys.readouterr().err
    assert "Network Access" in err and "TLSV1_ALERT_INTERNAL_ERROR" in err
    assert "Traceback" not in err


def test_other_errors_are_not_hidden():
    async def broken() -> int:
        raise ValueError("a real bug")

    with pytest.raises(ValueError):
        cli._run(broken())
