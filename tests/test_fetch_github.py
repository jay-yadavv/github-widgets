import json
import subprocess
import unittest
from unittest import mock

import fetch_github as fg


class FetchGitHubTests(unittest.TestCase):
    def test_sanitize_text_strips_controls_and_bounds(self) -> None:
        raw = "Hello\x00\n\t <img src='https://evil.invalid/x'>   world"
        cleaned = fg.sanitize_text(raw, 120)
        self.assertEqual(cleaned, "Hello <img src='https://evil.invalid/x'> world")
        self.assertEqual(len(fg.sanitize_text("a" * 50, 10)), 10)
        self.assertTrue(fg.sanitize_text("a" * 50, 10).endswith("…"))

    def test_safe_github_url_rejects_non_github_schemes(self) -> None:
        self.assertEqual(
            fg.safe_github_url("https://github.com/fleetdm/fleet/pull/60763"),
            "https://github.com/fleetdm/fleet/pull/60763",
        )
        self.assertEqual(
            fg.safe_github_url("javascript:alert(1)"),
            "https://github.com/notifications",
        )
        self.assertEqual(
            fg.safe_github_url("https://evil.example/phish"),
            "https://github.com/notifications",
        )

    def test_api_to_html_url_mapping(self) -> None:
        self.assertEqual(
            fg.api_to_html_url(
                "https://api.github.com/repos/org/repo/pulls/42", "org/repo", "PullRequest"
            ),
            "https://github.com/org/repo/pull/42",
        )
        self.assertEqual(
            fg.api_to_html_url(
                "https://api.github.com/repos/org/repo/issues/9", "org/repo", "Issue"
            ),
            "https://github.com/org/repo/issues/9",
        )
        self.assertEqual(
            fg.api_to_html_url(None, "org/repo", "CheckSuite"),
            "https://github.com/org/repo/actions",
        )
        self.assertEqual(
            fg.api_to_html_url(None, "org/repo", "Release"),
            "https://github.com/org/repo/releases",
        )

    def test_compute_streaks_allows_zero_today(self) -> None:
        days = [
            {"date": "2026-12-01", "contributionCount": 2},
            {"date": "2026-12-02", "contributionCount": 3},
            {"date": "2026-12-03", "contributionCount": 1},
            {"date": "2026-12-04", "contributionCount": 0},
        ]
        stats = fg.compute_streaks(days, "2026-12-04")
        self.assertEqual(stats["today"], 0)
        self.assertEqual(stats["last7Days"], 6)
        self.assertEqual(stats["currentStreak"], 3)
        self.assertEqual(stats["longestStreak"], 3)

    def test_classify_pr_merged_and_subscribed(self) -> None:
        item = {
            "id": "123",
            "unread": True,
            "reason": "subscribed",
            "updated_at": "2026-12-04T06:00:00Z",
            "subject": {
                "title": "Fix bug <script>alert(1)</script>",
                "type": "PullRequest",
                "url": "https://api.github.com/repos/acme/app/pulls/7",
            },
            "repository": {"full_name": "acme/app"},
        }
        enriched = {
            "https://api.github.com/repos/acme/app/pulls/7": {
                "kind": "pr",
                "state": "MERGED",
                "merged": True,
                "isDraft": False,
            }
        }
        out = fg.classify_notification(item, enriched)
        self.assertEqual(out["statusTag"], "PR Merged")
        self.assertEqual(out["tone"], "merged")
        self.assertEqual(out["reason"], "subscribed")
        self.assertEqual(out["url"], "https://github.com/acme/app/pull/7")
        self.assertTrue(out["unread"])

    def test_parse_http_response_304(self) -> None:
        raw = "HTTP/2.0 304 Not Modified\r\nEtag: W/\"abc\"\r\n\r\n"
        status, headers, body = fg.parse_http_response(raw)
        self.assertEqual(status, 304)
        self.assertEqual(headers["etag"], 'W/"abc"')
        self.assertEqual(body, "")

    def test_is_relevant_notification_filters_to_participating_prs_and_issues(self) -> None:
        self.assertTrue(
            fg.is_relevant_notification(
                {"reason": "author", "subject": {"type": "PullRequest"}}
            )
        )
        self.assertTrue(
            fg.is_relevant_notification(
                {"reason": "mention", "subject": {"type": "Issue"}}
            )
        )
        self.assertFalse(
            fg.is_relevant_notification(
                {"reason": "ci_activity", "subject": {"type": "CheckSuite"}}
            )
        )
        self.assertFalse(
            fg.is_relevant_notification(
                {"reason": "subscribed", "subject": {"type": "PullRequest"}}
            )
        )

    def test_fetch_notifications_excludes_ci_and_counts_filtered_unread(self) -> None:
        raw_notifications = [
            {
                "id": "1",
                "unread": True,
                "reason": "ci_activity",
                "updated_at": "2026-12-04T10:00:00Z",
                "subject": {"type": "CheckSuite", "title": "CI failed", "url": None},
                "repository": {"full_name": "org/repo"},
            },
            {
                "id": "2",
                "unread": True,
                "reason": "subscribed",
                "updated_at": "2026-12-04T09:00:00Z",
                "subject": {
                    "type": "PullRequest",
                    "title": "Unrelated PR in watched repo",
                    "url": "https://api.github.com/repos/org/repo/pulls/100",
                },
                "repository": {"full_name": "org/repo"},
            },
            {
                "id": "3",
                "unread": True,
                "reason": "review_requested",
                "updated_at": "2026-12-04T08:00:00Z",
                "subject": {
                    "type": "PullRequest",
                    "title": "My review PR",
                    "url": "https://api.github.com/repos/org/repo/pulls/42",
                },
                "repository": {"full_name": "org/repo"},
            },
            {
                "id": "4",
                "unread": False,
                "reason": "author",
                "updated_at": "2026-12-04T07:00:00Z",
                "subject": {
                    "type": "Issue",
                    "title": "My issue",
                    "url": "https://api.github.com/repos/org/repo/issues/9",
                },
                "repository": {"full_name": "org/repo"},
            },
        ]
        notif_resp = subprocess.CompletedProcess(
            ["gh"],
            0,
            stdout='HTTP/2.0 200 OK\r\nETag: "e1"\r\n\r\n' + json.dumps(raw_notifications),
            stderr="",
        )
        graphql_resp = subprocess.CompletedProcess(
            ["gh"],
            0,
            stdout=json.dumps(
                {
                    "data": {
                        "n0": {"pullRequest": {"state": "OPEN", "merged": False, "isDraft": False}},
                        "n1": {"issue": {"state": "OPEN"}},
                    }
                }
            ),
            stderr="",
        )

        with mock.patch.object(fg, "run_gh", side_effect=[notif_resp, graphql_resp]) as mocked:
            changed, data, etag, _ = fg.fetch_notifications("gh", "", "", False)

        self.assertTrue(changed)
        self.assertEqual(etag, '"e1"')
        self.assertIn("participating=true", mocked.call_args_list[0].args[1][2])
        self.assertEqual(data["unreadCount"], 1)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["statusTag"], "PR Open")
        self.assertEqual(data["items"][1]["statusTag"], "Issue")

    def test_enrich_subjects_skips_graphql_when_cached_merged_or_unchanged(self) -> None:
        items = [
            {
                "updated_at": "2026-12-04T08:00:00Z",
                "subject": {
                    "type": "PullRequest",
                    "url": "https://api.github.com/repos/org/repo/pulls/10",
                },
            }
        ]
        cache = {
            "https://api.github.com/repos/org/repo/pulls/10": {
                "kind": "pr",
                "state": "MERGED",
                "merged": True,
                "isDraft": False,
                "reviewDecision": "",
                "_updatedAt": "2026-12-04T08:00:00Z",
            }
        }
        with mock.patch.object(fg, "run_gh") as mocked:
            out = fg.enrich_subjects("gh", items, enriched_cache=cache)
        mocked.assert_not_called()
        self.assertTrue(out["https://api.github.com/repos/org/repo/pulls/10"]["merged"])

    def test_main_fast_path_skips_subprocess_when_cache_fresh(self) -> None:
        import io
        import os
        import tempfile
        import time
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "omarchy" / "jay.github-desktop"
            cdir.mkdir(parents=True)
            now = int(time.time())
            fg.atomic_write_json(cdir / "state.json", {"calendar": {"total": 7}, "notifications": {"unreadCount": 0, "items": []}, "updatedAt": now})
            fg.atomic_write_json(
                cdir / "meta.json",
                {
                    "calendar_fetched_at": now,
                    "notif_fetched_at": now,
                    "notif_filter_version": fg.NOTIF_FILTER_VERSION,
                },
            )
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                 mock.patch.object(fg, "find_gh_binary") as mock_find, \
                 mock.patch("sys.argv", ["fetch_github.py"]), \
                 mock.patch("sys.stdout", buf):
                rc = fg.main()
            self.assertEqual(rc, 0)
            mock_find.assert_not_called()
            self.assertEqual(json.loads(buf.getvalue())["calendar"]["total"], 7)


if __name__ == "__main__":
    unittest.main()
