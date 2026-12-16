#!/usr/bin/env python3
"""Generate GitHub profile SVG cards (External OSS PRs & Star History) and update README.md."""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

GITHUB_API = "https://api.github.com"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0d1117",
        "panel": "#161b22",
        "border": "#30363d",
        "divider": "#21262d",
        "text": "#e6edf3",
        "muted": "#8b949e",
        "subtle": "#6e7681",
        "purple": "#a371f7",
        "purple_soft": "#a371f7",
        "purple_bg": "#271d3a",
        "blue": "#58a6ff",
        "green": "#3fb950",
        "gold": "#e3b341",
        "gold_soft": "#e3b341",
        "gold_bg": "#342a12",
        "bar_track": "#21262d",
        "grid": "#21262d",
        "badge_bg": "#1f2937",
        "badge_text": "#8b949e",
    },
    "light": {
        "bg": "#ffffff",
        "panel": "#f6f8fa",
        "border": "#d0d7de",
        "divider": "#eaeef2",
        "text": "#1f2328",
        "muted": "#656d76",
        "subtle": "#8c959f",
        "purple": "#8250df",
        "purple_soft": "#8250df",
        "purple_bg": "#fbefff",
        "blue": "#0969da",
        "green": "#1a7f37",
        "gold": "#bf8700",
        "gold_soft": "#d4a72c",
        "gold_bg": "#fff8c5",
        "bar_track": "#eaeef2",
        "grid": "#eaeef2",
        "badge_bg": "#f6f8fa",
        "badge_text": "#656d76",
    },
}


