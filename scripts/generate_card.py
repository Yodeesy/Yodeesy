"""Generates light and dark Cyberpunk 2077-styled GitHub profile SVG cards.

Queries public GitHub telemetry via the GraphQL API and renders a diagonal
split card: a 30-day commit oscilloscope with summary stats on the left, and
profile stats plus the most recently committed-to repository on the right.
The palette follows the Cyberpunk 2077 key-art scheme (signal yellow, cyan,
and red on black). Uses only the Python standard library and pure CSS
keyframes compatible with GitHub's SVG image sanitizer.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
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
MAX_REPO_DISPLAY_CHARS = 28
MAX_TITLE_FONT_SIZE = 34.0
TITLE_WIDTH_BUDGET = 180.0

# Signal colors used inside the always-dark oscilloscope screen.
SIGNAL_YELLOW = "#FCEE0A"
SIGNAL_CYAN = "#00F0FF"
SIGNAL_RED = "#FF003C"

# Card geometry (SVG user units on an 840x280 canvas).
FRAME_POINTS = "0.75,0.75 811,0.75 839.25,29 839.25,279.25 29,279.25 0.75,251"
SCOPE_POINTS = "26,48 428,48 440,60 440,170 38,170 26,158"
WAVE_X_START = 36.0
WAVE_WIDTH = 394.0
WAVE_BASELINE = 156.0
WAVE_MAX_AMPLITUDE = 84.0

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
      commitContributionsByRepository(maxRepositories: 100) {
        repository {
          name
          nameWithOwner
          isPrivate
          pushedAt
          owner {
            login
          }
        }
        contributions(first: 1, orderBy: {field: OCCURRED_AT, direction: DESC}) {
          nodes {
            occurredAt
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
  """Represents the repository that most recently received the user's commits."""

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
  """Color tokens for the dark (black) and light (signal yellow) variants."""

  name: str
  left_bg: str
  right_bg: str
  frame_stroke: str
  accent_a: str
  marker: str
  ink: str
  text: str
  muted: str
  label: str
  red: str
  glitch_cyan: str
  glitch_red: str
  seam: str
  scope_bg: str
  scope_border: str
  scope_grid: str
  box_bg: str
  box_border: str
  box_label: str
  box_text: str
  box_meta: str
  rule: str
  scanline: str
  scanline_opacity: float
  barcode: str
  hazard_a: str
  hazard_b: str
  stat_bars: tuple[str, str, str]
  bar_colors: tuple[str, str, str]
  bar_track: str


DARK_PALETTE = ThemePalette(
    name="dark",
    left_bg="#0A0A0B",
    right_bg="#0E0D11",
    frame_stroke="#2C2B31",
    accent_a=SIGNAL_YELLOW,
    marker=SIGNAL_YELLOW,
    ink=SIGNAL_YELLOW,
    text="#ECECEF",
    muted="#807F88",
    label=SIGNAL_YELLOW,
    red=SIGNAL_RED,
    glitch_cyan=SIGNAL_CYAN,
    glitch_red=SIGNAL_RED,
    seam=SIGNAL_YELLOW,
    scope_bg="#050506",
    scope_border="#0FA9B5",
    scope_grid="#17191E",
    box_bg="#121116",
    box_border=SIGNAL_RED,
    box_label=SIGNAL_RED,
    box_text="#F2F2F5",
    box_meta=SIGNAL_CYAN,
    rule="#1F1E24",
    scanline="#FFFFFF",
    scanline_opacity=0.03,
    barcode="#4B4A52",
    hazard_a=SIGNAL_YELLOW,
    hazard_b="#0E0D11",
    stat_bars=(SIGNAL_YELLOW, SIGNAL_CYAN, SIGNAL_RED),
    bar_colors=(SIGNAL_YELLOW, SIGNAL_CYAN, SIGNAL_RED),
    bar_track="#1B1A20",
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    left_bg=SIGNAL_YELLOW,
    right_bg="#F6E70A",
    frame_stroke="#0A0A0A",
    accent_a="#0A0A0A",
    marker="#D1002F",
    ink="#0A0A0A",
    text="#0A0A0A",
    muted="#5E5700",
    label="#0A0A0A",
    red="#D1002F",
    glitch_cyan="#00E1F0",
    glitch_red=SIGNAL_RED,
    seam="#0A0A0A",
    scope_bg="#0A0A0A",
    scope_border="#0A0A0A",
    scope_grid="#24231A",
    box_bg="#0A0A0A",
    box_border="#0A0A0A",
    box_label=SIGNAL_RED,
    box_text=SIGNAL_YELLOW,
    box_meta=SIGNAL_CYAN,
    rule="#C9BC00",
    scanline="#000000",
    scanline_opacity=0.04,
    barcode="#0A0A0A",
    hazard_a="#0A0A0A",
    hazard_b="#F6E70A",
    stat_bars=("#0A0A0A", "#00A6B5", "#D1002F"),
    bar_colors=("#0A0A0A", "#D1002F", "#00A6B5"),
    bar_track="#DCCE09",
)


