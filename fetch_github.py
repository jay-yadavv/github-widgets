#!/usr/bin/env python3
"""GitHub fetcher for the jay.github-desktop Omarchy shell widget.

Uses conditional HTTP (ETag / Last-Modified) for notifications and TTL-gated
GraphQL caching for the contribution calendar and PR/Issue state enrichment.

Adds Impact Score: weights merged PRs, reviews, docs, triage, and maintenance
higher than raw commits with diminishing returns and daily soft cap.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

CALENDAR_TTL_SECS = 900  # 15 minutes
NOTIF_TTL_SECS = 30      # 30 seconds (304 responses do not consume rate limit)
NOTIF_FILTER_VERSION = 2
MAX_WEEKS = 24
MAX_NOTIFICATIONS = 8
FETCH_NOTIF_COUNT = 50
GH_TIMEOUT_SECS = 12

# Impact Score configuration
IMPACT_WEIGHTS: dict[str, float] = {
    "pr_merged": 12.0,
    "pr_opened": 4.5,
    "review": 8.0,
    "docs": 6.5,
    "triage": 4.0,
    "maintenance": 5.0,
    "release": 7.0,
    "commit_unit": 1.2,
}
IMPACT_DAILY_COMMIT_SOFT_CAP = 4
IMPACT_MAX_EVENTS_SCORED = 250

ALLOWED_SUBJECT_TYPES = frozenset({"PullRequest", "Issue"})
EXCLUDED_REASONS = frozenset({"subscribed", "ci_activity"})

SAFE_REPO_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
API_SUBJECT_RE = re.compile(
    r"^https://api\.github\.com/repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(pulls|issues)/(\d+)$"
)
API_COMMIT_RE = re.compile(
    r"^https://api\.github\.com/repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/commits/([0-9a-fA-F]{7,40})$"
)
SAFE_HTML_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_./#-]+$")

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

CATEGORIES: tuple[str, ...] = ("code", "reviews", "docs", "triage", "maintenance")

DOCS_PATH_RE = re.compile(
    r"(^|/)(readme|changelog|contributing|license|docs?|wiki|guides?|tutorials?)([./_-]|$)"
    r"|\.(md|mdx|rst|adoc|txt)$",
    re.IGNORECASE,
)
DOCS_TEXT_RE = re.compile(
    r"\b(docs?|documentation|readme|changelog|guide|tutorial|typo|spelling|docstring|wiki)\b",
    re.IGNORECASE,
)

MAINT_PATH_RE = re.compile(
    r"(^|/)(\.github|\.gitlab-ci|\.woodpecker|ci|scripts|build|docker|makefile|pyproject\.toml|"
    r"package(-lock)?\.json|cargo\.(toml|lock)|go\.(mod|sum)|renovate|dependabot)",
    re.IGNORECASE,
)
MAINT_TEXT_RE = re.compile(
    r"\b(chore|ci|cd|workflow|deps?|dependency|dependencies|bump|upgrade|dependabot|renovate|"
    r"release|lint|format|refactor|cleanup|build|docker|flake|nix|packaging|maint)\b",
    re.IGNORECASE,
)


def classify_event_category(
    *,
    kind: str,
    title: str = "",
    labels: tuple[str, ...] = (),
    paths: tuple[str, ...] = (),
) -> str:
    """Classify a normalized event into one of the 5 core categories.

    Priority order:
    1. Explicit review events -> 'reviews'
    2. Explicit issue/triage events -> 'triage' (unless clearly docs/maint by labels)
    3. Explicit release events -> 'maintenance'
    4. Docs match on paths, labels, or conventional title -> 'docs'
    5. Maintenance match on paths, labels, or conventional title -> 'maintenance'
    6. Fallback -> 'code'
    """
    k = str(kind or "").strip().lower()
    lowered_labels = [str(lb).strip().lower() for lb in labels if lb]
    path_list = [str(p).strip() for p in paths if p]
    title_str = str(title or "").strip()

    if k in {"review", "pr_review", "mr_review", "review_comment", "approval"}:
        return "reviews"

    if k in {"issue_triage", "issue_opened", "issue_closed", "issue_comment", "triage"}:
        if any(lb in {"documentation", "docs"} for lb in lowered_labels):
            return "docs"
        return "triage"

    if k in {"release", "tag", "maintenance", "ci_fix", "deps"}:
        return "maintenance"

    # Check labels for explicit category signal
    if any(lb in {"documentation", "docs", "doc"} for lb in lowered_labels):
        return "docs"
    if any(
        lb in {"dependencies", "ci", "build", "maintenance", "chore", "release", "security"}
        for lb in lowered_labels
    ):
        return "maintenance"

    # Check changed file paths if available (strong signal when all/most paths are docs or CI)
    if path_list:
        doc_hits = sum(1 for p in path_list if DOCS_PATH_RE.search(p))
        maint_hits = sum(1 for p in path_list if MAINT_PATH_RE.search(p))
        if doc_hits == len(path_list) or (doc_hits > 0 and doc_hits >= len(path_list) * 0.7):
            return "docs"
        if maint_hits == len(path_list) or (maint_hits > 0 and maint_hits >= len(path_list) * 0.7):
            return "maintenance"

    # Check conventional commit / PR title prefixes and strong keywords
    if re.match(r"^(docs?)(\([^)]+\))?:", title_str, re.IGNORECASE) or DOCS_TEXT_RE.search(title_str):
        # Avoid misclassifying "fix doc parser bug" if it starts with fix/feat unless clearly doc-only
        if not re.match(r"^(feat|fix|perf)(\([^)]+\))?:", title_str, re.IGNORECASE):
            return "docs"

    if re.match(r"^(chore|ci|build|deps?|release|style)(\([^)]+\))?:", title_str, re.IGNORECASE):
        return "maintenance"
    if MAINT_TEXT_RE.search(title_str) and not re.match(
        r"^(feat|fix)(\([^)]+\))?:", title_str, re.IGNORECASE
    ):
        return "maintenance"

    return "code"


def _empty_category_counts() -> dict[str, int]:
    return {cat: 0 for cat in CATEGORIES}


def _empty_category_scores() -> dict[str, float]:
    return {cat: 0.0 for cat in CATEGORIES}


def score_event(
    kind: str,
    category: str,
    comments_count: int = 0,
    count: int = 1,
    weights: dict[str, float] | None = None,
) -> float:
    """Compute the impact points for a single normalized event."""
    w = {**IMPACT_WEIGHTS, **(weights or {})}

    if kind == "pr_merged":
        base = float(w["docs"] * 1.4 if category == "docs" else (w["maintenance"] * 1.3 if category == "maintenance" else w["pr_merged"]))
        collab_bonus = min(3.0, 0.5 * max(0, int(comments_count)))
        return round(base + collab_bonus, 2)

    if kind == "pr_opened":
        return round(float(w["docs"] if category == "docs" else (w["maintenance"] if category == "maintenance" else w["pr_opened"])), 2)

    if kind in {"review", "pr_review", "mr_review", "approval"}:
        depth_bonus = min(3.0, 0.75 * max(0, int(comments_count)))
        return round(float(w["review"]) + depth_bonus, 2)

    if kind in {"issue_triage", "issue_opened", "issue_closed", "issue_comment", "triage"}:
        return round(float(w["triage"]), 2)

    if kind == "release":
        return round(float(w["release"]), 2)

    if kind in {"docs", "maintenance"}:
        return round(float(w[kind]), 2)

    # Commit batch / raw commits use diminishing returns (log curve + soft cap)
    n = max(1, int(count))
    effective_commits = min(float(IMPACT_DAILY_COMMIT_SOFT_CAP), math.log1p(n) * 1.55)
    base_unit = float(w["commit_unit"])
    if category == "docs":
        base_unit *= 1.15
    elif category == "maintenance":
        base_unit *= 1.05
    return round(effective_commits * base_unit, 2)


def compute_impact_summary(
    events: list[dict[str, Any]],
    daily_counts: dict[str, int],
    today_iso: str,
    last7_dates: set[str],
    last30_dates: set[str],
    impact_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute cross-platform Impact Score, category breakdown, and daily impact series."""
    cfg = impact_config or {}
    weights = {**IMPACT_WEIGHTS, **(cfg.get("weights") or {})}
    max_events = int(cfg.get("maxEventsScored") or IMPACT_MAX_EVENTS_SCORED)
    daily_commit_cap = int(cfg.get("dailyCommitSoftCap") or IMPACT_DAILY_COMMIT_SOFT_CAP)

    category_counts = _empty_category_counts()
    category_scores = _empty_category_scores()
    daily_impact: dict[str, float] = defaultdict(float)
    daily_commit_score: dict[str, float] = defaultdict(float)

    scored_events = events[:max_events]
    seen_event_dates: set[str] = set()
    event_daily_raw: dict[str, int] = defaultdict(int)

    for ev in scored_events:
        pts = score_event(
            kind=ev.get("kind", ""),
            category=ev.get("category", "code"),
            comments_count=ev.get("comments_count", 0),
            count=ev.get("count", 1),
            weights=weights,
        )
        cat = ev.get("category", "code")
        if cat not in CATEGORIES:
            cat = "code"

        # Apply per-day commit soft cap so commit bursts remain bounded
        if ev.get("kind") == "commit_batch":
            cap_points = daily_commit_cap * float(weights["commit_unit"])
            remaining = max(0.0, cap_points - daily_commit_score[ev.get("date", "")])
            pts = min(pts, remaining)
            daily_commit_score[ev.get("date", "")] += pts

        category_counts[cat] += max(1, int(ev.get("count", 1)))
        category_scores[cat] = round(category_scores[cat] + pts, 2)
        if ev.get("date"):
            daily_impact[ev["date"]] = round(daily_impact[ev["date"]] + pts, 2)
            seen_event_dates.add(ev["date"])
            event_daily_raw[ev["date"]] += max(1, int(ev.get("count", 1)))

    # For calendar days outside the detailed event window, apply diminishing
    # log-based baseline impact so historical consistency is fairly reflected
    # without letting raw commit counts dominate high-value PR/review work.
    baseline_unit = float(weights["commit_unit"])
    for date_iso, count in daily_counts.items():
        if count <= 0:
            continue
        unaccounted = max(0, int(count) - event_daily_raw.get(date_iso, 0))
        if unaccounted > 0:
            diminished = min(
                float(daily_commit_cap) * baseline_unit,
                math.log1p(unaccounted) * 1.45 * baseline_unit,
            )
            daily_impact[date_iso] = round(daily_impact[date_iso] + diminished, 2)
            if date_iso not in seen_event_dates:
                category_counts["code"] += unaccounted
                category_scores["code"] = round(category_scores["code"] + diminished, 2)

    total_score = round(sum(daily_impact.values()), 1)
    today_score = round(daily_impact.get(today_iso, 0.0), 1)
    last7_score = round(sum(daily_impact.get(d, 0.0) for d in last7_dates), 1)
    last30_score = round(sum(daily_impact.get(d, 0.0) for d in last30_dates), 1)

    total_cat_pts = sum(category_scores.values())
    categories_detail: dict[str, dict[str, Any]] = {}
    for cat in CATEGORIES:
        pts = round(category_scores[cat], 1)
        pct = round((pts / total_cat_pts) * 100.0, 1) if total_cat_pts > 0 else 0.0
        categories_detail[cat] = {
            "count": int(category_counts[cat]),
            "score": pts,
            "share": pct,
        }

    # Quality ratio: meaningful non-commit-only work vs total events
    meaningful_events = sum(
        1
        for ev in scored_events
        if ev.get("kind") in {"pr_merged", "review", "pr_review", "mr_review", "approval", "issue_triage", "release", "docs", "maintenance"}
    )
    total_scored = max(1, len(scored_events))
    signal_ratio = round(min(100.0, (meaningful_events / total_scored) * 100.0), 1) if scored_events else 0.0

    return {
        "total": int(round(total_score)),
        "exactTotal": total_score,
        "today": int(round(today_score)),
        "last7Days": int(round(last7_score)),
        "last30Days": int(round(last30_score)),
        "signalRatio": signal_ratio,
        "daily": {k: round(v, 2) for k, v in sorted(daily_impact.items())},
        "categories": categories_detail,
        "methodology": {
            "weights": weights,
            "dailyCommitSoftCap": daily_commit_cap,
            "formula": "Weighted sum of merged PRs, substantive reviews, docs, triage, and maintenance with logarithmic diminishing returns and daily soft cap on raw commits.",
        },
    }