def parse_iso_utc(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_int(value: int) -> str:
    return f"{int(value):,}"


def truncate(text: str, max_len: int) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[: max(1, max_len - 1)].rstrip() + "…"


def escape_md_cell(text: str) -> str:
    clean = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return clean.replace("|", "\\|")


class GitHubClient:
    def __init__(self, token: str | None = None) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    def _headers(self, accept: str = "application/vnd.github+json", *, use_auth: bool = True) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "User-Agent": "bunnyloop7-profile-updater",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if use_auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def get_json(self, path_or_url: str, accept: str = "application/vnd.github+json") -> Any:
        url = path_or_url if path_or_url.startswith("http") else f"{GITHUB_API}{path_or_url}"
        req = urllib.request.Request(url, headers=self._headers(accept, use_auth=True))
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # GitHub Actions repo-scoped GITHUB_TOKEN returns 403 on other public repos' REST endpoints;
            # retry unauthenticated for public read endpoints.
            if exc.code == 403 and self.token:
                retry_req = urllib.request.Request(url, headers=self._headers(accept, use_auth=False))
                with urllib.request.urlopen(retry_req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            raise

    def graphql(self, query: str, variables: dict[str, Any]) -> Any:
        payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        req = urllib.request.Request(
            f"{GITHUB_API}/graphql",
            data=payload,
            headers={**self._headers(), "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("errors"):
            raise RuntimeError(f"GraphQL errors: {data['errors']}")
        return data["data"]

    def get_public_source_repos(self, username: str) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self.get_json(
                f"/users/{urllib.parse.quote(username)}/repos?type=owner&sort=updated&per_page=100&page={page}"
            )
            if not batch:
                break
            for repo in batch:
                if repo.get("private") or repo.get("fork"):
                    continue
                if repo.get("name", "").lower() == username.lower():
                    continue
                repos.append(repo)
            if len(batch) < 100:
                break
            page += 1
        repos.sort(key=lambda r: (-int(r.get("stargazers_count", 0)), r.get("name", "").lower()))
        return repos

    def get_repo_stargazer_timestamps(self, owner: str, repo_name: str) -> list[datetime] | None:
        if self.token:
            try:
                timestamps: list[datetime] = []
                cursor: str | None = None
                query = """
                query($owner: String!, $name: String!, $cursor: String) {
                  repository(owner: $owner, name: $name) {
                    stargazers(first: 100, after: $cursor) {
                      edges {
                        starredAt
                      }
                      pageInfo {
                        hasNextPage
                        endCursor
                      }
                    }
                  }
                }
                """
                while True:
                    data = self.graphql(query, {"owner": owner, "name": repo_name, "cursor": cursor})
                    repo_node = data.get("repository")
                    if not repo_node:
                        return None
                    sg = repo_node["stargazers"]
                    for edge in sg.get("edges", []):
                        starred_at = edge.get("starredAt")
                        if starred_at:
                            timestamps.append(parse_iso_utc(starred_at))
                    page_info = sg.get("pageInfo", {})
                    if not page_info.get("hasNextPage"):
                        break
                    cursor = page_info.get("endCursor")
                return timestamps
            except Exception:
                pass

        try:
            timestamps = []
            page = 1
            while True:
                batch = self.get_json(
                    f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(repo_name)}/stargazers?per_page=100&page={page}",
                    accept="application/vnd.github.star+json",
                )
                if not batch:
                    break
                for item in batch:
                    starred_at = item.get("starred_at")
                    if starred_at:
                        timestamps.append(parse_iso_utc(starred_at))
                if len(batch) < 100:
                    break
                page += 1
            return timestamps
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return None
            raise

    def get_external_prs(self, username: str) -> dict[str, Any]:
        merged_q = urllib.parse.quote(f"is:pr is:merged is:public author:{username} -user:{username}")
        open_q = urllib.parse.quote(f"is:pr is:open is:public author:{username} -user:{username}")

        merged_items: list[dict[str, Any]] = []
        total_merged = 0
        page = 1
        while page <= 10:
            res = self.get_json(
                f"/search/issues?q={merged_q}&sort=updated&order=desc&per_page=100&page={page}"
            )
            total_merged = int(res.get("total_count", 0))
            items = res.get("items", [])
            if not items:
                break
            merged_items.extend(items)
            if len(merged_items) >= total_merged or len(items) < 100:
                break
            page += 1

        open_res = self.get_json(f"/search/issues?q={open_q}&per_page=1")
        total_open = int(open_res.get("total_count", 0))

        parsed_prs: list[dict[str, Any]] = []
        repo_counts: Counter[str] = Counter()
        repo_latest: dict[str, datetime] = {}

        for item in merged_items:
            repo_url = item.get("repository_url", "")
            repo_full = repo_url.replace("https://api.github.com/repos/", "")
            if not repo_full:
                continue
            closed_raw = item.get("closed_at") or item.get("updated_at") or item.get("created_at")
            merged_dt = parse_iso_utc(closed_raw) if closed_raw else datetime.now(timezone.utc)
            repo_counts[repo_full] += 1
            if repo_full not in repo_latest or merged_dt > repo_latest[repo_full]:
                repo_latest[repo_full] = merged_dt
            parsed_prs.append(
                {
                    "repo": repo_full,
                    "number": int(item.get("number", 0)),
                    "title": str(item.get("title", "")),
                    "url": str(item.get("html_url", "")),
                    "merged_at": merged_dt,
                }
            )

        parsed_prs.sort(key=lambda pr: pr["merged_at"], reverse=True)
        repo_breakdown = sorted(
            repo_counts.items(),
            key=lambda kv: (-kv[1], -repo_latest[kv[0]].timestamp(), kv[0].lower()),
        )

        return {
            "total_merged": total_merged,
            "total_open": total_open,
            "unique_repos": len(repo_counts),
            "repo_breakdown": repo_breakdown,
            "recent_prs": parsed_prs,
        }

    def get_total_contributions_1y(self, username: str) -> int | None:
        if not self.token:
            return None
        query = """
        query($login: String!) {
          user(login: $login) {
            contributionsCollection {
              contributionCalendar {
                totalContributions
              }
            }
          }
        }
        """
        try:
            data = self.graphql(query, {"login": username})
            return int(
                data["user"]["contributionsCollection"]["contributionCalendar"]["totalContributions"]
            )
        except Exception:
            return None


def nice_y_ticks(max_val: int, target_ticks: int = 4) -> tuple[int, list[int]]:
    if max_val <= 0:
        return 4, [0, 1, 2, 3, 4]
    if max_val <= 4:
        top = max(4, max_val)
        return top, list(range(0, top + 1))

    raw_step = max_val / target_ticks
    magnitude = 10 ** math.floor(math.log10(raw_step))
    normalized = raw_step / magnitude
    if normalized <= 1:
        step = 1 * magnitude
    elif normalized <= 2:
        step = 2 * magnitude
    elif normalized <= 5:
        step = 5 * magnitude
    else:
        step = 10 * magnitude

    step = max(1, int(step))
    top = int(math.ceil(max_val / step) * step)
    ticks = list(range(0, top + 1, step))
    return top, ticks


def build_cumulative_star_series(
    star_events: list[datetime],
    earliest_repo_created: datetime | None,
    now_utc: datetime,
) -> list[tuple[datetime, int]]:
    events = sorted(star_events)
    if not events:
        start = earliest_repo_created or (now_utc - timedelta(days=30))
        if start >= now_utc:
            start = now_utc - timedelta(days=7)
        return [(start, 0), (now_utc, 0)]

    first_event = events[0]
    if earliest_repo_created and earliest_repo_created < first_event:
        start = earliest_repo_created
    else:
        start = first_event - timedelta(days=1)

    if (now_utc - start).total_seconds() < 86400:
        start = now_utc - timedelta(days=7)

    series: list[tuple[datetime, int]] = [(start, 0)]
    count = 0
    for ts in events:
        count += 1
        if series and series[-1][0] == ts:
            series[-1] = (ts, count)
        else:
            series.append((ts, count))

    if series[-1][0] < now_utc:
        series.append((now_utc, count))

    return series


def format_date_tick(dt: datetime, span_days: float) -> str:
    if span_days >= 365:
        return dt.strftime("%Y-%m")
    return dt.strftime("%b %d")


def monotone_cubic_path(coords: list[tuple[float, float]]) -> str:
    """Build a smooth monotone cubic Bezier SVG path (Fritsch-Carlson) that never overshoots."""
    n = len(coords)
    if n == 0:
        return ""
    if n == 1:
        return f"M {coords[0][0]:.1f} {coords[0][1]:.1f}"
    if n == 2:
        (x0, y0), (x1, y1) = coords
        return f"M {x0:.1f} {y0:.1f} L {x1:.1f} {y1:.1f}"

    xs = [p[0] for p in coords]
    ys = [p[1] for p in coords]
    dx = [xs[i + 1] - xs[i] for i in range(n - 1)]
    dy = [ys[i + 1] - ys[i] for i in range(n - 1)]
    secants = [dy[i] / dx[i] if dx[i] > 1e-6 else 0.0 for i in range(n - 1)]

    tangents = [0.0] * n
    tangents[0] = secants[0]
    tangents[-1] = secants[-1]
    for i in range(1, n - 1):
        if secants[i - 1] * secants[i] <= 0:
            tangents[i] = 0.0
        else:
            tangents[i] = 0.5 * (secants[i - 1] + secants[i])

    for i in range(n - 1):
        s = secants[i]
        if abs(s) < 1e-9:
            tangents[i] = 0.0
            tangents[i + 1] = 0.0
        else:
            a = tangents[i] / s
            b = tangents[i + 1] / s
            hypot = math.hypot(a, b)
            if hypot > 3.0:
                scale = 3.0 / hypot
                tangents[i] = scale * a * s
                tangents[i + 1] = scale * b * s

    cmds = [f"M {xs[0]:.1f} {ys[0]:.1f}"]
    for i in range(n - 1):
        h = dx[i]
        if h <= 1e-6:
            cmds.append(f"L {xs[i + 1]:.1f} {ys[i + 1]:.1f}")
            continue
        cp1x = xs[i] + h / 3.0
        cp1y = ys[i] + tangents[i] * h / 3.0
        cp2x = xs[i + 1] - h / 3.0
        cp2y = ys[i + 1] - tangents[i + 1] * h / 3.0
        cmds.append(
            f"C {cp1x:.1f} {cp1y:.1f}, {cp2x:.1f} {cp2y:.1f}, {xs[i + 1]:.1f} {ys[i + 1]:.1f}"
        )
    return " ".join(cmds)


def render_external_prs_svg(
    *,
    theme_name: str,
    total_merged: int,
    unique_repos: int,
    total_open: int,
    contributions_1y: int | None,
    repo_breakdown: list[tuple[str, int]],
) -> str:
    c = THEMES[theme_name]
    width, height = 435, 260

    # Prepare up to 5 bars; fold remainder into "+N other repos"
    max_rows = 5
    rows: list[tuple[str, int]] = []
    if len(repo_breakdown) <= max_rows:
        rows = list(repo_breakdown)
    else:
        rows = list(repo_breakdown[: max_rows - 1])
        other_repos = len(repo_breakdown) - (max_rows - 1)
        other_prs = sum(cnt for _, cnt in repo_breakdown[max_rows - 1 :])
        rows.append((f"+{other_repos} other repos", other_prs))

    max_count = max((cnt for _, cnt in rows), default=1)
    bar_x = 188
    bar_max_w = 192

    bars_svg: list[str] = []
    start_y = 155
    row_gap = 21

    if not rows:
        bars_svg.append(
            f'<text x="20" y="176" fill="{c["muted"]}" font-size="12" '
            f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif">'
            f'No merged external PRs yet.</text>'
        )
    else:
        for idx, (repo_name, cnt) in enumerate(rows):
            y = start_y + idx * row_gap
            label = html.escape(truncate(repo_name, 24))
            fill_w = max(8, round((cnt / max_count) * bar_max_w))
            is_other = repo_name.startswith("+")
            bar_color = c["muted"] if is_other else c["purple"]
            bars_svg.append(
                f'<text x="20" y="{y}" fill="{c["text"] if not is_other else c["muted"]}" '
                f'font-size="11.5" font-weight="{"500" if not is_other else "400"}" '
                f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif">{label}</text>'
                f'<rect x="{bar_x}" y="{y - 9}" width="{bar_max_w}" height="8" rx="4" fill="{c["bar_track"]}"/>'
                f'<rect x="{bar_x}" y="{y - 9}" width="{fill_w}" height="8" rx="4" fill="{bar_color}"/>'
                f'<text x="{width - 20}" y="{y}" text-anchor="end" fill="{c["text"]}" '
                f'font-size="11.5" font-weight="600" '
                f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif">{format_int(cnt)}</text>'
            )

    contrib_val = format_int(contributions_1y) if contributions_1y is not None else "—"
    contrib_label = "1Y Contribs"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="External Open-Source PRs: {total_merged} merged across {unique_repos} repositories">
  <defs>
    <style>
      .f {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
    </style>
  </defs>
  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="12" fill="{c['bg']}" stroke="{c['border']}"/>

  <!-- Header -->
  <g transform="translate(20, 20)">
    <rect x="0" y="0" width="24" height="24" rx="6" fill="{c['purple_bg']}"/>
    <path d="M9.45 7.45a1.5 1.5 0 1 1-2.9 0 1.5 1.5 0 0 1 2.9 0Zm0 9.1a1.5 1.5 0 1 1-2.9 0 1.5 1.5 0 0 1 2.9 0Zm7.1 0a1.5 1.5 0 1 1-2.9 0 1.5 1.5 0 0 1 2.9 0ZM8 9v6m0-6c0 2.6 2 3.2 4.2 3.2h1.4c1 0 1.5.5 1.5 1.5v1.3" fill="none" stroke="{c['purple']}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    <text x="33" y="16" class="f" fill="{c['text']}" font-size="14" font-weight="700">External OSS PRs</text>
    <rect x="319" y="3" width="76" height="18" rx="9" fill="{c['purple_bg']}"/>
    <text x="357" y="15.5" text-anchor="middle" class="f" fill="{c['purple']}" font-size="10" font-weight="600">AUTO-SYNC</text>
  </g>

  <!-- Hero KPI Row -->
  <g transform="translate(20, 58)">
    <rect x="0" y="0" width="124" height="58" rx="8" fill="{c['panel']}" stroke="{c['divider']}"/>
    <text x="12" y="29" class="f" fill="{c['purple']}" font-size="26" font-weight="800">{format_int(total_merged)}</text>
    <text x="12" y="47" class="f" fill="{c['muted']}" font-size="11" font-weight="500">Merged PRs</text>

    <rect x="134" y="0" width="80" height="58" rx="8" fill="{c['panel']}" stroke="{c['divider']}"/>
    <text x="145" y="29" class="f" fill="{c['blue']}" font-size="20" font-weight="700">{format_int(unique_repos)}</text>
    <text x="145" y="47" class="f" fill="{c['muted']}" font-size="10.5" font-weight="500">Ext. Repos</text>

    <rect x="224" y="0" width="76" height="58" rx="8" fill="{c['panel']}" stroke="{c['divider']}"/>
    <text x="235" y="29" class="f" fill="{c['green']}" font-size="20" font-weight="700">{format_int(total_open)}</text>
    <text x="235" y="47" class="f" fill="{c['muted']}" font-size="10.5" font-weight="500">Open PRs</text>

    <rect x="310" y="0" width="85" height="58" rx="8" fill="{c['panel']}" stroke="{c['divider']}"/>
    <text x="321" y="29" class="f" fill="{c['text']}" font-size="18" font-weight="700">{contrib_val}</text>
    <text x="321" y="47" class="f" fill="{c['muted']}" font-size="10.5" font-weight="500">{contrib_label}</text>
  </g>

  <!-- Breakdown Section -->
  <text x="20" y="133" class="f" fill="{c['muted']}" font-size="10.5" font-weight="600" letter-spacing="0.4">MERGED BY REPOSITORY</text>
  <line x1="20" y1="138" x2="{width - 20}" y2="138" stroke="{c['divider']}" stroke-width="1"/>
  {''.join(bars_svg)}
</svg>
"""


def render_star_history_svg(
    *,
    theme_name: str,
    total_stars: int,
    public_repos: list[dict[str, Any]],
    series: list[tuple[datetime, int]],
) -> str:
    c = THEMES[theme_name]
    width, height = 435, 260

    plot_left = 46.0
    plot_right = 411.0
    plot_top = 68.0
    plot_bottom = 198.0
    plot_w = plot_right - plot_left
    plot_h = plot_bottom - plot_top

    max_stars = max((pt[1] for pt in series), default=0)
    y_top, y_ticks = nice_y_ticks(max_stars, target_ticks=4)

    t0 = series[0][0].timestamp()
    t1 = series[-1][0].timestamp()
    t_span = max(1.0, t1 - t0)
    span_days = t_span / 86400.0

    def map_x(dt: datetime) -> float:
        return plot_left + ((dt.timestamp() - t0) / t_span) * plot_w

    def map_y(val: int) -> float:
        return plot_bottom - (val / max(1, y_top)) * plot_h

    # Gridlines and Y ticks
    grid_parts: list[str] = []
    y_tick_labels: list[str] = []
    for tick in y_ticks:
        y = map_y(tick)
        if tick > 0:
            grid_parts.append(
                f'<line x1="{plot_left:.1f}" y1="{y:.1f}" x2="{plot_right:.1f}" y2="{y:.1f}" '
                f'stroke="{c["grid"]}" stroke-width="1.2" stroke-dasharray="4 4"/>'
            )
        # Small hand-drawn tick mark on Y-axis
        grid_parts.append(
            f'<line x1="{plot_left - 4:.1f}" y1="{y:.1f}" x2="{plot_left:.1f}" y2="{y:.1f}" '
            f'stroke="{c["muted"]}" stroke-width="1.6" stroke-linecap="round"/>'
        )
        y_tick_labels.append(
            f'<text x="{plot_left - 9:.1f}" y="{y + 3.5:.1f}" text-anchor="end" class="xkcd" '
            f'fill="{c["muted"]}" font-size="10.5">{format_int(tick)}</text>'
        )

    # Hand-drawn L-shaped X & Y axes (xkcd / star-history style)
    axes_svg = (
        f'<path d="M {plot_left:.1f} {plot_top - 4:.1f} L {plot_left:.1f} {plot_bottom:.1f} '
        f'L {plot_right + 4:.1f} {plot_bottom:.1f}" fill="none" stroke="{c["muted"]}" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
    )

    # X ticks (start, mid, end)
    dt_start = series[0][0]
    dt_end = series[-1][0]
    dt_mid = datetime.fromtimestamp((t0 + t1) / 2.0, tz=timezone.utc)
    x_ticks = [
        (plot_left, format_date_tick(dt_start, span_days), "start"),
        (plot_left + plot_w / 2.0, format_date_tick(dt_mid, span_days), "middle"),
        (plot_right, format_date_tick(dt_end, span_days), "end"),
    ]
    x_tick_marks = [
        f'<line x1="{x:.1f}" y1="{plot_bottom:.1f}" x2="{x:.1f}" y2="{plot_bottom + 4:.1f}" '
        f'stroke="{c["muted"]}" stroke-width="1.6" stroke-linecap="round"/>'
        for x, _, _ in x_ticks
    ]
    x_tick_parts = [
        f'<text x="{x:.1f}" y="{plot_bottom + 17:.1f}" text-anchor="{anchor}" class="xkcd" '
        f'fill="{c["muted"]}" font-size="10.5">{html.escape(label)}</text>'
        for x, label, anchor in x_ticks
    ]

    # Build smooth monotone cubic curve (just like star-history.com / chart.xkcd)
    raw_coords: list[tuple[float, float]] = [(map_x(dt), map_y(val)) for dt, val in series]
    # Deduplicate points that collapse to nearly identical X pixels so spline stays smooth
    coords: list[tuple[float, float]] = []
    for x, y in raw_coords:
        if coords and abs(x - coords[-1][0]) < 2.0:
            coords[-1] = (x, y)
        else:
            coords.append((x, y))
    if len(coords) == 1:
        coords.insert(0, (plot_left, plot_bottom))

    line_d = monotone_cubic_path(coords)
    area_d = f"{line_d} L {coords[-1][0]:.1f} {plot_bottom:.1f} L {coords[0][0]:.1f} {plot_bottom:.1f} Z"

    # Hand-drawn milestone dots
    dot_parts: list[str] = []
    if total_stars > 0:
        if len(coords) <= 18:
            for idx, (x, y) in enumerate(coords):
                if idx == 0 and y >= plot_bottom - 0.5:
                    continue
                dot_parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="{c["bg"]}" stroke="{c["gold"]}" stroke-width="2.2"/>'
                )
        lx, ly = coords[-1]
        dot_parts.append(
            f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="5.8" fill="{c["gold"]}" opacity="0.22"/>'
            f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.5" fill="{c["gold"]}"/>'
        )

    # Bottom repo legend
    repo_chips: list[str] = []
    shown_repos = public_repos[:3]
    for repo in shown_repos:
        rname = truncate(str(repo.get("name", "")), 16)
        rstars = int(repo.get("stargazers_count", 0))
        repo_chips.append(f"{rname} ★ {format_int(rstars)}")
    if len(public_repos) > 3:
        repo_chips.append(f"+{len(public_repos) - 3} more")
    legend_text = "  ·  ".join(repo_chips) if repo_chips else "No public repositories yet"
    subtitle = f"Cumulative stars across {len(public_repos)} public {'repo' if len(public_repos) == 1 else 'repos'}"

    star_pill_text = f"★ {format_int(total_stars)}"
    star_pill_w = max(63, 24 + len(star_pill_text) * 8)
    star_pill_x = 395 - star_pill_w
    star_pill_cx = star_pill_x + star_pill_w / 2.0

    grad_id = f"starArea_{theme_name}"
    xkcd_id = f"xkcdify_{theme_name}"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Star History: {total_stars} total stars across {len(public_repos)} public repositories">
  <defs>
    <style>
      .f {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
      .xkcd {{ font-family: 'Comic Sans MS', 'Chalkboard SE', 'Segoe Print', 'Bradley Hand', cursive, sans-serif; }}
    </style>
    <filter id="{xkcd_id}" x="-12%" y="-12%" width="124%" height="124%">
      <feTurbulence type="fractalNoise" baseFrequency="0.045" numOctaves="2" seed="7" result="noise"/>
      <feDisplacementMap in="SourceGraphic" in2="noise" scale="3.8" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
    <linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{c['gold']}" stop-opacity="0.26"/>
      <stop offset="100%" stop-color="{c['gold']}" stop-opacity="0.01"/>
    </linearGradient>
  </defs>
  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="12" fill="{c['bg']}" stroke="{c['border']}"/>

  <!-- Header -->
  <g transform="translate(20, 20)">
    <rect x="0" y="0" width="24" height="24" rx="6" fill="{c['gold_bg']}"/>
    <path d="M12 5.4l1.95 3.95 4.35.63-3.15 3.07.74 4.34L12 15.34l-3.89 2.05.74-4.34L5.7 9.98l4.35-.63L12 5.4z" fill="{c['gold']}"/>
    <text x="33" y="13" class="f" fill="{c['text']}" font-size="14" font-weight="700">Star History</text>
    <text x="33" y="27" class="f" fill="{c['muted']}" font-size="10.5">{html.escape(subtitle)}</text>

    <rect x="{star_pill_x}" y="1" width="{star_pill_w}" height="24" rx="8" fill="{c['gold_bg']}"/>
    <text x="{star_pill_cx:.1f}" y="17.5" text-anchor="middle" class="f" fill="{c['gold']}" font-size="13" font-weight="800">{html.escape(star_pill_text)}</text>
  </g>

  <!-- Hand-drawn XKCD-style Chart -->
  <g filter="url(#{xkcd_id})">
    {''.join(grid_parts)}
    <path d="{area_d}" fill="url(#{grad_id})"/>
    {axes_svg}
    {''.join(x_tick_marks)}
    <path d="{line_d}" fill="none" stroke="{c['gold']}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
    {''.join(dot_parts)}
  </g>
  <g>
    {''.join(y_tick_labels)}
    {''.join(x_tick_parts)}
  </g>

  <!-- Footer Legend -->
  <line x1="20" y1="227" x2="{width - 20}" y2="227" stroke="{c['divider']}" stroke-width="1"/>
  <text x="20" y="245" class="f" fill="{c['muted']}" font-size="11" font-weight="500">{html.escape(legend_text)}</text>
</svg>
"""


def replace_section(content: str, start_marker: str, end_marker: str, body: str) -> str:
    pattern = re.compile(
        rf"({re.escape(start_marker)})(.*?)({re.escape(end_marker)})",
        flags=re.DOTALL,
    )
    if not pattern.search(content):
        raise ValueError(f"Missing markers {start_marker} .. {end_marker}")
    return pattern.sub(rf"\1\n{body.strip()}\n\3", content, count=1)


def build_kpi_badges_md(
    *,
    username: str,
    total_merged: int,
    unique_repos: int,
    total_stars: int,
    contributions_1y: int | None,
) -> str:
    merged_url = f"https://github.com/pulls?q=is%3Apr+is%3Amerged+author%3A{username}+-user%3A{username}"
    repos_url = f"https://github.com/{username}?tab=repositories"
    badges = [
        f'  <a href="{merged_url}"><img src="https://img.shields.io/badge/External_PRs_Merged-{total_merged}-8250df?style=for-the-badge&logo=git&logoColor=white" alt="External PRs Merged: {total_merged}" /></a>',
        f'  <a href="{merged_url}"><img src="https://img.shields.io/badge/External_Repos-{unique_repos}-0969da?style=for-the-badge&logo=github&logoColor=white" alt="External Repos: {unique_repos}" /></a>',
        f'  <a href="{repos_url}"><img src="https://img.shields.io/badge/Public_Stars-{total_stars}-d29922?style=for-the-badge" alt="Public Stars: {total_stars}" /></a>',
    ]
    if contributions_1y is not None:
        contrib_str = urllib.parse.quote(f"{contributions_1y:,}")
        badges.append(
            f'  <a href="https://github.com/{username}"><img src="https://img.shields.io/badge/1Y_Contributions-{contrib_str}-2da44e?style=for-the-badge&logo=github&logoColor=white" alt="1Y Contributions: {contributions_1y:,}" /></a>'
        )
    return '<p align="center">\n' + "\n".join(badges) + "\n</p>"


def build_star_history_link(username: str, public_repos: list[dict[str, Any]]) -> str:
    if not public_repos:
        return f"https://github.com/{username}?tab=repositories"
    top_names = [f"{username}/{r['name']}" for r in public_repos[:6]]
    return "https://star-history.com/#" + "&".join(top_names) + "&Date"


def build_dashboard_md(username: str, public_repos: list[dict[str, Any]]) -> str:
    merged_url = f"https://github.com/pulls?q=is%3Apr+is%3Amerged+author%3A{username}+-user%3A{username}"
    star_url = build_star_history_link(username, public_repos)
    raw_base = f"https://raw.githubusercontent.com/{username}/{username}/output"
    return f"""<p align="center">
  <a href="{merged_url}">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="{raw_base}/external-prs-dark.svg" />
      <source media="(prefers-color-scheme: light)" srcset="{raw_base}/external-prs-light.svg" />
      <img alt="External Open-Source PRs Counter" src="{raw_base}/external-prs-dark.svg" width="49%" />
    </picture>
  </a>
  <a href="{star_url}">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="{raw_base}/star-history-dark.svg" />
      <source media="(prefers-color-scheme: light)" srcset="{raw_base}/star-history-light.svg" />
      <img alt="Star History Chart" src="{raw_base}/star-history-dark.svg" width="49%" />
    </picture>
  </a>
</p>"""


def build_recent_prs_md(
    username: str,
    recent_prs: list[dict[str, Any]],
    total_merged: int,
    limit: int = 8,
) -> str:
    if not recent_prs:
        return "_No merged external pull requests yet._"

    lines = [
        "| Repository | Pull Request | Merged |",
        "| :--- | :--- | :---: |",
    ]
    for pr in recent_prs[:limit]:
        repo = escape_md_cell(pr["repo"])
        repo_link = f"[`{repo}`](https://github.com/{pr['repo']})"
        title = escape_md_cell(truncate(pr["title"], 88))
        pr_link = f"[{title} (#{pr['number']})]({pr['url']})"
        date_str = pr["merged_at"].strftime("%Y-%m-%d")
        lines.append(f"| {repo_link} | {pr_link} | `{date_str}` |")

    merged_url = f"https://github.com/pulls?q=is%3Apr+is%3Amerged+author%3A{username}+-user%3A{username}"
    lines.append("")
    lines.append(
        f'<p align="right"><a href="{merged_url}">View all {format_int(total_merged)} merged external PRs →</a></p>'
    )
    return "\n".join(lines)


# Featured Projects lists these repos first, in this order; the rest follow by stars.
FEATURED_PINNED: tuple[str, ...] = ("giterview", "draw2prompt", "prompt-sharpen")


def order_featured_repos(
    public_repos: list[dict[str, Any]], pinned: tuple[str, ...] = FEATURED_PINNED
) -> list[dict[str, Any]]:
    by_name = {str(r.get("name", "")).lower(): r for r in public_repos}
    head = [by_name[n.lower()] for n in pinned if n.lower() in by_name]
    pinned_names = {str(r.get("name", "")).lower() for r in head}
    return head + [r for r in public_repos if str(r.get("name", "")).lower() not in pinned_names]


def build_featured_projects_md(
    public_repos: list[dict[str, Any]], limit: int = 6, pinned: tuple[str, ...] = FEATURED_PINNED
) -> str:
    if not public_repos:
        return "_No public projects yet._"

    lines = [
        "| Project | Description | Language | Stars |",
        "| :--- | :--- | :---: | :---: |",
    ]
    for repo in order_featured_repos(public_repos, pinned)[:limit]:
        name = escape_md_cell(str(repo.get("name", "")))
        url = str(repo.get("html_url", ""))
        desc = escape_md_cell(truncate(str(repo.get("description") or "—"), 140))
        lang = escape_md_cell(str(repo.get("language") or "—"))
        stars = int(repo.get("stargazers_count", 0))
        lines.append(f"| [**{name}**]({url}) | {desc} | `{lang}` | ★ {format_int(stars)} |")
    return "\n".join(lines)


def load_and_update_star_ledger(
    ledger_path: Path,
    *,
    total_stars: int,
    public_repos: list[dict[str, Any]],
    earliest_repo_created: datetime | None,
    now_utc: datetime,
) -> list[tuple[datetime, int]]:
    history: list[dict[str, Any]] = []
    if ledger_path.exists():
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
        history = list(raw.get("history", []))

    repo_counts = {
        str(r.get("name", "")): int(r.get("stargazers_count", 0))
        for r in public_repos
        if r.get("name")
    }

    changed = False
    if not history:
        start_dt = earliest_repo_created or (now_utc - timedelta(days=7))
        if start_dt < now_utc and total_stars > 0:
            history.append({"date": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "total_stars": 0, "repos": {}})
        history.append(
            {
                "date": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "total_stars": total_stars,
                "repos": repo_counts,
            }
        )
        changed = True
    else:
        last_entry = history[-1]
        if int(last_entry.get("total_stars", -1)) != total_stars or last_entry.get("repos") != repo_counts:
            history.append(
                {
                    "date": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "total_stars": total_stars,
                    "repos": repo_counts,
                }
            )
            changed = True

    if changed:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(json.dumps({"history": history}, indent=2) + "\n", encoding="utf-8")

    series = [(parse_iso_utc(item["date"]), int(item["total_stars"])) for item in history]
    series.sort(key=lambda pt: pt[0])
    if series and series[-1][0] < now_utc:
        series.append((now_utc, total_stars))
    return series


def run(
    username: str,
    output_dir: Path,
    readme_path: Path,
    ledger_path: Path | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    client = GitHubClient(token=token)
    now_utc = datetime.now(timezone.utc)
    if ledger_path is None:
        ledger_path = readme_path.parent / "data" / "star-history.json"

    public_repos = client.get_public_source_repos(username)
    star_events: list[datetime] = []
    earliest_created: datetime | None = None
    exact_stars_ok = True

    for repo in public_repos:
        created_raw = repo.get("created_at")
        if created_raw:
            created_dt = parse_iso_utc(created_raw)
            if earliest_created is None or created_dt < earliest_created:
                earliest_created = created_dt
        if int(repo.get("stargazers_count", 0)) > 0 and exact_stars_ok:
            events = client.get_repo_stargazer_timestamps(username, repo["name"])
            if events is None:
                exact_stars_ok = False
            else:
                star_events.extend(events)

    total_stars = sum(int(r.get("stargazers_count", 0)) for r in public_repos)
    if exact_stars_ok and (len(star_events) == total_stars):
        star_series = build_cumulative_star_series(star_events, earliest_created, now_utc)
    else:
        star_series = load_and_update_star_ledger(
            ledger_path,
            total_stars=total_stars,
            public_repos=public_repos,
            earliest_repo_created=earliest_created,
            now_utc=now_utc,
        )

    ext_prs = client.get_external_prs(username)
    contributions_1y = client.get_total_contributions_1y(username)

    output_dir.mkdir(parents=True, exist_ok=True)
    for theme in ("dark", "light"):
        (output_dir / f"external-prs-{theme}.svg").write_text(
            render_external_prs_svg(
                theme_name=theme,
                total_merged=ext_prs["total_merged"],
                unique_repos=ext_prs["unique_repos"],
                total_open=ext_prs["total_open"],
                contributions_1y=contributions_1y,
                repo_breakdown=ext_prs["repo_breakdown"],
            ),
            encoding="utf-8",
        )
        (output_dir / f"star-history-{theme}.svg").write_text(
            render_star_history_svg(
                theme_name=theme,
                total_stars=total_stars,
                public_repos=public_repos,
                series=star_series,
            ),
            encoding="utf-8",
        )

    if readme_path.exists():
        content = readme_path.read_text(encoding="utf-8")
        content = replace_section(
            content,
            "<!-- KPI-BADGES:START -->",
            "<!-- KPI-BADGES:END -->",
            build_kpi_badges_md(
                username=username,
                total_merged=ext_prs["total_merged"],
                unique_repos=ext_prs["unique_repos"],
                total_stars=total_stars,
                contributions_1y=contributions_1y,
            ),
        )
        content = replace_section(
            content,
            "<!-- DASHBOARD:START -->",
            "<!-- DASHBOARD:END -->",
            build_dashboard_md(username, public_repos),
        )
        content = replace_section(
            content,
            "<!-- RECENT-PRS:START -->",
            "<!-- RECENT-PRS:END -->",
            build_recent_prs_md(username, ext_prs["recent_prs"], ext_prs["total_merged"]),
        )
        content = replace_section(
            content,
            "<!-- FEATURED-PROJECTS:START -->",
            "<!-- FEATURED-PROJECTS:END -->",
            build_featured_projects_md(public_repos),
        )
        readme_path.write_text(content, encoding="utf-8")

    return {
        "username": username,
        "public_repos": len(public_repos),
        "total_stars": total_stars,
        "total_merged_prs": ext_prs["total_merged"],
        "unique_ext_repos": ext_prs["unique_repos"],
        "total_open_prs": ext_prs["total_open"],
        "contributions_1y": contributions_1y,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub profile cards and update README.")
    parser.add_argument("--username", default="bunnyloop7")
    parser.add_argument("--output-dir", default="dist")
    parser.add_argument("--readme", default="README.md")
    args = parser.parse_args(argv)

    summary = run(
        username=args.username,
        output_dir=Path(args.output_dir),
        readme_path=Path(args.readme),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
