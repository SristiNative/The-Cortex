# tests/test_option_order.py — Served options must not cue the answer.
#
# Position (display_order) and choice-id suffixes both told the learner which
# option was correct before they had judged it. These tests describe the
# contract the API has to meet: a stored per-attempt seed, a uniform position
# for the correct option, and ids that are neither telling nor stable.

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from core.security import create_access_token
from core.tenant import set_tenant_context
from db.session import async_session_factory, database_ready

ROOT = Path(__file__).resolve().parents[1]
PRACTICES = ROOT / "content" / "practices"
SCENARIOS = PRACTICES / "scenarios_v1_1.json"
TELLING_SUFFIXES = ("_incorrect", "_correct", "_controlled", "_wrong", "_right")
LONGEST_CORRECT_BASELINE = 23


def _walk_strings(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, str):
        found.append(node)
    elif isinstance(node, dict):
        for value in node.values():
            found.extend(_walk_strings(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk_strings(value))
    return found


def _telling(value: str) -> bool:
    return value.endswith(TELLING_SUFFIXES)


def _practice_strings() -> list[str]:
    found: list[str] = []
    for path in sorted(PRACTICES.glob("*.json")):
        found.extend(_walk_strings(json.loads(path.read_text(encoding="utf-8"))))
    return found


def _longest_correct_count() -> tuple[int, int]:
    document = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    longest = 0
    stages = 0
    for scenario in document["scenarios"]:
        for stage in scenario["stages"]:
            choices = list(stage.get("choices") or [])
            if not choices:
                continue
            stages += 1
            correct = [choice for choice in choices if choice.get("is_correct")]
            assert len(correct) == 1
            correct_len = len(str(correct[0]["label"]))
            distractors = [
                len(str(choice["label"])) for choice in choices if choice is not correct[0]
            ]
            if distractors and correct_len > max(distractors):
                longest += 1
    return longest, stages


def _chi_square_sf(statistic: float, df: int) -> float:
    """Survival function of the chi-square distribution, P(X > statistic).

    The lower regularized gamma is the series from Numerical Recipes. For the
    small degrees of freedom in a 4- or 5-option stage it converges well before
    the term limit, which keeps the uniformity test free of a scipy dependency.
    """
    if df < 1 or statistic < 0:
        raise ValueError("chi-square inputs must be non-negative")
    if statistic == 0:
        return 1.0
    shape = df / 2.0
    value = statistic / 2.0
    term = 1.0 / shape
    total = term
    for index in range(1, 500):
        term *= value / (shape + index)
        total += term
        if term < 1e-16 * total:
            break
    lower = total * math.exp(-value + shape * math.log(value) - math.lgamma(shape))
    return 1.0 - lower


def test_chi_square_helper_matches_the_one_percent_critical_value() -> None:
    """df=3 critical value at p=0.01 is about 11.345; the helper must agree."""
    survival = _chi_square_sf(11.344866730144373, 3)
    assert 0.009 < survival < 0.011


def test_practice_content_has_no_telling_choice_ids() -> None:
    telling = sorted({value for value in _practice_strings() if _telling(value)})
    assert telling == []


def test_longest_correct_stays_at_or_below_the_published_baseline() -> None:
    longest, stages = _longest_correct_count()
    assert stages == 50
    assert longest <= LONGEST_CORRECT_BASELINE


def test_shuffle_puts_the_correct_option_in_a_uniform_position(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_SHUFFLE_KEY", "unit-test-shuffle-key-not-a-secret")
    monkeypatch.setenv("CORTEX_ENVIRONMENT", "local")
    from core.agents.option_order import present_choices, reset_shuffle_key_cache

    reset_shuffle_key_cache()

    class _Choice:
        def __init__(self, choice_id: str, label: str) -> None:
            self.choice_id = choice_id
            self.label = label

    # Authored order puts the correct option first, which is the cue we remove.
    authored = (
        _Choice("correct", "right"),
        _Choice("d1", "one"),
        _Choice("d2", "two"),
        _Choice("d3", "three"),
    )
    counts = [0, 0, 0, 0]
    for index in range(1000):
        seed = f"attempt-{index:04d}"
        presented = present_choices(
            authored, stage="access_request", order_seed=seed, id_seed=seed
        )
        position = next(
            offset for offset, choice in enumerate(presented) if choice["label"] == "right"
        )
        counts[position] += 1
    expected = 250
    statistic = sum((count - expected) ** 2 / expected for count in counts)
    assert _chi_square_sf(statistic, 3) > 0.01


def test_served_ids_are_opaque_and_not_stable_predictors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_SHUFFLE_KEY", "unit-test-shuffle-key-not-a-secret")
    monkeypatch.setenv("CORTEX_ENVIRONMENT", "local")
    from core.agents.option_order import (
        opaque_choice_id,
        present_choices,
        reset_shuffle_key_cache,
        resolve_submitted,
    )

    reset_shuffle_key_cache()

    class _Choice:
        def __init__(self, choice_id: str, label: str) -> None:
            self.choice_id = choice_id
            self.label = label

    choices = (
        _Choice("triage_correct", "do the careful thing"),
        _Choice("triage_delay", "wait"),
    )
    first = present_choices(choices, stage="triage", order_seed="seed-a", id_seed="seed-a")
    second = present_choices(choices, stage="triage", order_seed="seed-b", id_seed="seed-b")
    replay = present_choices(choices, stage="triage", order_seed="seed-a", id_seed="seed-a")
    assert first == replay
    correct_ids = set()
    for presented in (first, second):
        for choice in presented:
            assert choice["id"].startswith("opt_")
            assert not _telling(choice["id"])
            assert "correct" not in choice["id"]
        correct = next(choice["id"] for choice in presented if choice["label"] == "do the careful thing")
        correct_ids.add(correct)
    assert len(correct_ids) == 2
    assert (
        resolve_submitted(first[0]["id"], choices, stage="triage", id_seed="seed-a")
        == next(choice.choice_id for choice in choices if choice.label == first[0]["label"])
    )
    # The canonical id is not itself a credential the client can submit.
    assert resolve_submitted("triage_correct", choices, stage="triage", id_seed="seed-a") is None
    assert opaque_choice_id(seed="seed-a", stage="triage", canonical_id="triage_correct") != (
        opaque_choice_id(seed="seed-b", stage="triage", canonical_id="triage_correct")
    )


def test_production_refuses_to_derive_ids_without_a_shuffle_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_ENVIRONMENT", "production")
    monkeypatch.delenv("CORTEX_SHUFFLE_KEY", raising=False)
    from core.agents.option_order import require_shuffle_key, reset_shuffle_key_cache

    reset_shuffle_key_cache()
    with pytest.raises(RuntimeError, match="CORTEX_SHUFFLE_KEY"):
        require_shuffle_key()


def test_dev_uses_an_ephemeral_key_and_does_not_read_jwt_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_ENVIRONMENT", "local")
    monkeypatch.delenv("CORTEX_SHUFFLE_KEY", raising=False)
    monkeypatch.setenv("JWT_SECRET", "jwt-secret-value-that-must-not-be-reused")
    from core.agents.option_order import reset_shuffle_key_cache, shuffle_key

    reset_shuffle_key_cache()
    first = shuffle_key()
    second = shuffle_key()
    assert first == second
    assert len(first) >= 32
    assert first != b"jwt-secret-value-that-must-not-be-reused"
    source = (ROOT / "core" / "agents" / "option_order.py").read_text(encoding="utf-8")
    assert 'os.environ.get("JWT_SECRET"' not in source
    assert "os.getenv(\"JWT_SECRET\")" not in source


def test_lint_fails_closed_above_the_baseline_and_on_telling_suffixes() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "lint_option_cues", ROOT / "scripts" / "lint_option_cues.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.main() == 0

    padded = []
    for index in range(24):
        padded.append(
            {
                "slug": f"s{index}",
                "stages": [
                    {
                        "id": "only",
                        "choices": [
                            {"id": f"ok_{index}", "label": "x" * 20, "is_correct": True},
                            {"id": f"no_{index}", "label": "y", "is_correct": False},
                        ],
                    }
                ],
            }
        )
    rows = module.stage_cue_rows({"scenarios": padded})
    assert module.longest_correct_count(rows) == 24
    assert module.exceeds_baseline(rows) is True

    leaked = module.telling_strings([{"id": "stage_correct", "label": "a sentence"}])
    assert leaked == ["stage_correct"]


def _headers(org_id: str) -> dict[str, str]:
    token = create_access_token(
        {
            "sub": str(uuid.uuid4()),
            "email": f"order-{org_id}@example.com",
            "org_id": org_id,
            "role": "ADMIN",
            "onboarding_complete": True,
            "onboarding_step": 5,
        }
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_api_stores_a_seed_and_replays_the_same_opaque_order(client: TestClient) -> None:
    if not await database_ready():
        pytest.skip("database not reachable")

    org_id = f"org-option-order-{uuid.uuid4().hex[:8]}"
    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        await session.execute(
            text(
                """
                INSERT INTO organizations (id, name, jurisdiction, purpose_tags)
                VALUES (:id, :name, 'EU', '[]'::jsonb)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {"id": org_id, "name": "Option Order Org"},
        )
        await session.commit()

    headers = _headers(org_id)
    created = client.post(
        "/api/v1/learning/sessions",
        headers=headers,
        json={"org_id": org_id, "scenario_slug": "cloud_access_onboarding"},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    session_id = body["id"]
    served = list(body["state"]["choices"])
    assert served
    assert all(choice["id"].startswith("opt_") for choice in served)
    assert all(not _telling(choice["id"]) for choice in served)

    replay = client.get(
        f"/api/v1/learning/sessions/{session_id}?org_id={org_id}",
        headers=headers,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["state"]["choices"] == served

    again = client.post(
        "/api/v1/learning/sessions",
        headers=headers,
        json={"org_id": org_id, "scenario_slug": "cloud_access_onboarding"},
    )
    assert again.status_code == 200, again.text
    other = {choice["label"]: choice["id"] for choice in again.json()["state"]["choices"]}
    own = {choice["label"]: choice["id"] for choice in served}
    assert own.keys() == other.keys()
    assert any(own[label] != other[label] for label in own)

    rejected = client.post(
        f"/api/v1/learning/sessions/{session_id}/decide",
        headers=headers,
        json={"choice": "approve_all"},
    )
    assert rejected.status_code == 400, rejected.text
    message = rejected.json()["error"]["message"]
    assert "approve_all" not in message
    assert "least_privilege" not in message

    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        seed = (
            await session.execute(
                text(
                    """
                    SELECT option_order_seed
                    FROM scenario_sessions
                    WHERE id = CAST(:id AS uuid)
                    """
                ),
                {"id": session_id},
            )
        ).scalar()
    assert isinstance(seed, str) and seed

    from core.agents.option_order import canonical_content_id
    from core.agents.scenario import load_scenario

    async with async_session_factory() as session:
        await set_tenant_context(session, org_id)
        version_id = body.get("scenario_version_id")
        content = await load_scenario(
            "cloud_access_onboarding",
            session,
            version_id=version_id,
        )
    stage = content.stage(body["stage"])
    assert stage is not None
    correct = next(choice for choice in stage.choices if choice.is_correct)
    served_correct = next(choice["id"] for choice in served if choice["label"] == correct.label)
    assert served_correct != correct.choice_id
    assert served_correct != canonical_content_id(correct.choice_id)

    decided = client.post(
        f"/api/v1/learning/sessions/{session_id}/decide",
        headers=headers,
        json={"choice": served_correct, "rationale": "Least privilege is the evidenced call.", "confidence": 0.8},
    )
    assert decided.status_code == 200, decided.text
    recorded = decided.json()["state"]["decisions"][-1]
    assert recorded["choice"] == served_correct
    assert recorded["graded"]["correct"] is True

    debrief = client.get(
        f"/api/v1/learning/sessions/{session_id}/debrief?org_id={org_id}",
        headers=headers,
    )
    assert debrief.status_code == 200, debrief.text
    decision = debrief.json()["decisions"][0]
    assert [option["id"] for option in decision["options"]] == [choice["id"] for choice in served]
    assert decision["chosen_id"] == served_correct
    assert not _telling(decision["reference_id"] or "")
