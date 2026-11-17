# core/agents/option_order.py — Per-attempt option order and opaque choice ids.
#
# Two cues were visible to the browser before a learner had judged the stage:
# the correct option was usually display_order 1, and its id often ended in
# _correct or _controlled. Grading still keys on the canonical choice id stored
# with the content. What the browser receives is a seeded permutation of those
# options, each labeled with an HMAC id that only this process can reverse.
#
# The HMAC key is CORTEX_SHUFFLE_KEY, never JWT_SECRET. Production refuses to
# start without it so a deployment cannot silently fall back to a guessable id.
# Dev and tests mint an ephemeral key in memory; it is not logged.

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Any, Sequence

import structlog

from core.environment import is_production_environment

logger = structlog.get_logger()

# Longer suffixes first so `_incorrect` is not described as merely `_correct`.
TELLING_SUFFIXES: tuple[str, ...] = (
    "_incorrect",
    "_controlled",
    "_correct",
    "_wrong",
    "_right",
)

_MIN_KEY_CHARS = 32
_ephemeral: str | None = None


def has_telling_suffix(choice_id: str) -> bool:
    return choice_id.endswith(TELLING_SUFFIXES)


def canonical_content_id(choice_id: str) -> str:
    """Stable non-telling id for a content choice.

    Reviewed labels stay as written. Only ids that spelled out the answer are
    replaced, and the replacement is a hash of the old id so a forward
    migration and the content files agree without embedding a secret.
    """
    if not has_telling_suffix(choice_id):
        return choice_id
    digest = hashlib.sha256(choice_id.encode("utf-8")).hexdigest()[:20]
    renamed = f"ch_{digest}"
    if has_telling_suffix(renamed):
        raise RuntimeError("renamed choice id still has a telling suffix")
    return renamed


def new_attempt_seed() -> str:
    """Random seed stored on the attempt. It is not the HMAC key."""
    return secrets.token_hex(16)


def presentation_seed(order_seed: str | None, session_id: str) -> str:
    """Material that makes opaque ids stable for one attempt.

    Attempts created before the seed column keep authored order (order_seed is
    null) but still must not send canonical ids. Their ids are derived from the
    session id so a replay stays stable without reshuffling history.
    """
    if order_seed and order_seed.strip():
        return order_seed.strip()
    return f"legacy:{session_id}"


def reset_shuffle_key_cache() -> None:
    """Drop the in-process ephemeral key. Tests use this between env changes."""
    global _ephemeral
    _ephemeral = None


def shuffle_key() -> bytes:
    """Return the HMAC key, or raise in production when it was not configured."""
    configured = os.environ.get("CORTEX_SHUFFLE_KEY", "").strip()
    if configured:
        if len(configured) < _MIN_KEY_CHARS:
            raise RuntimeError(
                "CORTEX_SHUFFLE_KEY must be at least 32 characters. "
                "Generate one at install time; do not reuse JWT_SECRET."
            )
        return configured.encode("utf-8")
    if is_production_environment():
        raise RuntimeError(
            "CORTEX_SHUFFLE_KEY must be set in production. "
            "Generate it at install time; do not reuse JWT_SECRET."
        )
    global _ephemeral
    if _ephemeral is None:
        _ephemeral = secrets.token_hex(32)
    return _ephemeral.encode("utf-8")


def require_shuffle_key() -> None:
    """Fail startup in production when option ids cannot be derived safely."""
    configured = bool(os.environ.get("CORTEX_SHUFFLE_KEY", "").strip())
    shuffle_key()
    logger.info("shuffle_key_ready", source="env" if configured else "ephemeral")


def opaque_choice_id(*, seed: str, stage: str, canonical_id: str) -> str:
    """HMAC id for one canonical choice on one attempt and stage.

    A different attempt seed produces a different id, so the id string is not
    a stable predictor of correctness across attempts. The browser never sees
    the canonical id this was derived from.
    """
    digest = hmac.new(
        shuffle_key(),
        f"{seed}|{stage}|{canonical_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"opt_{digest[:32]}"


def ordered_choices(
    choices: Sequence[Any],
    *,
    stage: str,
    order_seed: str | None,
) -> list[Any]:
    """Permute choices with a Fisher-Yates draw keyed by the attempt seed.

    A null seed means the attempt predates seeded shuffle and must keep the
    authored display order the learner originally saw.
    """
    items = list(choices)
    if not order_seed or not order_seed.strip() or len(items) < 2:
        return items
    material = order_seed.strip()
    for index in range(len(items) - 1, 0, -1):
        digest = hmac.new(
            shuffle_key(),
            f"{material}|{stage}|swap|{index}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        swap_with = int.from_bytes(digest[:8], "big") % (index + 1)
        items[index], items[swap_with] = items[swap_with], items[index]
    return items


def present_choices(
    choices: Sequence[Any],
    *,
    stage: str,
    order_seed: str | None,
    id_seed: str,
) -> list[dict[str, str]]:
    """Browser payload: opaque id plus the reviewed label, in seeded order."""
    presented: list[dict[str, str]] = []
    for choice in ordered_choices(choices, stage=stage, order_seed=order_seed):
        presented.append(
            {
                "id": opaque_choice_id(
                    seed=id_seed,
                    stage=stage,
                    canonical_id=str(choice.choice_id),
                ),
                "label": str(choice.label),
            }
        )
    return presented


def resolve_submitted(
    submitted: str,
    choices: Sequence[Any],
    *,
    stage: str,
    id_seed: str,
) -> str | None:
    """Map a browser id back to the canonical choice, or None if it is not one of them."""
    for choice in choices:
        expected = opaque_choice_id(
            seed=id_seed,
            stage=stage,
            canonical_id=str(choice.choice_id),
        )
        if len(expected) == len(submitted) and hmac.compare_digest(expected, submitted):
            return str(choice.choice_id)
    return None
