"""Embedding adapters: the Gemini API, and any OpenAI-compatible `/embeddings` endpoint.

The OpenAI-compatible adapter serves both hosted routers (several providers' models behind
one API) and local embedding servers, which speak the same protocol; the model then runs in
its own process, outside the agent's memory.

Each adapter owns its provider's way of telling queries from documents:
- Gemini embedding 2 takes text prefixes ("task: search result | query: ..."); embedding-001
  takes a `taskType`. Both accept `outputDimensionality` (smaller vectors, Matryoshka-style).
- OpenAI-compatible routers pass `input_type` ("query" / "document") to models that use it,
  and `dimensions` to models that can shorten their vectors; others get a text prefix.
Vectors are returned unit length (re-normalized when a provider does not), so a dot product
is a cosine similarity. Large inputs are sent in batches; no call is retried here.
"""

import asyncio
import math
import re
import time
from collections import deque
from collections.abc import Sequence
from typing import Any

import httpx2

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import EmbeddingInfo, Embeddings, EmbedTask, ModelError

_DETAIL = 300


def _unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return vector if norm == 0 or abs(norm - 1) < 1e-4 else [x / norm for x in vector]


async def _post(client: httpx2.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        response = await client.post(path, json=body)
    except httpx2.TimeoutException as error:
        raise ModelError("timeout", type(error).__name__) from error
    except httpx2.TransportError as error:
        raise ModelError("unavailable", type(error).__name__) from error
    if response.status_code != 200:
        raise ModelError(
            error_kind_for_status(response.status_code),
            response.text[:_DETAIL],
            status=response.status_code,
            retry_after_s=_retry_after(response),
        )
    try:
        data: dict[str, Any] = response.json()
    except ValueError as error:
        raise ModelError("malformed", "response is not JSON") from error
    return data


def _retry_after(response: httpx2.Response) -> float | None:
    """The wait a rate-limited provider asks for: the Retry-After header (seconds), or
    Gemini's RetryInfo in the error body ("retryDelay": "23s")."""
    header = response.headers.get("retry-after", "")
    if header.replace(".", "", 1).isdigit():
        return float(header)
    if m := _RETRY_DELAY.search(response.text):
        return float(m[1])
    return None


_RETRY_DELAY = re.compile(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"')


class _Pacer:
    """At most `per_minute` texts in any 60 s window: waits (never retries) so a free-tier
    quota counted per text is not exceeded. The time waited is kept for the reports."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self.waited_s = 0.0
        self._sent: deque[tuple[float, int]] = deque()

    async def take(self, n: int) -> None:
        while True:
            now = time.monotonic()
            while self._sent and now - self._sent[0][0] >= 60:
                self._sent.popleft()
            if sum(k for _, k in self._sent) + n <= self.per_minute or not self._sent:
                self._sent.append((now, n))
                return
            pause = 60 - (now - self._sent[0][0]) + 0.05
            self.waited_s += pause
            await asyncio.sleep(pause)


class GeminiEmbeddings:
    BATCH = 100  # the API's limit on requests per batchEmbedContents call

    def __init__(
        self,
        *,
        model_id: str,
        dims: int,
        base_url: str,
        api_key: str,
        timeout_s: float,
        query_prefix: str = "",
        document_prefix: str = "",
        task_types: bool = False,
        price_per_m: float = 0.0,
        texts_per_minute: int | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.info = EmbeddingInfo("gemini", model_id, dims, price_per_m)
        # The free tier counts every text of a batch as one request (100 a minute per model).
        self.pacer = _Pacer(texts_per_minute) if texts_per_minute else None
        self._batch = min(self.BATCH, texts_per_minute or self.BATCH)
        self._prefix = {"query": query_prefix, "document": document_prefix}
        self._task_types = task_types
        # The key goes only into this header; it is never logged or returned.
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"x-goog-api-key": api_key},
            timeout=timeout_s,
            transport=transport,
        )

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        vectors: list[list[float]] = []
        tokens = 0
        for start in range(0, len(texts), self._batch):
            requests = [self._request(t, task) for t in texts[start : start + self._batch]]
            if self.pacer:
                await self.pacer.take(len(requests))
            data = await _post(
                self._client,
                f"/models/{self.info.model_id}:batchEmbedContents",
                {"requests": requests},
            )
            try:
                vectors += [_unit(e["values"]) for e in data["embeddings"]]
            except (KeyError, TypeError) as error:
                raise ModelError("malformed", "no embeddings in the response") from error
            tokens += data.get("usageMetadata", {}).get("promptTokenCount", 0)
        _check(vectors, texts, self.info.dims)
        return Embeddings(vectors, tokens or None)

    def _request(self, text: str, task: EmbedTask) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": f"models/{self.info.model_id}",
            "content": {"parts": [{"text": self._prefix[task] + text}]},
            "outputDimensionality": self.info.dims,
        }
        if self._task_types:
            request["taskType"] = "RETRIEVAL_QUERY" if task == "query" else "RETRIEVAL_DOCUMENT"
        return request

    async def aclose(self) -> None:
        await self._client.aclose()


class OpenAICompatibleEmbeddings:
    BATCH = 64

    def __init__(
        self,
        *,
        route: str,
        model_id: str,
        dims: int,
        base_url: str,
        api_key: str | None,
        timeout_s: float,
        send_dimensions: bool = False,
        input_types: bool = False,
        query_prefix: str = "",
        document_prefix: str = "",
        price_per_m: float = 0.0,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.info = EmbeddingInfo(route, model_id, dims, price_per_m)
        self._send_dimensions = send_dimensions
        self._input_types = input_types
        self._prefix = {"query": query_prefix, "document": document_prefix}
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s, transport=transport
        )
        self.cost_usd = 0.0  # what the provider billed, when it reports it (routers do)

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        vectors: list[list[float]] = []
        tokens = 0
        for start in range(0, len(texts), self.BATCH):
            body: dict[str, Any] = {
                "model": self.info.model_id,
                "input": [self._prefix[task] + t for t in texts[start : start + self.BATCH]],
            }
            if self._send_dimensions:
                body["dimensions"] = self.info.dims
            if self._input_types:
                body["input_type"] = task
            data = await _post(self._client, "/embeddings", body)
            try:
                rows = sorted(data["data"], key=lambda r: r["index"])
                vectors += [_unit(r["embedding"]) for r in rows]
            except (KeyError, TypeError) as error:
                raise ModelError("malformed", "no embeddings in the response") from error
            usage = data.get("usage") or {}
            tokens += usage.get("prompt_tokens") or usage.get("total_tokens") or 0
            self.cost_usd += float(usage.get("cost") or 0)
        _check(vectors, texts, self.info.dims)
        return Embeddings(vectors, tokens or None)

    async def aclose(self) -> None:
        await self._client.aclose()


def _check(vectors: list[list[float]], texts: Sequence[str], dims: int) -> None:
    if len(vectors) != len(texts):
        raise ModelError("malformed", f"{len(vectors)} vectors for {len(texts)} texts")
    if vectors and len(vectors[0]) != dims:
        raise ModelError("malformed", f"vectors have {len(vectors[0])} dims, expected {dims}")


# What each known model needs to tell queries from documents (from its documentation), and
# its list price per million input tokens. A model not listed here gets no prefixes.
_G2_QUERY, _G2_DOC = "task: search result | query: ", "title: none | text: "
_E5_QUERY, _E5_DOC = "query: ", "passage: "
_QWEN_QUERY = "Instruct: Given a shopper's search query, retrieve matching products\nQuery: "
KNOWN_MODELS: dict[str, dict[str, Any]] = {
    "gemini-embedding-2": {"query_prefix": _G2_QUERY, "document_prefix": _G2_DOC,
                           "price_per_m": 0.20},
    "gemini-embedding-001": {"task_types": True, "price_per_m": 0.15},
    "mongodb/voyage-4-lite": {"input_types": True, "send_dimensions": True, "price_per_m": 0.02},
    "mongodb/voyage-4": {"input_types": True, "send_dimensions": True, "price_per_m": 0.06},
    "openai/text-embedding-3-small": {"send_dimensions": True, "price_per_m": 0.02},
    "openai/text-embedding-3-large": {"send_dimensions": True, "price_per_m": 0.13},
    "qwen/qwen3-embedding-8b": {"query_prefix": _QWEN_QUERY, "price_per_m": 0.01},
    "baai/bge-m3": {"price_per_m": 0.01},
    "BAAI/bge-m3": {},
    "intfloat/multilingual-e5-large": {"query_prefix": _E5_QUERY, "document_prefix": _E5_DOC},
}  # fmt: skip


def make_embedder(
    model: str,
    dims: int,
    *,
    base_url: str,
    api_key: str | None,
    timeout_s: float,
    texts_per_minute: int | None = None,
) -> GeminiEmbeddings | OpenAICompatibleEmbeddings:
    """`model` as `<route>/<model id>`: route "gemini" uses the Gemini API; any other route
    ("openrouter", "local"...) an OpenAI-compatible endpoint at `base_url`."""
    route, _, model_id = model.partition("/")
    quirks = dict(KNOWN_MODELS.get(model_id, {}))
    if route == "gemini":
        if not api_key:
            raise ValueError("the Gemini API needs a key")
        return GeminiEmbeddings(
            model_id=model_id,
            dims=dims,
            base_url=base_url,
            api_key=api_key,
            timeout_s=timeout_s,
            texts_per_minute=texts_per_minute,
            **quirks,
        )
    return OpenAICompatibleEmbeddings(
        route=route,
        model_id=model_id,
        dims=dims,
        base_url=base_url,
        api_key=api_key,
        timeout_s=timeout_s,
        **quirks,
    )
