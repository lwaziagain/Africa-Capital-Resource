import copy
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
from unittest.mock import patch

from test_editorial import FakeClaude, brief
import claude_batch as batch
import claude_editorial as editorial


def briefs():
    return [{**copy.deepcopy(brief()), 'id': 'test-%d' % i} for i in range(5)]


class BatchTests(unittest.TestCase):
    def test_aggregate_budget_rejected_before_any_paid_call(self):
        client = FakeClaude(tokens=8000)
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(editorial.EditorialError):
                batch.run_batch(client, briefs(), out)
            self.assertEqual(len(client.calls), 5)
            self.assertTrue(all(p == '/messages/count_tokens' for p, _ in client.calls))
            self.assertFalse((Path(out) / 'batch-attempt.json').exists())

    def test_all_evidence_checked_before_payment(self):
        data = briefs()
        data[4]['facts'] = []
        client = FakeClaude()
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(editorial.EditorialError):
                batch.run_batch(client, data, out)
        self.assertEqual(client.calls, [])

    def test_five_drafts_no_retries_or_publication(self):
        client = FakeClaude()
        with tempfile.TemporaryDirectory() as out:
            batch.run_batch(client, briefs(), out)
            self.assertEqual(sum(p == '/messages' for p, _ in client.calls), 5)
            self.assertEqual([p for p, _ in client.calls[:5]], ['/messages/count_tokens'] * 5)
            self.assertTrue((Path(out) / 'drafts.json').exists())
            with self.assertRaises(editorial.EditorialError):
                batch.run_batch(client, briefs(), out)
            self.assertEqual(sum(p == '/messages' for p, _ in client.calls), 5)
        self.assertEqual(editorial.MAX_OUTPUT, 2000)

    def test_timeout_consumes_attempt_and_stops_batch(self):
        client = FakeClaude(error=True)
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(editorial.EditorialError):
                batch.run_batch(client, briefs(), out)
            with self.assertRaises(editorial.EditorialError):
                batch.run_batch(client, briefs(), out)
            self.assertEqual(sum(p == '/messages' for p, _ in client.calls), 1)

    def test_resume_charges_only_remaining_story_and_includes_prior_spend(self):
        client = FakeClaude()
        data = briefs()
        completed = [b['id'] for b in data[:4]]
        with tempfile.TemporaryDirectory() as out:
            batch.run_batch(client, data, out, completed, Decimal('0.035924'))
            paid = [b for p, b in client.calls if p == '/messages']
            self.assertEqual(len(paid), 1)
            self.assertIn('test-4', paid[0]['messages'][0]['content'])
            self.assertIn('0.038324', (Path(out) / 'usage.json').read_text())
        client = FakeClaude()
        with self.assertRaises(editorial.EditorialError):
            batch.preflight(client, data, completed, Decimal('0.124'))
        self.assertTrue(all(p != '/messages' for p, _ in client.calls))

    def test_only_public_sens_query_is_allowed(self):
        data = brief()
        data['sources'][0]['url'] = 'https://dn.sharenet.co.za/v3/sens_display.php?scode=&seq=4&tdate=20261203071000'
        editorial.validate_brief(data)
        for suffix in ('&key=secret', '&token=secret', '#secret'):
            bad = copy.deepcopy(data)
            bad['sources'][0]['url'] += suffix
            with self.assertRaises(editorial.EditorialError):
                editorial.validate_brief(bad)


if __name__ == '__main__':
    unittest.main()
