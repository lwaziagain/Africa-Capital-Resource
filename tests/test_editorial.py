"""Offline tests: no credentials, publisher requests or paid model calls."""
import copy
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import claude_editorial as editorial


def brief():
    return {
        "id": "test-brief", "approved_for_drafting": True,
        "event_date": "2026-01-01", "checked_date": "2026-01-02",
        "category": "companies", "country": "South Africa",
        "sources": [{"id": "s1", "name": "Example organisation",
                     "title": "Test announcement", "url": "https://example.com/news",
                     "date": "2026-01-01"}],
        "facts": [
            {"id": "f1", "source_id": "s1", "text": "An organisation announced a new training programme."},
            {"id": "f2", "source_id": "s1", "text": "The programme is open to adults."},
            {"id": "f3", "source_id": "s1", "text": "Applications can be made at the organisation's office."}]}


def response_draft():
    return {"can_draft": True, "headline": "Organisation announces adult training programme",
            "paragraphs": [
                {"section": "lead", "text": "An organisation has announced a new training programme for adults, according to its announcement. The organisation outlined eligibility and application arrangements in the statement about the programme.",
                 "fact_ids": ["f1", "f2"]},
                {"section": "details", "text": "Adults can apply at the organisation's office, according to the announcement. The programme is open to adult applicants.",
                 "fact_ids": ["f2", "f3"]}], "review_notes": []}


class FakeClaude:
    def __init__(self, tokens=600, response=None, error=False):
        self.calls = []
        self.tokens, self.error = tokens, error
        self.response = response or {"stop_reason": "end_turn", "usage": {"input_tokens": 600, "output_tokens": 120},
                                     "content": [{"type": "text", "text": json.dumps(response_draft())}]}

    def request(self, path, body=None):
        self.calls.append((path, body))
        if path == "/messages/count_tokens":
            return {"input_tokens": self.tokens}
        if self.error:
            raise editorial.EditorialError("Simulated timeout; no retry.")
        return self.response


