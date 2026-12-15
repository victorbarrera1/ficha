"""A recording HTTP client for provider tests. No network is used."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit


class FakeHttp:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, bytes]] = {}
        self.calls: list[dict] = []

    def reply(self, method: str, url: str, status: int, data) -> None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.routes[(method, url)] = (status, body)

    def __call__(self, method, url, headers, body):
        parts = urlsplit(url)
        bare = f"{parts.scheme}://{parts.netloc}{parts.path}"
        self.calls.append(
            {
                "method": method,
                "url": bare,
                "query": parse_qs(parts.query),
                "headers": dict(headers),
                "body": body,
            }
        )
        try:
            return self.routes[(method, bare)]
        except KeyError:
            raise AssertionError(f"unexpected request {method} {bare}") from None

    @property
    def last(self) -> dict:
        return self.calls[-1]
