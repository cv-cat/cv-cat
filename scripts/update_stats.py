#!/usr/bin/env python3
"""Fetch public GitHub stats for cv-cat and render assets/stats-row.svg.

Zero third-party dependencies. Uses GITHUB_TOKEN (or PROFILE_TOKEN) in CI,
falling back to `gh auth token` when run locally.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import subprocess
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_SVG = ROOT / "assets" / "stats-row.svg"

USERNAME = "cv-cat"
DISPLAY_NAME = "Cato"
TZ = datetime.timezone(datetime.timedelta(hours=8))

# Tokyo Night palette
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
BG = "#1a1b27"
BORDER = "#2f334d"
GRID = "#262b40"
PURPLE = "#bb9af7"
TEAL = "#73daca"
BLUE = "#7aa2f7"
GREEN = "#9ece6a"
DIM = "#565f89"

ICONS = {
    "star": (
        '<path d="M6 .8l1.7 3.5 3.8.5-2.8 2.7.7 3.8L6 9.4l-3.4 1.9.7-3.8L.5 4.8l3.8-.5z"'
        ' fill="{c}"/>'
    ),
    "clock": (
        '<circle cx="6" cy="6" r="5" fill="none" stroke="{c}" stroke-width="1.1"/>'
        '<path d="M6 3.1V6l2 1.4" stroke="{c}" stroke-width="1.1" fill="none"'
        ' stroke-linecap="round"/>'
    ),
    "pr": (
        '<circle cx="3" cy="3" r="1.7" fill="none" stroke="{c}" stroke-width="1.1"/>'
        '<circle cx="3" cy="9" r="1.7" fill="none" stroke="{c}" stroke-width="1.1"/>'
        '<path d="M3 4.7v2.6" stroke="{c}" stroke-width="1.1"/>'
        '<circle cx="9" cy="9" r="1.7" fill="none" stroke="{c}" stroke-width="1.1"/>'
        '<path d="M9 7.3V4.6a1.6 1.6 0 00-1.6-1.6H6" stroke="{c}" stroke-width="1.1" fill="none"/>'
    ),
    "issue": (
        '<circle cx="6" cy="6" r="5" fill="none" stroke="{c}" stroke-width="1.1"/>'
        '<circle cx="6" cy="6" r="1.5" fill="{c}"/>'
    ),
    "repo": (
        '<rect x="2.2" y="1.4" width="7.6" height="9.2" rx="1.2" fill="none" stroke="{c}"'
        ' stroke-width="1.1"/>'
        '<path d="M4.5 1.4v9.2" stroke="{c}" stroke-width="1"/>'
    ),
}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    followers { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    repositoriesContributedTo(
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
      includeUserRepositories: false
    ) {
      totalCount
    }
    contributionsCollection {
      totalPullRequestReviewContributions
    }
    repositories(
      first: 100
      ownerAffiliations: OWNER
      privacy: PUBLIC
      orderBy: {field: PUSHED_AT, direction: DESC}
    ) {
      nodes {
        isFork
        stargazerCount
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 50) {
                nodes {
                  committedDate
                  author { user { login } }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def get_token() -> str:
    for key in ("PROFILE_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    try:
        return subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    except Exception:
        return ""


def request_json(url: str, token: str, payload: dict | None = None) -> dict:
    headers = {
        "User-Agent": "cv-cat-profile-stats",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def fetch_stats(token: str) -> dict:
    gql = request_json(
        "https://api.github.com/graphql",
        token,
        {"query": GRAPHQL_QUERY, "variables": {"login": USERNAME}},
    )
    if "errors" in gql:
        raise RuntimeError(f"GraphQL error: {gql['errors']}")

    user = gql["data"]["user"]
    repos = user["repositories"]["nodes"]
    stars = sum(r["stargazerCount"] for r in repos)

    q = urllib.parse.quote(f"author:{USERNAME}")
    commits = request_json(
        f"https://api.github.com/search/commits?q={q}&per_page=1",
        token,
    )["total_count"]

    hours = [0] * 24
    sampled = 0
    for repo in repos:
        if repo.get("isFork"):
            continue
        ref = repo.get("defaultBranchRef") or {}
        hist = ((ref.get("target") or {}).get("history") or {}).get("nodes") or []
        for commit in hist:
            login = ((commit.get("author") or {}).get("user") or {}).get("login")
            if login and login.lower() != USERNAME.lower():
                continue
            dt = datetime.datetime.fromisoformat(
                commit["committedDate"].replace("Z", "+00:00")
            ).astimezone(TZ)
            hours[dt.hour] += 1
            sampled += 1

    prs = user["pullRequests"]["totalCount"]
    issues = user["issues"]["totalCount"]
    reviews = user["contributionsCollection"]["totalPullRequestReviewContributions"]
    followers = user["followers"]["totalCount"]
    contributed_to = user["repositoriesContributedTo"]["totalCount"]

    rank_letter, rank_progress = compute_rank(
        commits=commits,
        prs=prs,
        issues=issues,
        reviews=reviews,
        stars=stars,
        followers=followers,
    )

    return {
        "stars": stars,
        "commits": commits,
        "prs": prs,
        "issues": issues,
        "contributed_to": contributed_to,
        "rank": rank_letter,
        "rank_progress": rank_progress,
        "hours": hours,
        "commits_sampled": sampled,
    }


def compute_rank(
    *,
    commits: int,
    prs: int,
    issues: int,
    reviews: int,
    stars: int,
    followers: int,
) -> tuple[str, float]:
    """Match github-readme-stats rank percentile (all_commits mode)."""
    def exp_cdf(x: float) -> float:
        return 1.0 - (2.0 ** (-x))

    def log_normal_cdf(x: float) -> float:
        return x / (1.0 + x)

    total_weight = 2 + 3 + 1 + 1 + 4 + 1
    weighted = (
        2 * exp_cdf(commits / 1000.0)
        + 3 * exp_cdf(prs / 50.0)
        + 1 * exp_cdf(issues / 25.0)
        + 1 * exp_cdf(reviews / 2.0)
        + 4 * log_normal_cdf(stars / 50.0)
        + 1 * log_normal_cdf(followers / 10.0)
    )
    score = weighted / total_weight
    percentile = (1.0 - score) * 100.0

    thresholds = [
        (1.0, "S"),
        (12.5, "A+"),
        (25.0, "A"),
        (37.5, "A-"),
        (50.0, "B+"),
        (62.5, "B"),
        (75.0, "B-"),
        (87.5, "C+"),
    ]
    letter = "C"
    for limit, grade in thresholds:
        if percentile <= limit:
            letter = grade
            break
    return letter, max(0.15, min(0.96, score))


def render_stats_card(stats: dict) -> str:
    rows = [
        ("star", "Total Stars Earned", f'{stats["stars"]:,}'),
        ("clock", "Total Commits", f'{stats["commits"]:,}'),
        ("pr", "Total PRs", f'{stats["prs"]:,}'),
        ("issue", "Total Issues", f'{stats["issues"]:,}'),
        ("repo", "Contributed to (last year)", f'{stats["contributed_to"]:,}'),
    ]
    body = [
        f'<text x="22" y="34" font-family="{FONT}" font-size="15" font-weight="700"'
        f' fill="{PURPLE}">{DISPLAY_NAME}\'s GitHub Stats</text>'
    ]
    for i, (icon, label, value) in enumerate(rows):
        y = 64 + i * 24
        body.append(
            f'<g transform="translate(22,{y - 9})">{ICONS[icon].format(c=BLUE)}</g>'
            f'<text x="44" y="{y}" font-family="{FONT}" font-size="11.5"'
            f' fill="{TEAL}">{label}</text>'
            f'<text x="278" y="{y}" text-anchor="end" font-family="{FONT}"'
            f' font-size="11.5" font-weight="600" fill="{PURPLE}">{value}</text>'
        )

    cx, cy, r = 342, 102, 36
    circ = 2 * math.pi * r
    arc = circ * stats["rank_progress"]
    rank_size = 24 if len(stats["rank"]) > 1 else 26
    body.append(
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{BORDER}" stroke-width="6.5"/>'
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{BLUE}" stroke-width="6.5"'
        f' stroke-linecap="round" stroke-dasharray="{arc:.1f} {circ:.1f}"'
        f' transform="rotate(-90 {cx} {cy})"/>'
        f'<text x="{cx}" y="{cy + 9}" text-anchor="middle" font-family="{FONT}"'
        f' font-size="{rank_size}" font-weight="700" fill="{GREEN}">{stats["rank"]}</text>'
    )
    return "".join(body)


def render_hours_card(stats: dict) -> str:
    hours = stats["hours"]
    peak = max(hours) if hours else 0
    step = max(5, 5 * math.ceil(peak / 25)) if peak > 0 else 5
    ymax = step * 5

    x0, x1, y0, y1 = 52, 374, 52, 148
    slot = (x1 - x0) / 24
    parts = [
        f'<text x="202" y="34" text-anchor="middle" font-family="{FONT}" font-size="15"'
        f' font-weight="700" fill="{PURPLE}">Commits (UTC +8.00)</text>'
    ]
    for tick in range(0, ymax + 1, step):
        y = y1 - (tick / ymax) * (y1 - y0)
        parts.append(
            f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>'
            f'<text x="{x0 - 8}" y="{y + 3:.1f}" text-anchor="end" font-family="{FONT}"'
            f' font-size="8.5" fill="{DIM}">{tick}</text>'
        )
    for h, count in enumerate(hours):
        bar_h = (count / ymax) * (y1 - y0)
        if bar_h <= 0:
            continue
        bx = x0 + h * slot + (slot - 9) / 2
        parts.append(
            f'<rect x="{bx:.1f}" y="{y1 - bar_h:.1f}" width="9" height="{bar_h:.1f}"'
            f' rx="1.5" fill="{PURPLE}"/>'
        )
    for h in (0, 6, 12, 18, 23):
        tx = x0 + h * slot + slot / 2
        parts.append(
            f'<text x="{tx:.1f}" y="{y1 + 14}" text-anchor="middle" font-family="{FONT}"'
            f' font-size="8.5" fill="{DIM}">{h}</text>'
        )
    parts.append(
        f'<text x="202" y="{y1 + 30}" text-anchor="middle" font-family="{FONT}"'
        f' font-size="8.5" fill="{DIM}">'
        f'per day hour · {stats["commits_sampled"]:,} sampled commits</text>'
    )
    return "".join(parts)


def render_svg(stats: dict) -> str:
    width, height, gap = 820, 190, 12
    half = (width - gap) // 2

    def panel(x: int, body: str) -> str:
        return (
            f'<g transform="translate({x},0)">'
            f'<rect x="0.5" y="0.5" width="{half - 1}" height="{height - 1}"'
            f' rx="9" fill="{BG}" stroke="{BORDER}"/>'
            f"{body}</g>"
        )

    inner = panel(0, render_stats_card(stats)) + panel(half + gap, render_hours_card(stats))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"'
        f' viewBox="0 0 {width} {height}" role="img"'
        f' aria-label="{DISPLAY_NAME}\'s GitHub Stats and Commit Hours">{inner}</svg>\n'
    )


def main() -> None:
    token = get_token()
    stats = fetch_stats(token)
    OUT_SVG.parent.mkdir(parents=True, exist_ok=True)
    OUT_SVG.write_text(render_svg(stats), encoding="utf-8")
    print(
        f"updated {OUT_SVG.relative_to(ROOT)}: "
        f"{stats['stars']:,} stars · {stats['commits']:,} commits · "
        f"rank {stats['rank']} ({stats['rank_progress']:.1%}) · "
        f"{stats['commits_sampled']:,} sampled commits"
    )


if __name__ == "__main__":
    main()
