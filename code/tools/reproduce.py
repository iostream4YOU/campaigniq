"""Recompute plans using the actual scored model-call outcomes saved with the traces."""
import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import paths
from agent.assets import AssetStore
from agent.inference import InferenceGateway, load_config
from agent.inference.base import InferenceResponse, InferenceUnavailable
from agent.inference.ollama import InferenceFailed
from agent.output import write_csv
from agent.planner import plan_case
from agent.store import EvidenceStore, load_requests


def _as_returned(task, answer):
    """The planner annotates interpret_sentences items with the exclusion it applied; drop that to get the answer
    exactly as the model returned it."""
    if task == 'interpret_sentences' and isinstance(answer, dict):
        return {**answer, 'items': [{k: v for k, v in it.items() if k != 'applied'} for it in answer.get('items', [])]}
    return answer


class RecordedGateway(InferenceGateway):
    def __init__(self, digest, index):
        super().__init__(load_config(paths.CODE_DIR / 'config/inference.production.json'))
        self.digest = digest
        self.index = index
        self.events = defaultdict(deque)
        self.key_mismatches = 0
        self.unrecorded = 0

    def identity(self, role):
        return {'digest': self.digest}

    def complete(self, role, req):
        key = self._cache_key(self.specs[role], req)
        if not self.events[req.task]:
            # The scored run did not make this call. Treat it as unavailable (the planner's fallback); the row check
            # below decides whether the case still reproduces.
            self.unrecorded += 1
            raise InferenceUnavailable('not requested in the scored run')
        event = self.events[req.task].popleft()
        entry = self.index[event['position']] if self.index is not None else key
        expected = entry['key'] if isinstance(entry,dict) else entry
        if key != expected:
            # The prompt hash can differ when an asset record was first analysed in memory during the scored run and
            # is now read back from its JSON cache. The recorded outcome is still replayed; the row check below decides.
            self.key_mismatches += 1
        if self.index is None and event['status']=='ok':
            cached = self.cache_dir/(key+'.json')
            if cached.exists():
                saved=json.loads(cached.read_text())
                if saved.get('data') != event['answer']:
                    entry = {'key':key,'original_answer':saved['data']}
            else:
                entry = {'key':key,'original_answer':_as_returned(req.task, event['answer']),
                         'source':'scored trace (prompt hash not in the local cache)'}
        self.keys[event['position']] = entry
        if event['status'] == 'model_failed':
            raise InferenceFailed(event['error'], attempts=[{}])
        if event['status'] != 'ok':
            raise InferenceUnavailable(event['error'] or 'recorded deferral')
        return InferenceResponse(text='', data=entry['original_answer'] if isinstance(entry,dict) else event['answer'], model=event['model'], from_cache=True)

    def load(self, trace, keys):
        events = [e for e in trace['inference'] if e.get('status') in
                  ('ok','model_failed','deferred_policy','deferred_no_model')]
        self.events.clear()
        self.index = keys
        self.keys = [None]*len(events)
        for i, e in enumerate(events):
            self.events[e['task']].append(dict(e, position=i))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--case')
    ap.add_argument('--index-out', type=Path, help=argparse.SUPPRESS)
    ap.add_argument('--report', type=Path, help='record cases whose replay differs instead of stopping at the first one')
    args=ap.parse_args()
    directory=paths.TRACES_DIR/'scored'
    index_file=paths.CODE_DIR/'config/recorded_request_keys.json'
    index={} if args.index_out else json.loads(index_file.read_text())
    digest='84f7ed8042fa7cdbd902f7dcb7d0370e032095047cc3244179f263b77b5bc318'
    gateway=RecordedGateway(digest,None)
    store,assets=EvidenceStore(),AssetStore()
    rows=[]
    differs={}
    path_only={}
    for req in load_requests(paths.SCORED_REQUESTS):
        cid=req['case_id']
        if args.case and args.case!=cid: continue
        trace=json.loads((directory/(cid+'.json')).read_text())
        try:
            if not args.index_out and cid not in index:
                raise ValueError('no recorded request keys for this case')
            gateway.load(trace,None if args.index_out else index[cid])
            row,_=plan_case(store,gateway,req,asset_store=assets)
            left={k:len(v) for k,v in gateway.events.items() if v}
            fields=[k for k in row if row[k]!=trace['output_row'].get(k)]
            if fields or (left and not args.report):
                raise ValueError(f'reproduction differs from scored trace (unused recorded calls {left}, fields {fields})')
            if left or gateway.unrecorded:
                path_only[cid]=f'row identical; call path differs (unused recorded calls {left}, unrecorded requests {gateway.unrecorded})'
            gateway.unrecorded=0
        except Exception as e:
            gateway.unrecorded=0
            if not args.report: raise ValueError(f'{cid}: {e}') from e
            differs[cid]=str(e)[:300]
            continue
        index[cid]=gateway.keys
        rows.append(row)
    if args.report:
        args.report.write_text(json.dumps({'rows_reproduced':len(rows),'differs':differs,'row_identical_path_differs':path_only,
                                           'prompt_hash_mismatches':gateway.key_mismatches},indent=1,sort_keys=True)+'\n')
    if not rows and not args.report:raise ValueError('No matching request')
    if args.index_out:args.index_out.write_text(json.dumps(index,sort_keys=True)+'\n')
    write_csv(rows,args.out)
    print(f'Recomputed {len(rows)} requests. No fresh inference. {gateway.key_mismatches} recorded calls replayed '
          f'by position where the prompt hash differs. SHA-256 {hashlib.sha256(args.out.read_bytes()).hexdigest()}')

if __name__=='__main__':main()
