#!/usr/bin/env python3
"""Fail when the README calls a Practice Library framework live with no tagged practices.

The Practice Library a learner is graded on is content/practices/scenarios_v1_1.json.
A framework is live only when at least one scenario lists it in ``frameworks``.
The README Frameworks table is marketing unless it matches those tags. Display
names ("SOC 2", "NIST CSF") are mapped onto the tags the scenario file uses
("soc2", "nist-csf-2.0"). A status of "GDPR mapping planned" is not a live claim.

This script is standalone on purpose: it uses the standard library only and does
not import other checkers, so a parallel lint script can land without coupling.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# README wording → scenario ``frameworks`` tags. A claim matches when any alias
# is present. Both ISO 27001 spellings count: the corpus uses ``iso27001`` and
# ``iso27001-2022`` for the same family, and NIST CSF is tagged ``nist-csf-2.0``.
_ALIASES: dict[str, tuple[str, ...]] = {
    "iso 27001:2022": ("iso27001-2022", "iso27001"),
    "iso/iec 27001": ("iso27001", "iso27001-2022"),
    "iso 27001": ("iso27001", "iso27001-2022"),
    "nist csf 2.0": ("nist-csf-2.0", "nist-csf"),
    "nist csf": ("nist-csf-2.0", "nist-csf"),
    "iso/iec 42001:2023": ("iso42001", "iso42001-2023"),
    "iso 42001:2023": ("iso42001", "iso42001-2023"),
    "iso 42001": ("iso42001", "iso42001-2023"),
    "soc 2": ("soc2",),
    "gdpr": ("gdpr", "gdpr-2016-679"),
    "nis2": ("nis2",),
    "nis 2": ("nis2",),
    "dora": ("dora",),
}

_LIVE_WORD = re.compile(r"\blive\b", re.IGNORECASE)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _normalize_key(name: str) -> str:
    cleaned = name.replace("**", "").replace("`", "").replace("*", "")
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def framework_tags(display_name: str) -> tuple[str, ...]:
    """Map a README framework label onto scenario tags.

    Unknown labels fall back to a slug and a compacted form so a newly
    invented live claim still fails closed when nothing is tagged with it.
    """
    key = _normalize_key(display_name)
    known = _ALIASES.get(key)
    if known is not None:
        return known
    slug = re.sub(r"[^a-z0-9]+", "-", key).strip("-")
    compact = re.sub(r"[^a-z0-9]+", "", key)
    if compact and compact != slug:
        return (slug, compact)
    return (slug or key,)


def scenario_frameworks(scenario: object) -> set[str]:
    if not isinstance(scenario, dict):
        return set()
    raw = scenario.get("frameworks", [])
    if not isinstance(raw, list):
        return set()
    return {item for item in raw if isinstance(item, str) and item}


def tagged_practice_count(tags: tuple[str, ...], scenarios: list[object]) -> int:
    """Count scenarios that carry at least one of ``tags``."""
    wanted = set(tags)
    return sum(1 for scenario in scenarios if scenario_frameworks(scenario) & wanted)


def live_framework_names(readme: str) -> list[str]:
    """Framework labels from table rows whose status cell says they are live.

    "GDPR mapping planned" does not match. The word "live" has to be its own
    word, so a status like "delivered" is not a live claim.
    """
    names: list[str] = []
    for line in readme.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        if not _LIVE_WORD.search(cells[1]):
            continue
        raw = cells[0].replace("**", "").replace("`", "").replace("*", "")
        for part in raw.split(","):
            name = re.sub(r"\s+", " ", part).strip()
            if name and not set(name) <= {"-", ":"}:
                names.append(name)
    return names


def load_scenarios(path: Path) -> list[object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must be a JSON object with a scenarios list")
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, list):
        raise ValueError(f"{path} has no scenarios list")
    return scenarios


def claim_rows(readme: str, scenarios: list[object]) -> list[tuple[str, tuple[str, ...], int]]:
    rows: list[tuple[str, tuple[str, ...], int]] = []
    for name in live_framework_names(readme):
        tags = framework_tags(name)
        rows.append((name, tags, tagged_practice_count(tags, scenarios)))
    return rows


def main(argv: list[str] | None = None) -> int:
    root = _repo_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readme", type=Path, default=root / "README.md")
    parser.add_argument(
        "--scenarios",
        type=Path,
        default=root / "content" / "practices" / "scenarios_v1_1.json",
    )
    args = parser.parse_args(argv)

    if not args.readme.is_file():
        print(f"README not found: {args.readme}", file=sys.stderr)
        return 2
    if not args.scenarios.is_file():
        print(f"scenarios file not found: {args.scenarios}", file=sys.stderr)
        return 2

    try:
        scenarios = load_scenarios(args.scenarios)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"could not read scenarios: {exc}", file=sys.stderr)
        return 2

    rows = claim_rows(args.readme.read_text(encoding="utf-8"), scenarios)
    missing = [row for row in rows if row[2] == 0]
    if missing:
        print(
            "README lists framework(s) as live in the Practice Library with "
            f"0 tagged practices in {args.scenarios}:",
            file=sys.stderr,
        )
        for name, tags, _count in missing:
            listed = ", ".join(tags)
            print(f"  - {name} (looked for tags: {listed})", file=sys.stderr)
        return 1

    if not rows:
        print("No live Practice Library framework claims in README.")
        return 0

    print("Practice-library claims ok:")
    for name, _tags, count in rows:
        noun = "practice" if count == 1 else "practices"
        print(f"  {name}: {count} tagged {noun}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