def _parse_github_datetime(value: str) -> datetime:
  """Parses a GitHub ISO-8601 timestamp (with trailing Z) into a datetime."""
  return datetime.fromisoformat(value.replace("Z", "+00:00"))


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


def format_relative_age(timestamp_iso: str, reference_now: datetime) -> str:
  """Formats an ISO-8601 timestamp into a concise relative age string.

  Args:
    timestamp_iso: UTC ISO-8601 timestamp string from GitHub.
    reference_now: Current UTC datetime used as reference.

  Returns:
    Short relative label such as "today", "3d ago", "2mo ago", or "1y ago".
  """
  event_dt = _parse_github_datetime(timestamp_iso)
  delta_days = max(0, (reference_now.date() - event_dt.date()).days)
  if delta_days == 0:
    return "today"
  if delta_days < 30:
    return f"{delta_days}d ago"
  if delta_days < 365:
    return f"{delta_days // 30}mo ago"
  return f"{delta_days // 365}y ago"


def select_latest_commit_repo(
    contribution_nodes: list[dict[str, Any] | None],
    username: str,
    reference_now: datetime,
) -> LatestRepo | None:
  """Selects the public repository that most recently received user commits.

  Considers every repository the user committed to (own, organization, or
  third-party). Private repositories are skipped, and so is the profile README
  repository (<username>/<username>) because it is maintained by this tool.
  Ties on commit date are broken by the repository's latest push time.

  Args:
    contribution_nodes: GraphQL commitContributionsByRepository entries.
    username: Owner's GitHub login.
    reference_now: Current UTC timestamp for relative age computation.

  Returns:
    LatestRepo for the most recent commit target, or None if unavailable.
  """
  profile_repo = f"{username}/{username}".lower()
  best_key: tuple[datetime, datetime] | None = None
  best_repo: LatestRepo | None = None

  for entry in contribution_nodes:
    if not entry:
      continue
    repo = entry.get("repository") or {}
    name_with_owner = str(repo.get("nameWithOwner") or "").strip()
    if not name_with_owner or repo.get("isPrivate"):
      continue
    if name_with_owner.lower() == profile_repo:
      continue

    nodes = (entry.get("contributions") or {}).get("nodes") or []
    latest_node = nodes[0] if nodes else None
    if not latest_node or not latest_node.get("occurredAt"):
      continue

    occurred_iso = str(latest_node["occurredAt"])
    occurred_dt = _parse_github_datetime(occurred_iso)
    pushed_raw = repo.get("pushedAt")
    pushed_dt = _parse_github_datetime(pushed_raw) if pushed_raw else occurred_dt
    sort_key = (occurred_dt, pushed_dt)
    if best_key is not None and sort_key <= best_key:
      continue

    owner_login = str((repo.get("owner") or {}).get("login") or "")
    is_own_repo = owner_login.lower() == username.lower()
    display_name = (
        str(repo.get("name") or name_with_owner)
        if is_own_repo
        else name_with_owner
    )
    best_key = sort_key
    best_repo = LatestRepo(
        name=display_name,
        updated_label=format_relative_age(occurred_iso, reference_now),
    )

  return best_repo


