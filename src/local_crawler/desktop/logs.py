"""Small rotating event logs with final-format secret redaction."""
from __future__ import annotations

from dataclasses import fields
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sys
import time


class Redactor:
    def __init__(self, values=()):
        self.values = set(value for value in values if isinstance(value, str) and value)

    def add(self, value: str):
        if value:
            self.values.add(value)

    def clean(self, text: str) -> str:
        for value in sorted(self.values, key=len, reverse=True):
            text = text.replace(value, "[redacted]")
        text = re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)\S+", r"\1[redacted]", text)
        return re.sub(r"(?i)([?&](?:b|key|token|api_key|apikey|access_token)=)[^&\s]+",
                      r"\1[redacted]", text)

    def contains_secret(self, text: str) -> bool:
        return any(value in text for value in self.values)


class _Formatter(logging.Formatter):
    def __init__(self, redactor):
        super().__init__("%(asctime)s %(levelname)s %(message)s")
        self.redactor = redactor

    def format(self, record):
        # Exception text is formatted before redaction, too.
        return self.redactor.clean(super().format(record))


class _Rotator(RotatingFileHandler):
    """Close between writes so simultaneous launcher clients can rotate on Windows."""
    def emit(self, record):
        from .instance_lock import InstanceLock
        lock = InstanceLock(Path(self.baseFilename).parent / ".rotation")
        acquired = False
        try:
            deadline = time.monotonic() + 0.3
            while not (acquired := lock.acquire()):
                if time.monotonic() >= deadline:
                    self.failed = True
                    return
                time.sleep(0.01)
            # RotatingFileHandler otherwise catches errors and may print an
            # unredacted LogRecord to stderr through logging.handleError.
            if self.shouldRollover(record):
                self.doRollover()
            logging.FileHandler.emit(self, record)
        except Exception:
            self.failed = True
        finally:
            if self.stream:
                self.stream.close()
                self.stream = None
            if acquired:
                lock.release()

    def handleError(self, record):
        self.failed = True


class _Stream:
    encoding = "utf-8"

    def __init__(self, logger, level):
        self.logger, self.level, self.buffer = logger, level, ""

    def write(self, text):
        if not isinstance(text, str):
            text = str(text)
        self.buffer += text
        if len(self.buffer) > 8192:
            self.buffer = "[long console output suppressed]\n"
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if line.strip():
                self.logger.log(self.level, line)
        return len(text)

    def flush(self):
        if self.buffer.strip():
            self.logger.log(self.level, self.buffer)
        self.buffer = ""

    def isatty(self):
        return False


def configure_logging(folder: Path, settings, *, role="host", redactor=None,
                      redirect_stdout=False, redirect_stderr=False):
    folder.mkdir(parents=True, exist_ok=True)
    values = [getattr(settings, f.name) for f in fields(settings)
              if any(part in f.name for part in ("api_key", "bearer_token", "contact_email"))]
    redactor = redactor or Redactor(values)
    logger = logging.getLogger("local_crawler.desktop")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    if role not in {"host", "launcher"}:
        raise ValueError("Invalid desktop log role")
    handler = _Rotator(folder / (role + ".log"), maxBytes=1024 * 1024,
                       backupCount=3, encoding="utf-8", delay=True)
    handler.setFormatter(_Formatter(redactor))
    logger.addHandler(handler)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore"):
        other = logging.getLogger(name)
        other.handlers = [handler]
        other.propagate = False
        other.setLevel(logging.WARNING)
    if sys.stdout is None or redirect_stdout:
        sys.stdout = _Stream(logger, logging.INFO)
    if sys.stderr is None or redirect_stderr:
        sys.stderr = _Stream(logger, logging.WARNING)
    return logger, redactor
