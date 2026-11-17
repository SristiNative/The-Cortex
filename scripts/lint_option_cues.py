#!/usr/bin/env python3
"""Report option-length cues and fail on regressions or telling choice ids.

The correct option is the longest label in 23 of the 50 published stages.
Rewriting those labels is out of scope; this lint stops the count from rising
and rejects choice ids that spell out the answer (_correct, _controlled, and
the other telling suffixes). It reads content files only. It does not need
CORTEX_SHUFFLE_KEY and it does not print secrets.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PRACTICES = ROOT / "content" / "practices"
SCENARIOS = PRACTICES / "scenarios_v1_1.json"

# Kept in lockstep with core.agents.option_order.TELLING_SUFFIXES. The lint
# stays importable before the application package is installed.
TELLING_SUFFIXES = (
    "_incorrect",
    "_controlled",
    "_correct",
    "_wrong",
    "_right",
)
LONGEST_CORRECT_BASELINE = 23


def _telling(value: str) -> bool:
    return value.endswith(TELLING_SUFFIXES)


def telling_strings(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, str):
        if _telling(node):
            found.append(node)
    elif isinstance(node, dict):
        for value in node.values():
            found.extend(telling_strings(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(telling_strings(value))
    return found


def stage_cue_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per decision stage: whether the correct label is the longest, and by how much."""
    rows: list[dict[str, Any]] = []
    for scenario in document.get("scenarios") or []:
        slug = str(scenario.get("slug") or "")
        for stage in scenario.get("stages") or []:
            choices = list(stage.get("choices") or [])
            if not choices:
                continue
            correct = [choice for choice in choices if choice.get("is_correct")]
            if len(correct) != 1:
                rows.append(
                    {
                        "scenario": slug,
                        "stage": str(stage.get("id") or ""),
                        "n_options": len(choices),
                        "correct_is_longest": False,
                        "length_ratio": None,
                        "error": f"expected one correct option, found {len(correct)}",
                    }
                )
                continue
            correct_len = len(str(correct[0].get("label") or ""))
            distractors = [
                len(str(choice.get("label") or ""))
                for choice in choices
                if choice is not correct[0]
            ]
            if distractors:
                median = statistics.median(distractors)
                ratio = (correct_len / median) if median else None
                longest = correct_len > max(distractors)
            else:
                ratio = None
                longest = False
            rows.append(
                {
                    "scenario": slug,
                    "stage": str(stage.get("id") or ""),
                    "n_options": len(choices),
                    "correct_is_longest": longest,
                    "length_ratio": ratio,
                    "error": None,
                }
            )
    return rows


def longest_correct_count(rows: list[dict[str, Any]]) -> int:
    return sum(1 for row in rows if row["correct_is_longest"])


def exceeds_baseline(rows: list[dict[str, Any]]) -> bool:
    return longest_correct_count(rows) > LONGEST_CORRECT_BASELINE


def _format_ratio(ratio: float | None) -> str:
    if ratio is None:
        return "n/a"
    return f"{ratio:.3f}"


def main() -> int:
    document = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    rows = stage_cue_rows(document)
    print(
        f"{'scenario':<42} {'stage':<28} {'n':>2} {'longest':<8} {'len/median':>10}"
    )
    for row in rows:
        print(
            f"{row['scenario']:<42} {row['stage']:<28} {row['n_options']:>2} "
            f"{('yes' if row['correct_is_longest'] else 'no'):<8} "
            f"{_format_ratio(row['length_ratio']):>10}"
        )
        if row["error"]:
            print(f"  error: {row['error']}", file=sys.stderr)

    longest = longest_correct_count(rows)
    print(
        f"longest-correct {longest}/{len(rows)} "
        f"(baseline {LONGEST_CORRECT_BASELINE}; fail if the count rises)"
    )

    leaked: list[str] = []
    for path in sorted(PRACTICES.glob("*.json")):
        leaked.extend(telling_strings(json.loads(path.read_text(encoding="utf-8"))))
    unique = sorted(set(leaked))
    if unique:
        print(
            f"telling choice ids: {len(unique)}",
            file=sys.stderr,
        )
        for choice_id in unique:
            print(f"  {choice_id}", file=sys.stderr)

    failed = False
    if any(row["error"] for row in rows):
        failed = True
    if exceeds_baseline(rows):
        print(
            f"option-length cue count {longest} exceeds baseline {LONGEST_CORRECT_BASELINE}",
            file=sys.stderr,
        )
        failed = True
    if unique:
        print("telling choice-id suffixes are not allowed in content/practices", file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
