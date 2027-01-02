"""GitHub Actions helper for `assigned` label syncing and 48-hour assignment reminders.

Uses only the Python 3.10+ standard library and GitHub's native Issue Timeline API
so assignment timestamps and PR references stay authoritative with zero external state.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ASSIGNED_LABEL = "assigned"
ASSIGNED_LABEL_COLOR = "6e7681"
ASSIGNED_LABEL_DESCRIPTION = "Issue is currently assigned to a contributor"
API_BASE = "https://api.github.com"
API_VERSION = "2022-11-28"
DEFAULT_REMINDER_HOURS = 48.0

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_REMINDER_MARKER_RE = re.compile(
    r"<!--\s*buttress-48h-reminder\s+issue=(\d+)\s+assignee=([^\s>]+)\s+assigned_at=([^\s>]+)\s*-->"
)


@dataclass(frozen=True)
class ReminderCandidate:
    """An overdue issue assignment eligible for an automated reminder comment."""

    issue_number: int
    assignee: str
    assigned_at: str
    marker: str
    comment_body: str


def parse_iso_timestamp(raw: str) -> datetime:
    """Parse a GitHub ISO-8601 timestamp into a timezone-aware UTC datetime (Python 3.10-safe)."""
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a datetime as canonical GitHub UTC ISO-8601 string."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_reminder_marker(issue_number: int, assignee: str, assigned_at: str) -> str:
    """Build the deterministic HTML comment marker used to deduplicate reminders."""
    canonical_at = format_utc_timestamp(parse_iso_timestamp(assigned_at))
    return (
        f"<!-- buttress-48h-reminder issue={issue_number} "
        f"assignee={assignee.lower()} assigned_at={canonical_at} -->"
    )


def build_reminder_comment(issue_number: int, assignee: str, assigned_at: str) -> tuple[str, str]:
    """Return (deduplication_marker, markdown_body) for a 48-hour reminder comment."""
    marker = build_reminder_marker(issue_number, assignee, assigned_at)
    body = (
        f"{marker}\n"
        f"Hi @{assignee}! This is an automated reminder that 48 hours have passed since this "
        "issue was assigned to you. Please submit your PR or share a progress update with the "
        "maintainer. If you need additional time, please communicate with the maintainer. Thanks!"
    )
    return marker, body


def compute_assigned_label_action(
    *,
    state: str,
    assignees: list[str],
    labels: list[str],
) -> str:
    """Return 'add', 'remove', or 'noop' to keep the `assigned` label in sync.

    - Open issue with >= 1 assignee -> ensure `assigned` label is present.
    - Open issue with 0 assignees -> ensure `assigned` label is absent.
    - Closed issue -> remove `assigned` label if present (other labels remain untouched).
    """
    has_label = any(name.lower() == ASSIGNED_LABEL for name in labels)
    is_open = state.lower() == "open"
    should_have_label = is_open and len(assignees) > 0

    if should_have_label and not has_label:
        return "add"
    if not should_have_label and has_label:
        return "remove"
    return "noop"


def extract_active_assignment_times(
    timeline_events: list[dict[str, Any]],
    current_assignees: list[str],
) -> dict[str, tuple[str, datetime]]:
    """Return {assignee_lower: (canonical_login, latest_active_assigned_at)} from timeline events.

    Each assignee is tracked independently: unassigning clears their active timestamp,
    and reassigning records the newer assignment timestamp (resetting the 48-hour clock).
    """
    current_map = {login.lower(): login for login in current_assignees if login}
    if not current_map:
        return {}

    relevant: list[tuple[datetime, int, str, str]] = []
    for idx, event in enumerate(timeline_events):
        ev_type = event.get("event")
        if ev_type not in ("assigned", "unassigned"):
            continue
        assignee_obj = event.get("assignee")
        created_at = event.get("created_at")
        if not isinstance(assignee_obj, dict) or not isinstance(created_at, str):
            continue
        login = assignee_obj.get("login")
        if not isinstance(login, str) or login.lower() not in current_map:
            continue
        relevant.append((parse_iso_timestamp(created_at), idx, ev_type, login.lower()))

    relevant.sort(key=lambda item: (item[0], item[1]))

    active: dict[str, datetime] = {}
    for ts, _idx, ev_type, login_key in relevant:
        if ev_type == "assigned":
            active[login_key] = ts
        elif ev_type == "unassigned":
            active.pop(login_key, None)

    return {
        login_key: (current_map[login_key], ts)
        for login_key, ts in active.items()
    }


def has_active_or_merged_pr_reference(timeline_events: list[dict[str, Any]]) -> bool:
    """Return True if timeline contains a cross-referenced PR that is open or merged."""
    for event in timeline_events:
        if event.get("event") != "cross-referenced":
            continue
        source = event.get("source")
        if not isinstance(source, dict):
            continue
        src_issue = source.get("issue")
        if not isinstance(src_issue, dict):
            continue
        pr_info = src_issue.get("pull_request")
        if not isinstance(pr_info, dict):
            continue
        state = str(src_issue.get("state") or "").lower()
        merged_at = pr_info.get("merged_at")
        if state == "open" or bool(merged_at):
            return True
    return False


def existing_reminder_markers(comments: list[dict[str, Any]]) -> set[tuple[int, str, str]]:
    """Extract (issue_number, assignee_lower, canonical_assigned_at) tuples from reminder markers."""
    found: set[tuple[int, str, str]] = set()
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str):
            continue
        for match in _REMINDER_MARKER_RE.finditer(body):
            issue_num = int(match.group(1))
            assignee_key = match.group(2).lower()
            try:
                canonical_at = format_utc_timestamp(parse_iso_timestamp(match.group(3)))
            except ValueError:
                canonical_at = match.group(3)
            found.add((issue_num, assignee_key, canonical_at))
    return found


def find_overdue_reminders(
    *,
    issue: dict[str, Any],
    timeline_events: list[dict[str, Any]],
    comments: list[dict[str, Any]],
    now: datetime,
    reminder_hours: float = DEFAULT_REMINDER_HOURS,
) -> list[ReminderCandidate]:
    """Evaluate a single open issue and return any due, non-duplicate reminders."""
    if str(issue.get("state") or "").lower() != "open":
        return []
    if "pull_request" in issue:
        return []

    raw_assignees = issue.get("assignees") or []
    current_assignees = [
        str(a["login"])
        for a in raw_assignees
        if isinstance(a, dict) and isinstance(a.get("login"), str) and a["login"]
    ]
    if not current_assignees:
        return []

    if has_active_or_merged_pr_reference(timeline_events):
        return []

    issue_number = int(issue["number"])
    active_times = extract_active_assignment_times(timeline_events, current_assignees)
    if not active_times:
        return []

    sent_markers = existing_reminder_markers(comments)
    threshold = timedelta(hours=reminder_hours)
    now_utc = now.astimezone(timezone.utc)
    candidates: list[ReminderCandidate] = []

    for login_key in sorted(active_times.keys()):
        canonical_login, assigned_dt = active_times[login_key]
        if (now_utc - assigned_dt) < threshold:
            continue
        canonical_at = format_utc_timestamp(assigned_dt)
        if (issue_number, login_key, canonical_at) in sent_markers:
            continue
        marker, body = build_reminder_comment(issue_number, canonical_login, canonical_at)
        candidates.append(
            ReminderCandidate(
                issue_number=issue_number,
                assignee=canonical_login,
                assigned_at=canonical_at,
                marker=marker,
                comment_body=body,
            )
        )

    return candidates


class GitHubClient:
    """Minimal GitHub REST API client using Python stdlib only."""

    def __init__(self, token: str, api_base: str = API_BASE) -> None:
        self._token = token
        self._api_base = api_base.rstrip("/")
        self._allowed_host = urllib.parse.urlparse(self._api_base).netloc

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        payload: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> tuple[int, Any, str]:
        if path_or_url.startswith("https://") or path_or_url.startswith("http://"):
            parsed = urllib.parse.urlparse(path_or_url)
            if parsed.netloc != self._allowed_host:
                raise RuntimeError(f"Refusing redirect/pagination URL to unexpected host: {parsed.netloc}")
            url = path_or_url
        else:
            url = f"{self._api_base}/{path_or_url.lstrip('/')}"

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "buttress-issue-automation",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                link_header = resp.headers.get("Link", "")
                return int(resp.status), (json.loads(raw) if raw.strip() else None), link_header
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return 404, None, ""
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"GitHub API {method.upper()} {url} failed ({exc.code}): {err_body}") from exc

    def get_paginated(self, path: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_target: str | None = path
        while next_target:
            _status, page, link_header = self.request("GET", next_target)
            if isinstance(page, list):
                items.extend(entry for entry in page if isinstance(entry, dict))
            match = _NEXT_LINK_RE.search(link_header)
            next_target = match.group(1) if match else None
        return items


def _ensure_assigned_label_exists(client: GitHubClient, repo: str) -> None:
    status, _data, _link = client.request(
        "GET",
        f"/repos/{repo}/labels/{urllib.parse.quote(ASSIGNED_LABEL, safe='')}",
        allow_404=True,
    )
    if status == 404:
        client.request(
            "POST",
            f"/repos/{repo}/labels",
            payload={
                "name": ASSIGNED_LABEL,
                "color": ASSIGNED_LABEL_COLOR,
                "description": ASSIGNED_LABEL_DESCRIPTION,
            },
        )
        print(f"[info] Created missing label '{ASSIGNED_LABEL}' in {repo}.")


def cmd_sync_assigned_label(args: argparse.Namespace) -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GITHUB_TOKEN environment variable is required.")

    issue_number = args.issue_number
    if issue_number is None:
        event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
        if not event_path or not Path(event_path).is_file():
            raise RuntimeError("Provide --issue-number or set GITHUB_EVENT_PATH.")
        event_payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
        issue_obj = event_payload.get("issue")
        if not isinstance(issue_obj, dict) or "number" not in issue_obj:
            raise RuntimeError("Event payload does not contain an issue number.")
        issue_number = int(issue_obj["number"])

    client = GitHubClient(token)
    _status, issue, _link = client.request("GET", f"/repos/{args.repo}/issues/{issue_number}")
    if not isinstance(issue, dict) or "pull_request" in issue:
        print(f"[info] #{issue_number} is not a standard issue; skipping.")
        return 0

    assignees = [
        str(a["login"])
        for a in (issue.get("assignees") or [])
        if isinstance(a, dict) and isinstance(a.get("login"), str)
    ]
    labels = [
        str(lbl["name"])
        for lbl in (issue.get("labels") or [])
        if isinstance(lbl, dict) and isinstance(lbl.get("name"), str)
    ]
    state = str(issue.get("state") or "")
    action = compute_assigned_label_action(state=state, assignees=assignees, labels=labels)

    if action == "noop":
        print(f"[info] #{issue_number} (state={state}, assignees={len(assignees)}): no label change needed.")
        return 0

    if args.dry_run:
        print(f"[dry-run] #{issue_number}: would {action} label '{ASSIGNED_LABEL}'.")
        return 0

    if action == "add":
        _ensure_assigned_label_exists(client, args.repo)
        client.request(
            "POST",
            f"/repos/{args.repo}/issues/{issue_number}/labels",
            payload={"labels": [ASSIGNED_LABEL]},
        )
        print(f"[ok] Added label '{ASSIGNED_LABEL}' to #{issue_number}.")
    elif action == "remove":
        client.request(
            "DELETE",
            f"/repos/{args.repo}/issues/{issue_number}/labels/{urllib.parse.quote(ASSIGNED_LABEL, safe='')}",
            allow_404=True,
        )
        print(f"[ok] Removed label '{ASSIGNED_LABEL}' from #{issue_number}.")
    return 0


def cmd_check_reminders(args: argparse.Namespace) -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GITHUB_TOKEN environment variable is required.")

    client = GitHubClient(token)
    open_issues = client.get_paginated(f"/repos/{args.repo}/issues?state=open&per_page=100")
    assigned_issues = [
        issue
        for issue in open_issues
        if "pull_request" not in issue and bool(issue.get("assignees"))
    ]
    now = parse_iso_timestamp(args.now) if args.now else datetime.now(timezone.utc)
    print(f"[info] Checking {len(assigned_issues)} open assigned issue(s) at {format_utc_timestamp(now)}.")

    posted = 0
    for issue in assigned_issues:
        issue_number = int(issue["number"])
        timeline = client.get_paginated(f"/repos/{args.repo}/issues/{issue_number}/timeline?per_page=100")
        comments = client.get_paginated(f"/repos/{args.repo}/issues/{issue_number}/comments?per_page=100")
        candidates = find_overdue_reminders(
            issue=issue,
            timeline_events=timeline,
            comments=comments,
            now=now,
            reminder_hours=args.hours,
        )
        for cand in candidates:
            if args.dry_run:
                print(
                    f"[dry-run] Would remind @{cand.assignee} on #{cand.issue_number} "
                    f"(assigned_at={cand.assigned_at})."
                )
            else:
                client.request(
                    "POST",
                    f"/repos/{args.repo}/issues/{cand.issue_number}/comments",
                    payload={"body": cand.comment_body},
                )
                print(
                    f"[ok] Reminded @{cand.assignee} on #{cand.issue_number} "
                    f"(assigned_at={cand.assigned_at})."
                )
            posted += 1

    print(f"[info] Completed reminder sweep ({posted} reminder(s) {'planned' if args.dry_run else 'posted'}).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Buttress issue label and reminder automation.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser("sync-assigned-label", help="Sync the `assigned` label for an issue.")
    sync_parser.add_argument("--repo", required=True, help="Repository in owner/name format.")
    sync_parser.add_argument("--issue-number", type=int, default=None, help="Issue number override.")
    sync_parser.add_argument("--dry-run", action="store_true", help="Log planned change without mutating GitHub.")
    sync_parser.set_defaults(func=cmd_sync_assigned_label)

    rem_parser = subparsers.add_parser("check-reminders", help="Post 48-hour reminders for assigned issues.")
    rem_parser.add_argument("--repo", required=True, help="Repository in owner/name format.")
    rem_parser.add_argument("--hours", type=float, default=DEFAULT_REMINDER_HOURS, help="Deadline threshold in hours.")
    rem_parser.add_argument("--now", type=str, default=None, help="Optional ISO-8601 current timestamp override.")
    rem_parser.add_argument("--dry-run", action="store_true", help="Log planned reminders without posting comments.")
    rem_parser.set_defaults(func=cmd_check_reminders)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
