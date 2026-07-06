from __future__ import annotations

import unittest
from datetime import datetime
from pathlib import Path

from beam.gui import BeamApi


class BeamApiSnapshotTests(unittest.TestCase):
    def test_ui_task_passes_codex_background_terminal_to_card_row(self) -> None:
        row = BeamApi().ui_task(
            "session:codex:test",
            {
                "id": "session:codex:test",
                "tool": "codex",
                "title": "Build release",
                "cwd": "/tmp/beam",
                "status": "running",
                "updated_at": datetime.fromtimestamp(1_782_897_300).isoformat(),
                "background_terminal": {
                    "cmd": "./scripts/build-release.sh > /tmp/build.log 2>&1",
                    "session_id": 86965,
                    "count": 1,
                },
            },
        )

        self.assertEqual(
            row["backgroundTerminal"],
            {
                "cmd": "./scripts/build-release.sh > /tmp/build.log 2>&1",
                "sessionId": 86965,
                "count": 1,
            },
        )

    def test_ui_task_passes_codex_plan_to_card_row(self) -> None:
        row = BeamApi().ui_task(
            "session:codex:test",
            {
                "id": "session:codex:test",
                "tool": "codex",
                "title": "Build release",
                "cwd": "/tmp/beam",
                "status": "running",
                "updated_at": datetime.fromtimestamp(1_782_897_300).isoformat(),
                "plan": {
                    "items": [
                        {"step": "Inspect current card", "status": "completed"},
                        {"step": "Render plan chip", "status": "in_progress"},
                        {"step": "Run tests", "status": "pending"},
                    ],
                    "open": 2,
                    "completed": 1,
                    "total": 3,
                },
            },
        )

        self.assertEqual(row["plan"]["open"], 2)
        self.assertEqual(row["plan"]["completed"], 1)
        self.assertEqual(row["plan"]["total"], 3)
        self.assertEqual(
            row["plan"]["items"],
            [
                {"step": "Inspect current card", "status": "completed"},
                {"step": "Render plan chip", "status": "in_progress"},
                {"step": "Run tests", "status": "pending"},
            ],
        )

    def test_session_card_contains_plan_toggle_ui(self) -> None:
        html_path = Path(__file__).resolve().parents[1] / "beam" / "resources" / "beam.html"
        html = html_path.read_text()

        self.assertIn("planExpanded", html)
        self.assertIn("plan-chip", html)
        self.assertIn("plan-panel", html)

    def test_background_terminal_context_menu_does_not_offer_resume(self) -> None:
        html_path = Path(__file__).resolve().parents[1] / "beam" / "resources" / "beam.html"
        html = html_path.read_text()
        branch = html.split('if (virtualType === "background-terminal") {', 1)[1].split(
            'openMenu(card.querySelector(".title")?.textContent || "会话"',
            1,
        )[0]

        self.assertIn('label: "打开父会话终端"', branch)
        self.assertNotIn("resume_task", branch)
        self.assertNotIn("恢复会话", branch)

    def test_resume_rejects_background_terminal_virtual_task_id(self) -> None:
        result = BeamApi().resume_task("session:codex:test:background-terminal:86965")

        self.assertEqual(result["message"], "后台终端是脚本任务，不支持恢复 AI 会话")


if __name__ == "__main__":
    unittest.main()
