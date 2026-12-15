#!/usr/bin/env python3
"""Generate developer-telemetry.svg from real GitHub API data."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "codename-harsh")
OUT_PATH = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/developer-telemetry.svg")

SANS = "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
MONO = "'JetBrains Mono', 'Fira Code', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

BG = "#080C12"
SURFACE = "#111827"
PANEL = "#0C121D"
TEAL = "#00D9B5"
CYAN = "#38BDF8"
TEXT = "#EAF2F8"
MUTED = "#94A3B8"
DIM = "#64748B"
BORDER = "#1E293B"

LANG_COLORS = [TEAL, CYAN, "#2DD4BF", "#60A5FA", "#94A3B8"]

REDUCED_MOTION = """
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.001ms !important;
      animation-iteration-count: 1 !important;
      transition-duration: 0.001ms !important;
    }
  }
"""


def http_json(url: str, token: str | None = None, payload: dict | None = None) -> dict | list:
    headers = {
        "User-Agent": "codename-harsh-telemetry-generator",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compute_streaks(days: list[dict]) -> tuple[int, int]:
    """Compute current and longest streak from chronologically ordered contributionDays."""
    if not days:
        return 0, 0
    longest = 0
    run = 0
    for d in days:
        if d.get("contributionCount", 0) > 0:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 0

    # Current streak: if today has 0 commits yet, allow streak continuing through yesterday
    current = 0
    idx = len(days) - 1
    if idx >= 0 and days[idx].get("contributionCount", 0) == 0:
        idx -= 1
    while idx >= 0 and days[idx].get("contributionCount", 0) > 0:
        current += 1
        idx -= 1
    return current, longest


def fetch_graphql_data(username: str, token: str) -> dict:
    query = """
    query($login: String!) {
      user(login: $login) {
        repositories(first: 100, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false) {
          totalCount
          nodes {
            name
            stargazerCount
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node { name }
              }
            }
          }
        }
        allPublicRepos: repositories(privacy: PUBLIC) {
          totalCount
        }
        contributionsCollection {
          totalCommitContributions
          totalPullRequestContributions
          totalIssueContributions
          totalRepositoryContributions
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                date
                contributionCount
              }
            }
          }
        }
      }
    }
    """
    res = http_json(
        "https://api.github.com/graphql",
        token=token,
        payload={"query": query, "variables": {"login": username}},
    )
    if "errors" in res and not res.get("data", {}).get("user"):
        raise RuntimeError(f"GraphQL errors: {res['errors']}")
    user = res["data"]["user"]

    lang_bytes: dict[str, int] = {}
    stars = 0
    for repo in user["repositories"]["nodes"]:
        stars += int(repo.get("stargazerCount", 0))
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            size = int(edge["size"])
            lang_bytes[name] = lang_bytes.get(name, 0) + size

    cal = user["contributionsCollection"]["contributionCalendar"]
    all_days = [d for w in cal["weeks"] for d in w["contributionDays"]]
    all_days.sort(key=lambda d: d["date"])
    current_streak, longest_streak = compute_streaks(all_days)

    return {
        "public_repos": int(user["allPublicRepos"]["totalCount"]),
        "stars": stars,
        "contributions_1y": int(cal["totalContributions"]),
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "lang_bytes": lang_bytes,
        "last_30_days": all_days[-30:] if len(all_days) >= 30 else all_days,
    }


def fetch_rest_fallback(username: str, token: str | None) -> dict:
    user = http_json(f"https://api.github.com/users/{username}", token=token)
    repos = http_json(
        f"https://api.github.com/users/{username}/repos?per_page=100&type=owner&sort=updated",
        token=token,
    )
    stars = 0
    lang_bytes: dict[str, int] = {}
    recent_repos = []
    for repo in repos:
        if repo.get("fork"):
            continue
        stars += int(repo.get("stargazers_count", 0))
        recent_repos.append((repo.get("name", ""), repo.get("language") or "Code", int(repo.get("size", 0))))
        try:
            langs = http_json(repo["languages_url"], token=token)
            for k, v in langs.items():
                lang_bytes[k] = lang_bytes.get(k, 0) + int(v)
        except Exception:
            lang = repo.get("language")
            if lang:
                lang_bytes[lang] = lang_bytes.get(lang, 0) + max(1, int(repo.get("size", 1)))

    return {
        "public_repos": int(user.get("public_repos", len(repos))),
        "stars": stars,
        "contributions_1y": None,
        "current_streak": None,
        "longest_streak": None,
        "lang_bytes": lang_bytes,
        "last_30_days": None,
        "recent_repos": recent_repos[:5],
    }


def esc(val: str) -> str:
    return (
        val.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_svg(metrics: dict) -> str:
    kpis: list[tuple[str, str, str, str]] = [
        ("PUBLIC REPOSITORIES", str(metrics["public_repos"]), "owned public repos", TEAL),
    ]
    if metrics.get("contributions_1y") is not None:
        kpis.append(("1Y CONTRIBUTIONS", f"{metrics['contributions_1y']:,}", "commits, PRs & issues", CYAN))
    kpis.append(("STARS RECEIVED", str(metrics["stars"]), "across owned repos", TEAL))
    if metrics.get("current_streak") is not None:
        streak_sub = (
            f"longest: {metrics['longest_streak']}d"
            if metrics.get("longest_streak") is not None
            else "consecutive active days"
        )
        kpis.append(("CURRENT STREAK", f"{metrics['current_streak']}d", streak_sub, CYAN))

    # Layout KPIs across x=28..972 (width=944)
    n_kpi = len(kpis)
    gap = 14
    card_w = (944 - gap * (n_kpi - 1)) / n_kpi
    kpi_els = []
    for i, (label, val, sub, col) in enumerate(kpis):
        x = 28 + i * (card_w + gap)
        kpi_els.append(
            f'<rect x="{x:.1f}" y="54" width="{card_w:.1f}" height="74" rx="10" fill="{PANEL}" stroke="{BORDER}" stroke-width="1.2"/>'
            f'<circle cx="{x + card_w - 18:.1f}" cy="71" r="3" fill="{col}">'
            f'<animate attributeName="opacity" values="1;0.3;1" dur="{2.2 + i*0.4:.1f}s" repeatCount="indefinite"/>'
            f'</circle>'
            f'<text x="{x + 16:.1f}" y="74" font-family="{MONO}" font-size="9.5" font-weight="600" fill="{DIM}" letter-spacing="1.2">{esc(label)}</text>'
            f'<text x="{x + 16:.1f}" y="103" font-family="{SANS}" font-size="24" font-weight="700" fill="{TEXT}">{esc(val)}</text>'
            f'<text x="{x + 16:.1f}" y="120" font-family="{MONO}" font-size="9.5" fill="{MUTED}">{esc(sub)}</text>'
        )

    # Language breakdown (left bottom card: x=28, y=144, w=464, h=158)
    lang_bytes: dict[str, int] = metrics.get("lang_bytes") or {}
    total_bytes = sum(lang_bytes.values())
    top_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:5]
    lang_els = []
    if total_bytes > 0 and top_langs:
        for idx, (lang, size) in enumerate(top_langs):
            pct = (size / total_bytes) * 100.0
            col = LANG_COLORS[idx % len(LANG_COLORS)]
            ly = 188 + idx * 21
            bar_max = 230.0
            bar_w = max(4.0, (pct / 100.0) * bar_max)
            lang_els.append(
                f'<text x="46" y="{ly + 10}" font-family="{MONO}" font-size="10.5" fill="{TEXT}">{esc(lang)}</text>'
                f'<rect x="164" y="{ly + 2}" width="{bar_max:.0f}" height="7" rx="3.5" fill="#090E17" stroke="{BORDER}" stroke-width="0.8"/>'
                f'<rect x="164" y="{ly + 2}" width="{bar_w:.1f}" height="7" rx="3.5" fill="{col}">'
                f'<animate attributeName="width" from="0" to="{bar_w:.1f}" dur="0.9s" begin="{idx*0.1:.1f}s" fill="freeze"/>'
                f'</rect>'
                f'<text x="472" y="{ly + 10}" text-anchor="end" font-family="{MONO}" font-size="10.5" fill="{MUTED}">{pct:.1f}%</text>'
            )
    else:
        lang_els.append(
            f'<text x="46" y="220" font-family="{MONO}" font-size="11" fill="{DIM}">No public language byte data available</text>'
        )

    # Activity 30d (right bottom card: x=508, y=144, w=464, h=158)
    days = metrics.get("last_30_days")
    act_els = []
    if days:
        counts = [int(d.get("contributionCount", 0)) for d in days]
        total_30d = sum(counts)
        peak_30d = max(counts) if counts else 0
        scale_max = max(1, peak_30d)
        act_title_right = f"30D TOTAL: {total_30d} · PEAK: {peak_30d}/DAY"
        n_bars = len(counts)
        chart_x = 528.0
        chart_w = 424.0
        slot_w = chart_w / max(1, n_bars)
        bar_w = max(5.0, slot_w - 4.0)
        base_y = 276.0
        max_h = 84.0
        poly_pts = []
        for idx, c in enumerate(counts):
            bx = chart_x + idx * slot_w
            bh = 3.0 if c == 0 else max(6.0, (c / scale_max) * max_h)
            by = base_y - bh
            col = TEAL if c > 0 else BORDER
            op = "0.85" if c > 0 else "0.5"
            act_els.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{col}" fill-opacity="{op}"/>'
            )
            poly_pts.append(f"{bx + bar_w / 2:.1f},{by:.1f}")
        act_els.append(
            f'<polyline points="{" ".join(poly_pts)}" fill="none" stroke="{CYAN}" stroke-width="1.4" stroke-opacity="0.75"/>'
        )
        # Highlight latest day point
        last_pt = poly_pts[-1].split(",")
        act_els.append(
            f'<circle cx="{last_pt[0]}" cy="{last_pt[1]}" r="3.5" fill="{TEAL}">'
            f'<animate attributeName="r" values="3;5.5;3" dur="2.2s" repeatCount="indefinite"/>'
            f'</circle>'
        )
        start_lbl = days[0].get("date", "")[5:]
        end_lbl = days[-1].get("date", "")[5:]
        act_els.append(f'<text x="528" y="292" font-family="{MONO}" font-size="9" fill="{DIM}">{esc(start_lbl)}</text>')
        act_els.append(f'<text x="952" y="292" text-anchor="end" font-family="{MONO}" font-size="9" fill="{DIM}">{esc(end_lbl)} (LATEST)</text>')
    else:
        act_title_right = "RECENT REPOSITORIES (REST FALLBACK)"
        for idx, (rname, rlang, _) in enumerate(metrics.get("recent_repos") or []):
            ry = 198 + idx * 21
            act_els.append(
                f'<text x="528" y="{ry}" font-family="{MONO}" font-size="10.5" fill="{TEXT}">{esc(rname[:34])}</text>'
                f'<text x="952" y="{ry}" text-anchor="end" font-family="{MONO}" font-size="10" fill="{CYAN}">{esc(rlang)}</text>'
            )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="320" viewBox="0 0 1000 320" role="img" aria-label="GitHub engineering telemetry dashboard for {esc(USERNAME)}">
  <title>GitHub Telemetry Dashboard — {esc(USERNAME)}</title>
  <style>{REDUCED_MOTION}</style>
  <defs>
    <linearGradient id="tel-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{BG}"/>
      <stop offset="100%" stop-color="{SURFACE}"/>
    </linearGradient>
  </defs>

  <rect x="1" y="1" width="998" height="318" rx="16" fill="url(#tel-bg)" stroke="{BORDER}" stroke-width="1.2"/>

  <circle cx="34" cy="28" r="3.5" fill="{TEAL}">
    <animate attributeName="opacity" values="1;0.3;1" dur="2s" repeatCount="indefinite"/>
  </circle>
  <text x="46" y="32" font-family="{MONO}" font-size="10.5" font-weight="600" fill="{TEAL}" letter-spacing="2">GITHUB TELEMETRY · LIVE ENGINEERING METRICS</text>
  <text x="972" y="32" text-anchor="end" font-family="{MONO}" font-size="10" fill="{DIM}">SOURCE: GITHUB API · DAILY SYNC</text>

  {"".join(kpi_els)}

  <!-- Left panel: Languages -->
  <rect x="28" y="144" width="464" height="158" rx="12" fill="{PANEL}" stroke="{BORDER}" stroke-width="1.2"/>
  <text x="46" y="168" font-family="{MONO}" font-size="10" font-weight="600" fill="{TEXT}" letter-spacing="1.2">REPOSITORY LANGUAGE SHARE</text>
  <text x="472" y="168" text-anchor="end" font-family="{MONO}" font-size="9" fill="{DIM}">BYTE DISTRIBUTION</text>
  <line x1="28" y1="178" x2="492" y2="178" stroke="{BORDER}" stroke-width="1"/>
  {"".join(lang_els)}

  <!-- Right panel: 30d activity -->
  <rect x="508" y="144" width="464" height="158" rx="12" fill="{PANEL}" stroke="{BORDER}" stroke-width="1.2"/>
  <text x="528" y="168" font-family="{MONO}" font-size="10" font-weight="600" fill="{TEXT}" letter-spacing="1.2">CONTRIBUTION ACTIVITY</text>
  <text x="952" y="168" text-anchor="end" font-family="{MONO}" font-size="9" fill="{CYAN}">{esc(act_title_right)}</text>
  <line x1="508" y1="178" x2="972" y2="178" stroke="{BORDER}" stroke-width="1"/>
  {"".join(act_els)}
</svg>'''
    return svg.strip() + "\n"


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    metrics = None
    if token:
        try:
            metrics = fetch_graphql_data(USERNAME, token)
            print("Fetched telemetry via GitHub GraphQL API")
        except Exception as exc:
            print(f"GraphQL fetch failed ({exc}); falling back to REST API", file=sys.stderr)

    if metrics is None:
        metrics = fetch_rest_fallback(USERNAME, token)
        print("Fetched telemetry via GitHub REST API fallback")

    svg = render_svg(metrics)
    ET.fromstring(svg)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(svg, encoding="utf-8", newline="\n")
    print(f"Generated {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