CALENDAR_QUERY = """
{
  viewer {
    login
    contributionsCollection {
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
    }
  }
}
""".strip()

# GraphQL query to fetch recent contribution events for impact scoring
ACTIVITY_EVENTS_QUERY = """
query($from: DateTime!, $to: DateTime!) {
  viewer {
    login
    pullRequests(first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id
        number
        title
        state
        merged
        mergedAt
        closedAt
        createdAt
        updatedAt
        isDraft
        reviewDecision
        repository { nameWithOwner }
        reviews(first: 5) { nodes { id state submittedAt body comments { totalCount } } }
        comments { totalCount }
        labels(first: 10) { nodes { name } }
      }
    }
    pullRequestReviews(first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id
        state
        submittedAt
        body
        pullRequest { id number title state merged repository { nameWithOwner } }
        comments { totalCount }
      }
    }
    issues(first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id
        number
        title
        state
        createdAt
        updatedAt
        closedAt
        repository { nameWithOwner }
        comments { totalCount }
        labels(first: 10) { nodes { name } }
      }
    }
    issueComments(first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id
        body
        createdAt
        updatedAt
        issue { id number title state repository { nameWithOwner } }
      }
    }
    repositoriesContributedTo(first: 10, contributionTypes: [COMMIT, REPOSITORY], orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        nameWithOwner
        pushedAt
      }
    }
  }
}
""".strip()


