"""Final-score policy for the Branchwork teacher dashboard.

Edit this file to change how final scores are computed. The same file is used
by the teacher dashboard (Final scores page) and by the grade calculator in
each student's Branchwork app, so both always apply the same policy. Both
reload it on every visit, so changes appear after a browser refresh.

How a final score is built
--------------------------
1. Every item (an assessment such as ``homework_03``, or one attendance
   session) gets a percentage score from 0 to 100, or ``None`` when it has no
   score yet.
2. Each category's ``process`` function may adjust its list of item scores,
   for example by dropping the lowest one. Each process function has a short
   name (such as "Drop lowest") that students see in the grade calculator.
3. The category score is the weighted mean of the item scores that remain.
   Items share the same weight unless ``item_weights`` says otherwise.
4. The raw final score is the weighted mean of the category scores, using the
   category ``weight`` values (which must add up to 100).
5. ``curve`` turns the class's raw final scores into curved final scores,
   including bonus points (see BONUS_POINTS).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Optional


# The folder that contains this file: the teacher folder, or the root of one
# student repository (recognized by its student.yaml).
POLICY_ROOT = Path(__file__).resolve().parent
IN_STUDENT_REPOSITORY = (POLICY_ROOT / "student.yaml").is_file()


# ---------------------------------------------------------------------------
# Building blocks (normally no need to edit)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ItemScore:
    """One item's percentage score within a category."""

    id: str
    label: str
    score: Optional[float]      # 0-100, or None when not available yet
    weight: float = 1.0         # relative weight inside the category
    dropped: bool = False       # True when a process function removed it
    note: str = ""              # shown on the Final scores page


@dataclass(frozen=True)
class Category:
    """One part of the final score.

    Use ``items`` for Branchwork assessments (their IDs in ``src/data``), or
    ``source`` for scores that live outside Branchwork. A source is called as
    ``source(student)`` and returns a list of ``ItemScore`` values; ``student``
    has ``name``, ``student_id`` and ``directory_name`` attributes.
    """

    id: str
    label: str
    weight: float
    items: tuple[str, ...] = ()
    source: Optional[Callable[..., list[ItemScore]]] = None
    item_weights: dict[str, float] = field(default_factory=dict)
    process: Optional[Callable[[list[ItemScore]], list[ItemScore]]] = None
    # Optional display name that overrides the process function's own name.
    policy_name: str = ""

    @property
    def policy_label(self) -> str:
        if self.policy_name:
            return self.policy_name
        return getattr(self.process, "policy_name", "") or "No adjustment"


# ---------------------------------------------------------------------------
# Processing functions. Each takes and returns a list of ItemScore values in
# the order listed in the category. Add your own here, and give each one a
# short display name with @policy("...").
# ---------------------------------------------------------------------------

def policy(name: str):
    """Attach a short display name to a processing function."""

    def decorate(function):
        function.policy_name = name
        return function

    return decorate


@policy("No adjustment")
def keep_all(items: list[ItemScore]) -> list[ItemScore]:
    """Use every score as it is."""
    return items

def drop_one_assignment(assignment_id: str) -> Callable[[list[ItemScore]], list[ItemScore]]:
    """Drop one specific assignment"""

    @policy(f"Drop the {assignment_id} entry")
    def process(items: list[ItemScore]) -> list[ItemScore]:
        return [
            replace(item, dropped=True, note="dropped")
            if item.id == assignment_id else item
            for item in items
        ]

    return process

def drop_lowest(count: int = 1) -> Callable[[list[ItemScore]], list[ItemScore]]:
    """Drop the ``count`` lowest available scores (ungraded items are kept)."""

    @policy("Drop lowest" if count == 1 else f"Drop lowest {count}")
    def process(items: list[ItemScore]) -> list[ItemScore]:
        scored = [
            index for index, item in enumerate(items)
            if item.score is not None and not item.dropped
        ]
        # Never drop every score in a category.
        scored = sorted(scored, key=lambda index: items[index].score)
        to_drop = set(scored[: max(0, min(count, len(scored) - 1))])
        return [
            replace(item, dropped=True, note="lowest score dropped")
            if index in to_drop else item
            for index, item in enumerate(items)
        ]

    return process


@policy("Last replaces lowest")
def replace_lowest_with_last(items: list[ItemScore]) -> list[ItemScore]:
    """If the last item beats the lowest earlier score, use it for that one.

    Typical use: the final exam replaces the lowest midterm. Nothing changes
    until the last item has a score.
    """
    if len(items) < 2 or items[-1].score is None:
        return items
    last = items[-1]
    earlier = [
        index for index, item in enumerate(items[:-1])
        if item.score is not None and not item.dropped
    ]
    if not earlier:
        return items
    lowest = min(earlier, key=lambda index: items[index].score)
    if last.score <= items[lowest].score:
        return items
    result = list(items)
    result[lowest] = replace(
        items[lowest],
        score=last.score,
        note=(
            f"replaced {items[lowest].score:.1f} with {last.label} "
            f"({last.score:.1f})"
        ),
    )
    return result


