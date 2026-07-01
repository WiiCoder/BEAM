from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from beam.discovery import claude_running_agents


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


class ClaudeRunningAgentsTests(unittest.TestCase):
    def count_for(self, rows: list[dict]) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            write_jsonl(path, rows)
            with patch("beam.discovery.claude_session_log", return_value=path):
                return claude_running_agents("session")

    def test_background_agent_does_not_count_main_agent(self) -> None:
        count = self.count_for(
            [
                {
                    "message": {
                        "content": [
                            {"type": "tool_use", "name": "Task", "id": "toolu_1"},
                        ],
                    },
                },
                {
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": "Async agent launched successfully",
                            },
                        ],
                    },
                },
            ]
        )

        self.assertEqual(count, 1)

    def test_plain_busy_session_has_no_sub_agent_badge_count(self) -> None:
        self.assertEqual(self.count_for([]), 0)

    def test_finished_background_agent_is_not_counted(self) -> None:
        count = self.count_for(
            [
                {
                    "message": {
                        "content": [
                            {"type": "tool_use", "name": "Task", "id": "toolu_1"},
                        ],
                    },
                },
                {
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": "Async agent launched successfully",
                            },
                        ],
                    },
                },
                {
                    "message": {
                        "content": "<task-notification><tool-use-id>toolu_1</tool-use-id></task-notification>",
                    },
                },
            ]
        )

        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
