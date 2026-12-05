"""LIVE (opt-in): real Jev calls. Run with  TA_RUN_LIVE=1 uv run --system-certs pytest -m live tests/live

Reads TYPESAFE_API_KEY from the environment or .env. Never prints, logs or asserts on the key.
Costs ~12 API calls per run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from specs.schemas import MAX_STATE_TOKENS
from tests.conftest import MAX_WIDTH_SNAPSHOT, TYPICAL_SNAPSHOT

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("TA_RUN_LIVE") != "1", reason="live Jev calls are opt-in (TA_RUN_LIVE=1)"),
]
ROOT = Path(__file__).resolve().parents[2]


def _api_key() -> str:
    key = os.environ.get("TYPESAFE_API_KEY", "")
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("TYPESAFE_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        pytest.skip("TYPESAFE_API_KEY not configured")
    return key


@pytest.fixture(scope="module")
def client():
    import truststore
    from typesafe_sdk import RetryPolicy, TypeSafeClient

    truststore.inject_into_ssl()
    with TypeSafeClient(api_key=_api_key(), model="jev-1.14.0", retry=RetryPolicy(max_retries=0, timeout=5.0)) as c:
        yield c


def _q():
    from typesafe_sdk import Choice
    return {"direction": Choice(instructions="Best position for the next 1 hour given the snapshot.",
                                criteria={"long": "expected upside move exceeds downside",
                                          "short": "expected downside move exceeds upside",
                                          "flat": "no clear edge; stay out"})}


def test_typical_snapshot_measures_within_360_tokens(client) -> None:
    base = client.system_one(state={"sess": "us"}, questions=_q()).usage.input_tokens
    used = client.system_one(state=TYPICAL_SNAPSHOT, questions=_q()).usage.input_tokens - base
    assert used <= MAX_STATE_TOKENS


def test_max_width_snapshot_really_exceeds_budget(client) -> None:
    """Confirms the serializer's rejection of max-width snapshots is necessary, not over-cautious."""
    base = client.system_one(state={"sess": "us"}, questions=_q()).usage.input_tokens
    used = client.system_one(state=MAX_WIDTH_SNAPSHOT, questions=_q()).usage.input_tokens - base
    assert used > MAX_STATE_TOKENS


def test_sampling_controls_are_still_rejected(client) -> None:
    """Re-verifies 02 §1.1 (no temperature / seed). If this starts passing, revisit ADR-0002."""
    from typesafe_sdk import TypeSafeAPIError
    with pytest.raises(TypeSafeAPIError):
        client.system_one(state={"sess": "us"}, questions=_q(), extra_body={"temperature": 0})


def test_pinned_model_is_served(client) -> None:
    r = client.system_one(state=TYPICAL_SNAPSHOT, questions=_q())
    assert r.model == "jev-1.14.0"
