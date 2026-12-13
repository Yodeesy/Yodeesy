"""Unit tests for the Cyberpunk 2077-styled GitHub profile SVG generator."""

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
  """Tests telemetry parsing, repo attribution, and SVG sanitizer safety."""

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

  def test_select_latest_commit_repo_includes_external_and_skips_private_and_self(
      self,
  ) -> None:
    """Picks newest public committed repo (including external), skipping self/private."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    contributions = [
        {
            "repository": {
                "name": "Yodeesy",
                "nameWithOwner": "Yodeesy/Yodeesy",
                "isPrivate": False,
                "pushedAt": "2026-12-13T00:00:00Z",
                "owner": {"login": "Yodeesy"},
            },
            "contributions": {"nodes": [{"occurredAt": "2026-12-13T00:00:00Z"}]},
        },
        {
            "repository": {
                "name": "secret-lab",
                "nameWithOwner": "AgenticFin/secret-lab",
                "isPrivate": True,
                "pushedAt": "2026-12-12T20:00:00Z",
                "owner": {"login": "AgenticFin"},
            },
            "contributions": {"nodes": [{"occurredAt": "2026-12-12T20:00:00Z"}]},
        },
        {
            "repository": {
                "name": "open-rl-bench",
                "nameWithOwner": "AgenticFin/open-rl-bench",
                "isPrivate": False,
                "pushedAt": "2026-12-11T09:00:00Z",
                "owner": {"login": "AgenticFin"},
            },
            "contributions": {"nodes": [{"occurredAt": "2026-12-11T08:00:00Z"}]},
        },
        {
            "repository": {
                "name": "Yodeesy.github.io",
                "nameWithOwner": "Yodeesy/Yodeesy.github.io",
                "isPrivate": False,
                "pushedAt": "2026-12-01T12:00:00Z",
                "owner": {"login": "Yodeesy"},
            },
            "contributions": {"nodes": [{"occurredAt": "2026-12-01T12:00:00Z"}]},
        },
    ]

    latest = gc.select_latest_commit_repo(contributions, "Yodeesy", now)
    self.assertIsNotNone(latest)
    assert latest is not None
    self.assertEqual(latest.name, "AgenticFin/open-rl-bench")
    self.assertEqual(latest.updated_label, "2d ago")

  def test_select_latest_commit_repo_omits_owner_prefix_for_own_repo(
      self,
  ) -> None:
    """Owned repositories display concise repo name without username prefix."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    contributions = [
        {
            "repository": {
                "name": "Yodeesy.github.io",
                "nameWithOwner": "Yodeesy/Yodeesy.github.io",
                "isPrivate": False,
                "pushedAt": "2026-12-12T10:00:00Z",
                "owner": {"login": "Yodeesy"},
            },
            "contributions": {"nodes": [{"occurredAt": "2026-12-12T10:00:00Z"}]},
        },
    ]
    latest = gc.select_latest_commit_repo(contributions, "Yodeesy", now)
    self.assertIsNotNone(latest)
    assert latest is not None
    self.assertEqual(latest.name, "Yodeesy.github.io")
    self.assertEqual(latest.updated_label, "1d ago")

  def test_select_latest_owned_repo_fallback_excludes_profile_repo(self) -> None:
    """Owned-repo fallback skips <username> and returns the newest project."""
    now = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)
    repos = [
        {"name": "Yodeesy", "pushedAt": "2026-12-13T00:00:00Z"},
        {"name": "Yodeesy.github.io", "pushedAt": "2026-12-01T12:00:00Z"},
    ]
    latest = gc.select_latest_owned_repo(repos, "Yodeesy", now)
    self.assertIsNotNone(latest)
    assert latest is not None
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
    short = "AgenticFin/open-rl-bench"
    self.assertEqual(gc.truncate_repo_name(short), short)
    long_name = "organization-name/federated-reinforcement-learning-benchmark"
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

  def test_parse_graphql_telemetry_prefers_commit_contributions_repo(
      self,
  ) -> None:
    """GraphQL parsing prefers the newest committed external repo over owned."""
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
                    },
                    "commitContributionsByRepository": [
                        {
                            "repository": {
                                "name": "Yquoter",
                                "nameWithOwner": "Yquoter/Yquoter",
                                "isPrivate": False,
                                "pushedAt": "2026-12-12T08:00:00Z",
                                "owner": {"login": "Yquoter"},
                            },
                            "contributions": {
                                "nodes": [{"occurredAt": "2026-12-12T08:00:00Z"}]
                            },
                        },
                    ],
                },
                "repositories": {
                    "nodes": [
                        {
                            "name": "Yodeesy.github.io",
                            "pushedAt": "2026-12-01T00:00:00Z",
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
    self.assertEqual(telemetry.latest_repo.name, "Yquoter/Yquoter")
    self.assertEqual(telemetry.latest_repo.updated_label, "1d ago")
    self.assertEqual(telemetry.top_languages[0].name, "Python")

  def test_barcode_is_deterministic(self) -> None:
    """Decorative barcode output stays stable across repeated generations."""
    first = gc.build_barcode_svg("yodeesy", "#4B4A52")
    second = gc.build_barcode_svg("yodeesy", "#4B4A52")
    self.assertEqual(first, second)
    self.assertIn("<rect", first)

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
      self.assertIn("LAST COMMIT", svg_text)
      self.assertIn("Yodeesy.github.io", svg_text)

  def test_render_svg_handles_all_zero_commits(self) -> None:
    """Zero-commit series renders valid XML without peak marker errors."""
    telemetry = gc.ProfileTelemetry(
        username="Yodeesy",
        commits_last_30_days=tuple([0] * 30),
        yearly_commits=0,
        current_streak_days=0,
        uptime_days=10,
        top_languages=(),
        latest_repo=gc.LatestRepo(name="n/a", updated_label="-"),
        synced_date_utc="2026-12-13",
    )
    for palette in (gc.DARK_PALETTE, gc.LIGHT_PALETTE):
      ET.fromstring(gc.render_svg(telemetry, palette))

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
