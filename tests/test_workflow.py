from __future__ import annotations

import unittest
from pathlib import Path

import yaml


class WorkflowTests(unittest.TestCase):
    def test_branches_and_daily_updates_remain_enabled(self) -> None:
        path = Path(__file__).resolve().parents[1] / '.github/workflows/check.yml'
        workflow = yaml.safe_load(path.read_text())
        events = workflow.get('on', workflow.get(True))
        self.assertEqual(events['push'], {'branches': ['**']})
        self.assertIn('pull_request', events)
        self.assertIn('workflow_dispatch', events)
        self.assertEqual(events['schedule'], [{'cron': '23 2 * * *'}])
        steps = workflow['jobs']['engines']['steps']
        self.assertTrue(any('ensure_latest()' in step.get('run', '') for step in steps))
        self.assertTrue(any(step.get('run') == 'uv run python -m unittest discover -s tests -v' for step in steps))
        self.assertTrue(any(step.get('run') == 'uv run --with ty ty check src tests' for step in steps))
