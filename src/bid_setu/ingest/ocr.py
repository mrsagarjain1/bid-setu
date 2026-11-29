"""Reads scanned pages with Tesseract, run as a subprocess so the event loop is never blocked."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

_WINDOWS_DEFAULTS = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)


class OcrError(Exception):
    """Tesseract failed on a page."""


def find_tesseract(configured: str | None = None) -> str | None:
    """Path of the Tesseract program: the configured one, the PATH entry or a default install."""
    if configured and configured.strip():
        candidate = configured.strip()
        return shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
    found = shutil.which("tesseract")
    if found:
        return found
    if os.name == "nt":
        for path in _WINDOWS_DEFAULTS:
            if Path(path).is_file():
                return path
    return None


def _exec_blocking(
    args: list[str], data: bytes | None, env: dict[str, str], timeout: float
) -> tuple[int, bytes, bytes]:
    try:
        done = subprocess.run(  # noqa: S603 - arguments are built here, never from user input
            args,
            input=data,
            capture_output=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError(f"Tesseract did not finish within {timeout:g} s") from exc
    return done.returncode, done.stdout, done.stderr


class TesseractOcr:
    """Runs Tesseract on page images, a few at a time."""

    def __init__(
        self,
        *,
        command: str | None = None,
        language: str = "eng",
        dpi: int = 300,
        timeout_seconds: float = 120.0,
        concurrency: int = 2,
    ) -> None:
        self._command = find_tesseract(command)
        self._language = language
        self._dpi = dpi
        self._timeout = timeout_seconds
        self._slots = asyncio.Semaphore(concurrency)
        self._stdin_works: bool | None = None

    @property
    def available(self) -> bool:
        return self._command is not None

    async def recognize(self, png: bytes) -> str:
        """Text of one page image. Raises OcrError when Tesseract fails."""
        if self._command is None:
            raise OcrError("Tesseract is not installed or not found.")
        async with self._slots:
            if self._stdin_works is not False:
                try:
                    text = await self._run_stdin(png)
                except OcrError as exc:
                    if self._stdin_works is None:
                        logger.info("Tesseract could not read from stdin (%s); using a file", exc)
                        self._stdin_works = False
                    else:
                        raise
                else:
                    self._stdin_works = True
                    return text
            return await self._run_file(png)

    def _args(self, source: str) -> list[str]:
        assert self._command is not None
        return [
            self._command,
            source,
            "stdout",
            "-l",
            self._language,
            "--psm",
            "3",
            "--dpi",
            str(self._dpi),
        ]

    async def _exec(self, args: list[str], data: bytes | None) -> tuple[int, bytes, bytes]:
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}  # one thread each, so parallel pages share
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except NotImplementedError:
            # An event loop that cannot start processes (uvicorn with --reload on Windows).
            return await asyncio.to_thread(_exec_blocking, args, data, env, self._timeout)
        try:
            out, err = await asyncio.wait_for(process.communicate(data), timeout=self._timeout)
        except TimeoutError:
            await self._stop(process)
            raise OcrError(f"Tesseract did not finish within {self._timeout:g} s") from None
        except BaseException:
            await self._stop(process)
            raise
        return process.returncode or 0, out, err

    @staticmethod
    async def _stop(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    @staticmethod
    def _decode(code: int, out: bytes, err: bytes) -> str:
        if code != 0:
            detail = err.decode("utf-8", "replace").strip().splitlines()
            raise OcrError(f"Tesseract exited with code {code}: {detail[-1] if detail else ''}")
        return out.decode("utf-8", "replace")

    async def _run_stdin(self, png: bytes) -> str:
        code, out, err = await self._exec(self._args("stdin"), png)
        return self._decode(code, out, err)

    async def _run_file(self, png: bytes) -> str:
        handle, name = await asyncio.to_thread(tempfile.mkstemp, ".png", "bid_setu_ocr_")
        path = Path(name)
        try:
            await asyncio.to_thread(self._write_and_close, handle, png)
            code, out, err = await self._exec(self._args(str(path)), None)
            return self._decode(code, out, err)
        finally:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    @staticmethod
    def _write_and_close(handle: int, data: bytes) -> None:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
