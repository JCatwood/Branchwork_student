"""Project a student's final score with the instructor's final_grade_policy.py.

``final_grade_policy.py`` at the repository root is the same file the
instructor's dashboard uses, so published scores are combined exactly as the
instructor combines them. Students may add hypothetical percentages for items
that have no published score yet.

The final score is passed through the policy's ``curve`` (which also adds
bonus points) with this student's score alone, so a curve that depends on
the whole class cannot be reproduced here.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Mapping, Optional


_POLICY_MODULE = "branchwork_final_grade_policy"


class GradePolicyError(ValueError):
    """The instructor-managed grading policy is missing or invalid."""


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def load_grading_policy(path: Path) -> ModuleType | None:
    """Import a fresh copy of final_grade_policy.py, or None if it is absent."""
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(_POLICY_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up in sys.modules while it executes.
    sys.modules[_POLICY_MODULE] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(_POLICY_MODULE, None)
        raise GradePolicyError(
            f"{path.name} could not be loaded: {type(exc).__name__}: {exc}"
        ) from exc

    categories = getattr(module, "CATEGORIES", None)
    if not isinstance(categories, (list, tuple)) or not categories:
        raise GradePolicyError(f"{path.name} needs a non-empty CATEGORIES list")
    if len({category.id for category in categories}) != len(categories):
        raise GradePolicyError(f"Category ids in {path.name} must be unique")
    total = sum(float(category.weight) for category in categories)
    if not math.isclose(total, 100.0, abs_tol=1e-6):
        raise GradePolicyError(
            f"Category weights in {path.name} must add to 100, not {total:g}"
        )
    if getattr(module, "UNSCORED_ITEMS", None) not in {"exclude", "zero"}:
        raise GradePolicyError("UNSCORED_ITEMS must be 'exclude' or 'zero'")
    return module


def _weighted_mean(pairs: list[tuple[float, float]]) -> Optional[float]:
    total_weight = sum(weight for _, weight in pairs)
    if total_weight <= 0:
        return None
    return sum(score * weight for score, weight in pairs) / total_weight


def _hypothetical(raw_value: str, label: str, errors: list[str]) -> Optional[float]:
    if not raw_value:
        return None
    try:
        value = float(raw_value)
    except ValueError:
        errors.append(f"{label} must be a number.")
        return None
    if not 0 <= value <= 100:
        errors.append(f"{label} must be between 0 and 100.")
        return None
    return value


def build_gradebook(
    policy: ModuleType,
    student: Mapping[str, str],
    assessments: Mapping[str, Mapping[str, Any]],
    official_scores: Mapping[str, Mapping[str, float]],
    submitted_scores: Mapping[str, Any],
) -> dict[str, Any]:
    """Combine published and hypothetical scores under the policy.

    ``assessments`` maps assessment IDs to {"title": ...}; ``official_scores``
    maps fully graded assessment IDs to points awarded and possible.
    """
    ItemScore = policy.ItemScore
    zero_unscored = policy.UNSCORED_ITEMS == "zero"
    student_ns = SimpleNamespace(**student)
    errors: list[str] = []
    categories = []

    for category in policy.CATEGORIES:
        rows = []          # display rows, aligned with the items list
        items = []
        if category.source is not None:
            try:
                sourced = list(category.source(student_ns))
            except Exception as exc:
                errors.append(f"{category.label}: {type(exc).__name__}: {exc}")
                sourced = []
            for item in sourced:
                items.append(item)
                rows.append({"source": "official", "input_name": "", "raw_value": ""})
        else:
            for assessment_id in category.items:
                title = str(
                    assessments.get(assessment_id, {}).get("title")
                    or assessment_id.replace("_", " ").title()
                )
                input_name = f"grade_{assessment_id}"
                raw_value = str(submitted_scores.get(input_name, "")).strip()
                official = official_scores.get(assessment_id)
                row = {"input_name": input_name, "raw_value": raw_value}
                if official is not None and official["points_possible"] > 0:
                    score = 100.0 * official["points_awarded"] / official["points_possible"]
                    row.update(
                        source="official",
                        points_awarded=official["points_awarded"],
                        points_possible=official["points_possible"],
                    )
                else:
                    score = _hypothetical(raw_value, title, errors)
                    row["source"] = "hypothetical" if score is not None else "missing"
                items.append(ItemScore(id=assessment_id, label=title, score=score))
                rows.append(row)

        items = [
            replace(item, weight=float(category.item_weights.get(item.id, item.weight)))
            for item in items
        ]
        if zero_unscored:
            items = [
                replace(item, score=0.0, note="counted as 0") if item.score is None else item
                for item in items
            ]

        # Raw weighted average: every available score, before the policy.
        raw_average = _weighted_mean([
            (float(item.score), float(item.weight))
            for item in items if item.score is not None and item.weight > 0
        ])

        processed = items
        if category.process is not None:
            try:
                processed = list(category.process(items))
            except Exception as exc:
                errors.append(f"{category.label}: {type(exc).__name__}: {exc}")
        if len(processed) != len(items) or any(
            not isinstance(item, ItemScore)
            or (item.score is not None and not _finite(item.score))
            for item in processed
        ):
            errors.append(f"{category.label}: the policy returned invalid items.")
            processed = items

        counted = [item for item in processed if not item.dropped and item.weight > 0]
        policy_score = _weighted_mean([
            (float(item.score), float(item.weight))
            for item in counted if item.score is not None
        ])
        pending = sum(1 for item in counted if item.score is None)
        if policy_score is None and zero_unscored:
            policy_score = 0.0

        categories.append({
            "id": category.id,
            "label": category.label,
            "weight": float(category.weight),
            "policy_name": category.policy_label,
            "is_source": category.source is not None,
            "raw_average": raw_average,
            "score": policy_score,
            "pending": pending,
            "contribution": (
                None if policy_score is None
                else policy_score * float(category.weight) / 100.0
            ),
            "rows": [
                {**row, "item": item, "original": original}
                for row, item, original in zip(rows, processed, items)
            ],
        })

    available = [c for c in categories if c["score"] is not None and c["weight"] > 0]
    final_score = _weighted_mean([(c["score"], c["weight"]) for c in available])
    curved_score = final_score
    if final_score is not None and callable(getattr(policy, "curve", None)):
        try:
            curved = policy.curve({student["student_id"]: final_score})[student["student_id"]]
            curved_score = None if curved is None else float(curved)
        except Exception as exc:
            errors.append(f"Curve: {type(exc).__name__}: {exc}")
    missing_count = sum(c["pending"] for c in categories) + sum(
        1 for c in categories if c["score"] is None and c["weight"] > 0
    )
    return {
        "categories": categories,
        "errors": errors,
        "final_score": final_score,      # before the curve
        "curved_score": curved_score,    # after the curve and bonus points
        "missing_count": missing_count,
        "complete": missing_count == 0 and not errors,
        "unscored_items": policy.UNSCORED_ITEMS,
        "uses_hypothetical": any(
            row["source"] == "hypothetical"
            for category in categories for row in category["rows"]
        ),
    }
