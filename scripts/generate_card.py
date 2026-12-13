"""Generates light and dark cyberpunk split-panel GitHub profile SVGs.

Queries public GitHub contribution and repository telemetry via the GitHub
GraphQL API and renders self-contained static SVG cards featuring a diagonal
split layout: a 30-day commit heartbeat oscilloscope on the left and public
telemetry plus the latest pushed repository on the right. Uses only the Python
standard library and pure CSS keyframes compatible with GitHub's SVG sanitizer.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
import html
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.request

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
DEFAULT_USERNAME = "Yodeesy"
HEARTBEAT_WINDOW_DAYS = 30
MAX_LANGUAGE_SEGMENTS = 3
MAX_REPO_DISPLAY_CHARS = 21

# Abbreviated language names keep the telemetry readout compact.
LANGUAGE_ABBREVIATIONS: dict[str, str] = {
    "Python": "Py",
    "JavaScript": "JS",
    "TypeScript": "TS",
    "Jupyter Notebook": "Jupyter",
    "Objective-C": "Obj-C",
    "Makefile": "Make",
}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    createdAt
    contributionsCollection {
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
    repositories(
      first: 100
      ownerAffiliations: OWNER
      isFork: false
      privacy: PUBLIC
      orderBy: {field: PUSHED_AT, direction: DESC}
    ) {
      nodes {
        name
        pushedAt
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class LanguageShare:
  """Represents a programming language's share of public repository bytes."""

  name: str
  percentage: float
  color: str


@dataclass(frozen=True)
class LatestRepo:
  """Represents the most recently updated public non-profile repository."""

  name: str
  updated_label: str


@dataclass(frozen=True)
class ProfileTelemetry:
  """Public GitHub activity metrics rendered onto the profile SVG card."""

  username: str
  commits_last_30_days: tuple[int, ...]
  yearly_commits: int
  current_streak_days: int
  uptime_days: int
  top_languages: tuple[LanguageShare, ...]
  latest_repo: LatestRepo
  synced_date_utc: str

  @property
  def peak_daily_commits(self) -> int:
    """Returns the highest single-day commit count in the 30-day window."""
    return max(self.commits_last_30_days, default=0)

  @property
  def avg_daily_commits(self) -> float:
    """Returns the arithmetic mean of daily commits in the 30-day window."""
    if not self.commits_last_30_days:
      return 0.0
    return sum(self.commits_last_30_days) / len(self.commits_last_30_days)


@dataclass(frozen=True)
class ThemePalette:
  """Color tokens for GitHub dark and tactical light cyberpunk variants."""

  name: str
  card_bg: str
  left_bg: str
  right_bg: str
  panel_bg: str
  panel_alt: str
  screen_bg: str
  border: str
  grid: str
  text: str
  muted: str
  cyan: str
  crimson: str
  accent: str
  bar_colors: tuple[str, str, str]


DARK_PALETTE = ThemePalette(
    name="dark",
    card_bg="#08090e",
    left_bg="#0a101b",
    right_bg="#140914",
    panel_bg="#10131d",
    panel_alt="#171c2b",
    screen_bg="#060a12",
    border="#262e44",
    grid="#172236",
    text="#eef2ff",
    muted="#8b95b0",
    cyan="#00f0ff",
    crimson="#ff2a6d",
    accent="#fcee0a",
    bar_colors=("#00f0ff", "#ff2a6d", "#fcee0a"),
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    card_bg="#f8fafc",
    left_bg="#f0f7ff",
    right_bg="#fff5f7",
    panel_bg="#ffffff",
    panel_alt="#e2e8f0",
    screen_bg="#09111e",
    border="#cbd5e1",
    grid="#192842",
    text="#0f172a",
    muted="#64748b",
    cyan="#0284c7",
    crimson="#e11d48",
    accent="#ca8a04",
    bar_colors=("#0284c7", "#e11d48", "#d97706"),
)


