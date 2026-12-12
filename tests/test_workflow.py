from __future__ import annotations

import unittest
from pathlib import Path

import yaml


class WorkflowTests(unittest.TestCase):
    @staticmethod
    def test_branches_and_daily_updates_remain_enabled() -> None:
        path = Path(__file__).resolve().parents[1] / ".github/workflows/check.yml"
        workflow = yaml.safe_load(path.read_text())
        events = workflow.get("on", workflow.get(True))
        assert events["push"] == {"branches": ["**"]}
        assert "pull_request" in events
        assert "workflow_dispatch" in events
        assert events["schedule"] == [{"cron": "23 2 * * *"}]
        steps = workflow["jobs"]["engines"]["steps"]
        assert any("ensure_latest()" in step.get("run", "") for step in steps)
        assert any(step.get("run") == "uv run python -m unittest discover -s tests -v" for step in steps)
        assert any(step.get("run") == "uv run --with ty ty check src tests" for step in steps)
