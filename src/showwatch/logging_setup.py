"""Structured JSON logging (file) + readable console logging, with redaction."""
from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from datetime import datetime
from typing import Any

import structlog

from . import paths
from .redact import structlog_processor

_configured = False


def _redact_processor(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    res: MutableMapping[str, Any] = structlog_processor(_logger, _method, dict(event_dict))
    return res


def setup_logging(verbose: bool = False) -> None:
    global _configured
    if _configured:
        return
    paths.ensure_dirs()
    logfile = paths.LOG_DIR / f"showwatch-{datetime.now():%Y%m%d}.jsonl"

    level = logging.DEBUG if verbose else logging.INFO
    file_handler = logging.FileHandler(logfile, encoding="utf-8")
    file_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(processor=structlog.processors.JSONRenderer())
    )
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(
        structlog.stdlib.ProcessorFormatter(processor=structlog.dev.ConsoleRenderer(colors=False))
    )
    root = logging.getLogger()
    root.handlers[:] = [file_handler, console]
    root.setLevel(level)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_processor,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    _configured = True


def get_logger(name: str = "showwatch") -> Any:
    return structlog.get_logger(name)
