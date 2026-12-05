"""Run in a separate worker; does not read/write the user's IndexedDB save."""
import copy
import hashlib
import json
import time
from web_engine import WebDraft
from draft_manager import TEAMS

def browser_check():
    started=time.perf_counter()
    report={'drafts':0,'hashes':0,'lotteries':0,'resume_checks':0,'pick_ms':[]}
    for trial in range(3):
        dm=WebDraft(state_path='check_state.json',commit_path='check_commit.json')
        dm.init_new_draft()
        dm.prepare()
        while not dm.state['completed']:
            before=time.perf_counter()
            b=copy.deepcopy(dm.bundle())
            dm.restore(b)
            dm.prepare()
            assert b==dm.bundle()
            report['resume_checks']+=1
            h=dm.state['pending_commit_hash']
            pk=dm.decide_ai_picks(['自分'])['自分']
            dm.resolve_attempt(pk,h)
            dm.prepare()
            report['pick_ms'].append(round((time.perf_counter()-before)*1000,2))
        dm.audit()
        assert len(dm.state['acquired'])==126
        assert all(dm.team_counts(t)==(9,12,21) and dm.starter_count(t)<=6 for t in TEAMS)
        for h in dm.state['history']:
            assert hashlib.sha256(h['raw_commit_json'].encode()).hexdigest()==h['commit_hash']
        report['hashes']+=len(dm.state['history'])
        report['lotteries']+=sum(len(h['lotteries']) for h in dm.state['history'])
        report['drafts']+=1
    report['elapsed_seconds']=round(time.perf_counter()-started,3)
    report['max_pick_ms']=max(report.pop('pick_ms'))
    return json.dumps(report,ensure_ascii=False)