def compute_current_streak(daily_counts: list[tuple[date, int]]) -> int:
  """Computes the current consecutive contribution streak in days.

  If the most recent UTC day has zero commits so far, streak counting starts
  from the previous day so active streaks are not prematurely reset.

  Args:
    daily_counts: Chronologically sorted sequence of (date, commit_count) pairs.

  Returns:
    Consecutive days with at least one contribution.
  """
  if not daily_counts:
    return 0

  idx = len(daily_counts) - 1
  if daily_counts[idx][1] == 0:
    idx -= 1

  streak = 0
  while idx >= 0 and daily_counts[idx][1] > 0:
    streak += 1
    idx -= 1
  return streak


def format_relative_age(pushed_at_iso: str, reference_now: datetime) -> str:
  """Formats an ISO-8601 timestamp into a concise relative age string.

  Args:
    pushed_at_iso: UTC ISO-8601 timestamp string from GitHub.
    reference_now: Current UTC datetime used as reference.

  Returns:
    Short relative label such as "today", "3d ago", "2mo ago", or "1y ago".
  """
  pushed_dt = datetime.fromisoformat(pushed_at_iso.replace("Z", "+00:00"))
  delta_days = max(0, (reference_now.date() - pushed_dt.date()).days)
  if delta_days == 0:
    return "today"
  if delta_days < 30:
    return f"{delta_days}d ago"
  if delta_days < 365:
    return f"{delta_days // 30}mo ago"
  return f"{delta_days // 365}y ago"


def select_latest_repo(
    repo_nodes: list[dict[str, Any] | None],
    username: str,
    reference_now: datetime,
) -> LatestRepo:
  """Selects the most recently pushed public repository excluding the profile.

  The profile repository (<username>/<username>) is skipped because this
  workflow updates it daily.

  Args:
    repo_nodes: GraphQL repository node list ordered by PUSHED_AT DESC.
    username: Owner's GitHub login.
    reference_now: Current UTC timestamp for relative age computation.

  Returns:
    LatestRepo describing the most recently updated project repository.
  """
  profile_repo_lower = username.lower()
  fallback: LatestRepo | None = None

  for repo in repo_nodes:
    if not repo:
      continue
    name = str(repo.get("name") or "").strip()
    pushed_at = str(repo.get("pushedAt") or "").strip()
    if not name or not pushed_at:
      continue
    candidate = LatestRepo(
        name=name,
        updated_label=format_relative_age(pushed_at, reference_now),
    )
    if name.lower() != profile_repo_lower:
      return candidate
    if fallback is None:
      fallback = candidate

  return fallback or LatestRepo(name=username, updated_label="recent")


def aggregate_languages(
    language_bytes: dict[str, int],
    language_colors: dict[str, str],
) -> tuple[LanguageShare, ...]:
  """Aggregates raw repository byte counts into at most three display shares.

  Args:
    language_bytes: Mapping from language name to total byte count.
    language_colors: Optional hex color codes keyed by language name.

  Returns:
    Tuple of up to three LanguageShare items whose integer percentages sum to 100.
  """
  positive = [(name, size) for name, size in language_bytes.items() if size > 0]
  if not positive:
    return (LanguageShare(name="Code", percentage=100.0, color="#00f0ff"),)

  positive.sort(key=lambda item: item[1], reverse=True)
  total_bytes = sum(size for _, size in positive)

  if len(positive) <= MAX_LANGUAGE_SEGMENTS:
    shares = [
        LanguageShare(
            name=name,
            percentage=round((size / total_bytes) * 100.0, 1),
            color=language_colors.get(name, "#00f0ff"),
        )
        for name, size in positive
    ]
  else:
    top_two = positive[:2]
    other_bytes = sum(size for _, size in positive[2:])
    shares = [
        LanguageShare(
            name=name,
            percentage=round((size / total_bytes) * 100.0, 1),
            color=language_colors.get(name, "#00f0ff"),
        )
        for name, size in top_two
    ]
    shares.append(
        LanguageShare(
            name="Other",
            percentage=round((other_bytes / total_bytes) * 100.0, 1),
            color="#8b95b0",
        )
    )

  rounded_ints = [int(round(s.percentage)) for s in shares]
  drift = 100 - sum(rounded_ints)
  if rounded_ints:
    rounded_ints[0] = max(0, rounded_ints[0] + drift)
  return tuple(
      LanguageShare(name=s.name, percentage=float(pct), color=s.color)
      for s, pct in zip(shares, rounded_ints)
  )