def select_latest_owned_repo(
    repo_nodes: list[dict[str, Any] | None],
    username: str,
    reference_now: datetime,
) -> LatestRepo | None:
  """Selects the most recently pushed owned repository as a fallback.

  Args:
    repo_nodes: GraphQL repository nodes ordered by PUSHED_AT DESC.
    username: Owner's GitHub login.
    reference_now: Current UTC timestamp for relative age computation.

  Returns:
    LatestRepo for the newest owned non-profile repository, or None.
  """
  for repo in repo_nodes:
    if not repo:
      continue
    name = str(repo.get("name") or "").strip()
    pushed_at = str(repo.get("pushedAt") or "").strip()
    if not name or not pushed_at or name.lower() == username.lower():
      continue
    return LatestRepo(
        name=name, updated_label=format_relative_age(pushed_at, reference_now)
    )
  return None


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
    return (LanguageShare(name="Code", percentage=100.0, color=SIGNAL_CYAN),)

  positive.sort(key=lambda item: item[1], reverse=True)
  total_bytes = sum(size for _, size in positive)

  if len(positive) <= MAX_LANGUAGE_SEGMENTS:
    shares = [
        LanguageShare(
            name=name,
            percentage=round((size / total_bytes) * 100.0, 1),
            color=language_colors.get(name, SIGNAL_CYAN),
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
            color=language_colors.get(name, SIGNAL_CYAN),
        )
        for name, size in top_two
    ]
    shares.append(
        LanguageShare(
            name="Other",
            percentage=round((other_bytes / total_bytes) * 100.0, 1),
            color="#807F88",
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
  created_dt = _parse_github_datetime(user["createdAt"])
  uptime_days = max(1, (reference_now.date() - created_dt.date()).days)

  collection = user["contributionsCollection"]
  calendar = collection["contributionCalendar"]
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

  contribution_nodes = collection.get("commitContributionsByRepository") or []
  latest_repo = (
      select_latest_commit_repo(contribution_nodes, username, reference_now)
      or select_latest_owned_repo(repo_nodes, username, reference_now)
      or LatestRepo(name="n/a", updated_label="-")
  )

  return ProfileTelemetry(
      username=username,
      commits_last_30_days=tuple(last_30),
      yearly_commits=yearly_commits,
      current_streak_days=compute_current_streak(daily_counts),
      uptime_days=uptime_days,
      top_languages=aggregate_languages(lang_bytes, lang_colors),
      latest_repo=latest_repo,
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
          LanguageShare(name="Other", percentage=10.0, color="#807F88"),
      ),
      latest_repo=LatestRepo(name="Yodeesy.github.io", updated_label="11d ago"),
      synced_date_utc=reference_now.strftime("%Y-%m-%d"),
  )


def _normalize_series(commits: tuple[int, ...]) -> tuple[int, ...]:
  """Ensures the waveform series has at least two samples."""
  return commits if len(commits) >= 2 else (0, 0)


def compute_heartbeat_points(
    commits: tuple[int, ...],
    x_start: float = WAVE_X_START,
    width: float = WAVE_WIDTH,
    y_baseline: float = WAVE_BASELINE,
    max_amplitude: float = WAVE_MAX_AMPLITUDE,
) -> list[tuple[float, float]]:
  """Maps daily commit counts to SVG waveform coordinates.

  Args:
    commits: Daily commit counts ordered oldest to newest.
    x_start: Leftmost SVG x-coordinate of the waveform.
    width: Horizontal span of the waveform in SVG user units.
    y_baseline: SVG y-coordinate representing zero commits.
    max_amplitude: Maximum upward deflection in SVG user units.

  Returns:
    List of (x, y) coordinates, one per day.
  """
  series = _normalize_series(commits)
  peak = max(series, default=0)
  step = width / (len(series) - 1)

  points: list[tuple[float, float]] = []
  for idx, count in enumerate(series):
    x = x_start + idx * step
    if peak > 0 and count > 0:
      y = y_baseline - (count / peak) * max_amplitude - 4.0
    else:
      y = y_baseline
    points.append((x, y))
  return points


def build_heartbeat_paths(
    commits: tuple[int, ...],
    x_start: float = WAVE_X_START,
    width: float = WAVE_WIDTH,
    y_baseline: float = WAVE_BASELINE,
    max_amplitude: float = WAVE_MAX_AMPLITUDE,
) -> tuple[str, str]:
  """Builds SVG stroke and filled-area paths for the 30-day commit waveform.

  Returns:
    Tuple of (stroke_path, area_path) SVG path data strings.
  """
  points = compute_heartbeat_points(
      commits, x_start, width, y_baseline, max_amplitude
  )
  joined = " L ".join(f"{x:.1f},{y:.1f}" for x, y in points)
  area_bottom = y_baseline + 10.0
  stroke_path = f"M {joined}"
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


def compute_title_font_size(title: str) -> float:
  """Scales the headline font size so long usernames stay within budget."""
  estimated = TITLE_WIDTH_BUDGET / (max(1, len(title)) * 0.58)
  return round(min(MAX_TITLE_FONT_SIZE, estimated), 1)


def build_language_bar_svg(
    languages: tuple[LanguageShare, ...],
    palette: ThemePalette,
    x_start: float = 504.0,
    y_pos: float = 170.0,
    total_width: float = 310.0,
    height: float = 6.0,
) -> str:
  """Renders the segmented horizontal language bar SVG markup."""
  segments = [
      f'  <rect x="{x_start:.1f}" y="{y_pos:.1f}" width="{total_width:.1f}" '
      f'height="{height:.1f}" fill="{palette.bar_track}"/>'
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


def build_barcode_svg(
    seed_text: str,
    color: str,
    x_start: float = 706.0,
    x_end: float = 814.0,
    y_pos: float = 26.0,
    height: float = 20.0,
) -> str:
  """Renders a deterministic decorative barcode derived from the seed text.

  The pattern is stable for a given seed, so daily regenerations do not
  produce spurious diffs.
  """
  digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
  bars: list[str] = []
  cursor_x = x_start
  idx = 0
  while True:
    byte = digest[idx % len(digest)]
    bar_w = 1 + byte % 3
    gap = 1 + (byte // 3) % 3
    if cursor_x + bar_w > x_end:
      break
    bars.append(
        f'  <rect x="{cursor_x:.0f}" y="{y_pos:.0f}" width="{bar_w}" '
        f'height="{height:.0f}" fill="{color}"/>'
    )
    cursor_x += bar_w + gap
    idx += 1
  return "\n".join(bars)


def render_svg(telemetry: ProfileTelemetry, palette: ThemePalette) -> str:
  """Renders the complete standalone Cyberpunk 2077-styled SVG card.

  Args:
    telemetry: Public GitHub metrics to render.
    palette: Dark or light color token set.

  Returns:
    Well-formed UTF-8 SVG document string.
  """
  p = palette
  uid = p.name
  series = _normalize_series(telemetry.commits_last_30_days)
  points = compute_heartbeat_points(series)
  wave_path, area_path = build_heartbeat_paths(series)

  peak_markup = ""
  if max(series) > 0:
    peak_idx = max(range(len(series)), key=lambda i: (series[i], i))
    peak_x, peak_y = points[peak_idx]
    peak_markup = (
        f'    <line x1="{peak_x:.1f}" y1="{peak_y:.1f}" x2="{peak_x:.1f}" '
        f'y2="{WAVE_BASELINE:.1f}" stroke="{SIGNAL_RED}" stroke-width="1" '
        'stroke-dasharray="2 3" opacity="0.85"/>\n'
        f'    <circle cx="{peak_x:.1f}" cy="{peak_y:.1f}" r="3.2" '
        f'fill="{SIGNAL_RED}"/>'
    )
  last_x, last_y = points[-1]

  username_upper = telemetry.username.upper()
  esc_user_upper = html.escape(username_upper, quote=True)
  title_size = compute_title_font_size(username_upper)
  esc_langs = html.escape(
      format_language_summary(telemetry.top_languages), quote=True
  )
  esc_synced = html.escape(telemetry.synced_date_utc, quote=True)
  esc_repo = html.escape(
      truncate_repo_name(telemetry.latest_repo.name), quote=True
  )
  esc_repo_age = html.escape(telemetry.latest_repo.updated_label, quote=True)
  streak_unit = "DAY" if telemetry.current_streak_days == 1 else "DAYS"
  uptime_unit = "day" if telemetry.uptime_days == 1 else "days"
  lang_bar_svg = build_language_bar_svg(telemetry.top_languages, p)
  barcode_svg = build_barcode_svg(telemetry.username.lower(), p.barcode)

  return f"""<svg viewBox="0 0 840 280" width="840" height="280" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc_user_upper} GitHub Profile Telemetry">
  <defs>
    <clipPath id="{uid}-frame">
      <polygon points="{FRAME_POINTS}"/>
    </clipPath>
    <clipPath id="{uid}-scope">
      <polygon points="{SCOPE_POINTS}"/>
    </clipPath>
    <linearGradient id="{uid}-area" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{SIGNAL_CYAN}" stop-opacity="0.34"/>
      <stop offset="100%" stop-color="{SIGNAL_CYAN}" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="{uid}-scan" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{SIGNAL_YELLOW}" stop-opacity="0"/>
      <stop offset="88%" stop-color="{SIGNAL_YELLOW}" stop-opacity="0.16"/>
      <stop offset="100%" stop-color="{SIGNAL_YELLOW}" stop-opacity="0.65"/>
    </linearGradient>
    <pattern id="{uid}-scanlines" width="4" height="4" patternUnits="userSpaceOnUse">
      <rect width="4" height="1" fill="{p.scanline}" fill-opacity="{p.scanline_opacity}"/>
    </pattern>
    <pattern id="{uid}-hazard" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="10" height="10" fill="{p.hazard_b}"/>
      <rect width="5" height="10" fill="{p.hazard_a}"/>
    </pattern>
  </defs>

  <style>
    .mono {{
      font-family: "JetBrains Mono", "Cascadia Code", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .sans {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    .display {{
      font-family: "Bahnschrift", "DIN Condensed", "DIN Alternate", "Roboto Condensed", "Arial Narrow", "Helvetica Neue", Arial, sans-serif;
      font-stretch: condensed;
      font-weight: 700;
    }}
    @keyframes traceMove {{
      0% {{ stroke-dashoffset: 100; }}
      70%, 100% {{ stroke-dashoffset: 0; }}
    }}
    @keyframes scanSlide {{
      0% {{ transform: translateX(-50px); }}
      100% {{ transform: translateX(420px); }}
    }}
    @keyframes seamJitter {{
      0%, 87%, 100% {{ transform: translateX(0); }}
      89% {{ transform: translateX(-3.5px); }}
      91% {{ transform: translateX(2.5px); }}
      93% {{ transform: translateX(0); }}
    }}
    @keyframes glitchRed {{
      0%, 90%, 100% {{ opacity: 0; transform: translate(0, 0); }}
      91% {{ opacity: 0.9; transform: translate(-3px, -1px); }}
      93% {{ opacity: 0.6; transform: translate(2px, 1px); }}
      95% {{ opacity: 0; }}
    }}
    @keyframes glitchCyan {{
      0%, 90%, 100% {{ opacity: 0; transform: translate(0, 0); }}
      92% {{ opacity: 0.9; transform: translate(3px, 1px); }}
      94% {{ opacity: 0.5; transform: translate(-2px, 0); }}
      96% {{ opacity: 0; }}
    }}
    @keyframes flicker {{
      0%, 95%, 100% {{ opacity: 1; }}
      96% {{ opacity: 0.55; }}
      97% {{ opacity: 1; }}
      98% {{ opacity: 0.75; }}
    }}
    @keyframes blink {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.2; }}
    }}
    .trace {{
      animation: traceMove 4.4s ease-in-out infinite;
      stroke-dasharray: 100;
    }}
    .scan {{
      animation: scanSlide 4.4s linear infinite;
    }}
    .seam {{
      animation: seamJitter 5.5s steps(1) infinite;
    }}
    .gl-red {{
      animation: glitchRed 6s steps(1) infinite;
      opacity: 0;
    }}
    .gl-cyan {{
      animation: glitchCyan 6s steps(1) infinite;
      opacity: 0;
    }}
    .flicker {{
      animation: flicker 6s steps(1) infinite;
    }}
    .blink {{
      animation: blink 1.6s ease-in-out infinite;
    }}
    @media (prefers-reduced-motion: reduce) {{
      .trace, .scan, .seam, .gl-red, .gl-cyan, .flicker, .blink {{
        animation: none;
      }}
    }}
  </style>

  <!-- Card surfaces, diagonal seam, and scanline overlay. -->
  <g clip-path="url(#{uid}-frame)">
    <polygon points="0,0 482,0 450,280 0,280" fill="{p.left_bg}"/>
    <polygon points="482,0 840,0 840,280 450,280" fill="{p.right_bg}"/>
    <g class="seam">
      <polygon points="478,0 486,0 454,280 446,280" fill="{p.seam}"/>
      <line x1="472" y1="0" x2="440" y2="280" stroke="{p.glitch_red}" stroke-width="1.2" opacity="0.85"/>
      <line x1="492" y1="0" x2="460" y2="280" stroke="{p.glitch_cyan}" stroke-width="1.2" opacity="0.85"/>
      <rect x="458" y="58" width="38" height="3" fill="{p.glitch_red}"/>
      <rect x="452" y="132" width="40" height="3" fill="{p.glitch_cyan}"/>
      <rect x="444" y="214" width="34" height="3" fill="{p.seam}"/>
    </g>
    <rect width="840" height="280" fill="url(#{uid}-scanlines)"/>
  </g>

  <!-- Outer frame and corner accents. -->
  <polygon points="{FRAME_POINTS}" fill="none" stroke="{p.frame_stroke}" stroke-width="1.5"/>
  <polyline points="1.5,46 1.5,1.5 140,1.5" fill="none" stroke="{p.accent_a}" stroke-width="3"/>
  <polyline points="796,278.5 838.5,278.5 838.5,236" fill="none" stroke="{p.red}" stroke-width="3"/>

  <!-- Left panel header. -->
  <rect x="26" y="25" width="8" height="8" fill="{p.marker}"/>
  <text x="42" y="33" fill="{p.ink}" font-size="13" font-weight="700" letter-spacing="2" class="mono">COMMIT PULSE</text>
  <text x="440" y="33" fill="{p.muted}" font-size="12" text-anchor="end" letter-spacing="1" class="mono">LAST 30 DAYS · UTC</text>

  <!-- 30-day commit oscilloscope. -->
  <polygon points="{SCOPE_POINTS}" fill="{p.scope_bg}"/>
  <g clip-path="url(#{uid}-scope)">
    <line x1="26" y1="72" x2="440" y2="72" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="26" y1="100" x2="440" y2="100" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="26" y1="128" x2="440" y2="128" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="26" y1="156" x2="440" y2="156" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="95" y1="48" x2="95" y2="170" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="164" y1="48" x2="164" y2="170" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="233" y1="48" x2="233" y2="170" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="302" y1="48" x2="302" y2="170" stroke="{p.scope_grid}" stroke-width="1"/>
    <line x1="371" y1="48" x2="371" y2="170" stroke="{p.scope_grid}" stroke-width="1"/>
    <path d="{area_path}" fill="url(#{uid}-area)"/>
    <path d="{wave_path}" fill="none" stroke="{SIGNAL_CYAN}" stroke-width="1" opacity="0.3"/>
    <path d="{wave_path}" fill="none" stroke="{SIGNAL_CYAN}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" pathLength="100" class="trace"/>
{peak_markup}
    <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="2.6" fill="{SIGNAL_CYAN}" class="blink"/>
    <rect x="26" y="48" width="44" height="122" fill="url(#{uid}-scan)" class="scan"/>
  </g>
  <polygon points="{SCOPE_POINTS}" fill="none" stroke="{p.scope_border}" stroke-width="1.2"/>

  <g class="mono" font-size="12" fill="{p.muted}" letter-spacing="1">
    <text x="26" y="186">-30D</text>
    <text x="233" y="186" text-anchor="middle">-15D</text>
    <text x="440" y="186" text-anchor="end">NOW</text>
  </g>

  <!-- Left summary stats. -->
  <rect x="26" y="204" width="2" height="50" fill="{p.stat_bars[0]}"/>
  <text x="38" y="218" fill="{p.muted}" font-size="12" letter-spacing="1.5" class="mono">PEAK</text>
  <text x="38" y="250" fill="{p.ink}" class="display"><tspan font-size="30">{telemetry.peak_daily_commits}</tspan><tspan dx="5" font-size="12" fill="{p.muted}" class="mono">/DAY</tspan></text>

  <rect x="166" y="204" width="2" height="50" fill="{p.stat_bars[1]}"/>
  <text x="178" y="218" fill="{p.muted}" font-size="12" letter-spacing="1.5" class="mono">AVG</text>
  <text x="178" y="250" fill="{p.ink}" class="display"><tspan font-size="30">{telemetry.avg_daily_commits:.1f}</tspan><tspan dx="5" font-size="12" fill="{p.muted}" class="mono">/DAY</tspan></text>

  <rect x="306" y="204" width="2" height="50" fill="{p.stat_bars[2]}"/>
  <text x="318" y="218" fill="{p.muted}" font-size="12" letter-spacing="1.5" class="mono">STREAK</text>
  <text x="318" y="250" fill="{p.ink}" class="display"><tspan font-size="30">{telemetry.current_streak_days}</tspan><tspan dx="5" font-size="12" fill="{p.muted}" class="mono">{streak_unit}</tspan></text>

  <!-- Right panel headline with chromatic offset. -->
{barcode_svg}
  <text x="506" y="56" fill="{p.glitch_cyan}" font-size="{title_size}" letter-spacing="3" class="display">{esc_user_upper}</text>
  <text x="504" y="54" fill="{p.glitch_red}" font-size="{title_size}" letter-spacing="3" class="display gl-red">{esc_user_upper}</text>
  <text x="504" y="54" fill="{p.glitch_cyan}" font-size="{title_size}" letter-spacing="3" class="display gl-cyan">{esc_user_upper}</text>
  <text x="504" y="54" fill="{p.ink}" font-size="{title_size}" letter-spacing="3" class="display flicker">{esc_user_upper}</text>
  <text x="504" y="76" fill="{p.muted}" font-size="12" class="sans">GitHub telemetry · synced {esc_synced} UTC</text>

  <!-- Profile stats. -->
  <g class="mono" font-size="12.5">
    <text x="504" y="108" fill="{p.label}" font-weight="700" letter-spacing="1">COMMITS</text>
    <text x="814" y="108" fill="{p.text}" text-anchor="end">{telemetry.yearly_commits:,} this year</text>
    <line x1="504" y1="117" x2="814" y2="117" stroke="{p.rule}" stroke-width="1"/>

    <text x="504" y="134" fill="{p.label}" font-weight="700" letter-spacing="1">UPTIME</text>
    <text x="814" y="134" fill="{p.text}" text-anchor="end">{telemetry.uptime_days:,} {uptime_unit}</text>
    <line x1="504" y1="143" x2="814" y2="143" stroke="{p.rule}" stroke-width="1"/>

    <text x="504" y="160" fill="{p.label}" font-weight="700" letter-spacing="1">LANGS</text>
    <text x="814" y="160" fill="{p.text}" text-anchor="end">{esc_langs}</text>
  </g>

  <!-- Language proportion bar. -->
{lang_bar_svg}

  <!-- Most recent commit target repository. -->
  <polygon points="514,190 814,190 814,242 804,252 504,252 504,200" fill="{p.box_bg}" stroke="{p.box_border}" stroke-width="1.2"/>
  <text x="518" y="212" fill="{p.box_label}" font-size="12" font-weight="700" letter-spacing="1.5" class="mono">LAST COMMIT</text>
  <text x="800" y="212" fill="{p.box_meta}" font-size="12" text-anchor="end" class="mono">{esc_repo_age}</text>
  <text x="518" y="238" fill="{p.box_meta}" font-size="15" font-weight="700" class="mono">›</text>
  <text x="532" y="238" fill="{p.box_text}" font-size="15" font-weight="700" class="mono">{esc_repo}</text>
  <rect x="694" y="262" width="96" height="6" fill="url(#{uid}-hazard)"/>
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
      description="Generate Cyberpunk 2077-styled GitHub profile SVG cards."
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
