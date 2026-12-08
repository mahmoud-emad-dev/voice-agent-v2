"""A shop's published JSON files (such as `/data/vs/index.json`, `/data/p/<sku>.json`)."""

import asyncio
import json
from typing import Any

import httpx2

MAX_BYTES = 256_000
TIMEOUT_S = 1.5


class StorefrontData:
    """Best-effort reads: a slow, missing, oversized or malformed file is None (unknown)."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/") + "/"

    async def json(self, path: str) -> Any:
        try:
            async with (
                asyncio.timeout(TIMEOUT_S),
                httpx2.AsyncClient(base_url=self._base_url) as client,
                client.stream("GET", path) as response,
            ):
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        return None
            return json.loads(body)
        except TimeoutError, httpx2.HTTPError, ValueError:
            return None