def parse_graphql_telemetry(
    payload: dict[str, Any],
    username: str,
    now_utc: datetime | None = None,
) -> ProfileTelemetry:
  """Parses a GitHub GraphQL user response into ProfileTelemetry.

  Args:
    payload: Decoded JSON response from GitHub's GraphQL API.
    username: Target GitHub login.
    now_utc: Optional override for current UTC timestamp (used in tests).

  Returns:
    Parsed ProfileTelemetry instance.

  Raises:
    ValueError: If the GraphQL payload is missing expected user data.
  """
  if payload.get("errors"):
    raise ValueError(f"GitHub GraphQL error: {payload['errors']}")

  user = (payload.get("data") or {}).get("user")
  if not user:
    raise ValueError(f"GitHub user '{username}' not found in GraphQL payload.")

  reference_now = now_utc or datetime.now(timezone.utc)
  created_raw = user["createdAt"].replace("Z", "+00:00")
  created_dt = datetime.fromisoformat(created_raw)
  uptime_days = max(1, (reference_now.date() - created_dt.date()).days)

  calendar = user["contributionsCollection"]["contributionCalendar"]
  yearly_commits = int(calendar["totalContributions"])

  daily_counts: list[tuple[date, int]] = []
  for week in calendar.get("weeks", []):
    for day in week.get("contributionDays", []):
      day_date = date.fromisoformat(day["date"])
      daily_counts.append((day_date, int(day["contributionCount"])))
  daily_counts.sort(key=lambda item: item[0])

  last_30 = [count for _, count in daily_counts[-HEARTBEAT_WINDOW_DAYS:]]
  if len(last_30) < HEARTBEAT_WINDOW_DAYS:
    last_30 = [0] * (HEARTBEAT_WINDOW_DAYS - len(last_30)) + last_30

  streak = compute_current_streak(daily_counts)

  lang_bytes: dict[str, int] = {}
  lang_colors: dict[str, str] = {}
  repo_nodes = (user.get("repositories") or {}).get("nodes") or []
  for repo in repo_nodes:
    if not repo:
      continue
    edges = (repo.get("languages") or {}).get("edges") or []
    for edge in edges:
      size = int(edge.get("size") or 0)
      node = edge.get("node") or {}
      name = node.get("name")
      if name and size > 0:
        lang_bytes[name] = lang_bytes.get(name, 0) + size
        if node.get("color"):
          lang_colors[name] = node["color"]

  return ProfileTelemetry(
      username=username,
      commits_last_30_days=tuple(last_30),
      yearly_commits=yearly_commits,
      current_streak_days=streak,
      uptime_days=uptime_days,
      top_languages=aggregate_languages(lang_bytes, lang_colors),
      latest_repo=select_latest_repo(repo_nodes, username, reference_now),
      synced_date_utc=reference_now.strftime("%Y-%m-%d"),
  )


def fetch_github_telemetry(
    username: str,
    token: str,
    timeout_seconds: int = 20,
) -> ProfileTelemetry:
  """Queries the GitHub GraphQL API for public profile telemetry.

  Args:
    username: GitHub username to query.
    token: GitHub authentication token (e.g., GITHUB_TOKEN in Actions).
    timeout_seconds: HTTP request timeout in seconds.

  Returns:
    Live ProfileTelemetry populated from GitHub.

  Raises:
    RuntimeError: If the HTTP request fails or returns invalid data.
  """
  body = json.dumps({
      "query": GRAPHQL_QUERY,
      "variables": {"login": username},
  }).encode("utf-8")

  request = urllib.request.Request(
      GITHUB_GRAPHQL_URL,
      data=body,
      headers={
          "Authorization": f"Bearer {token}",
          "Content-Type": "application/json",
          "User-Agent": f"{username}-profile-card-generator",
      },
      method="POST",
  )

  try:
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
      payload = json.loads(response.read().decode("utf-8"))
  except urllib.error.HTTPError as exc:
    detail = exc.read().decode("utf-8", errors="replace")
    raise RuntimeError(
        f"GitHub GraphQL HTTP {exc.code} error: {detail}"
    ) from exc
  except urllib.error.URLError as exc:
    raise RuntimeError(f"Network error contacting GitHub API: {exc}") from exc

  try:
    return parse_graphql_telemetry(payload, username)
  except ValueError as exc:
    raise RuntimeError(str(exc)) from exc


