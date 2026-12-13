"""Unit tests for the cyberpunk split GitHub profile SVG generator."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

# Ensure scripts/ is importable regardless of working directory.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
  sys.path.insert(0, str(REPO_ROOT / "scripts"))

import generate_card as gc  # noqa: E402


class GenerateCardTest(unittest.TestCase):
  """Tests telemetry parsing, repo selection, and SVG sanitization rules."""

  def test_compute_current_streak_handles_today_zero_gracefully(self) -> None:
    """Streak continues through yesterday when today has zero commits so far."""
    base = date(2026, 12, 10)
    daily = [
        (base, 0),
        (base + timedelta(days=1), 2),
        (base + timedelta(days=2), 5),
        (base + timedelta(days=3), 1),
        (base + timedelta(days=4), 0),
    ]
    self.assertEqual(gc.compute_current_streak(daily), 3)

  def test_compute_current_streak_breaks_after_two_zero_days(self) -> None:
    """Two trailing zero-commit days result in a streak of zero."""
    base = date(2026, 12, 10)
    daily = [
        (base, 4),
        (base + timedelta(days=1), 0),
        (base + timedelta(days=2), 0),
    ]
    self.assertEqual(gc.compute_current_streak(daily), 0)

  def test_select_latest_repo_excludes_profile_repository(self) -> None:
    """The profile repo (<username>) is skipped in favor of project repos."""
    now = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)
    repos = [
        {"name": "Yodeesy", "pushedAt": "2026-12-13T00:00:00Z"},
        {"name": "Yodeesy.github.io", "pushedAt": "2026-12-01T12:00:00Z"},
        {"name": "older-repo", "pushedAt": "2026-10-01T00:00:00Z"},
    ]
    latest = gc.select_latest_repo(repos, "Yodeesy", now)
    self.assertEqual(latest.name, "Yodeesy.github.io")
    self.assertEqual(latest.updated_label, "12d ago")

  def test_format_relative_age_tiers(self) -> None:
    """Relative timestamps format cleanly across day, month, and year ranges."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    self.assertEqual(gc.format_relative_age("2026-12-13T01:00:00Z", now), "today")
    self.assertEqual(gc.format_relative_age("2026-12-08T00:00:00Z", now), "5d ago")
    self.assertEqual(gc.format_relative_age("2026-09-10T00:00:00Z", now), "3mo ago")
    self.assertEqual(gc.format_relative_age("2025-01-01T00:00:00Z", now), "1y ago")

  def test_truncate_repo_name_limits_length(self) -> None:
    """Overlong repository names truncate cleanly with an ellipsis."""
    short = "Yodeesy.github.io"
    self.assertEqual(gc.truncate_repo_name(short), short)
    long_name = "federated-reinforcement-learning-benchmark"
    truncated = gc.truncate_repo_name(long_name)
    self.assertEqual(len(truncated), gc.MAX_REPO_DISPLAY_CHARS)
    self.assertTrue(truncated.endswith("…"))

  def test_aggregate_languages_caps_at_three_and_sums_to_100(self) -> None:
    """More than three languages collapse into top two plus Other."""
    shares = gc.aggregate_languages(
        {"Python": 700, "C++": 200, "HTML": 60, "Shell": 40},
        {"Python": "#3572A5", "C++": "#f34b7d"},
    )
    self.assertEqual(len(shares), 3)
    self.assertEqual([s.name for s in shares], ["Python", "C++", "Other"])
    self.assertEqual(sum(int(s.percentage) for s in shares), 100)

  def test_parse_graphql_telemetry_extracts_stats_and_latest_repo(self) -> None:
    """GraphQL parsing extracts commits, uptime, languages, and latest repo."""
    now = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)
    days = [
        {
            "date": (date(2026, 11, 14) + timedelta(days=i)).isoformat(),
            "contributionCount": i % 4,
        }
        for i in range(30)
    ]
    payload = {
        "data": {
            "user": {
                "createdAt": "2024-08-04T00:00:00Z",
                "contributionsCollection": {
                    "contributionCalendar": {
                        "totalContributions": 62,
                        "weeks": [{"contributionDays": days}],
                    }
                },
                "repositories": {
                    "nodes": [
                        {
                            "name": "Yodeesy",
                            "pushedAt": "2026-12-13T00:00:00Z",
                            "languages": {"edges": []},
                        },
                        {
                            "name": "SPEAR-FGL",
                            "pushedAt": "2026-12-10T00:00:00Z",
                            "languages": {
                                "edges": [
                                    {
                                        "size": 700,
                                        "node": {
                                            "name": "Python",
                                            "color": "#3572A5",
                                        },
                                    },
                                    {
                                        "size": 300,
                                        "node": {
                                            "name": "C++",
                                            "color": "#f34b7d",
                                        },
                                    },
                                ]
                            },
                        },
                    ]
                },
            }
        }
    }

    telemetry = gc.parse_graphql_telemetry(payload, "Yodeesy", now_utc=now)
    self.assertEqual(telemetry.yearly_commits, 62)
    self.assertEqual(len(telemetry.commits_last_30_days), 30)
    self.assertEqual(telemetry.latest_repo.name, "SPEAR-FGL")
    self.assertEqual(telemetry.latest_repo.updated_label, "3d ago")
    self.assertEqual(telemetry.top_languages[0].name, "Python")

  def test_render_svg_is_valid_xml_and_github_sanitizer_safe(self) -> None:
    """Both dark and light SVGs parse as valid XML without forbidden tags."""
    telemetry = gc.build_demo_telemetry()
    for palette in (gc.DARK_PALETTE, gc.LIGHT_PALETTE):
      svg_text = gc.render_svg(telemetry, palette)
      root = ET.fromstring(svg_text)
      self.assertTrue(root.tag.endswith("svg"))
      self.assertNotIn("<script", svg_text.lower())
      self.assertNotIn("<animate", svg_text.lower())
      self.assertIn("COMMIT PULSE", svg_text)
      self.assertIn("YODEESY // STATS", svg_text)
      self.assertIn("Yodeesy.github.io", svg_text)

  def test_write_cards_outputs_both_themes(self) -> None:
    """write_cards creates both profile-dark.svg and profile-light.svg."""
    telemetry = gc.build_demo_telemetry()
    with tempfile.TemporaryDirectory() as tmp_dir:
      dark_path, light_path = gc.write_cards(telemetry, Path(tmp_dir))
      self.assertTrue(dark_path.is_file())
      self.assertTrue(light_path.is_file())
      ET.fromstring(dark_path.read_text(encoding="utf-8"))
      ET.fromstring(light_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