def chain(*steps: Callable[[list[ItemScore]], list[ItemScore]]):
    """Apply several processing functions in order."""

    @policy(" + ".join(
        getattr(step, "policy_name", step.__name__) for step in steps
    ))
    def process(items: list[ItemScore]) -> list[ItemScore]:
        for step in steps:
            items = step(items)
        return items

    return process


# ---------------------------------------------------------------------------
# Attendance
# ---------------------------------------------------------------------------

# The teacher's Attendance page writes attendance.csv at the root of each
# student repository (<teacher folder>/<student folder>/attendance.csv):
#
#   date,present
#   2026-11-30,true
#   2026-12-02,false
#
# Each class meeting is one item: 100 when present, 0 when absent. A date
# that is missing for a student is simply not counted for that student.


def attendance_items(student) -> list[ItemScore]:
    """Read one student's attendance.csv as 0-100 item scores."""
    if IN_STUDENT_REPOSITORY:
        path = POLICY_ROOT / "attendance.csv"
    else:
        path = POLICY_ROOT / student.directory_name / "attendance.csv"
    if not path.is_file():
        return []
    items = []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            day = (row.get("date") or "").strip()
            present = (row.get("present") or "").strip().lower()
            if not day or present not in {"true", "false"}:
                continue
            items.append(ItemScore(
                id=day,
                label=day,
                score=100.0 if present == "true" else 0.0,
            ))
    return items


# ---------------------------------------------------------------------------
# Bonus events
# ---------------------------------------------------------------------------

# Each student repository has bonus.csv at its root, one row per event:
#
#   event, done
#   evaluation, true
#
# A missing file, a missing row, or anything other than "true" earns nothing.


def bonus_events(student_id: str) -> set[str]:
    """Return the events marked done in one student's bonus.csv."""
    if IN_STUDENT_REPOSITORY:
        paths = [POLICY_ROOT / "bonus.csv"]
    else:
        # Student folders are named <name>_<student_id>.
        paths = list(POLICY_ROOT.glob(f"*_{student_id}/bonus.csv"))
    if len(paths) != 1 or not paths[0].is_file():
        return set()
    path = paths[0]
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))[1:]   # skip the header
    return {
        row[0].strip() for row in rows
        if len(row) >= 2 and row[1].strip().lower() == "true"
    }


# ---------------------------------------------------------------------------
# EDIT BELOW: the final-score composition
# ---------------------------------------------------------------------------

# Category weights must add up to 100.
CATEGORIES = [
    Category(
        id="attendance",
        label="Attendance",
        weight=15,
        source=attendance_items,
        process=drop_lowest(3),
    ),
    Category(
        id="homework",
        label="Homework",
        weight=25,
        items=tuple(f"homework_{number:02d}" for number in range(1, 8)),
        process=chain(drop_one_assignment("homework_01"), drop_lowest(1)),
        policy_name="Drop HW1 and the lowest"
    ),
    Category(
        id="exam",
        label="Exams",
        weight=60,
        items=("exam_01", "exam_02", "exam_03"),
        # Example of unequal weights: item_weights={"exam_03": 2},
        process=replace_lowest_with_last,
    ),
]

# What to do with an item that has no score yet (not fully graded, or an
# assessment that does not exist yet):
#   "exclude" - leave it out; scores are marked provisional (good mid-term)
#   "zero"    - count it as 0 (use for the final computation)
UNSCORED_ITEMS = "exclude"


def curve(raw_scores: dict[str, Optional[float]]) -> dict[str, Optional[float]]:
    """Return curved final scores.

    ``raw_scores`` maps each student_id to the raw final score (0-100), or
    ``None`` when a student has no score yet. Return a dict with the same
    keys. The whole class is passed in so that a curve can depend on the
    class distribution (mean, maximum, ranks, ...).

    Currently: no curve, only bonus points (see BONUS_POINTS below), with
    the result capped at 100. Examples of a curve you could add:

        # Add a flat 3 points, capped at 100.
        return {sid: None if s is None else min(100.0, s + 3)
                for sid, s in raw_scores.items()}

        # Scale so the highest score becomes 100.
        top = max((s for s in raw_scores.values() if s is not None), default=0)
        return {sid: None if s is None or not top else s * 100 / top
                for sid, s in raw_scores.items()}
    """
    return {
        sid: None if score is None else min(100.0, score + 4.0 + bonus_points(sid))
        for sid, score in raw_scores.items()
    }


# Points added in curve() for each event marked done in bonus.csv.
BONUS_POINTS = {"evaluation": 1.0}


def bonus_points(student_id: str) -> float:
    """Total bonus points for one student."""
    return sum(BONUS_POINTS.get(event, 0.0) for event in bonus_events(student_id))
