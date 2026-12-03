#!/usr/bin/env python3
"""One-off, manually approved five-draft batch. No publishing or scheduling."""
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import claude_editorial as editorial

LIMIT = Decimal('0.125')
OUTPUT_TOKENS = 1200
BRIEFS = editorial.ROOT / 'config/editorial-five-20261203.json'
OUT = editorial.ROOT / '.local/editorial-five'


def request_body(brief):
    return {'model': editorial.MODEL, 'system': editorial.SYSTEM,
            'messages': [{'role': 'user', 'content': json.dumps(brief, ensure_ascii=False)}]}


def preflight(client, briefs, completed=(), prior_spend=Decimal('0')):
    if not isinstance(briefs, list) or len(briefs) != 5:
        raise editorial.EditorialError('This one-off batch requires exactly five approved briefs.')
    clean = [editorial.validate_brief(b) for b in briefs]
    if len({b['id'] for b in clean}) != 5:
        raise editorial.EditorialError('Duplicate story in batch.')
    if not set(completed).issubset({b['id'] for b in clean}) or not Decimal('0') <= prior_spend <= LIMIT:
        raise editorial.EditorialError('Invalid batch progress record.')
    costs = []
    for b in clean:
        if b['id'] in completed:
            continue
        count = client.request('/messages/count_tokens', request_body(b)).get('input_tokens')
        if type(count) is not int or not 0 < count <= editorial.MAX_INPUT:
            raise editorial.EditorialError('Invalid or excessive input token count.')
        # Account for structured-output framing and a 25% pricing allowance.
        costs.append(editorial.estimate_cost(count + 1024, OUTPUT_TOKENS) * Decimal('1.25'))
    if prior_spend + sum(costs) > LIMIT:
        raise editorial.EditorialError('Five-draft maximum exceeds $0.125; no generation started.')
    return costs


class BoundedClient:
    def __init__(self, client, costs, out, prior_spend=Decimal('0')):
        self.client, self.costs, self.out = client, costs, Path(out)
        self.calls = 0
        self.actual = prior_spend

    def request(self, path, body=None):
        if path != '/messages':
            return self.client.request(path, body)
        if self.calls >= len(self.costs) or body.get('max_tokens') != OUTPUT_TOKENS:
            raise editorial.EditorialError('Batch call or output limit reached.')
        if self.actual + sum(self.costs[self.calls:]) > LIMIT:
            raise editorial.EditorialError('Remaining batch would exceed the approved limit.')
        self.calls += 1  # Reserve the attempt before calling; never retry errors.
        response = self.client.request(path, body)
        editorial.write_json(self.out / ('response-%d.json' % self.calls), response)
        usage = response.get('usage', {})
        cost = editorial.estimate_cost(usage.get('input_tokens'), usage.get('output_tokens'))
        self.actual += cost
        editorial.write_json(self.out / 'usage.json', {
            'model': editorial.MODEL, 'attempted_calls': self.calls,
            'estimated_usage_usd': str(self.actual), 'approved_limit_usd': str(LIMIT),
            'pricing_reference': editorial.PRICING_URL})
        return response


def run_batch(client, briefs, out, completed=(), prior_spend=Decimal('0')):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    marker = out / 'batch-attempt.json'
    if marker.exists():
        raise editorial.EditorialError('Batch already attempted here; refusing duplicate charges.')
    costs = preflight(client, briefs, completed, prior_spend)
    with marker.open('x', encoding='utf-8') as f:
        json.dump({'started_at': editorial.utc_now(), 'maximum_estimated_usd': str(prior_spend + sum(costs)),
                   'approved_limit_usd': str(LIMIT), 'story_ids': [b['id'] for b in briefs]}, f)
    bounded = BoundedClient(client, costs, out, prior_spend)
    original_output = editorial.MAX_OUTPUT
    documents, summaries = [], []
    try:
        editorial.MAX_OUTPUT = OUTPUT_TOKENS
        for b in briefs:
            if b['id'] in completed:
                continue
            doc, md = editorial.draft_once(bounded, b, out / b['id'])
            documents.append(doc)
            summaries.append(md)
    finally:
        editorial.MAX_OUTPUT = original_output
    editorial.write_json(out / 'drafts.json', documents)
    summary = '# ACS batch review\n\nEstimated total API usage including previous attempts: $' + str(bounded.actual) + '\n\n'
    summary += '\n\n'.join(summaries)
    (out / 'review.md').write_text(summary, encoding='utf-8')
    return summary


def main():
    try:
        if os.environ.get('ACS_GENERATE_FIVE') != 'true':
            raise editorial.EditorialError('Explicit five-draft approval is required.')
        briefs = json.loads(BRIEFS.read_text(encoding='utf-8'))
        published = json.loads((editorial.ROOT / 'data/articles.json').read_text(encoding='utf-8'))
        if any(a.get('id') in {'ai-' + b['id'] for b in briefs} for a in published):
            raise editorial.EditorialError('This batch already has published articles; no repeat generation.')
        client = editorial.Claude(os.environ.get('ANTHROPIC_API_KEY'))
        client.verify()
        progress_file = editorial.ROOT / 'config/editorial-five-progress.json'
        progress = json.loads(progress_file.read_text()) if progress_file.exists() else {}
        summary = run_batch(client, briefs, OUT, progress.get('completed_ids', []),
                            Decimal(progress.get('estimated_usage_usd', '0')))
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            Path(os.environ['GITHUB_STEP_SUMMARY']).write_text(summary, encoding='utf-8')
        print('Remaining unpublished drafts saved. Previous attempts were not repeated. No website changes.')
    except Exception as exc:
        print(str(exc) if isinstance(exc, editorial.EditorialError) else
              'Batch stopped. Review saved response and usage records; no automatic retry.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