def build_demo_telemetry(
    username: str = DEFAULT_USERNAME,
    now_utc: datetime | None = None,
) -> ProfileTelemetry:
  """Builds sample telemetry for offline local previewing."""
  reference_now = now_utc or datetime.now(timezone.utc)
  sample_30 = (
      0, 1, 0, 0, 2, 0, 0, 1, 0, 0,
      0, 3, 1, 0, 0, 0, 2, 0, 0, 0,
      0, 0, 1, 0, 0, 0, 0, 0, 6, 1,
  )
  return ProfileTelemetry(
      username=username,
      commits_last_30_days=sample_30,
      yearly_commits=62,
      current_streak_days=1,
      uptime_days=861,
      top_languages=(
          LanguageShare(name="Python", percentage=70.0, color="#3572A5"),
          LanguageShare(name="C++", percentage=20.0, color="#f34b7d"),
          LanguageShare(name="Other", percentage=10.0, color="#8b95b0"),
      ),
      latest_repo=LatestRepo(name="Yodeesy.github.io", updated_label="11d ago"),
      synced_date_utc=reference_now.strftime("%Y-%m-%d"),
  )


def build_heartbeat_paths(
    commits: tuple[int, ...],
    x_start: float = 34.0,
    width: float = 344.0,
    y_baseline: float = 182.0,
    max_amplitude: float = 80.0,
) -> tuple[str, str]:
  """Builds SVG stroke and filled-area paths for the 30-day commit waveform.

  Args:
    commits: Daily commit counts ordered oldest to newest.
    x_start: Leftmost SVG x-coordinate inside the oscilloscope viewport.
    width: Horizontal span of the waveform in SVG user units.
    y_baseline: Baseline SVG y-coordinate representing zero commits.
    max_amplitude: Maximum upward deflection in SVG user units.

  Returns:
    Tuple of (stroke_path, area_path) SVG path data strings.
  """
  series = commits if len(commits) >= 2 else (0, 0)
  peak = max(series, default=0)
  step = width / (len(series) - 1)

  points: list[str] = []
  for idx, count in enumerate(series):
    x = x_start + idx * step
    if peak > 0 and count > 0:
      amplitude = (count / peak) * max_amplitude
      y = y_baseline - amplitude - 4.0
    else:
      y = y_baseline
    points.append(f"{x:.1f},{y:.1f}")

  joined = " L ".join(points)
  stroke_path = f"M {joined}"
  area_bottom = y_baseline + 10.0
  area_path = (
      f"M {x_start:.1f},{area_bottom:.1f} "
      f"L {joined} "
      f"L {x_start + width:.1f},{area_bottom:.1f} Z"
  )
  return stroke_path, area_path


def format_language_summary(languages: tuple[LanguageShare, ...]) -> str:
  """Formats language shares into a compact single-line summary."""
  parts: list[str] = []
  for lang in languages:
    short_name = LANGUAGE_ABBREVIATIONS.get(lang.name, lang.name)
    if len(short_name) > 8:
      short_name = short_name[:7] + "."
    parts.append(f"{short_name} {int(round(lang.percentage))}%")
  return " · ".join(parts)


def truncate_repo_name(
    name: str, max_chars: int = MAX_REPO_DISPLAY_CHARS
) -> str:
  """Truncates overly long repository names to keep the footer box aligned."""
  if len(name) <= max_chars:
    return name
  return name[: max_chars - 1] + "…"


def build_language_bar_svg(
    languages: tuple[LanguageShare, ...],
    palette: ThemePalette,
    x_start: float = 456.0,
    y_pos: float = 185.0,
    total_width: float = 354.0,
    height: float = 7.0,
) -> str:
  """Renders the segmented horizontal language bar SVG markup."""
  segments = [
      f'  <rect x="{x_start:.1f}" y="{y_pos:.1f}" width="{total_width:.1f}" '
      f'height="{height:.1f}" fill="{palette.panel_alt}"/>'
  ]

  gap = 2.0
  active_langs = [lang for lang in languages if lang.percentage > 0]
  usable_width = max(0.0, total_width - gap * max(0, len(active_langs) - 1))

  cursor_x = x_start
  for idx, lang in enumerate(active_langs):
    seg_w = (lang.percentage / 100.0) * usable_width
    if idx == len(active_langs) - 1:
      seg_w = max(0.0, (x_start + total_width) - cursor_x)
    if seg_w < 1.0:
      continue
    fill = palette.bar_colors[idx % len(palette.bar_colors)]
    segments.append(
        f'  <rect x="{cursor_x:.1f}" y="{y_pos:.1f}" width="{seg_w:.1f}" '
        f'height="{height:.1f}" fill="{fill}"/>'
    )
    cursor_x += seg_w + gap

  return "\n".join(segments)