class EditorialTests(unittest.TestCase):
    def test_requires_evidence_and_explicit_approval(self):
        for change in ({"approved_for_drafting": False}, {"facts": []}, {"facts": brief()["facts"][:1]}):
            data = {**brief(), **change}
            with self.assertRaises(editorial.EditorialError):
                editorial.validate_brief(data)

    def test_missing_key_never_starts_network(self):
        with patch.object(editorial, "build_opener") as opener:
            with self.assertRaises(editorial.EditorialError):
                editorial.Claude(None)
            opener.assert_not_called()

    def test_old_word_limits_are_not_sent_to_the_writer(self):
        data = {**brief(), 'max_words': 150}
        client = FakeClaude()
        with tempfile.TemporaryDirectory() as out:
            editorial.draft_once(client, data, out)
        for _, request in client.calls:
            self.assertNotIn('max_words', json.loads(request['messages'][0]['content']))

    def test_article_length_follows_evidence_not_word_or_paragraph_count(self):
        data = response_draft()
        data['paragraphs'] += [copy.deepcopy(data['paragraphs'][1]) for _ in range(30)]
        self.assertGreater(len(' '.join(p['text'] for p in data['paragraphs']).split()), 500)
        self.assertEqual(editorial.validate_draft(data, brief()), data)
        data['paragraphs'] = [
            {'section': 'lead', 'text': 'An organisation announced adult training.', 'fact_ids': ['f1', 'f2']},
            {'section': 'details', 'text': 'Applications open at its office.', 'fact_ids': ['f3']}]
        self.assertEqual(editorial.validate_draft(data, brief()), data)
        data['paragraphs'][1]['text'] = 'Applications open at 99 offices.'
        with self.assertRaises(editorial.EditorialError):
            editorial.validate_draft(data, brief())

    def test_source_links_and_evidence_must_be_valid(self):
        for url in ("javascript:alert(1)", "https://user:password@example.com", "https://example.com?key=secret"):
            data = brief()
            data["sources"][0]["url"] = url
            with self.assertRaises(editorial.EditorialError):
                editorial.validate_brief(data)
        data = brief()
        data["facts"][0]["source_id"] = "unknown"
        with self.assertRaises(editorial.EditorialError):
            editorial.validate_brief(data)

    def test_budget_blocks_before_generation(self):
        for tokens in (9000, -1, True, None):
            client = FakeClaude(tokens=tokens)
            with tempfile.TemporaryDirectory() as out:
                with self.assertRaises(editorial.EditorialError):
                    editorial.draft_once(client, brief(), out)
                self.assertEqual([c[0] for c in client.calls], ["/messages/count_tokens"])
                self.assertFalse((Path(out) / "generation-attempt.json").exists())
        with patch.object(editorial, "BUDGET", Decimal("0.001")):
            with self.assertRaises(editorial.EditorialError):
                editorial.check_budget(600)

    def test_draft_never_gets_published_and_sources_come_from_brief(self):
        with tempfile.TemporaryDirectory() as out:
            client = FakeClaude()
            doc, md = editorial.draft_once(client, brief(), out)
            self.assertEqual(doc["status"], "draft")
            self.assertTrue(doc["ai"]["human_review_required"])
            self.assertEqual(doc["ai"]["paragraph_sections"], ["lead", "details"])
            self.assertEqual(doc["body"], [p["text"] for p in response_draft()["paragraphs"]])
            self.assertEqual(doc["sources"][0]["url"], "https://example.com/news")
            self.assertIn("Not published", md)
            self.assertEqual([c[0] for c in client.calls], ["/messages/count_tokens", "/messages"])
            self.assertEqual(client.calls[1][1]["max_tokens"], 2000)
            self.assertNotIn("tools", client.calls[1][1])
            self.assertEqual(client.calls[0][1]["system"], client.calls[1][1]["system"])
            self.assertIn("Clear business newsroom", client.calls[1][1]["system"])
            self.assertEqual(set(p.name for p in Path(out).iterdir()), {"draft.json", "draft.md", "generation-attempt.json", "response-unreviewed.json"})

    def test_timeout_or_repeat_cannot_generate_twice(self):
        with tempfile.TemporaryDirectory() as out:
            client = FakeClaude(error=True)
            with self.assertRaises(editorial.EditorialError):
                editorial.draft_once(client, brief(), out)
            with self.assertRaises(editorial.EditorialError):
                editorial.draft_once(client, brief(), out)
            self.assertEqual(sum(path == "/messages" for path, _ in client.calls), 1)
            self.assertFalse((Path(out) / "draft.json").exists())

    def test_truncated_generation_is_not_a_valid_draft(self):
        client = FakeClaude()
        client.response["stop_reason"] = "max_tokens"
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(editorial.EditorialError):
                editorial.draft_once(client, brief(), out)
            record = json.loads((Path(out) / "generation-attempt.json").read_text())
            self.assertEqual(record["output_tokens"], 120)
            self.assertFalse((Path(out) / "draft.md").exists())

    def test_untrusted_output_rejected(self):
        for change in ("bad-evidence", "new-number", "html", "new-status", "refusal"):
            data = response_draft()
            if change == "bad-evidence": data["paragraphs"][0]["fact_ids"] = ["missing"]
            if change == "new-number": data["paragraphs"][0]["text"] += " There are 99 places."
            if change == "html": data["paragraphs"][0]["text"] += " <script>alert(1)</script>"
            if change == "new-status": data["status"] = "published"
            if change == "refusal": data["can_draft"] = False
            with self.subTest(change=change), self.assertRaises(editorial.EditorialError):
                editorial.validate_draft(data, brief())

    def test_article_structure_rejects_missing_repeated_or_misordered_sections(self):
        for sections in (["details", "lead"], ["lead", "lead"],
                         ["lead", "context"], ["lead", "details", "next_steps", "context"],
                         ["lead", "details", "conclusion"], ["lead", "details", None]):
            data = response_draft()
            detail = copy.deepcopy(data["paragraphs"][1])
            data["paragraphs"] += [copy.deepcopy(detail) for _ in sections[2:]]
            for para, section in zip(data["paragraphs"], sections):
                para["section"] = section
            with self.subTest(sections=sections), self.assertRaises(editorial.EditorialError):
                editorial.validate_draft(data, brief())
        data = response_draft()
        del data["paragraphs"][0]["section"]
        with self.assertRaises(editorial.EditorialError):
            editorial.validate_draft(data, brief())

    def test_optional_sections_can_be_omitted_or_added_in_order(self):
        data = response_draft()
        self.assertEqual(editorial.validate_draft(data, brief()), data)
        data["paragraphs"].append({"section": "next_steps",
                                   "text": "Applications can be made at the organisation's office.",
                                   "fact_ids": ["f3"]})
        self.assertEqual(editorial.validate_draft(data, brief()), data)
        data["paragraphs"][2]["fact_ids"] = []
        with self.assertRaises(editorial.EditorialError):
            editorial.validate_draft(data, brief())

    def test_bad_structure_is_not_saved_or_retried(self):
        data = response_draft()
        data["paragraphs"].reverse()
        client = FakeClaude()
        client.response["content"][0]["text"] = json.dumps(data)
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(editorial.EditorialError):
                editorial.draft_once(client, brief(), out)
            self.assertFalse((Path(out) / "draft.json").exists())
            self.assertTrue((Path(out) / "generation-attempt.json").exists())
            saved = json.loads((Path(out) / "response-unreviewed.json").read_text())
            self.assertEqual(saved, client.response)
            self.assertEqual(sum(path == "/messages" for path, _ in client.calls), 1)

    def test_previous_attempt_cost_counts_towards_the_same_budget(self):
        for cost in ("0.09", "-1", "NaN", "Infinity", "invalid"):
            client = FakeClaude()
            with self.subTest(cost=cost), tempfile.TemporaryDirectory() as out:
                with self.assertRaises(editorial.EditorialError):
                    editorial.draft_once(client, {**brief(), "previous_attempt_cost_usd": cost}, out)
                self.assertFalse(any(path == "/messages" for path, _ in client.calls))
        client = FakeClaude()
        with tempfile.TemporaryDirectory() as out:
            editorial.draft_once(client, {**brief(), "previous_attempt_cost_usd": "0.01572"}, out)
            record = json.loads((Path(out) / "generation-attempt.json").read_text())
            self.assertEqual(Decimal(record["total_estimated_usage_usd"]), Decimal("0.01812"))
            self.assertNotIn("previous_attempt_cost_usd", json.loads(client.calls[0][1]["messages"][0]["content"]))

    def test_workflow_has_no_schedule_or_publish_permission(self):
        path = editorial.ROOT / ".github/workflows/claude-draft.yml"
        workflow = path.read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("default: false", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("github.run_attempt == 1", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("git push", workflow)
        self.assertNotIn("contents: write", workflow)


if __name__ == "__main__":
    unittest.main()
