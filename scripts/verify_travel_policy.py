"""Verify the unified sample travel policy through a running local rule-mode API.

Uses frozen reference excerpts; saves actual responses and traces. This is a
targeted regression check, not a general RAG faithfulness benchmark.
"""
import argparse
import hashlib
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api', default='http://127.0.0.1:8000')
    parser.add_argument('--out', type=Path, default=ROOT / 'data/eval/policy_unification_20261017')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(args.api.rstrip('/') + path, data=data,
                                     headers={'Content-Type': 'application/json; charset=utf-8'})
        with http.open(req, timeout=90) as response:
            return json.load(response)

    def write(name, value):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')

    def norm(value):
        return re.sub(r'\s+', '', value)

    health = request('/health')
    assert health.get('mock') is True, 'Run with MOCK_LLM=true; real-model results are outside this protocol.'
    cases = json.loads((out / 'reference_cases.json').read_text(encoding='utf-8'))
    records = []
    for case in cases:
        payload = {'question': case['question'], 'session_id': 'policy-unification-' + case['id']}
        response = request('/api/ask', payload)
        answer = norm(response.get('answer') or '')
        docs = response.get('retrieved_docs') or []
        citations = response.get('citations') or []
        missing = [s for s in case['required_claims'] if norm(s) not in answer]
        obsolete = [s for s in case.get('forbidden_claims', []) if norm(s) in answer]
        evidence = any(norm(case['reference_excerpt']) in norm(d['content']) for d in docs)
        ids = {int(x) for x in re.findall(r'\[(\d+)\]', response.get('answer') or '')}
        citation_ids = {c['id'] for c in citations}
        citation_valid = bool(ids) and ids <= citation_ids
        quoted_sources_valid = True
        for citation in citations:
            filename = ROOT / 'data/docs' / citation['source']
            if filename.suffix.lower() in ('.md', '.txt', '.markdown'):
                quoted_sources_valid &= norm(citation.get('quote') or '') in norm(filename.read_text(encoding='utf-8-sig'))
            else:
                # PDF excerpts are verified separately against the selected policy snapshot.
                quoted_sources_valid &= norm(citation.get('quote') or '') in norm((out / 'canonical_policy.md').read_text(encoding='utf-8'))
        passed = response.get('route') == 'rag' and not missing and not obsolete and evidence and citation_valid and quoted_sources_valid
        record = {'case': case, 'request': payload, 'response': response,
                  'missing_required_claims': missing, 'obsolete_claims': obsolete,
                  'reference_evidence_retrieved': evidence, 'citation_ids_valid': citation_valid,
                  'citation_quotes_in_sources': bool(citations) and quoted_sources_valid,
                  'passed': bool(passed and citations)}
        write(case['id'] + '.json', record)
        write(case['id'] + '_trace.json', request('/api/trace/' + response['trace_id']))
        records.append(record)
        print(json.dumps({'id': case['id'], 'passed': record['passed'], 'missing': missing,
                          'obsolete': obsolete, 'answer': response.get('answer')}, ensure_ascii=False), flush=True)
    write('results.json', records)
    summary = {'scope': 'Full 10-file sample KB; targeted travel-policy rule-extractive regression only.',
               'api': args.api, 'health': health, 'total': len(records),
               'passed': sum(r['passed'] for r in records),
               'reference_sha256': hashlib.sha256((out / 'reference_cases.json').read_bytes()).hexdigest(),
               'limitations': 'Not a real-model, arbitrary-question, general conflict-resolution or multi-turn benchmark.'}
    write('summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0 if summary['passed'] == summary['total'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
