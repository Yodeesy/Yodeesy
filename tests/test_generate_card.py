"""Unit tests for the GitHub profile desk SVG generator."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import random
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
  """Tests telemetry parsing, streak logic, and GitHub SVG sanitization rules."""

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

  def test_aggregate_languages_caps_at_three_and_sums_to_100(self) -> None:
    """More than three languages collapse into top two plus Other."""
    shares = gc.aggregate_languages(
        {"Python": 680, "C++": 190, "HTML": 80, "Shell": 50},
        {"Python": "#3572A5", "C++": "#f34b7d"},
    )
    self.assertEqual(len(shares), 3)
    self.assertEqual([s.name for s in shares], ["Python", "C++", "Other"])
    self.assertEqual(sum(int(s.percentage) for s in shares), 100)

  def test_aggregate_languages_handles_empty_repositories(self) -> None:
    """Empty language data produces a safe 100% fallback."""
    shares = gc.aggregate_languages({}, {})
    self.assertEqual(len(shares), 1)
    self.assertEqual(shares[0].percentage, 100.0)

  def test_parse_graphql_telemetry_extracts_all_metrics(self) -> None:
    """GraphQL response parsing computes uptime, 30-day series, and languages."""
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
                "createdAt": "2023-10-01T00:00:00Z",
                "contributionsCollection": {
                    "contributionCalendar": {
                        "totalContributions": 312,
                        "weeks": [{"contributionDays": days}],
                    }
                },
                "repositories": {
                    "nodes": [
                        {
                            "languages": {
                                "edges": [
                                    {
                                        "size": 750,
                                        "node": {
                                            "name": "Python",
                                            "color": "#3572A5",
                                        },
                                    },
                                    {
                                        "size": 250,
                                        "node": {
                                            "name": "C++",
                                            "color": "#f34b7d",
                                        },
                                    },
                                ]
                            }
                        }
                    ]
                },
            }
        }
    }

    telemetry = gc.parse_graphql_telemetry(payload, "Yodeesy", now_utc=now)
    self.assertEqual(telemetry.yearly_commits, 312)
    self.assertEqual(len(telemetry.commits_last_30_days), 30)
    self.assertEqual(telemetry.uptime_days, (now.date() - date(2023, 10, 1)).days)
    self.assertEqual(telemetry.synced_date_utc, "2026-12-13")
    self.assertEqual(telemetry.top_languages[0].name, "Python")

  def test_render_svg_is_valid_xml_and_github_sanitizer_safe(self) -> None:
    """Both dark and light SVGs parse as valid XML without forbidden tags."""
    verses = gc.load_verses()
    telemetry = gc.build_demo_telemetry(verses=verses)
    for palette in (gc.DARK_PALETTE, gc.LIGHT_PALETTE):
      svg_text = gc.render_svg(telemetry, palette)
      root = ET.fromstring(svg_text)
      self.assertTrue(root.tag.endswith("svg"))
      self.assertNotIn("<script", svg_text.lower())
      self.assertNotIn("<animate", svg_text.lower())
      self.assertIn("YODEESY // VITALS", svg_text)
      self.assertIn(telemetry.daily_verse.text, svg_text)

  def test_verses_catalog_fits_single_line_and_avoids_immediate_repeat(
      self,
  ) -> None:
    """All curated verses fit the single-line width budget and avoid repeats."""
    verses = gc.load_verses()
    self.assertGreaterEqual(len(verses), 10)
    for verse in verses:
      self.assertTrue(verse.text)
      self.assertLessEqual(
          gc.estimate_display_units(verse.text),
          gc.MAX_VERSE_DISPLAY_UNITS,
          msg=f"Verse too wide for single-line banner: {verse.text}",
      )

    rng = random.Random(12345)
    first = gc.select_random_verse(verses, rng=rng)
    for _ in range(25):
      nxt = gc.select_random_verse(verses, exclude_text=first.text, rng=rng)
      self.assertNotEqual(nxt.text, first.text)
      first = nxt

  def test_extract_previous_verse_text_roundtrip(self) -> None:
    """Rendered SVG embeds a verse marker readable by subsequent runs."""
    verses = gc.load_verses()
    telemetry = gc.build_demo_telemetry(verses=verses, rng=random.Random(7))
    with tempfile.TemporaryDirectory() as tmp_dir:
      dark_path, _ = gc.write_cards(telemetry, Path(tmp_dir))
      extracted = gc.extract_previous_verse_text(dark_path)
      self.assertEqual(extracted, telemetry.daily_verse.text)

  def test_render_svg_all_zero_commits_shows_sleeping_cat(self) -> None:
    """Zero-commit telemetry renders cleanly and switches the cat to nap mode."""
    telemetry = gc.ProfileTelemetry(
        username="Yodeesy",
        commits_last_30_days=tuple([0] * 30),
        yearly_commits=0,
        current_streak_days=0,
        uptime_days=100,
        top_languages=(),
        synced_date_utc="2026-12-13",
    )
    svg_text = gc.render_svg(telemetry, gc.DARK_PALETTE)
    ET.fromstring(svg_text)
    self.assertFalse(telemetry.is_cat_awake)
    self.assertIn('class="mono zzz">z</text>', svg_text)

  def test_write_cards_outputs_both_themes(self) -> None:
    """write_cards creates both desk-dark.svg and desk-light.svg."""
    telemetry = gc.build_demo_telemetry()
    with tempfile.TemporaryDirectory() as tmp_dir:
      dark_path, light_path = gc.write_cards(telemetry, Path(tmp_dir))
      self.assertTrue(dark_path.is_file())
      self.assertTrue(light_path.is_file())
      ET.fromstring(dark_path.read_text(encoding="utf-8"))
      ET.fromstring(light_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