def find_gh_binary(cached_bin: str = "") -> str:
    if cached_bin and os.path.isfile(cached_bin) and os.access(cached_bin, os.X_OK):
        return cached_bin
    home = Path.home()
    mise_root = home / ".local/share/mise/installs/gh/latest"
    if mise_root.is_dir():
        for candidate in mise_root.glob("*/bin/gh"):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    found = shutil.which("gh")
    if found:
        return found
    for candidate in (
        home / ".local/share/mise/shims/gh",
        home / ".local/bin/gh",
        Path("/opt/homebrew/bin/gh"),
        Path("/usr/local/bin/gh"),
        Path("/usr/bin/gh"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "gh"


def sanitize_text(value: Any, max_len: int) -> str:
    text = str(value or "")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[: max(1, max_len - 1)].rstrip() + "…"
    return text


def safe_github_url(url: Any) -> str:
    s = str(url or "").strip()
    if SAFE_HTML_URL_RE.match(s):
        return s
    return "https://github.com/notifications"


def api_to_html_url(subject_url: Any, repo_full_name: str, subject_type: str) -> str:
    raw = str(subject_url or "").strip()
    m = API_SUBJECT_RE.match(raw)
    if m:
        owner, repo, kind, num = m.groups()
        web_kind = "pull" if kind == "pulls" else "issues"
        return safe_github_url(f"https://github.com/{owner}/{repo}/{web_kind}/{num}")

    m_commit = API_COMMIT_RE.match(raw)
    if m_commit:
        owner, repo, sha = m_commit.groups()
        return safe_github_url(f"https://github.com/{owner}/{repo}/commit/{sha}")

    if "/" in repo_full_name:
        owner, repo = repo_full_name.split("/", 1)
        if SAFE_REPO_PART_RE.match(owner) and SAFE_REPO_PART_RE.match(repo):
            if subject_type == "Release":
                return safe_github_url(f"https://github.com/{owner}/{repo}/releases")
            if subject_type == "CheckSuite":
                return safe_github_url(f"https://github.com/{owner}/{repo}/actions")
            return safe_github_url(f"https://github.com/{owner}/{repo}")
    return "https://github.com/notifications"


def cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    path = base / "omarchy" / "jay.github-desktop"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_json(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def atomic_write_json(path: Path, data: Any) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, separators=(",", ":"), ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def run_gh(gh_bin: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [gh_bin, *args],
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT_SECS,
        check=False,
    )


def compute_streaks(all_days: list[dict[str, Any]], today_iso: str) -> dict[str, int]:
    if not all_days:
        return {"today": 0, "last7Days": 0, "currentStreak": 0, "longestStreak": 0}

    ordered = sorted(all_days, key=lambda d: str(d.get("date", "")))
    today_count = 0
    for d in ordered:
        if d.get("date") == today_iso:
            today_count = int(d.get("contributionCount") or 0)
            break

    last7 = sum(int(d.get("contributionCount") or 0) for d in ordered[-7:])

    longest = 0
    running = 0
    for d in ordered:
        if int(d.get("contributionCount") or 0) > 0:
            running += 1
            if running > longest:
                longest = running
        else:
            running = 0

    filtered = [d for d in ordered if str(d.get("date", "")) <= today_iso]
    current = 0
    if filtered:
        idx = len(filtered) - 1
        if filtered[idx].get("date") == today_iso and int(filtered[idx].get("contributionCount") or 0) == 0:
            idx -= 1
        while idx >= 0 and int(filtered[idx].get("contributionCount") or 0) > 0:
            current += 1
            idx -= 1

    return {
        "today": today_count,
        "last7Days": last7,
        "currentStreak": current,
        "longestStreak": longest,
    }


def _normalize_events(payload: dict[str, Any], today_iso: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Extract and normalize contribution events from GitHub GraphQL response."""
    viewer = payload.get("data", {}).get("viewer") or {}
    events: list[dict[str, Any]] = []
    daily_counts: dict[str, int] = defaultdict(int)

    # Merged PRs
    for pr in (viewer.get("pullRequests") or {}).get("nodes", []):
        if not pr or pr.get("state") != "MERGED" or not pr.get("mergedAt"):
            continue
        repo = (pr.get("repository") or {}).get("nameWithOwner") or ""
        merged_date = pr["mergedAt"][:10]
        labels = tuple(
            lb["name"] for lb in ((pr.get("labels") or {}).get("nodes") or []) if lb and lb.get("name")
        )
        cat = classify_event_category(
            kind="pr_merged",
            title=pr.get("title", ""),
            labels=labels,
        )
        events.append({
            "id": f"gh-pr-{pr['number']}",
            "kind": "pr_merged",
            "category": cat,
            "title": sanitize_text(pr.get("title", ""), 120),
            "repo": repo,
            "date": merged_date,
            "timestamp": pr["mergedAt"],
            "url": f"https://github.com/{repo}/pull/{pr['number']}",
            "count": 1,
            "comments_count": int((pr.get("comments") or {}).get("totalCount") or 0),
            "merged": True,
        })
        daily_counts[merged_date] += 1

    # PR Reviews (substantive reviews)
    for review in (viewer.get("pullRequestReviews") or {}).get("nodes", []):
        if not review or review.get("state") not in {"APPROVED", "COMMENTED", "CHANGES_REQUESTED"}:
            continue
        pr = review.get("pullRequest") or {}
        if not pr:
            continue
        repo = (pr.get("repository") or {}).get("nameWithOwner") or ""
        review_date = review["submittedAt"][:10]
        events.append({
            "id": f"gh-review-{review['id'][-12:]}",
            "kind": "review",
            "category": "reviews",
            "title": sanitize_text(f"Reviewed: {pr.get('title', '')}", 120),
            "repo": repo,
            "date": review_date,
            "timestamp": review["submittedAt"],
            "url": f"https://github.com/{repo}/pull/{pr['number']}",
            "count": 1,
            "comments_count": int((review.get("comments") or {}).get("totalCount") or 0),
        })
        daily_counts[review_date] += 1

    # Issues (triage - opened, closed, commented)
    for issue in (viewer.get("issues") or {}).get("nodes", []):
        if not issue:
            continue
        repo = (issue.get("repository") or {}).get("nameWithOwner") or ""
        labels = tuple(
            lb["name"] for lb in ((issue.get("labels") or {}).get("nodes") or []) if lb and lb.get("name")
        )
        if issue.get("state") == "CLOSED" and issue.get("closedAt"):
            kind = "issue_closed"
            date = issue["closedAt"][:10]
            timestamp = issue["closedAt"]
        else:
            kind = "issue_opened"
            date = issue["createdAt"][:10]
            timestamp = issue["createdAt"]
        cat = classify_event_category(kind=kind, title=issue.get("title", ""), labels=labels)
        events.append({
            "id": f"gh-issue-{issue['number']}",
            "kind": kind,
            "category": cat,
            "title": sanitize_text(issue.get("title", ""), 120),
            "repo": repo,
            "date": date,
            "timestamp": timestamp,
            "url": f"https://github.com/{repo}/issues/{issue['number']}",
            "count": 1,
        })
        daily_counts[date] += 1

    # Issue comments (triage)
    for comment in (viewer.get("issueComments") or {}).get("nodes", []):
        if not comment:
            continue
        issue = comment.get("issue") or {}
        if not issue:
            continue
        repo = (issue.get("repository") or {}).get("nameWithOwner") or ""
        date = comment["createdAt"][:10]
        events.append({
            "id": f"gh-ic-{comment['id'][-12:]}",
            "kind": "issue_comment",
            "category": "triage",
            "title": sanitize_text(f"Commented on: {issue.get('title', '')}", 120),
            "repo": repo,
            "date": date,
            "timestamp": comment["createdAt"],
            "url": f"https://github.com/{repo}/issues/{issue['number']}",
            "count": 1,
        })
        daily_counts[date] += 1

    # Sort events by timestamp descending
    events.sort(key=lambda ev: ev["timestamp"], reverse=True)
    return events, dict(daily_counts)


def fetch_calendar(gh_bin: str) -> dict[str, Any]:
    # Fetch calendar data
    proc = run_gh(gh_bin, ["api", "graphql", "-f", f"query={CALENDAR_QUERY}"])
    if proc.returncode != 0:
        raise RuntimeError(sanitize_text(proc.stderr or proc.stdout or "gh graphql failed", 160))
    payload = json.loads(proc.stdout)
    viewer = payload.get("data", {}).get("viewer") or {}
    login = sanitize_text(viewer.get("login"), 40)
    cal = (viewer.get("contributionsCollection") or {}).get("contributionCalendar") or {}
    raw_weeks = cal.get("weeks") or []

    all_days: list[dict[str, Any]] = []
    compact_weeks: list[list[list[int]]] = []
    daily_counts: dict[str, int] = defaultdict(int)
    for week in raw_weeks:
        days = week.get("contributionDays") or []
        all_days.extend(days)
        for day in days:
            cnt = max(0, int(day.get("contributionCount") or 0))
            if cnt > 0:
                daily_counts[day["date"]] += cnt

    for week in raw_weeks[-MAX_WEEKS:]:
        days = week.get("contributionDays") or []
        compact_days: list[list[int]] = []
        for day in days[:7]:
            count = max(0, int(day.get("contributionCount") or 0))
            level = LEVEL_MAP.get(str(day.get("contributionLevel") or "NONE"), 0)
            compact_days.append([count, level])
        while len(compact_days) < 7:
            compact_days.append([-1, 0])
        compact_weeks.append(compact_days)

    today_iso = dt.date.today().isoformat()
    stats = compute_streaks(all_days, today_iso)

    # Fetch recent activity events for impact scoring
    now = dt.datetime.now(dt.timezone.utc)
    from_iso = (now - dt.timedelta(days=90)).isoformat().replace("+00:00", "Z")
    to_iso = now.isoformat().replace("+00:00", "Z")
    events: list[dict[str, Any]] = []
    try:
        act_proc = run_gh(
            gh_bin,
            [
                "api",
                "graphql",
                "-f",
                f"query={ACTIVITY_EVENTS_QUERY}",
                "-F",
                f"from={from_iso}",
                "-F",
                f"to={to_iso}",
            ],
        )
        if act_proc.returncode == 0:
            act_payload = json.loads(act_proc.stdout)
            events, event_daily = _normalize_events(act_payload, today_iso)
            # Merge event daily counts into calendar daily counts
            for d, c in event_daily.items():
                daily_counts[d] = max(daily_counts.get(d, 0), c)
    except Exception:
        # If activity fetch fails, continue with calendar-only data
        pass

    # Build last7/last30 date sets for impact computation
    last7_dates = {(dt.date.today() - dt.timedelta(days=i)).isoformat() for i in range(7)}
    last30_dates = {(dt.date.today() - dt.timedelta(days=i)).isoformat() for i in range(30)}

    impact = compute_impact_summary(
        events=events,
        daily_counts=dict(daily_counts),
        today_iso=today_iso,
        last7_dates=last7_dates,
        last30_dates=last30_dates,
    )

    return {
        "login": login,
        "total": max(0, int(cal.get("totalContributions") or 0)),
        "today": stats["today"],
        "last7Days": stats["last7Days"],
        "currentStreak": stats["currentStreak"],
        "longestStreak": stats["longestStreak"],
        "weeks": compact_weeks,
        "impact": impact,
    }


def parse_http_response(raw: str) -> tuple[int, dict[str, str], str]:
    sep = "\r\n\r\n" if "\r\n\r\n" in raw else "\n\n"
    if sep not in raw:
        return 0, {}, raw
    header_block, body = raw.split(sep, 1)
    lines = [line.rstrip("\r") for line in header_block.split("\n") if line.strip()]
    status_code = 0
    if lines:
        parts = lines[0].split()
        if len(parts) >= 2 and parts[1].isdigit():
            status_code = int(parts[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, body


def enrich_subjects(
    gh_bin: str,
    items: list[dict[str, Any]],
    enriched_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    targets: list[tuple[str, str, str, str, int, str]] = []
    seen: set[str] = set()
    cache = enriched_cache if isinstance(enriched_cache, dict) else {}

    for item in items[:MAX_NOTIFICATIONS]:
        subject_url = str((item.get("subject") or {}).get("url") or "")
        if not subject_url or subject_url in seen:
            continue
        m = API_SUBJECT_RE.match(subject_url)
        if not m:
            continue
        owner, repo, kind, num_str = m.groups()
        if not (SAFE_REPO_PART_RE.match(owner) and SAFE_REPO_PART_RE.match(repo)):
            continue
        seen.add(subject_url)
        updated_at = str(item.get("updated_at") or "")
        cached = cache.get(subject_url)
        if isinstance(cached, dict) and (
            cached.get("merged")
            or cached.get("state") == "CLOSED"
            or (updated_at and cached.get("_updatedAt") == updated_at)
        ):
            result[subject_url] = cached
            continue
        targets.append((subject_url, owner, repo, kind, int(num_str), updated_at))

    if not targets:
        return result

    clauses = []
    alias_to_meta: dict[str, tuple[str, str]] = {}
    for idx, (subject_url, owner, repo, kind, num, updated_at) in enumerate(targets):
        alias = f"n{idx}"
        alias_to_meta[alias] = (subject_url, updated_at)
        if kind == "pulls":
            clauses.append(
                f'{alias}: repository(owner: "{owner}", name: "{repo}") {{ '
                f'pullRequest(number: {num}) {{ state merged isDraft reviewDecision }} }}'
            )
        else:
            clauses.append(
                f'{alias}: repository(owner: "{owner}", name: "{repo}") {{ '
                f'issue(number: {num}) {{ state }} }}'
            )

    query = "{ " + " ".join(clauses) + " }"
    proc = run_gh(gh_bin, ["api", "graphql", "-f", f"query={query}"])
    if not proc.stdout.strip():
        return result

    try:
        payload = json.loads(proc.stdout)
        data = (payload or {}).get("data") or {}
    except json.JSONDecodeError:
        return result
    if not isinstance(data, dict) or not data:
        return result

    for alias, (subject_url, updated_at) in alias_to_meta.items():
        repo_node = data.get(alias) or {}
        if repo_node.get("pullRequest"):
            pr = repo_node["pullRequest"]
            entry = {
                "kind": "pr",
                "state": str(pr.get("state") or "").upper(),
                "merged": bool(pr.get("merged")),
                "isDraft": bool(pr.get("isDraft")),
                "reviewDecision": str(pr.get("reviewDecision") or ""),
                "_updatedAt": updated_at,
            }
            result[subject_url] = entry
            if isinstance(enriched_cache, dict):
                enriched_cache[subject_url] = entry
        elif repo_node.get("issue"):
            issue = repo_node["issue"]
            entry = {
                "kind": "issue",
                "state": str(issue.get("state") or "").upper(),
                "merged": False,
                "isDraft": False,
                "reviewDecision": "",
                "_updatedAt": updated_at,
            }
            result[subject_url] = entry
            if isinstance(enriched_cache, dict):
                enriched_cache[subject_url] = entry
    return result


def classify_notification(item: dict[str, Any], enriched: dict[str, dict[str, Any]]) -> dict[str, Any]:
    subject = item.get("subject") or {}
    repo_obj = item.get("repository") or {}
    repo = sanitize_text(repo_obj.get("full_name"), 60)
    subject_type = sanitize_text(subject.get("type"), 24)
    reason = sanitize_text(item.get("reason"), 24)
    title = sanitize_text(subject.get("title"), 120)
    subject_url = str(subject.get("url") or "")
    info = enriched.get(subject_url) or {}

    status_tag = subject_type or "Update"
    tone = "neutral"

    if subject_type == "PullRequest":
        if info.get("merged"):
            status_tag = "PR Merged"
            tone = "merged"
        elif info.get("isDraft") and info.get("state") == "OPEN":
            status_tag = "PR Draft"
            tone = "muted"
        elif info.get("state") == "CLOSED":
            status_tag = "PR Closed"
            tone = "closed"
        elif info.get("state") == "OPEN":
            status_tag = "PR Open"
            tone = "open"
        else:
            status_tag = "PR"
            tone = "open"
    elif subject_type == "Issue":
        if info.get("state") == "CLOSED":
            status_tag = "Issue Closed"
            tone = "closed"
        else:
            status_tag = "Issue"
            tone = "open"
    elif subject_type == "CheckSuite":
        status_tag = "CI"
        tone = "alert"
    elif subject_type == "Release":
        status_tag = "Release"
        tone = "merged"

    reason_labels = {
        "subscribed": "subscribed",
        "author": "author",
        "mention": "mention",
        "team_mention": "team mention",
        "review_requested": "review req",
        "assign": "assigned",
        "ci_activity": "ci",
        "state_change": "state",
        "comment": "comment",
    }

    return {
        "id": sanitize_text(item.get("id"), 32),
        "unread": bool(item.get("unread")),
        "reason": reason_labels.get(reason, reason.replace("_", " ")),
        "rawReason": reason,
        "type": subject_type,
        "statusTag": status_tag,
        "tone": tone,
        "repo": repo,
        "title": title,
        "updatedAt": sanitize_text(item.get("updated_at"), 32),
        "url": api_to_html_url(subject_url, repo, subject_type),
    }


def is_relevant_notification(item: dict[str, Any]) -> bool:
    """Keep only PR/Issue notifications directly relevant to the user."""
    if not isinstance(item, dict):
        return False
    subject = item.get("subject") or {}
    subject_type = str(subject.get("type") or "").strip()
    if subject_type not in ALLOWED_SUBJECT_TYPES:
        return False
    reason = str(item.get("reason") or "").strip()
    if reason in EXCLUDED_REASONS:
        return False
    return True


def fetch_notifications(
    gh_bin: str,
    etag: str,
    last_modified: str,
    force: bool,
    enriched_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str, str]:
    args = [
        "api",
        "-i",
        f"notifications?all=true&participating=true&per_page={FETCH_NOTIF_COUNT}",
    ]
    if not force:
        if etag:
            args.extend(["-H", f"If-None-Match: {etag}"])
        elif last_modified:
            args.extend(["-H", f"If-Modified-Since: {last_modified}"])

    proc = run_gh(gh_bin, args)
    combined = proc.stdout or proc.stderr or ""
    status_code, headers, body = parse_http_response(combined)

    if status_code == 304:
        return False, None, headers.get("etag", etag), headers.get("last-modified", last_modified)

    if proc.returncode != 0 and status_code not in (200, 304):
        raise RuntimeError(sanitize_text(proc.stderr or proc.stdout or "notifications fetch failed", 160))

    raw_items = json.loads(body) if body.strip() else []
    if not isinstance(raw_items, list):
        raw_items = []

    relevant_items = [item for item in raw_items if is_relevant_notification(item)]
    relevant_items.sort(key=lambda it: str(it.get("updated_at") or ""), reverse=True)

    deduped: list[tuple[dict[str, Any], int]] = []
    seen_keys: dict[tuple[str, str, str], int] = {}
    for item in relevant_items:
        subj = item.get("subject") or {}
        repo_name = str((item.get("repository") or {}).get("full_name") or "")
        subj_type = str(subj.get("type") or "")
        thread_ref = str(subj.get("url") or item.get("id") or subj.get("title") or "")
        key = (repo_name, subj_type, thread_ref)
        if key in seen_keys:
            idx = seen_keys[key]
            existing, cnt = deduped[idx]
            if item.get("unread"):
                existing = dict(existing, unread=True)
            deduped[idx] = (existing, cnt + 1)
        else:
            seen_keys[key] = len(deduped)
            deduped.append((item, 1))

    unread_count = sum(1 for item, _ in deduped if item.get("unread"))
    top_items = [pair[0] for pair in deduped[:MAX_NOTIFICATIONS]]
    enriched = enrich_subjects(gh_bin, top_items, enriched_cache=enriched_cache)
    items = []
    for item, cnt in deduped[:MAX_NOTIFICATIONS]:
        entry = classify_notification(item, enriched)
        entry["repeatCount"] = cnt
        items.append(entry)

    return (
        True,
        {"unreadCount": unread_count, "items": items},
        headers.get("etag", etag),
        headers.get("last-modified", last_modified),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch GitHub summary for jay.github-desktop")
    parser.add_argument("--force", action="store_true", help="Bypass caches and conditional headers")
    args = parser.parse_args()

    cdir = cache_dir()
    state_path = cdir / "state.json"
    meta_path = cdir / "meta.json"

    state = load_json(state_path, {})
    if not isinstance(state, dict):
        state = {}
    meta = load_json(meta_path, {})
    if not isinstance(meta, dict):
        meta = {}

    now = int(time.time())
    cal_age = now - int(meta.get("calendar_fetched_at") or 0)
    need_cal = args.force or cal_age >= CALENDAR_TTL_SECS or "calendar" not in state

    notif_age = now - int(meta.get("notif_fetched_at") or 0)
    filter_changed = int(meta.get("notif_filter_version") or 0) != NOTIF_FILTER_VERSION
    force_notif = args.force or filter_changed or "notifications" not in state
    need_notif = force_notif or notif_age >= NOTIF_TTL_SECS

    # Fast path: when both caches are fresh, return immediately without spawning gh.
    if not need_cal and not need_notif:
        print(json.dumps(state, separators=(",", ":"), ensure_ascii=False))
        return 0

    gh_bin = find_gh_binary(str(meta.get("gh_bin") or ""))
    meta["gh_bin"] = gh_bin
    enriched_cache = meta.get("enriched_cache")
    if not isinstance(enriched_cache, dict):
        enriched_cache = {}
    errors: list[str] = []

    if need_cal and need_notif:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_cal = pool.submit(fetch_calendar, gh_bin)
            fut_notif = pool.submit(
                fetch_notifications,
                gh_bin,
                "" if filter_changed else str(meta.get("notif_etag") or ""),
                "" if filter_changed else str(meta.get("notif_last_modified") or ""),
                force_notif,
                enriched_cache,
            )
            try:
                state["calendar"] = fut_cal.result()
                meta["calendar_fetched_at"] = now
            except Exception as exc:
                errors.append(f"calendar: {exc}")
            try:
                changed, notif_data, new_etag, new_last_mod = fut_notif.result()
                if changed and notif_data is not None:
                    state["notifications"] = notif_data
                meta["notif_etag"] = new_etag
                meta["notif_last_modified"] = new_last_mod
                meta["notif_fetched_at"] = now
                meta["notif_filter_version"] = NOTIF_FILTER_VERSION
            except Exception as exc:
                errors.append(f"notifications: {exc}")
    else:
        if need_cal:
            try:
                state["calendar"] = fetch_calendar(gh_bin)
                meta["calendar_fetched_at"] = now
            except Exception as exc:
                errors.append(f"calendar: {exc}")

        if need_notif:
            try:
                changed, notif_data, new_etag, new_last_mod = fetch_notifications(
                    gh_bin,
                    "" if filter_changed else str(meta.get("notif_etag") or ""),
                    "" if filter_changed else str(meta.get("notif_last_modified") or ""),
                    force_notif,
                    enriched_cache,
                )
                if changed and notif_data is not None:
                    state["notifications"] = notif_data
                meta["notif_etag"] = new_etag
                meta["notif_last_modified"] = new_last_mod
                meta["notif_fetched_at"] = now
                meta["notif_filter_version"] = NOTIF_FILTER_VERSION
            except Exception as exc:
                errors.append(f"notifications: {exc}")

    # Bound enrichment cache size to avoid unbounded meta.json growth.
    if len(enriched_cache) > 64:
        for stale_key in list(enriched_cache.keys())[:-64]:
            del enriched_cache[stale_key]
    meta["enriched_cache"] = enriched_cache

    # Promote impact to top-level for easy QML access
    if "calendar" in state and isinstance(state["calendar"], dict):
        state["impact"] = state["calendar"].get("impact", {})
        state["categories"] = state["impact"].get("categories", {})

    state["updatedAt"] = now
    state["error"] = "; ".join(errors) if errors else ""

    atomic_write_json(state_path, state)
    atomic_write_json(meta_path, meta)

    print(json.dumps(state, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
