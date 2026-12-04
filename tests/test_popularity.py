"""Publisher popularity is bounded, optional and short-lived."""
import copy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collect_popularity import LISTS, collect_popularity, fetch_page, parse_list
from editorial_ranking import rank_candidates

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)
SPEC = LISTS["techmoran-com"]
URL = "https://techmoran.com/2026/12/04/kenya-investment/"


def markup(label="Most Popular"):
    return ('<a href="/2026/12/04/outside/">Outside</a><div class="wpb_wrapper">'
            f'<h4>{label}</h4><a href="{URL}">Headline</a><a href="{URL}">Image</a>'
            '<a href="https://other.example/2026/12/04/story/">Other publisher</a>'
            '<a href="/category/news/">News</a></div>')


class PopularityTests(unittest.TestCase):
    def test_exact_list_boundary_deduplicates_and_excludes_other_links(self):
        self.assertEqual(parse_list(markup(), SPEC), [URL])

    def test_editorial_top_stories_and_ambiguous_lists_are_rejected(self):
        for html in [markup("Top Stories"), markup() + markup(), "<h4>Most Popular</h4>"]:
            with self.assertRaises(ValueError):
                parse_list(html, SPEC)

    def test_failed_refresh_removes_old_signals_and_disabled_sources_are_not_requested(self):
        config = {"sources": [{"id": "techmoran-com", "enabled": True},
                              {"id": "dailynewsegypt-com", "enabled": False}]}
        with tempfile.TemporaryDirectory() as directory:
            fetch = Mock(return_value=markup())
            good = collect_popularity(config, Path(directory), NOW, fetch)
            self.assertIn(URL, good["articles"])
            fetch.assert_called_once_with(SPEC["url"])
            failed = collect_popularity(config, Path(directory), NOW, Mock(side_effect=ValueError("offline")))
            self.assertEqual(failed["articles"], {})
            self.assertEqual(failed["sources"][0]["status"], "unavailable")

    @patch("collect_popularity.assert_public")
    def test_robots_denial_makes_no_page_request(self, public):
        robots, opener = Mock(), Mock()
        robots.allowed.return_value = False
        with self.assertRaisesRegex(ValueError, "excludes"):
            fetch_page(SPEC["url"], robots, opener)
        opener.open.assert_not_called()

    @patch("collect_popularity.assert_public")
    def test_redirect_cannot_leave_publisher(self, public):
        robots, opener = Mock(), Mock()
        robots.allowed.return_value = True
        opener.open.side_effect = HTTPError(SPEC["url"], 302, "redirect", {"Location": "https://other.example/"}, None)
        with self.assertRaisesRegex(ValueError, "left its publisher"):
            fetch_page(SPEC["url"], robots, opener)
        self.assertEqual(opener.open.call_count, 1)

    def test_only_fresh_exact_publisher_matches_get_bonus(self):
        row = {"id": "a", "headline": "Kenya approves solar investment", "kind": "syndicated",
               "status": "published", "sourceId": "techmoran-com", "sources": [{"url": URL}],
               "publishedAt": NOW.isoformat()}
        signal = {"sourceId": "techmoran-com", "listUrl": SPEC["url"], "label": SPEC["label"], "observedAt": NOW.isoformat()}
        data = {"version": 1, "articles": {URL: signal}}
        def score(popularity):
            return rank_candidates([row], [row], {}, NOW, popularity)[1]["a"]
        self.assertEqual(score(data)["score"] - score(None)["score"], 18)
        self.assertEqual(score(data)["popularity"], signal)
        for key, value in [("observedAt", (NOW - timedelta(hours=13)).isoformat()),
                           ("observedAt", (NOW + timedelta(minutes=1)).isoformat()),
                           ("observedAt", "invalid"), ("sourceId", "other"),
                           ("listUrl", "https://other.example/"), ("label", "Top Stories")]:
            wrong = copy.deepcopy(data)
            wrong["articles"][URL][key] = value
            self.assertNotIn("popularity", score(wrong))
        for wrong in [None, [], {"version": 1, "articles": []}, {"version": 1, "articles": {URL + "other": signal}}]:
            self.assertNotIn("popularity", score(wrong))


if __name__ == "__main__":
    unittest.main()
