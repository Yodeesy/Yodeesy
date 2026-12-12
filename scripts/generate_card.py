"""Generates light and dark animated GitHub profile SVGs for Yodeesy.

Fetches public GitHub contribution and repository language telemetry via the
GitHub GraphQL API and renders self-contained static SVG cards featuring a
privacy-safe pixel study desk, a 30-day commit heartbeat oscilloscope monitor,
and a terminal vitals readout. Uses only the Python standard library and pure
CSS keyframes compatible with GitHub's README SVG sanitizer.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
import html
import json
import os
from pathlib import Path
import random
import re
import sys
from typing import Any
import urllib.error
import urllib.request

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
DEFAULT_USERNAME = "Yodeesy"
DEFAULT_VERSES_PATH = Path(__file__).resolve().parents[1] / "data" / "verses.json"
HEARTBEAT_WINDOW_DAYS = 30
ACTIVE_CAT_COMMIT_THRESHOLD = 5
MAX_LANGUAGE_SEGMENTS = 3
MAX_VERSE_DISPLAY_UNITS = 22.5
VERSE_MARKER_RE = re.compile(r"<!--\s*verse:\s*(.*?)\s*-->")

# Abbreviated display names keep the language telemetry line compact.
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
class Verse:
  """Represents a short daily poetic line rendered in the bottom banner."""

  text: str
  author: str


DEFAULT_VERSE = Verse(text="明月松間照，清泉石上流", author="王維")


@dataclass(frozen=True)
class ProfileTelemetry:
  """Public GitHub activity metrics rendered onto the profile SVG card."""

  username: str
  commits_last_30_days: tuple[int, ...]
  yearly_commits: int
  current_streak_days: int
  uptime_days: int
  top_languages: tuple[LanguageShare, ...]
  synced_date_utc: str
  daily_verse: Verse = DEFAULT_VERSE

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

  @property
  def last_7_day_commits(self) -> int:
    """Returns total commits across the most recent 7 days."""
    return sum(self.commits_last_30_days[-7:])

  @property
  def is_cat_awake(self) -> bool:
    """Returns whether recent activity is high enough to keep the cat awake."""
    return self.last_7_day_commits >= ACTIVE_CAT_COMMIT_THRESHOLD


@dataclass(frozen=True)
class ThemePalette:
  """Color tokens tailored to GitHub dark or light README backgrounds."""

  name: str
  card_bg: str
  panel_bg: str
  border: str
  text: str
  muted: str
  accent_primary: str
  accent_green: str
  accent_purple: str
  accent_warm: str
  accent_gold: str
  sky_top: str
  sky_bottom: str
  sky_silhouette: str
  desk_top: str
  desk_edge: str
  screen_bg: str
  screen_grid: str
  bar_colors: tuple[str, str, str]


DARK_PALETTE = ThemePalette(
    name="dark",
    card_bg="#0d1117",
    panel_bg="#161b22",
    border="#30363d",
    text="#e6edf3",
    muted="#8b949e",
    accent_primary="#58a6ff",
    accent_green="#3fb950",
    accent_purple="#a371f7",
    accent_warm="#f78166",
    accent_gold="#e3b341",
    sky_top="#090d1f",
    sky_bottom="#182442",
    sky_silhouette="#263450",
    desk_top="#2b323c",
    desk_edge="#1e242c",
    screen_bg="#070b12",
    screen_grid="#162230",
    bar_colors=("#58a6ff", "#a371f7", "#e3b341"),
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    card_bg="#ffffff",
    panel_bg="#f6f8fa",
    border="#d0d7de",
    text="#1f2328",
    muted="#656d76",
    accent_primary="#00369f",
    accent_green="#1a7f37",
    accent_purple="#8250df",
    accent_warm="#cf222e",
    accent_gold="#bf8700",
    sky_top="#1e3a5f",
    sky_bottom="#4b6b94",
    sky_silhouette="#2d4666",
    desk_top="#cbd5e1",
    desk_edge="#94a3b8",
    screen_bg="#0d1117",
    screen_grid="#1d2837",
    bar_colors=("#00369f", "#8250df", "#bf8700"),
)


def compute_current_streak(daily_counts: list[tuple[date, int]]) -> int:
  """Computes the current consecutive contribution streak in days.

  If the most recent day (today in UTC) has zero commits so far, streak
  counting gracefully starts from the preceding day so active streaks are not
  reset prematurely at midnight UTC.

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


