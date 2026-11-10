import os
import sys

from django.apps import AppConfig


class AssessmentsConfig(AppConfig):
    name = "assessments"

    def ready(self):
        # Only the process that actually serves pages starts the watcher:
        # not tests or other management commands, and not the parent process
        # of Django's autoreloader (run.py uses --noreload).
        serving = "runserver" in sys.argv and (
            "--noreload" in sys.argv or os.environ.get("RUN_MAIN") == "true"
        )
        if serving:
            from . import auto_submit

            auto_submit.start()