def render_svg(telemetry: ProfileTelemetry, palette: ThemePalette) -> str:
  """Renders the complete standalone cyberpunk split SVG card for a theme.

  Args:
    telemetry: Public GitHub metrics to render.
    palette: Dark or light color token set.

  Returns:
    Well-formed UTF-8 SVG document string.
  """
  p = palette
  uid = p.name
  wave_path, area_path = build_heartbeat_paths(telemetry.commits_last_30_days)

  esc_user_upper = html.escape(telemetry.username.upper(), quote=True)
  esc_langs = html.escape(
      format_language_summary(telemetry.top_languages), quote=True
  )
  esc_synced = html.escape(telemetry.synced_date_utc, quote=True)
  esc_repo = html.escape(
      truncate_repo_name(telemetry.latest_repo.name), quote=True
  )
  esc_repo_age = html.escape(telemetry.latest_repo.updated_label, quote=True)
  lang_bar_svg = build_language_bar_svg(telemetry.top_languages, p)

  return f"""<svg viewBox="0 0 840 280" width="840" height="280" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc_user_upper} GitHub Profile Telemetry">
  <defs>
    <linearGradient id="{uid}-wave" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#00f0ff" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#00f0ff" stop-opacity="0.02"/>
    </linearGradient>
    <linearGradient id="{uid}-scan" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#00f0ff" stop-opacity="0"/>
      <stop offset="85%" stop-color="#00f0ff" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#ff2a6d" stop-opacity="0.72"/>
    </linearGradient>
    <clipPath id="{uid}-left">
      <polygon points="16,1 434,1 386,279 16,279 1,264 1,16"/>
    </clipPath>
    <clipPath id="{uid}-right">
      <polygon points="434,1 824,1 839,16 839,264 824,279 386,279"/>
    </clipPath>
    <clipPath id="{uid}-scope">
      <polygon points="36,78 384,78 384,190 376,198 28,198 28,86"/>
    </clipPath>
  </defs>

  <style>
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .sans {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    @keyframes traceMove {{
      0% {{ stroke-dashoffset: 640; }}
      100% {{ stroke-dashoffset: 0; }}
    }}
    @keyframes scanSlide {{
      0% {{ transform: translateX(-56px); }}
      100% {{ transform: translateX(370px); }}
    }}
    @keyframes seamJitter {{
      0%, 87%, 100% {{ transform: translateX(0); }}
      89% {{ transform: translateX(-3.5px); }}
      91% {{ transform: translateX(2.5px); }}
      93% {{ transform: translateX(0); }}
    }}
    @keyframes titleGlitch {{
      0%, 88%, 100% {{ opacity: 0; transform: translateX(0); }}
      90% {{ opacity: 0.8; transform: translateX(2.5px); }}
      92% {{ opacity: 0.55; transform: translateX(-2px); }}
      94% {{ opacity: 0; }}
    }}
    @keyframes pulseDot {{
      0%, 100% {{ opacity: 0.95; }}
      50% {{ opacity: 0.25; }}
    }}
    .trace {{
      animation: traceMove 4.4s ease-in-out infinite;
      stroke-dasharray: 640;
    }}
    .scan {{
      animation: scanSlide 4.4s linear infinite;
    }}
    .seam {{
      animation: seamJitter 5.5s steps(1) infinite;
    }}
    .gl-echo {{
      animation: titleGlitch 6s steps(1) infinite;
    }}
    .dot {{
      animation: pulseDot 2.2s ease-in-out infinite;
    }}
  </style>

  <!-- Outer chamfered frame. -->
  <polygon points="16,1 824,1 839,16 839,264 824,279 16,279 1,264 1,16" fill="{p.card_bg}" stroke="{p.border}" stroke-width="1.5"/>

  <!-- Left split panel: 30-day commit heartbeat oscilloscope. -->
  <g clip-path="url(#{uid}-left)">
    <rect x="1" y="1" width="438" height="278" fill="{p.left_bg}"/>
    <circle cx="33" cy="39" r="4" fill="{p.cyan}" class="dot"/>
    <text x="45" y="44" fill="{p.text}" font-size="14.5" font-weight="700" class="mono">COMMIT PULSE</text>
    <text x="28" y="65" fill="{p.muted}" font-size="12" class="sans">30-day contribution waveform · 24h sync</text>

    <!-- Oscilloscope screen. -->
    <polygon points="36,78 384,78 384,190 376,198 28,198 28,86" fill="{p.screen_bg}" stroke="{p.cyan}" stroke-width="1.2"/>
    <g clip-path="url(#{uid}-scope)">
      <line x1="28" y1="108" x2="384" y2="108" stroke="{p.grid}" stroke-width="1"/>
      <line x1="28" y1="145" x2="384" y2="145" stroke="{p.grid}" stroke-width="1"/>
      <line x1="28" y1="182" x2="384" y2="182" stroke="{p.grid}" stroke-width="1"/>
      <line x1="87" y1="78" x2="87" y2="198" stroke="{p.grid}" stroke-width="1"/>
      <line x1="146" y1="78" x2="146" y2="198" stroke="{p.grid}" stroke-width="1"/>
      <line x1="205" y1="78" x2="205" y2="198" stroke="{p.grid}" stroke-width="1"/>
      <line x1="264" y1="78" x2="264" y2="198" stroke="{p.grid}" stroke-width="1"/>
      <line x1="323" y1="78" x2="323" y2="198" stroke="{p.grid}" stroke-width="1"/>
      <path d="{area_path}" fill="url(#{uid}-wave)"/>
      <path d="{wave_path}" fill="none" stroke="#00f0ff" stroke-width="1.2" opacity="0.32"/>
      <path d="{wave_path}" fill="none" stroke="#00f0ff" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" class="trace"/>
      <rect x="28" y="78" width="48" height="120" fill="url(#{uid}-scan)" class="scan"/>
      <circle cx="373" cy="90" r="2.8" fill="#ff2a6d" class="dot"/>
    </g>

    <text x="28" y="227" fill="{p.text}" font-size="12.5" font-weight="600" class="mono">PEAK {telemetry.peak_daily_commits}/day · AVG {telemetry.avg_daily_commits:.1f}/day</text>
    <text x="28" y="250" fill="{p.muted}" font-size="12" class="mono">WINDOW: 30 DAYS · UTC</text>
  </g>

  <!-- Right split panel background and edge accents. -->
  <g clip-path="url(#{uid}-right)">
    <rect x="384" y="1" width="455" height="278" fill="{p.right_bg}"/>
    <rect x="833" y="26" width="5" height="86" fill="{p.crimson}"/>
    <rect x="833" y="122" width="5" height="32" fill="{p.accent}"/>
  </g>

  <!-- Outer chamfered border stroke and corner frame brackets. -->
  <polygon points="16,1 824,1 839,16 839,264 824,279 16,279 1,264 1,16" fill="none" stroke="{p.border}" stroke-width="1.5"/>
  <polyline points="1,34 1,16 16,1 48,1" fill="none" stroke="{p.cyan}" stroke-width="2.2"/>
  <polyline points="792,279 824,279 839,264 839,246" fill="none" stroke="{p.crimson}" stroke-width="2.2"/>

  <!-- Diagonal chromatic glitch seam. -->
  <g class="seam">
    <line x1="434" y1="2" x2="386" y2="278" stroke="{p.crimson}" stroke-width="2.8"/>
    <line x1="438" y1="2" x2="390" y2="278" stroke="{p.cyan}" stroke-width="1.3" opacity="0.78"/>
    <rect x="404" y="64" width="36" height="3.5" fill="{p.accent}"/>
    <rect x="392" y="138" width="42" height="3.5" fill="{p.crimson}"/>
    <rect x="384" y="206" width="34" height="3.5" fill="{p.cyan}"/>
  </g>

  <!-- Right telemetry readout. -->
  <text x="456" y="44" fill="{p.cyan}" font-size="15" font-weight="700" class="mono gl-echo">{esc_user_upper} // STATS</text>
  <text x="456" y="44" fill="{p.text}" font-size="15" font-weight="700" class="mono">{esc_user_upper} // STATS</text>
  <text x="456" y="65" fill="{p.muted}" font-size="12" class="sans">Public GitHub telemetry · synced {esc_synced} UTC</text>

  <g class="mono" font-size="12.5">
    <text x="456" y="98" fill="{p.accent}" font-weight="700">pulse</text>
    <text x="810" y="98" fill="{p.crimson}" text-anchor="end" font-weight="700">{telemetry.peak_daily_commits} peak · {telemetry.avg_daily_commits:.1f}/day</text>

    <text x="456" y="123" fill="{p.accent}" font-weight="700">commits</text>
    <text x="810" y="123" fill="{p.text}" text-anchor="end">{telemetry.yearly_commits:,} / yr · {telemetry.current_streak_days}d streak</text>

    <text x="456" y="148" fill="{p.accent}" font-weight="700">uptime</text>
    <text x="810" y="148" fill="{p.text}" text-anchor="end">{telemetry.uptime_days:,} days on GitHub</text>

    <text x="456" y="173" fill="{p.accent}" font-weight="700">langs</text>
    <text x="810" y="173" fill="{p.muted}" text-anchor="end">{esc_langs}</text>
  </g>

  <!-- Language proportion bar. -->
{lang_bar_svg}

  <!-- Latest pushed public repository module. -->
  <polygon points="466,210 810,210 810,248 800,258 456,258 456,220" fill="{p.panel_bg}" stroke="{p.crimson}" stroke-width="1.2"/>
  <text x="470" y="239" fill="{p.accent}" font-size="12" font-weight="700" class="mono">LAST PUSH ›</text>
  <text x="556" y="239" fill="{p.text}" font-size="12.5" font-weight="700" class="mono">{esc_repo}</text>
  <text x="798" y="239" fill="{p.cyan}" font-size="12" text-anchor="end" class="mono">{esc_repo_age}</text>
</svg>
"""


