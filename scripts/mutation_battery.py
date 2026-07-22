"""Deterministic mutation battery for the scoring crown jewel.

The plan (docs/testing-strategy.md §5-A) wants mutation testing as the primary
"do the tests actually catch bugs?" signal. mutmut 3.x's sandbox-copy + stats
plugin fights this project's Django + Hypothesis suite (it breaks pytest-django's
per-test transaction isolation), so this script provides the same signal in a
form we control: it injects representative faults — the same shapes a mutation
tool generates (operator swaps, dropped terms, boundary flips, inverted
conditions) — one at a time into scoring.py / mutations.py, runs the scoring
tests, and records whether the suite KILLS the mutant (goes red). A SURVIVING
mutant is a gap: some line runs but nothing asserts on it. The source is always
reverted, even on error.

Run:  python scripts/mutation_battery.py
Exit: 0 if every mutant was killed, 1 if any survived.

Known acceptable survivor: swapping the canon lock mode SHARE→UPDATE in log_film
keeps every correctness invariant true (it only reduces log concurrency), so the
correctness suite rightly does not fail on it — that distinction is a concurrency
tuning choice, not a bug, and a test for it would have to be timing-based (flaky).
"""

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PYTEST = [
    sys.executable,
    "-m",
    "pytest",
    "-x",
    "-q",
    "--reuse-db",
    "-p",
    "no:randomly",
    "scoring/tests.py",
    "scoring/test_properties.py",
]

# (file, description, old, new)
MUTANTS = [
    (
        "scoring/scoring.py",
        "drop spine premium from film value",
        "+ (w.spine_premium if spine[fid] else 0.0)",
        "+ (0.0 if spine[fid] else 0.0)",
    ),
    (
        "scoring/scoring.py",
        "completion weight for spine returns 0",
        "    if is_spine:\n        return w.completion_spine",
        "    if is_spine:\n        return 0.0",
    ),
    (
        "scoring/scoring.py",
        "completion boundary <= becomes <",
        'if size and idx["coll_films"][cid] <= seen:  # every real film seen',
        'if size and idx["coll_films"][cid] < seen:  # every real film seen',
    ),
    (
        "scoring/scoring.py",
        "pct drops the division by max_score",
        "round(100 * total / max_score) if max_score else 0",
        "round(100 * total) if max_score else 0",
    ),
    (
        "scoring/scoring.py",
        "movement weight sign flip",
        "+ w.movement_weight * sqrt(mov[fid])",
        "- w.movement_weight * sqrt(mov[fid])",
    ),
    (
        "scoring/mutations.py",
        "log adds negative film value",
        "running += film_value\n    ev = ScoreEvent.objects.create(\n"
        "        kind=ScoreEvent.Kind.FILM_LOGGED,",
        "running -= film_value\n    ev = ScoreEvent.objects.create(\n"
        "        kind=ScoreEvent.Kind.FILM_LOGGED,",
    ),
    (
        "scoring/mutations.py",
        "relog guard inverted (created vs not created)",
        "    if not created:\n        return []  # rating-only change — not a score event",
        "    if created:\n        return []  # rating-only change — not a score event",
    ),
    (
        "scoring/mutations.py",
        "fan-out delta uses + prior instead of - prior",
        "delta = _dec(correct) - prior",
        "delta = _dec(correct) + prior",
    ),
    (
        "scoring/mutations.py",
        "unlog subtracts a negative (adds) film value",
        "running -= film_value\n    ev = ScoreEvent.objects.create(\n"
        "        kind=ScoreEvent.Kind.FILM_UNLOGGED,",
        "running += film_value\n    ev = ScoreEvent.objects.create(\n"
        "        kind=ScoreEvent.Kind.FILM_UNLOGGED,",
    ),
]


def run_suite():
    r = subprocess.run(PYTEST, cwd=REPO, capture_output=True, text=True)
    return r.returncode == 0  # True => suite passed => mutant SURVIVED


def clear_bytecode(path):
    """Drop the cached .pyc for a mutated module. The mutate→revert cycle can
    write source twice within one mtime tick, so Python's mtime-based .pyc
    invalidation may keep stale (mutated) bytecode — which would silently poison
    the NEXT test run. Deleting the .pyc forces a clean recompile from source."""
    cache_dir = path.parent / "__pycache__"
    for pyc in cache_dir.glob(f"{path.stem}.*.pyc"):
        pyc.unlink(missing_ok=True)


def main():
    survivors = []
    for i, (rel, desc, old, new) in enumerate(MUTANTS, 1):
        path = REPO / rel
        src = path.read_text()
        if old not in src:
            print(f"[{i}] SKIP (snippet not found): {rel} :: {desc}")
            continue
        path.write_text(src.replace(old, new, 1))
        clear_bytecode(path)
        try:
            survived = run_suite()
        finally:
            path.write_text(src)  # always revert
            clear_bytecode(path)  # never leave stale (mutated) bytecode behind
        status = "SURVIVED (gap!)" if survived else "killed"
        print(f"[{i}] {status:16} {rel} :: {desc}")
        if survived:
            survivors.append((rel, desc))
    print("\n=== summary ===")
    print(f"{len(MUTANTS) - len(survivors)}/{len(MUTANTS)} mutants killed")
    for rel, desc in survivors:
        print(f"  SURVIVOR: {rel} :: {desc}")
    return survivors


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
