import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import update_profile as up  # noqa: E402


class TestUpdateProfile(unittest.TestCase):
    def test_nice_y_ticks_zero_and_small(self) -> None:
        self.assertEqual(up.nice_y_ticks(0), (4, [0, 1, 2, 3, 4]))
        self.assertEqual(up.nice_y_ticks(3), (4, [0, 1, 2, 3, 4]))
        top, ticks = up.nice_y_ticks(47)
        self.assertGreaterEqual(top, 47)
        self.assertEqual(ticks[0], 0)
        self.assertEqual(ticks[-1], top)
        self.assertTrue(all(isinstance(t, int) for t in ticks))

    def test_build_cumulative_star_series_empty(self) -> None:
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        series = up.build_cumulative_star_series([], None, now)
        self.assertEqual(len(series), 2)
        self.assertEqual(series[0][1], 0)
        self.assertEqual(series[-1][1], 0)
        self.assertLess(series[0][0], series[-1][0])

    def test_build_cumulative_star_series_same_timestamp_merges(self) -> None:
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        ts = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        created = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
        series = up.build_cumulative_star_series([ts, ts], created, now)
        self.assertEqual(series[0], (created, 0))
        self.assertEqual(series[1], (ts, 2))
        self.assertEqual(series[-1], (now, 2))

    def test_render_external_prs_svg_valid_xml_and_overflow(self) -> None:
        breakdown = [
            ("org/repo-1", 10),
            ("org/repo-2", 6),
            ("org/repo-3", 4),
            ("org/repo-4", 2),
            ("org/repo-5", 1),
            ("org/repo-<6>&x", 1),
        ]
        for theme in ("dark", "light"):
            svg = up.render_external_prs_svg(
                theme_name=theme,
                total_merged=24,
                unique_repos=6,
                total_open=3,
                contributions_1y=1865,
                repo_breakdown=breakdown,
            )
            ET.fromstring(svg)
            self.assertIn("24", svg)
            self.assertIn("+2 other repos", svg)

    def test_render_external_prs_svg_zero_prs(self) -> None:
        svg = up.render_external_prs_svg(
            theme_name="dark",
            total_merged=0,
            unique_repos=0,
            total_open=0,
            contributions_1y=None,
            repo_breakdown=[],
        )
        ET.fromstring(svg)
        self.assertIn("No merged external PRs yet.", svg)

    def test_render_star_history_svg_valid_xml_and_large_numbers(self) -> None:
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        series = [
            (datetime(2026, 12, 1, tzinfo=timezone.utc), 0),
            (datetime(2026, 12, 4, tzinfo=timezone.utc), 1),
            (datetime(2026, 12, 11, tzinfo=timezone.utc), 12345),
            (now, 12345),
        ]
        repos = [
            {"name": "giterview", "stargazers_count": 12000},
            {"name": "najeon", "stargazers_count": 345},
        ]
        for theme in ("dark", "light"):
            svg = up.render_star_history_svg(
                theme_name=theme,
                total_stars=12345,
                public_repos=repos,
                series=series,
            )
            ET.fromstring(svg)
            self.assertIn("★ 12,345", svg)

    def test_escape_md_cell_and_recent_prs_table(self) -> None:
        prs = [
            {
                "repo": "tox-dev/tox",
                "number": 4591,
                "title": "fix: handle a | b\ncase",
                "url": "https://github.com/tox-dev/tox/pull/4591",
                "merged_at": datetime(2026, 12, 10, tzinfo=timezone.utc),
            }
        ]
        md = up.build_recent_prs_md("bunnyloop7", prs, total_merged=1)
        self.assertIn("fix: handle a \\| b case (#4591)", md)
        self.assertIn("`2026-12-10`", md)

    def test_replace_section_roundtrip(self) -> None:
        doc = "top\n<!-- A:START -->\nold\n<!-- A:END -->\nbottom\n"
        out = up.replace_section(doc, "<!-- A:START -->", "<!-- A:END -->", "new")
        self.assertEqual(out, "top\n<!-- A:START -->\nnew\n<!-- A:END -->\nbottom\n")

    def test_get_json_retries_unauthenticated_on_403(self) -> None:
        import io
        import urllib.error
        from unittest import mock

        calls: list[dict[str, str]] = []

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=30):
            calls.append(dict(req.header_items()))
            if "Authorization" in req.headers:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return FakeResp(b'{"ok": true}')

        client = up.GitHubClient(token="scoped-token")
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.get_json("/repos/bunnyloop7/giterview/stargazers")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertIn("Authorization", calls[0])
        self.assertNotIn("Authorization", calls[1])

    def test_star_ledger_fallback_preserves_history_and_appends_on_change(self) -> None:
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "star-history.json"
            ledger.write_text(
                json.dumps(
                    {
                        "history": [
                            {"date": "2026-12-04T08:44:40Z", "total_stars": 1, "repos": {"giterview": 1}},
                            {"date": "2026-12-11T14:39:40Z", "total_stars": 4, "repos": {"giterview": 3, "najeon": 1}},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
            # Same star count: should NOT append duplicate history entry
            series_same = up.load_and_update_star_ledger(
                ledger,
                total_stars=4,
                public_repos=[
                    {"name": "giterview", "stargazers_count": 3},
                    {"name": "najeon", "stargazers_count": 1},
                ],
                earliest_repo_created=None,
                now_utc=now,
            )
            self.assertEqual(len(json.loads(ledger.read_text(encoding="utf-8"))["history"]), 2)
            self.assertEqual(series_same[-1], (now, 4))

            # New star added: should append new snapshot
            series_grown = up.load_and_update_star_ledger(
                ledger,
                total_stars=5,
                public_repos=[
                    {"name": "giterview", "stargazers_count": 4},
                    {"name": "najeon", "stargazers_count": 1},
                ],
                earliest_repo_created=None,
                now_utc=now,
            )
            saved = json.loads(ledger.read_text(encoding="utf-8"))["history"]
            self.assertEqual(len(saved), 3)
            self.assertEqual(saved[-1]["total_stars"], 5)
            self.assertEqual(series_grown[-1], (now, 5))

    def test_monotone_cubic_path_and_xkcd_filter(self) -> None:
        path = up.monotone_cubic_path([(0.0, 100.0), (50.0, 75.0), (100.0, 20.0), (150.0, 20.0)])
        self.assertTrue(path.startswith("M 0.0 100.0"))
        self.assertIn("C ", path)
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        svg = up.render_star_history_svg(
            theme_name="dark",
            total_stars=4,
            public_repos=[{"name": "giterview", "stargazers_count": 3}],
            series=[
                (datetime(2026, 12, 4, tzinfo=timezone.utc), 0),
                (datetime(2026, 12, 6, tzinfo=timezone.utc), 2),
                (now, 4),
            ],
        )
        ET.fromstring(svg)
        self.assertIn("xkcdify_dark", svg)
        self.assertIn("feDisplacementMap", svg)

    def test_featured_projects_pinned_order(self) -> None:
        repos = [
            {"name": "giterview", "stargazers_count": 6, "html_url": "u/g"},
            {"name": "najeon", "stargazers_count": 1, "html_url": "u/n"},
            {"name": "prompt-sharpen", "stargazers_count": 1, "html_url": "u/p"},
            {"name": "zeta", "stargazers_count": 0, "html_url": "u/z"},
        ]
        names = [r["name"] for r in up.order_featured_repos(repos, ("giterview", "Prompt-Sharpen", "missing"))]
        self.assertEqual(names, ["giterview", "prompt-sharpen", "najeon", "zeta"])
        self.assertEqual([r["name"] for r in up.order_featured_repos(repos, ())], [r["name"] for r in repos])

        md = up.build_featured_projects_md(repos, limit=3, pinned=("giterview", "prompt-sharpen"))
        rows = [line for line in md.splitlines() if line.startswith("| [**")]
        self.assertEqual(len(rows), 3)
        self.assertIn("prompt-sharpen", rows[1])
        self.assertIn("najeon", rows[2])


if __name__ == "__main__":
    unittest.main()