def aggregate_languages(
    language_bytes: dict[str, int],
    language_colors: dict[str, str],
) -> tuple[LanguageShare, ...]:
  """Aggregates raw repository byte counts into at most three display shares.

  Args:
    language_bytes: Mapping from language name to total byte count.
    language_colors: Optional hex color codes keyed by language name.

  Returns:
    Tuple of up to three LanguageShare items whose percentages sum to 100.
  """
  positive = [(name, size) for name, size in language_bytes.items() if size > 0]
  if not positive:
    return (LanguageShare(name="Code", percentage=100.0, color="#58a6ff"),)

  positive.sort(key=lambda item: item[1], reverse=True)
  total_bytes = sum(size for _, size in positive)

  if len(positive) <= MAX_LANGUAGE_SEGMENTS:
    shares = [
        LanguageShare(
            name=name,
            percentage=round((size / total_bytes) * 100.0, 1),
            color=language_colors.get(name, "#58a6ff"),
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
            color=language_colors.get(name, "#58a6ff"),
        )
        for name, size in top_two
    ]
    shares.append(
        LanguageShare(
            name="Other",
            percentage=round((other_bytes / total_bytes) * 100.0, 1),
            color="#8b949e",
        )
    )

  # Normalize rounding drift onto the largest segment so displayed totals hit 100%.
  rounded_ints = [int(round(s.percentage)) for s in shares]
  drift = 100 - sum(rounded_ints)
  if rounded_ints:
    rounded_ints[0] = max(0, rounded_ints[0] + drift)
  return tuple(
      LanguageShare(name=s.name, percentage=float(pct), color=s.color)
      for s, pct in zip(shares, rounded_ints)
  )


def estimate_display_units(text: str) -> float:
  """Estimates single-line width in CJK-character units (ASCII=0.55, CJK=1.0)."""
  return sum(0.55 if ord(ch) < 128 else 1.0 for ch in text)


def load_verses(verses_path: Path = DEFAULT_VERSES_PATH) -> tuple[Verse, ...]:
  """Loads curated short verses from a JSON file.

  Args:
    verses_path: Path to a JSON array of {"text", "author"} objects.

  Returns:
    Non-empty tuple of Verse entries (falls back to DEFAULT_VERSE if missing).
  """
  if not verses_path.is_file():
    return (DEFAULT_VERSE,)

  raw_items = json.loads(verses_path.read_text(encoding="utf-8"))
  verses = tuple(
      Verse(text=str(item["text"]).strip(), author=str(item["author"]).strip())
      for item in raw_items
      if item.get("text")
  )
  return verses or (DEFAULT_VERSE,)


def extract_previous_verse_text(svg_path: Path) -> str | None:
  """Extracts the previously rendered verse text from an existing SVG file."""
  if not svg_path.is_file():
    return None
  match = VERSE_MARKER_RE.search(svg_path.read_text(encoding="utf-8"))
  return html.unescape(match.group(1)) if match else None


def select_random_verse(
    verses: tuple[Verse, ...],
    exclude_text: str | None = None,
    rng: random.Random | None = None,
) -> Verse:
  """Randomly selects one verse, avoiding immediate repetition when possible.

  Args:
    verses: Non-empty pool of candidate verses.
    exclude_text: Optional previously rendered verse text to exclude.
    rng: Optional random generator instance (defaults to OS SystemRandom).

  Returns:
    Randomly selected Verse.
  """
  if not verses:
    return DEFAULT_VERSE
  candidates = [v for v in verses if v.text != exclude_text] or list(verses)
  chooser = rng or random.SystemRandom()
  return chooser.choice(candidates)


