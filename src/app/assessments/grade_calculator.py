"""Load a grading policy and calculate a student's projected final grade."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

import yaml


SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class GradePolicyError(ValueError):
    """The instructor-managed grading policy is invalid."""


def _positive_number(value: Any, location: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise GradePolicyError(f"{location} must be a number") from exc
    if number <= 0:
        raise GradePolicyError(f"{location} must be greater than zero")
    return number


def load_grading_policy(path: Path) -> dict[str, Any] | None:
    """Read and validate the optional repository-level grading policy."""
    if not path.is_file():
        return None

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise GradePolicyError(f"Cannot read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise GradePolicyError(f"{path.name} must contain a YAML mapping")

    raw_categories = data.get("categories")
    if not isinstance(raw_categories, list) or not raw_categories:
        raise GradePolicyError(f"{path.name} needs a non-empty categories list")

    categories = []
    category_ids: set[str] = set()
    item_ids: set[str] = set()
    total_weight = 0.0

    for category_number, raw_category in enumerate(raw_categories, start=1):
        if not isinstance(raw_category, dict):
            raise GradePolicyError(
                f"Category {category_number} in {path.name} must be a mapping"
            )

        category_id = str(raw_category.get("id", ""))
        if not SAFE_ID.fullmatch(category_id) or category_id in category_ids:
            raise GradePolicyError(
                f"Category {category_number} needs a unique simple id"
            )
        category_ids.add(category_id)

        weight = _positive_number(
            raw_category.get("weight"), f"Weight for category {category_id}"
        )
        total_weight += weight

        raw_items = raw_category.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise GradePolicyError(
                f"Category {category_id} needs a non-empty items list"
            )

        items = []
        for item_number, raw_item in enumerate(raw_items, start=1):
            if not isinstance(raw_item, dict):
                raise GradePolicyError(
                    f"Item {item_number} in category {category_id} must be a mapping"
                )

            item_id = str(raw_item.get("id", ""))
            if not SAFE_ID.fullmatch(item_id) or item_id in item_ids:
                raise GradePolicyError(
                    f"Item {item_number} in category {category_id} needs a "
                    "globally unique simple id"
                )
            item_ids.add(item_id)

            assessment_id = str(raw_item.get("assessment", "")).strip()
            if assessment_id and not SAFE_ID.fullmatch(assessment_id):
                raise GradePolicyError(
                    f"Assessment for item {item_id} must be a simple id"
                )

            points_possible = _positive_number(
                raw_item.get("points_possible"),
                f"points_possible for item {item_id}",
            )
            items.append(
                {
                    "id": item_id,
                    "label": str(
                        raw_item.get(
                            "label", item_id.replace("_", " ").title()
                        )
                    ),
                    "assessment": assessment_id,
                    "points_possible": points_possible,
                }
            )

        try:
            drop_lowest = int(raw_category.get("drop_lowest", 0))
        except (TypeError, ValueError) as exc:
            raise GradePolicyError(
                f"drop_lowest for category {category_id} must be an integer"
            ) from exc
        if drop_lowest < 0 or drop_lowest >= len(items):
            raise GradePolicyError(
                f"drop_lowest for category {category_id} must be between 0 "
                f"and {len(items) - 1}"
            )

        categories.append(
            {
                "id": category_id,
                "label": str(
                    raw_category.get(
                        "label", category_id.replace("_", " ").title()
                    )
                ),
                "weight": weight,
                "drop_lowest": drop_lowest,
                "items": items,
            }
        )

    if abs(total_weight - 100.0) > 0.001:
        raise GradePolicyError(
            f"Category weights in {path.name} must add to 100, not {total_weight:g}"
        )

    return {
        "title": str(data.get("title", "Final grade estimator")),
        "description": str(data.get("description", "")),
        "categories": categories,
        "total_weight": total_weight,
    }


def build_gradebook(
    policy: dict[str, Any],
    assessments: Mapping[str, Mapping[str, Any]],
    official_scores: Mapping[str, Mapping[str, float]],
    submitted_scores: Mapping[str, Any],
) -> dict[str, Any]:
    """Combine official and hypothetical scores and calculate the final grade."""
    categories = []
    errors = []
    missing_count = 0
    final_score = 0.0

    for category_definition in policy["categories"]:
        items = []
        category_has_error = False

        for item_definition in category_definition["items"]:
            item = dict(item_definition)
            assessment_id = item["assessment"]
            assessment = assessments.get(assessment_id) if assessment_id else None
            if assessment:
                item["label"] = str(assessment.get("title") or item["label"])

            input_name = f"grade_{item['id']}"
            raw_value = str(submitted_scores.get(input_name, "")).strip()
            official = official_scores.get(assessment_id) if assessment_id else None

            percentage = None
            points_awarded = None
            assessment_total = None
            source = "missing"

            if official is not None:
                points_awarded = float(official["points_awarded"])
                assessment_total = float(official["points_possible"])

                if assessment_total > 0:
                    percentage = 100.0 * points_awarded / assessment_total
                    source = "official"

            elif raw_value:
                try:
                    percentage = float(raw_value)
                except ValueError:
                    errors.append(f"{item['label']} must be a number.")
                    category_has_error = True
                else:
                    if not 0 <= percentage <= 100:
                        errors.append(
                            f"{item['label']} must be between 0 and 100."
                        )
                        percentage = None
                        category_has_error = True
                    else:
                        source = "hypothetical"

            if percentage is None:
                missing_count += 1

            item.update(
                {
                    "input_name": input_name,
                    "raw_value": raw_value,
                    "source": source,
                    "percentage": percentage,
                    "points_awarded": points_awarded,
                    "assessment_total": assessment_total,
                    "dropped": False,
                }
            )
            items.append(item)

        complete = not category_has_error and all(
            item["percentage"] is not None for item in items
        )
        category_percentage = None
        contribution = None

        if complete:
            drop_count = category_definition["drop_lowest"]
            drop_indices = sorted(
                range(len(items)),
                key=lambda index: (items[index]["percentage"], index),
            )[:drop_count]
            for index in drop_indices:
                items[index]["dropped"] = True

            counted_items = [item for item in items if not item["dropped"]]
            counted_weight = sum(
                item["points_possible"] for item in counted_items
            )

            category_percentage = sum(
                item["percentage"] * item["points_possible"]
                for item in counted_items
            ) / counted_weight
            contribution = (
                category_percentage * category_definition["weight"] / 100.0
            )
            final_score += contribution

        categories.append(
            {
                **category_definition,
                "items": items,
                "complete": complete,
                "percentage": category_percentage,
                "contribution": contribution,
            }
        )

    complete = missing_count == 0 and not errors
    return {
        **policy,
        "categories": categories,
        "errors": errors,
        "missing_count": missing_count,
        "complete": complete,
        "final_score": final_score if complete else None,
    }