def write_cards(telemetry: ProfileTelemetry, output_dir: Path) -> tuple[Path, Path]:
  """Writes dark and light SVG variants to the specified output directory.

  Args:
    telemetry: Telemetry snapshot to render.
    output_dir: Destination directory for generated SVGs.

  Returns:
    Tuple of written (dark_path, light_path).
  """
  output_dir.mkdir(parents=True, exist_ok=True)
  dark_path = output_dir / "profile-dark.svg"
  light_path = output_dir / "profile-light.svg"

  dark_path.write_text(
      render_svg(telemetry, DARK_PALETTE), encoding="utf-8", newline="\n"
  )
  light_path.write_text(
      render_svg(telemetry, LIGHT_PALETTE), encoding="utf-8", newline="\n"
  )
  return dark_path, light_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  """Parses command-line arguments for the SVG generator."""
  parser = argparse.ArgumentParser(
      description="Generate cyberpunk split GitHub profile telemetry SVGs."
  )
  parser.add_argument(
      "--username",
      default=os.environ.get("GITHUB_USERNAME", DEFAULT_USERNAME),
      help="GitHub username to fetch telemetry for.",
  )
  parser.add_argument(
      "--output-dir",
      type=Path,
      default=Path("assets"),
      help="Directory where profile-dark.svg and profile-light.svg are written.",
  )
  parser.add_argument(
      "--demo",
      action="store_true",
      help="Use sample telemetry instead of querying GitHub.",
  )
  return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint."""
  args = parse_args(argv)
  if args.demo:
    telemetry = build_demo_telemetry(username=args.username)
  else:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
      print(
          "Error: GITHUB_TOKEN environment variable is required unless --demo "
          "is specified.",
          file=sys.stderr,
      )
      return 1
    telemetry = fetch_github_telemetry(username=args.username, token=token)

  dark_path, light_path = write_cards(telemetry, args.output_dir)
  print(f"Generated {dark_path} and {light_path} for @{telemetry.username}.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