def parse_graphql_telemetry(
    payload: dict[str, Any],
    username: str,
    verses: tuple[Verse, ...] = (DEFAULT_VERSE,),
    exclude_verse_text: str | None = None,
    now_utc: datetime | None = None,
    rng: random.Random | None = None,
) -> ProfileTelemetry:
  """Parses a GitHub GraphQL user response into ProfileTelemetry.

  Args:
    payload: Decoded JSON response from GitHub's GraphQL API.
    username: Target GitHub login.
    verses: Curated verse pool used to randomly pick the daily poetic line.
    exclude_verse_text: Previously displayed verse text to avoid repeating.
    now_utc: Optional override for current UTC timestamp (used in tests).
    rng: Optional random generator for deterministic testing.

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
  repos = (user.get("repositories") or {}).get("nodes") or []
  for repo in repos:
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

  top_languages = aggregate_languages(lang_bytes, lang_colors)
  return ProfileTelemetry(
      username=username,
      commits_last_30_days=tuple(last_30),
      yearly_commits=yearly_commits,
      current_streak_days=streak,
      uptime_days=uptime_days,
      top_languages=top_languages,
      synced_date_utc=reference_now.strftime("%Y-%m-%d"),
      daily_verse=select_random_verse(
          verses, exclude_text=exclude_verse_text, rng=rng
      ),
  )


def fetch_github_telemetry(
    username: str,
    token: str,
    verses: tuple[Verse, ...] = (DEFAULT_VERSE,),
    exclude_verse_text: str | None = None,
    timeout_seconds: int = 20,
) -> ProfileTelemetry:
  """Queries the GitHub GraphQL API for public profile telemetry.

  Args:
    username: GitHub username to query.
    token: GitHub authentication token (e.g., GITHUB_TOKEN in Actions).
    verses: Curated verse pool used to randomly pick the daily poetic line.
    exclude_verse_text: Previously displayed verse text to avoid repeating.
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
    return parse_graphql_telemetry(
        payload,
        username,
        verses=verses,
        exclude_verse_text=exclude_verse_text,
    )
  except ValueError as exc:
    raise RuntimeError(str(exc)) from exc


def build_demo_telemetry(
    username: str = DEFAULT_USERNAME,
    verses: tuple[Verse, ...] = (DEFAULT_VERSE,),
    exclude_verse_text: str | None = None,
    now_utc: datetime | None = None,
    rng: random.Random | None = None,
) -> ProfileTelemetry:
  """Builds sample telemetry with a randomly chosen verse for local preview."""
  reference_now = now_utc or datetime.now(timezone.utc)
  sample_30 = (
      1, 0, 2, 4, 1, 0, 3, 8, 5, 2,
      1, 0, 0, 3, 6, 11, 4, 2, 0, 1,
      5, 9, 3, 2, 1, 0, 4, 7, 3, 5,
  )
  return ProfileTelemetry(
      username=username,
      commits_last_30_days=sample_30,
      yearly_commits=248,
      current_streak_days=4,
      uptime_days=1142,
      top_languages=(
          LanguageShare(name="Python", percentage=68.0, color="#3572A5"),
          LanguageShare(name="C++", percentage=19.0, color="#f34b7d"),
          LanguageShare(name="Other", percentage=13.0, color="#8b949e"),
      ),
      synced_date_utc=reference_now.strftime("%Y-%m-%d"),
      daily_verse=select_random_verse(
          verses, exclude_text=exclude_verse_text, rng=rng
      ),
  )


