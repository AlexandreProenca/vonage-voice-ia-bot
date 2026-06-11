from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import QueueHandler, QueueListener
from queue import SimpleQueue
from typing import Optional

call_id_var: ContextVar[str] = ContextVar("call_id", default="-")

_listener: Optional[QueueListener] = None


def bind_call_id(call_id: Optional[str]) -> None:
    """Attach a call correlation id to every log line in the current task."""
    call_id_var.set(call_id or "-")


class CallContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.call_id = call_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "call_id": getattr(record, "call_id", "-"),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str, log_format: str = "text") -> None:
    """Configure root logging with non-blocking handlers.

    Records are pushed to an in-memory queue and written to stdout by a
    dedicated thread, so a slow stdout pipe never stalls the event loop. The
    call_id filter runs on the producing task, where the contextvar is set.
    """
    global _listener

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    if _listener is not None:
        return

    stream_handler = logging.StreamHandler(sys.stdout)
    if log_format.lower() == "json":
        stream_handler.setFormatter(JsonFormatter())
    else:
        stream_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(call_id)s] %(message)s")
        )

    log_queue: SimpleQueue = SimpleQueue()
    queue_handler = QueueHandler(log_queue)
    queue_handler.addFilter(CallContextFilter())
    root.handlers = [queue_handler]

    _listener = QueueListener(log_queue, stream_handler, respect_handler_level=True)
    _listener.start()
