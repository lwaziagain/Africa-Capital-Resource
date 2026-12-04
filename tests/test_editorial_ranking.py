"""Ranking changes priorities, never evidence requirements or spending limits."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from editorial_ranking import rank_candidates, same_event

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


def story(id, title, hours=1, source="one", country="South Africa", category="economy"):
    return {"id": id, "headline": title, "sourceId": source, "country": country,
            "category": category, "status": "published", "kind": "syndicated",
            "publishedAt": (NOW - timedelta(hours=hours)).isoformat(),
            "sources": [{"url": "https://" + source + ".example/" + id}]}


class RankingTests(unittest.TestCase):
    def rank(self, *rows, attempts=None):
        return rank_candidates(list(rows), list(rows), attempts or {}, NOW)

    def test_significant_older_development_beats_new_routine_announcement(self):
        impact = story("rates", "South Africa reserve bank cuts repo rate", hours=20)
        routine = story("office", "Company announces new office reception", hours=0)
        ordered, scores = self.rank(routine, impact)
        self.assertEqual(ordered[0]["id"], "rates")
        self.assertIn("Household or economy-wide impact", scores["rates"]["signals"])

    def test_freshness_breaks_otherwise_equal_stories(self):
        fresh = story("fresh", "Kenya approves electricity tariff changes", 1)
        old = story("old", fresh["headline"], 36)
        self.assertEqual(self.rank(old, fresh)[0][0]["id"], "fresh")

    def test_african_financing_beats_larger_foreign_project(self):
        local = story("local", "Trafigura to lend $120m for new Congo gold mine")
        overseas = story("overseas", "BHP approves $4.3bn investment in Argentine copper project")
        self.assertEqual(self.rank(overseas, local)[0][0]["id"], "local")

    def test_diversity_is_soft_not_more_important_than_impact(self):
        repeat = story("impact", "South Africa reserve bank cuts repo rate", source="one")
        routine = story("routine", "Company announces new office reception", source="two")
        attempts = {str(i): {"source_id": "one", "started_at": NOW.isoformat(),
                            "category": "economy", "country": "South Africa"} for i in range(10)}
        self.assertEqual(self.rank(routine, repeat, attempts=attempts)[0][0]["id"], "impact")
        peer = {**repeat, "id": "peer", "sourceId": "two"}
        self.assertEqual(self.rank(repeat, peer, attempts=attempts)[0][0]["id"], "peer")

    def test_cross_publisher_coverage_counts_hosts_not_repeated_posts(self):
        a = story("a", "Kenya approves electricity tariff changes for households")
        same = {**a, "id": "copy"}
        b = story("b", a["headline"], source="two")
        _, no_boost = self.rank(a, same)
        _, boosted = self.rank(a, same, b)
        self.assertNotIn("Coverage by multiple publishers", no_boost["a"]["signals"])
        self.assertEqual(boosted["a"]["signals"]["Coverage by multiple publishers"], 6)

    def test_similar_keywords_are_not_enough_for_coverage(self):
        a = story("a", "Atlas raises $5 million for solar expansion in Kenya")
        b = story("b", "Atlas raises $15 million for solar expansion in Kenya", source="two")
        self.assertFalse(same_event(a, b))
        self.assertFalse(same_event(a, {**a, "headline": "Atlas may raise $5 million for solar expansion in Kenya"}))
        self.assertFalse(same_event(a, {**a, "headline": "Nova raises $5 million for payments in Kenya"}))
        self.assertFalse(same_event(a, {**a, "headline": "Nova raises $5 million for solar expansion in Kenya"}))

    def test_forecasts_and_clickbait_do_not_get_concrete_development_bonus(self):
        a = story("a", "South Africa may cut interest rates next month")
        b = story("b", "South Africa cuts interest rates")
        hype = story("hype", "Best stocks to buy: shocking investment picks in Africa")
        _, scores = self.rank(a, b, hype)
        self.assertGreater(scores["b"]["score"], scores["a"]["score"])
        self.assertNotIn("Reported concrete development", scores["a"]["signals"])
        self.assertLess(scores["hype"]["score"], scores["b"]["score"])

    def test_currency_and_metadata_do_not_manufacture_scale_or_african_relevance(self):
        dollar = story("usd", "Atlas secures $5 million funding")
        naira = story("ngn", "Atlas secures NGN900 billion funding")
        _, scores = self.rank(dollar, naira)
        self.assertEqual(scores["usd"]["score"], scores["ngn"]["score"])
        self.assertNotIn("Explicit African relevance", scores["usd"]["signals"])

    def test_old_attempts_do_not_penalise_today_and_sort_is_deterministic(self):
        a = story("a", "Kenya approves new solar investment")
        b = {**a, "id": "b"}
        attempts = {"old": {"started_at": (NOW-timedelta(days=1)).isoformat(), "source_id": "one"}}
        ordered, scores = self.rank(b, a, attempts=attempts)
        self.assertEqual([r["id"] for r in ordered], ["a", "b"])
        self.assertNotIn("Publisher already attempted today", scores["a"]["signals"])
        self.assertEqual(scores["a"]["score"], round(sum(scores["a"]["signals"].values()), 2))


if __name__ == "__main__":
    unittest.main()
