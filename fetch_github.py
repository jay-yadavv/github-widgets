#!/usr/bin/env python3
"""GitHub fetcher for the jay.github-desktop Omarchy shell widget.

Uses conditional HTTP (ETag / Last-Modified) for notifications and TTL-gated
GraphQL caching for the contribution calendar and PR/Issue state enrichment.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

CALENDAR_TTL_SECS = 900  # 15 minutes
NOTIF_TTL_SECS = 30      # 30 seconds (304 responses do not consume rate limit)
NOTIF_FILTER_VERSION = 2
MAX_WEEKS = 24
MAX_NOTIFICATIONS = 8
FETCH_NOTIF_COUNT = 50
GH_TIMEOUT_SECS = 12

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


def fetch_calendar(gh_bin: str) -> dict[str, Any]:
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
    for week in raw_weeks:
        days = week.get("contributionDays") or []
        all_days.extend(days)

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
    return {
        "login": login,
        "total": max(0, int(cal.get("totalContributions") or 0)),
        "today": stats["today"],
        "last7Days": stats["last7Days"],
        "currentStreak": stats["currentStreak"],
        "longestStreak": stats["longestStreak"],
        "weeks": compact_weeks,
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

    state["updatedAt"] = now
    state["error"] = "; ".join(errors) if errors else ""

    atomic_write_json(state_path, state)
    atomic_write_json(meta_path, meta)

    print(json.dumps(state, separators=(",", ":"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
