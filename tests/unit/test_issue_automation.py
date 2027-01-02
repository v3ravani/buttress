"""Unit tests for scripts/issue_automation.py (assigned label sync & 48-hour reminders)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "issue_automation.py"
_SPEC = importlib.util.spec_from_file_location("issue_automation", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
issue_automation: Any = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = issue_automation
_SPEC.loader.exec_module(issue_automation)


def _ts(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)


class TestAssignedLabelSync:
    """Verify `assigned` label transitions preserve other labels and handle edge cases."""

    def test_assign_adds_label_when_missing(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=["alice"],
                labels=["bug", "wocs", "woc-2027"],
            )
            == "add"
        )

    def test_reassign_keeps_label(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=["bob"],
                labels=["assigned", "wocs"],
            )
            == "noop"
        )

    def test_unassign_sole_assignee_removes_label(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=[],
                labels=["assigned", "wocs", "woc-2027"],
            )
            == "remove"
        )

    def test_multiple_assignees_keeps_label_until_all_removed(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=["alice", "bob"],
                labels=["assigned"],
            )
            == "noop"
        )
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=["bob"],
                labels=["assigned"],
            )
            == "noop"
        )
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=[],
                labels=["assigned"],
            )
            == "remove"
        )

    def test_closed_issue_removes_assigned_label(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="closed",
                assignees=["alice"],
                labels=["assigned", "wocs"],
            )
            == "remove"
        )
        assert (
            issue_automation.compute_assigned_label_action(
                state="closed",
                assignees=["alice"],
                labels=["wocs"],
            )
            == "noop"
        )

    def test_reopened_issue_with_assignee_restores_label(self) -> None:
        assert (
            issue_automation.compute_assigned_label_action(
                state="open",
                assignees=["alice"],
                labels=["wocs"],
            )
            == "add"
        )

    def test_ensure_label_creates_only_when_missing(self) -> None:
        client = MagicMock()
        client.request.side_effect = [(200, {"name": "assigned"}, "")]
        issue_automation._ensure_assigned_label_exists(client, "v3ravani/buttress")
        assert client.request.call_count == 1

        client.reset_mock()
        client.request.side_effect = [(404, None, ""), (201, {"name": "assigned"}, "")]
        issue_automation._ensure_assigned_label_exists(client, "v3ravani/buttress")
        assert client.request.call_count == 2
        assert client.request.call_args_list[1].args[0] == "POST"
        assert client.request.call_args_list[1].kwargs["payload"]["name"] == "assigned"


class TestFortyEightHourReminders:
    """Verify timeline-based 48-hour reminders, resets, PR checks, and idempotency."""

    def test_no_reminder_before_48_hours(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": [{"login": "alice"}]}
        timeline = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"}
        ]
        reminders = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-02T23:59:59Z"),
        )
        assert reminders == []

    def test_posts_reminder_at_48_hours_without_pr(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": [{"login": "Alice"}]}
        timeline = [
            {"event": "assigned", "assignee": {"login": "Alice"}, "created_at": "2027-01-01T00:00:00Z"}
        ]
        reminders = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-03T00:00:00Z"),
        )
        assert len(reminders) == 1
        assert reminders[0].assignee == "Alice"
        assert "Hi @Alice!" in reminders[0].comment_body
        assert "48 hours" in reminders[0].comment_body
        assert reminders[0].marker in reminders[0].comment_body

    def test_no_duplicate_reminder_on_rerun(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": [{"login": "alice"}]}
        timeline = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"}
        ]
        first = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-03T01:00:00Z"),
        )
        assert len(first) == 1
        second = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[{"body": first[0].comment_body}],
            now=_ts("2027-01-04T00:00:00Z"),
        )
        assert second == []

    def test_open_or_merged_pr_suppresses_reminder(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": [{"login": "alice"}]}
        for pr_state, merged_at in (("open", None), ("closed", "2027-01-02T12:00:00Z")):
            timeline = [
                {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"},
                {
                    "event": "cross-referenced",
                    "source": {
                        "issue": {
                            "state": pr_state,
                            "pull_request": {"merged_at": merged_at},
                        }
                    },
                },
            ]
            reminders = issue_automation.find_overdue_reminders(
                issue=issue,
                timeline_events=timeline,
                comments=[],
                now=_ts("2027-01-05T00:00:00Z"),
            )
            assert reminders == []

    def test_closed_unmerged_pr_does_not_suppress_reminder(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": [{"login": "bob"}]}
        timeline = [
            {
                "event": "cross-referenced",
                "source": {"issue": {"state": "closed", "pull_request": {"merged_at": None}}},
            },
            {"event": "assigned", "assignee": {"login": "bob"}, "created_at": "2027-01-01T00:00:00Z"},
        ]
        reminders = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-03T02:00:00Z"),
        )
        assert len(reminders) == 1
        assert reminders[0].assignee == "bob"

    def test_unassigned_before_deadline_skips_reminder(self) -> None:
        issue = {"number": 10, "state": "open", "assignees": []}
        timeline = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"},
            {"event": "unassigned", "assignee": {"login": "alice"}, "created_at": "2027-01-02T00:00:00Z"},
        ]
        reminders = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-05T00:00:00Z"),
        )
        assert reminders == []

    def test_reassignment_resets_deadline_for_new_and_returning_assignee(self) -> None:
        issue_new = {"number": 10, "state": "open", "assignees": [{"login": "bob"}]}
        timeline_new = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"},
            {"event": "unassigned", "assignee": {"login": "alice"}, "created_at": "2027-01-02T00:00:00Z"},
            {"event": "assigned", "assignee": {"login": "bob"}, "created_at": "2027-01-02T00:00:00Z"},
        ]
        # Only 25h elapsed for bob, even though alice was assigned 49h ago
        assert (
            issue_automation.find_overdue_reminders(
                issue=issue_new,
                timeline_events=timeline_new,
                comments=[],
                now=_ts("2027-01-03T01:00:00Z"),
            )
            == []
        )
        # After bob reaches 48h, remind bob
        bob_reminders = issue_automation.find_overdue_reminders(
            issue=issue_new,
            timeline_events=timeline_new,
            comments=[],
            now=_ts("2027-01-04T00:00:00Z"),
        )
        assert [r.assignee for r in bob_reminders] == ["bob"]

        # Same user unassigned and reassigned gets a fresh marker timestamp
        old_marker, old_body = issue_automation.build_reminder_comment(
            10, "alice", "2027-01-01T00:00:00Z"
        )
        issue_same = {"number": 10, "state": "open", "assignees": [{"login": "alice"}]}
        timeline_same = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"},
            {"event": "unassigned", "assignee": {"login": "alice"}, "created_at": "2027-01-04T00:00:00Z"},
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-05T00:00:00Z"},
        ]
        assert (
            issue_automation.find_overdue_reminders(
                issue=issue_same,
                timeline_events=timeline_same,
                comments=[{"body": old_body}],
                now=_ts("2027-01-06T12:00:00Z"),
            )
            == []
        )
        new_reminders = issue_automation.find_overdue_reminders(
            issue=issue_same,
            timeline_events=timeline_same,
            comments=[{"body": old_body}],
            now=_ts("2027-01-07T00:00:00Z"),
        )
        assert len(new_reminders) == 1
        assert new_reminders[0].marker != old_marker

    def test_multiple_assignees_tracked_independently(self) -> None:
        issue = {
            "number": 20,
            "state": "open",
            "assignees": [{"login": "alice"}, {"login": "bob"}],
        }
        timeline = [
            {"event": "assigned", "assignee": {"login": "alice"}, "created_at": "2027-01-01T00:00:00Z"},
            {"event": "assigned", "assignee": {"login": "bob"}, "created_at": "2027-01-02T12:00:00Z"},
        ]
        reminders = issue_automation.find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=[],
            now=_ts("2027-01-03T01:00:00Z"),
        )
        assert [r.assignee for r in reminders] == ["alice"]

    def test_github_client_blocks_cross_host_pagination(self) -> None:
        client = issue_automation.GitHubClient("fake-token")
        with pytest.raises(RuntimeError, match="unexpected host"):
            client.request("GET", "https://evil.example/repos/x/y/issues")
