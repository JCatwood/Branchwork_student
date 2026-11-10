"""Submit saved answers automatically when an assessment's due time arrives.

A single background thread runs while ``python run.py`` is serving the app.
For every assessment whose due time passes while the app is running, it
commits and pushes ``student_answer/<id>.json`` if that file exists, using
the same guarded Git routine as the Submit button. Nothing happens while the
app is stopped, and due times that passed before the app started are ignored.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable

from django.conf import settings


logger = logging.getLogger(__name__)

# Recent automatic-submission results, newest last, shown on the homepage.
EVENTS: deque[dict] = deque(maxlen=20)
_STARTED = False
_START_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _record(assessment_id: str, title: str, ok: bool, message: str) -> None:
    EVENTS.append(
        {
            "time": _now(),
            "assessment_id": assessment_id,
            "title": title,
            "ok": ok,
            "message": message,
        }
    )
    # The terminal running run.py is where students look if something fails.
    print(f"[Branchwork auto-submit] {title} ({assessment_id}): {message}",
          flush=True)


class AutoSubmitter:
    """Watch due times and submit each assessment once per due time."""

    def __init__(
        self,
        list_assessments: Callable[[], list[dict]],
        answer_exists: Callable[[str], bool],
        solution_exists: Callable[[str], bool],
        submit: Callable[[str, str], object],
        now: Callable[[], datetime] = _now,
        rescan_seconds: float = 60.0,
        retry_seconds: float = 60.0,
        max_attempts: int = 5,
    ) -> None:
        self.list_assessments = list_assessments
        self.answer_exists = answer_exists
        self.solution_exists = solution_exists
        self.submit = submit
        self.now = now
        self.rescan_seconds = rescan_seconds
        self.retry_seconds = retry_seconds
        self.max_attempts = max_attempts
        self.started_at = now()
        # (assessment_id, due_at) -> attempts made; a changed due time
        # (for example an extension pulled from the instructor) is a new key.
        self.attempts: dict[tuple[str, datetime], int] = {}
        self.finished: set[tuple[str, datetime]] = set()
        self.next_retry: dict[tuple[str, datetime], datetime] = {}

    def _due_assessments(self) -> list[dict]:
        try:
            return [item for item in self.list_assessments() if item.get("due_at")]
        except Exception as exc:  # invalid YAML must not stop the watcher
            logger.warning("Auto-submit could not read assessments: %s", exc)
            return []

    def run_once(self) -> float:
        """Submit everything that is due; return seconds until the next check."""
        now = self.now()
        wait = self.rescan_seconds
        for item in self._due_assessments():
            assessment_id = item["id"]
            due_at = item["due_at"]
            key = (assessment_id, due_at)
            if key in self.finished or due_at <= self.started_at:
                continue
            if due_at > now:
                wait = min(wait, (due_at - now).total_seconds())
                continue
            retry_at = self.next_retry.get(key)
            if retry_at and retry_at > now:
                wait = min(wait, (retry_at - now).total_seconds())
                continue

            title = item.get("title", assessment_id)
            if not self.answer_exists(assessment_id):
                self.finished.add(key)
                _record(assessment_id, title, False,
                        "No saved answer file, so nothing was submitted.")
                continue
            if self.solution_exists(assessment_id):
                self.finished.add(key)
                continue

            self.attempts[key] = self.attempts.get(key, 0) + 1
            try:
                result = self.submit(assessment_id, title)
            except Exception as exc:
                attempt = self.attempts[key]
                if attempt >= self.max_attempts:
                    self.finished.add(key)
                    _record(assessment_id, title, False,
                            f"Failed after {attempt} attempts: {exc} "
                            "Click Submit to GitHub or contact the instructor.")
                else:
                    self.next_retry[key] = now + timedelta(
                        seconds=self.retry_seconds
                    )
                    wait = min(wait, self.retry_seconds)
                    _record(assessment_id, title, False,
                            f"Attempt {attempt} failed, retrying in "
                            f"{int(self.retry_seconds)} s: {exc}")
            else:
                self.finished.add(key)
                _record(assessment_id, title, True,
                        getattr(result, "message", "Submitted."))
        return max(wait, 0.5)

    def run_forever(self) -> None:
        while True:
            try:
                wait = self.run_once()
            except Exception:  # keep the watcher alive no matter what
                logger.exception("Auto-submit check failed")
                wait = self.rescan_seconds
            # Wake at the due time, but re-scan at least every rescan_seconds
            # so newly downloaded assessments and changed due times are seen.
            time.sleep(min(wait, self.rescan_seconds))


def start() -> bool:
    """Start the background watcher once per process."""
    global _STARTED
    if not getattr(settings, "AUTO_SUBMIT_ENABLED", True):
        return False
    with _START_LOCK:
        if _STARTED:
            return False
        _STARTED = True

    from .git_service import submit_answer
    from .repository import answer_path, list_assessments, load_solution

    submitter = AutoSubmitter(
        list_assessments=list_assessments,
        answer_exists=lambda assessment_id: answer_path(assessment_id).is_file(),
        solution_exists=lambda assessment_id: load_solution(assessment_id) is not None,
        submit=lambda assessment_id, title: submit_answer(
            assessment_id, title, automatic=True
        ),
    )
    threading.Thread(
        target=submitter.run_forever,
        name="branchwork-auto-submit",
        daemon=True,
    ).start()
    print("[Branchwork auto-submit] Saved answers will be submitted "
          "automatically at each due time while this app is running.",
          flush=True)
    return True
