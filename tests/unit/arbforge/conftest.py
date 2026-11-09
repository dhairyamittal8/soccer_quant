from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from soccer_quant.data.providers.http import HttpResponse

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "arbforge" / "odds_api"


def load_fixture(name: str) -> list[dict[str, Any]]:
    data = json.loads((FIXTURES / name).read_text())
    assert isinstance(data, list)
    return data


@dataclass
class FakeHttp:
    """Scripted `HttpClient`. Each call pops the next (status, body, remaining)."""

    script: list[tuple[int, Any, int | None]]
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        params = dict(params or {})
        self.calls.append((url, params))
        self.headers.append(dict(headers or {}))
        status, body, remaining = self.script.pop(0)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        hdrs = {"x-requests-used": "10", "x-requests-last": "2"}
        if remaining is not None:
            hdrs["x-requests-remaining"] = str(remaining)
        return HttpResponse(
            status_code=status,
            content=content,
            headers=hdrs,
            url=f"{url}?{urlencode(params)}",
        )


@pytest.fixture
def odds_payload() -> list[dict[str, Any]]:
    return load_fixture("odds_soccer_epl.json")


@pytest.fixture
def scores_payload() -> list[dict[str, Any]]:
    return load_fixture("scores_soccer_epl.json")
