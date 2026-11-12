"""JSON logging with structlog for application and library loggers alike.

structlog loggers hand their event to the stdlib root handler, and one ProcessorFormatter
renders every record there: ours and foreign ones (uvicorn, later SDKs). All enrichment
runs in that formatter, inside the emitting call, so context bound with
`structlog.contextvars` (request_id now, turn and session ids later) is on every line.
"""

import logging
import sys
import uuid

import structlog
from structlog.typing import EventDict, WrappedLogger

from vagent.config import Settings


def configure_logging(settings: Settings) -> str:
    """Send all logs as JSON lines to stderr and return the new process run id."""
    run_id = uuid.uuid4().hex[:12]
    static = {
        "service": settings.runtime.service_name,
        "environment": settings.runtime.environment,
        "run_id": run_id,
    }

    def add_static_fields(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict.update(static)
        return event_dict

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.contextvars.merge_contextvars,
                structlog.stdlib.add_log_level,
                structlog.stdlib.add_logger_name,
                structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
                add_static_fields,
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(ensure_ascii=False),
            ]
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.observability.log_level)

    structlog.configure(
        processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # uvicorn installs its own handlers; send its server logs through ours instead.
    # Its access log is dropped because the request middleware writes a richer one.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # The HTTP library logs every request at INFO with its full URL, query included: the
    # shop's OAuth parameters and an order's key and billing email ride in queries. Our own
    # request logs name the path template only, so the library's are kept to warnings.
    for name in ("httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return run_id