def build_heartbeat_paths(
    commits: tuple[int, ...],
    x_start: float = 246.0,
    width: float = 166.0,
    y_baseline: float = 166.0,
    max_amplitude: float = 48.0,
) -> tuple[str, str]:
  """Builds SVG stroke and filled-area paths for the 30-day commit waveform.

  Args:
    commits: Daily commit counts ordered oldest to newest.
    x_start: Leftmost SVG x-coordinate inside the monitor viewport.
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
  area_bottom = y_baseline + 8.0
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


def build_language_bar_svg(
    languages: tuple[LanguageShare, ...],
    palette: ThemePalette,
    x_start: float = 478.0,
    y_pos: float = 183.0,
    total_width: float = 332.0,
    height: float = 7.0,
) -> str:
  """Renders the segmented horizontal language bar SVG markup."""
  segments = [
      f'  <rect x="{x_start:.1f}" y="{y_pos:.1f}" width="{total_width:.1f}" '
      f'height="{height:.1f}" rx="3.5" fill="{palette.panel_bg}"/>'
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
    rx = "3.5" if idx in (0, len(active_langs) - 1) else "2"
    segments.append(
        f'  <rect x="{cursor_x:.1f}" y="{y_pos:.1f}" width="{seg_w:.1f}" '
        f'height="{height:.1f}" rx="{rx}" fill="{fill}"/>'
    )
    cursor_x += seg_w + gap

  return "\n".join(segments)


def render_svg(telemetry: ProfileTelemetry, palette: ThemePalette) -> str:
  """Renders the complete standalone animated SVG card for a given theme.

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
  esc_verse_text = html.escape(telemetry.daily_verse.text, quote=True)
  esc_verse_author = html.escape(telemetry.daily_verse.author, quote=True)
  author_markup = (
      f'<text x="796" y="250" fill="{p.muted}" font-size="12" '
      f'text-anchor="end" class="verse">— {esc_verse_author}</text>'
      if esc_verse_author
      else ""
  )

  steam_duration = "2.0s" if telemetry.last_7_day_commits >= 14 else "3.0s"
  if telemetry.is_cat_awake:
    cat_face_svg = (
        '      <rect x="108" y="191" width="3" height="3" fill="#0f172a"/>\n'
        '      <rect x="121" y="191" width="3" height="3" fill="#0f172a"/>'
    )
  else:
    cat_face_svg = (
        '      <line x1="107" y1="193" x2="112" y2="193" '
        'stroke="#0f172a" stroke-width="1.6"/>\n'
        '      <line x1="120" y1="193" x2="125" y2="193" '
        'stroke="#0f172a" stroke-width="1.6"/>\n'
        f'      <text x="134" y="182" fill="{p.muted}" font-size="12" '
        'class="mono zzz">z</text>'
    )

  lang_bar_svg = build_language_bar_svg(telemetry.top_languages, p)

  return f"""<svg viewBox="0 0 840 280" width="840" height="280" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc_user_upper} GitHub Profile Telemetry Desk">
  <defs>
    <linearGradient id="{uid}-sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{p.sky_top}"/>
      <stop offset="100%" stop-color="{p.sky_bottom}"/>
    </linearGradient>
    <linearGradient id="{uid}-wave" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#3fb950" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#3fb950" stop-opacity="0.02"/>
    </linearGradient>
    <linearGradient id="{uid}-scan" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#58a6ff" stop-opacity="0"/>
      <stop offset="85%" stop-color="#58a6ff" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#58a6ff" stop-opacity="0.72"/>
    </linearGradient>
    <clipPath id="{uid}-win">
      <rect x="38" y="34" width="178" height="106" rx="4"/>
    </clipPath>
    <clipPath id="{uid}-mon">
      <rect x="242" y="100" width="174" height="82" rx="4"/>
    </clipPath>
  </defs>

  <style>
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .sans {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    .verse {{
      font-family: "Songti TC", "Songti SC", "STSong", "PMingLiU", "Noto Serif CJK TC", "Noto Serif CJK SC", "PingFang TC", "Microsoft JhengHei", "Microsoft YaHei", Georgia, serif;
      letter-spacing: 0.2px;
    }}
    @keyframes traceMove {{
      0% {{ stroke-dashoffset: 380; }}
      100% {{ stroke-dashoffset: 0; }}
    }}
    @keyframes scanSlide {{
      0% {{ transform: translateX(-40px); }}
      100% {{ transform: translateX(185px); }}
    }}
    @keyframes steamUp {{
      0% {{ opacity: 0; transform: translateY(4px); }}
      40% {{ opacity: 0.78; }}
      100% {{ opacity: 0; transform: translateY(-13px); }}
    }}
    @keyframes catBob {{
      0%, 100% {{ transform: translateY(0); }}
      50% {{ transform: translateY(-1.8px); }}
    }}
    @keyframes tailWag {{
      0%, 100% {{ transform: rotate(0deg); }}
      50% {{ transform: rotate(-10deg); }}
    }}
    @keyframes twinkle {{
      0%, 100% {{ opacity: 0.95; }}
      50% {{ opacity: 0.25; }}
    }}
    @keyframes zFloat {{
      0% {{ opacity: 0; transform: translate(0, 2px); }}
      50% {{ opacity: 0.9; }}
      100% {{ opacity: 0; transform: translate(6px, -10px); }}
    }}
    .trace {{
      animation: traceMove 4.2s ease-in-out infinite;
      stroke-dasharray: 380;
    }}
    .scan {{
      animation: scanSlide 4.2s linear infinite;
    }}
    .steam {{
      animation: steamUp {steam_duration} ease-out infinite;
    }}
    .cat {{
      animation: catBob 2.6s ease-in-out infinite;
    }}
    .tail {{
      animation: tailWag 2.2s ease-in-out infinite;
      transform-origin: 129px 203px;
    }}
    .twk {{
      animation: twinkle 2.6s ease-in-out infinite;
    }}
    .zzz {{
      animation: zFloat 2.4s ease-out infinite;
    }}
  </style>

  <!-- Outer card frame. -->
  <rect x="0.5" y="0.5" width="839" height="279" rx="12" fill="{p.card_bg}" stroke="{p.border}"/>

  <!-- Left study desk scene. -->
  <rect x="20" y="18" width="430" height="244" rx="10" fill="{p.panel_bg}" stroke="{p.border}"/>

  <!-- Privacy-safe twilight window with generic skyline. -->
  <rect x="34" y="30" width="186" height="114" rx="6" fill="{p.border}"/>
  <g clip-path="url(#{uid}-win)">
    <rect x="38" y="34" width="178" height="106" fill="url(#{uid}-sky)"/>
    <path d="M 76 51 A 10 10 0 1 0 76 69 A 9.5 9.5 0 0 1 76 51 Z" fill="#fde68a" transform="rotate(-22 72 60)"/>
    <circle cx="112" cy="50" r="1.4" fill="#ffffff" class="twk"/>
    <circle cx="148" cy="64" r="1.6" fill="#ffffff" class="twk" style="animation-delay: -1.1s;"/>
    <circle cx="186" cy="48" r="1.3" fill="#ffffff" class="twk" style="animation-delay: -0.5s;"/>
    <circle cx="132" cy="80" r="1.1" fill="#93c5fd" class="twk" style="animation-delay: -1.8s;"/>
    <circle cx="196" cy="76" r="1.2" fill="#ffffff" class="twk" style="animation-delay: -2.2s;"/>
    <path d="M 38 140 L 38 122 L 62 122 L 62 114 L 84 114 L 84 126 L 112 126 L 112 110 L 136 110 L 136 124 L 166 124 L 166 116 L 192 116 L 192 128 L 216 128 L 216 140 Z" fill="{p.sky_silhouette}"/>
  </g>
  <line x1="127" y1="34" x2="127" y2="140" stroke="{p.border}" stroke-width="2.5"/>

  <!-- Subtle monitor glow and desk surface. -->
  <ellipse cx="330" cy="212" rx="84" ry="12" fill="#3fb950" opacity="0.10"/>
  <rect x="32" y="210" width="406" height="12" rx="3" fill="{p.desk_top}"/>
  <rect x="32" y="220" width="406" height="4" rx="2" fill="{p.desk_edge}"/>

  <!-- Potted succulent. -->
  <rect x="48" y="190" width="22" height="20" rx="3" fill="#b45309"/>
  <rect x="45" y="186" width="28" height="5" rx="2" fill="#d97706"/>
  <ellipse cx="59" cy="180" rx="6" ry="9" fill="#16a34a"/>
  <ellipse cx="51" cy="182" rx="5" ry="6" fill="#22c55e" transform="rotate(-24 51 182)"/>
  <ellipse cx="67" cy="182" rx="5" ry="6" fill="#22c55e" transform="rotate(24 67 182)"/>

  <!-- Desk cat companion reacting to recent 7-day commit activity. -->
  <g class="cat">
    <rect x="102" y="185" width="28" height="25" rx="5" fill="#f59e0b"/>
    <polygon points="104,186 108,176 114,186" fill="#f59e0b"/>
    <polygon points="118,186 124,176 128,186" fill="#f59e0b"/>
{cat_face_svg}
    <rect x="114" y="196" width="4" height="2" rx="1" fill="#fb7185"/>
    <rect x="129" y="201" width="13" height="4.5" rx="2" fill="#d97706" class="tail"/>
  </g>

  <!-- Steaming mug. -->
  <rect x="180" y="186" width="22" height="24" rx="3" fill="{p.accent_warm}"/>
  <path d="M 202 191 Q 211 191 211 198 Q 211 205 202 205" fill="none" stroke="{p.accent_warm}" stroke-width="3"/>
  <path d="M 186 182 Q 183 175 187 169" fill="none" stroke="{p.muted}" stroke-width="1.8" stroke-linecap="round" class="steam"/>
  <path d="M 194 182 Q 197 175 193 169" fill="none" stroke="{p.muted}" stroke-width="1.8" stroke-linecap="round" class="steam" style="animation-delay: -1.1s;"/>

  <!-- Widescreen desk monitor showing the 30-day commit heartbeat oscilloscope. -->
  <rect x="234" y="92" width="190" height="100" rx="8" fill="#1e293b" stroke="{p.border}" stroke-width="2"/>
  <rect x="242" y="100" width="174" height="82" rx="4" fill="{p.screen_bg}"/>
  <rect x="319" y="192" width="20" height="15" fill="#475569"/>
  <rect x="297" y="205" width="64" height="5" rx="2" fill="#64748b"/>

  <g clip-path="url(#{uid}-mon)">
    <line x1="242" y1="120" x2="416" y2="120" stroke="{p.screen_grid}" stroke-width="1"/>
    <line x1="242" y1="142" x2="416" y2="142" stroke="{p.screen_grid}" stroke-width="1"/>
    <line x1="242" y1="166" x2="416" y2="166" stroke="{p.screen_grid}" stroke-width="1"/>
    <line x1="286" y1="100" x2="286" y2="182" stroke="{p.screen_grid}" stroke-width="1"/>
    <line x1="330" y1="100" x2="330" y2="182" stroke="{p.screen_grid}" stroke-width="1"/>
    <line x1="374" y1="100" x2="374" y2="182" stroke="{p.screen_grid}" stroke-width="1"/>
    <path d="{area_path}" fill="url(#{uid}-wave)"/>
    <path d="{wave_path}" fill="none" stroke="#3fb950" stroke-width="1.2" opacity="0.3"/>
    <path d="{wave_path}" fill="none" stroke="#3fb950" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" class="trace"/>
    <rect x="242" y="100" width="36" height="82" fill="url(#{uid}-scan)" class="scan"/>
    <circle cx="406" cy="110" r="2.8" fill="#3fb950" class="twk"/>
  </g>

  <text x="235" y="247" fill="{p.muted}" font-size="12" text-anchor="middle" class="mono">30D COMMIT HEARTBEAT · PEAK {telemetry.peak_daily_commits}/d · AVG {telemetry.avg_daily_commits:.1f}/d</text>

  <!-- Right terminal vitals telemetry panel. -->
  <circle cx="484" cy="40" r="4.5" fill="{p.accent_green}" class="twk"/>
  <text x="498" y="45" fill="{p.text}" font-size="15" font-weight="700" class="mono">{esc_user_upper} // VITALS</text>
  <text x="478" y="65" fill="{p.muted}" font-size="12" class="sans">Public GitHub telemetry · synced {esc_synced} UTC</text>

  <g class="mono" font-size="12.5">
    <text x="478" y="96" fill="{p.accent_purple}" font-weight="600">pulse</text>
    <text x="810" y="96" fill="{p.accent_green}" text-anchor="end" font-weight="600">{telemetry.peak_daily_commits} peak · {telemetry.avg_daily_commits:.1f}/day</text>

    <text x="478" y="121" fill="{p.accent_purple}" font-weight="600">commits</text>
    <text x="810" y="121" fill="{p.text}" text-anchor="end">{telemetry.yearly_commits:,} / yr · {telemetry.current_streak_days}d streak</text>

    <text x="478" y="146" fill="{p.accent_purple}" font-weight="600">uptime</text>
    <text x="810" y="146" fill="{p.text}" text-anchor="end">{telemetry.uptime_days:,} days on GitHub</text>

    <text x="478" y="171" fill="{p.accent_purple}" font-weight="600">langs</text>
    <text x="810" y="171" fill="{p.muted}" text-anchor="end">{esc_langs}</text>
  </g>

  <!-- Language proportion bar. -->
{lang_bar_svg}

  <!-- Daily poetic verse banner (two-tier layout prevents overflow on long verses). -->
  <!-- verse: {esc_verse_text} -->
  <rect x="478" y="205" width="332" height="57" rx="8" fill="{p.panel_bg}" stroke="{p.border}"/>
  <text x="491" y="228" fill="{p.accent_green}" font-size="13" font-weight="700" class="mono">›</text>
  <text x="504" y="228" fill="{p.text}" font-size="12.5" class="verse">{esc_verse_text}</text>
  {author_markup}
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
  dark_path = output_dir / "desk-dark.svg"
  light_path = output_dir / "desk-light.svg"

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
      description="Generate animated GitHub profile desk SVGs."
  )
  parser.add_argument(
      "--username",
      default=os.environ.get("GITHUB_USERNAME", DEFAULT_USERNAME),
      help="GitHub username to fetch telemetry for.",
  )
  parser.add_argument(
      "--verses-file",
      type=Path,
      default=DEFAULT_VERSES_PATH,
      help="JSON file containing curated short daily verses.",
  )
  parser.add_argument(
      "--output-dir",
      type=Path,
      default=Path("assets"),
      help="Directory where desk-dark.svg and desk-light.svg are written.",
  )
  parser.add_argument(
      "--demo",
      action="store_true",
      help="Use deterministic sample telemetry instead of querying GitHub.",
  )
  return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint."""
  args = parse_args(argv)
  verses = load_verses(args.verses_file)
  previous_verse = extract_previous_verse_text(args.output_dir / "desk-dark.svg")
  if args.demo:
    telemetry = build_demo_telemetry(
        username=args.username,
        verses=verses,
        exclude_verse_text=previous_verse,
    )
  else:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
      print(
          "Error: GITHUB_TOKEN environment variable is required unless --demo "
          "is specified.",
          file=sys.stderr,
      )
      return 1
    telemetry = fetch_github_telemetry(
        username=args.username,
        token=token,
        verses=verses,
        exclude_verse_text=previous_verse,
    )

  dark_path, light_path = write_cards(telemetry, args.output_dir)
  print(f"Generated {dark_path} and {light_path} for @{telemetry.username}.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
