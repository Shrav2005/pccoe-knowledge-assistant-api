"""Structured (JSON-line) logging with request IDs and secret redaction."""
from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import time

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_SECRET_RE = re.compile(r"(key=|api[_-]?key[\"':= ]+|password[\"':= ]+|AIza)[A-Za-z0-9_\-]{6,}", re.I)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        msg = _SECRET_RE.sub(lambda m: m.group(1) + "***", msg)
        data = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "rid": request_id_var.get(),
            "msg": msg,
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)[-2000:]
        for key in ("extra_data",):
            if hasattr(record, key):
                data["data"] = getattr(record, key)
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if getattr(root, "_pccoe_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.setLevel(level)
    for noisy in ("pypdf", "httpx", "urllib3", "fontTools", "PIL", "onnxruntime", "RapidOCR", "huggingface_hub", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._pccoe_configured = True  # type: ignore[attr-defined]
