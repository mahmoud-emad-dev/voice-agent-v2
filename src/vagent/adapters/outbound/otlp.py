"""Send turn records to a tracing backend over OTLP/HTTP (protobuf), without ever costing a turn.

`submit` only puts the record in a bounded queue; a background task sends batches. A full
queue or a failed send drops records and counts them (logged with the running total). No
retries: the turn ledger keeps every record, so a lost span is a gap in the viewer only.
"""

import asyncio
import contextlib

import httpx2
import structlog

from vagent.observability.measurement import TurnRecord
from vagent.observability.otel import export_request, turn_spans

logger = structlog.stdlib.get_logger("vagent.otel")


class TraceExporter:
    """Bounded, lossy, non-blocking export of turn records. One per process."""

    def __init__(
        self,
        endpoint: str,
        *,
        service: str,
        environment: str,
        authorization: str | None = None,
        content: bool = False,
        queue_size: int = 1000,
        batch_size: int = 64,
        timeout_s: float = 5.0,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._url = endpoint.rstrip("/") + "/v1/traces"
        self._service, self._environment, self._content = service, environment, content
        headers = {"Content-Type": "application/x-protobuf"}
        if authorization:
            headers["Authorization"] = authorization
        self._client = client or httpx2.AsyncClient(timeout=timeout_s)
        self._headers = headers
        self._queue: asyncio.Queue[TurnRecord] = asyncio.Queue(maxsize=queue_size)
        self._batch_size = batch_size
        self._task: asyncio.Task[None] | None = None
        self.sent = 0
        self.dropped = 0

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def submit(self, record: TurnRecord) -> None:
        """Never blocks and never raises: a full queue drops the record and counts it."""
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self._drop(1, "queue_full")

    async def _run(self) -> None:
        while True:
            batch = [await self._queue.get()]
            while len(batch) < self._batch_size and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            await self._send(batch)
            for _ in batch:
                self._queue.task_done()

    async def _send(self, batch: list[TurnRecord]) -> None:
        try:
            spans = [s for record in batch for s in turn_spans(record, content=self._content)]
            body = export_request(spans, service=self._service, environment=self._environment)
        except Exception:
            # A mapping bug must not stop the exporter task (every later record would then
            # be lost silently); it is logged with its traceback and the batch counted.
            logger.exception("trace export mapping failed")
            self._drop(len(batch), "mapping_error")
            return
        try:
            response = await self._client.post(self._url, content=body, headers=self._headers)
            response.raise_for_status()
        except httpx2.HTTPError as error:
            self._drop(len(batch), type(error).__name__)
            return
        except asyncio.CancelledError:
            self._drop(len(batch), "shutdown")
            raise
        self.sent += len(batch)

    def _drop(self, count: int, reason: str) -> None:
        self.dropped += count
        logger.warning(
            "trace export dropped", records=count, reason=reason, dropped_total=self.dropped
        )

    async def aclose(self, flush_timeout_s: float = 3.0) -> None:
        """Let the queue drain (for at most `flush_timeout_s`), then stop; what is left
        is counted as dropped."""
        if self._task:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._queue.join(), flush_timeout_s)
            self._task.cancel()
        left = self._queue.qsize()
        if left:
            self._drop(left, "shutdown")
        await self._client.aclose()
        logger.info("trace export stopped", sent=self.sent, dropped=self.dropped)
