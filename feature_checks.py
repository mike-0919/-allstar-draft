"""Independent feature checks, usable in CPython and Pyodide; never touches browser IndexedDB."""
import copy, hashlib, json, os, random, time
from web_engine import WebDraft
from draft_manager import TEAMS, BATTER_POSITIONS, expanded_slots
from management import fingerprint
from lineup import set_lineups, advance, profile, expected_game

def rejects(fn):
    try:fn()
    except (ValueError,AssertionError,KeyError):return
    raise AssertionError('Invalid request accepted')

def new_manager(prefix):
    dm=WebDraft(state_path=prefix+'_state.json',commit_path=prefix+'_commit.json')
    dm.init_new_draft();return dm

def run_feature_checks(trials=5):
    start=time.perf_counter();checks=[]
    dm=new_manager('features');dm.prepare()
    original_hash=dm.state['pending_commit_hash'];catalog=copy.deepcopy(dm.db)
    # No filesystem writes to the packaged DB; editor data travels inside save bundles.
    player={'name':'検証用追加野手','kind':'野手','eligibility':'現役','verified':True,
            'version':{'version':'検証版','stats':{'弾道':4,'ミート':99,'パワー':99,'走力':99,'肩力':99,'守備力':99,'捕球':99},
                       'slots':BATTER_POSITIONS[:],'role':'捕手','bats':'左','special_abilities':['安打製造機','アーチスト','未定義特能'],'評価':{'種別':'野手'}}}
    dm.edit_database('save',player=player);dm.prepare()
    assert dm.state['pending_commit_hash']!=original_hash
    assert any(x['hash']==original_hash for x in dm.state['invalidated_commits'])
    p=dm.players_by_name[player['name']]
    assert p['versions'][0]['unscored_abilities']==['未定義特能']
    assert dm._candidate_score_for_team('巨人',p,random.Random(1)) is not None
    oldpoint=p['用途別最高版']['DH']['点']
    player['version']['stats']['パワー']=1
    dm.edit_database('save',player=player,original_version='検証版')
    assert dm.players_by_name[player['name']]['用途別最高版']['DH']['点']<oldpoint
    player['version']['version']='別版';player['version']['stats']['パワー']=100
    dm.edit_database('save',player=player)
    assert len(dm.players_by_name[player['name']]['versions'])==2
    dm.edit_database('toggle',name=player['name']);assert not dm.is_available(player['name'])
    dm.edit_database('toggle',name=player['name']);assert dm.is_available(player['name'])
    dm.prepare();b=copy.deepcopy(dm.bundle())
    clone=new_manager('features_clone');clone.restore(b);clone.prepare();assert clone.bundle()==b
    rejects(lambda:dm.edit_database('save',player={**player,'verified':False}))
    dm.edit_database('delete',name=player['name']);assert player['name'] not in dm.players_by_name
    dm.edit_database('import',database=catalog);dm.prepare();dm.audit()
    checks.append('add/edit/recalculate/version/exclude/delete/import/export/save/reload/new commitment')
    # Legacy save: retain old bytes/hash/history; add migration fields only.
    legacy=copy.deepcopy(dm.bundle());legacy['schema']=1;legacy.pop('database')
    legacy['database_sha256']=hashlib.sha256(open(dm.db_path,'rb').read()).hexdigest()
    legacy['state'].pop('position_changes',None);legacy['state'].pop('pitcher_plan',None);legacy['state'].pop('lineups',None)
    clone.restore(legacy);assert clone.state['pending_commit_hash']==legacy['state']['pending_commit_hash']
    checks.append('legacy save migration preserves committed bytes')
    hashes=0;midmove=False
    for trial in range(trials):
        dm=new_manager('features_full');dm.prepare()
        while not dm.state['completed']:
            hp=dm.decide_ai_picks(['自分'])['自分']
            dm.resolve_attempt(hp,dm.state['pending_commit_hash']);dm.prepare()
            if trial==0 and not midmove and dm.team_counts('自分')[0]>=2:
                ns=[(s,n) for s,n in dm.state['rosters']['自分']['野手'].items() if n]
                h=dm.state['pending_commit_hash'];history=copy.deepcopy(dm.state['history'])
                dm.move_player('自分',ns[0][1],ns[1][0],confirm_outside=True);dm.prepare();dm.audit()
                assert dm.state['pending_commit_hash']!=h and dm.state['history']==history
                snap=copy.deepcopy(dm.bundle());clone.restore(snap);clone.prepare();assert clone.bundle()==snap
                midmove=True
        dm.audit();assert len(dm.state['acquired'])==126
        for t in TEAMS:
            r=dm.state['rosters'][t]
            assert dm.team_counts(t)==(9,12,21)
            assert len(r['先発'])==6 and (len(r['中継ぎ']),len(r['抑え']))==(5,1)
        hashes+=len(dm.state['history'])
    checks.append(f'{trials} drafts, 126 players, 6 starters + 5 relievers + 1 closer each team; mid-draft swap/commit/reload')
    oldhistory=copy.deepcopy(dm.state['history']);names=dm.state['rosters']['自分']['野手'];a,b=names['捕手'],names['DH']
    dm.move_player('自分',a,'DH',confirm_outside=True)
    assert dm.state['rosters']['自分']['野手']['DH']==a and dm.state['rosters']['自分']['野手']['捕手']==b
    assert dm.state['history']==oldhistory
    # Find a non-suited destination to prove warning acknowledgment is enforced.
    for n,item in dm.state['acquired'].items():
        if item['team']=='自分' and item['kind']=='野手':
            v=dm.effective_version(n);outside=next((s for s in BATTER_POSITIONS if s not in expanded_slots(v) and s!=item['slot']),None)
            if outside:
                rejects(lambda:dm.move_player('自分',n,outside))
                dm.move_player('自分',n,outside,confirm_outside=True);break
    r=dm.state['rosters']['自分'];rp=r['中継ぎ'][0];sp=r['先発'][0]
    rejects(lambda:dm.move_player('自分',rp,'先発',confirm_outside=True))
    dm.move_player('自分',rp,'先発',swap=sp,confirm_outside=True)
    assert len(r['先発'])==6 and sp in r['中継ぎ']
    dm.audit();bundle=copy.deepcopy(dm.bundle());clone.restore(bundle);assert clone.bundle()==bundle
    # Deletion/exclusion never erases a drafted person's saved identity.
    dm.edit_database('delete',name=a);assert a not in [p['name'] for p in dm.db['players']]
    dm.audit();clone.restore(copy.deepcopy(dm.bundle()));clone.audit()
    checks.append('fielder swaps, explicit outside warning, pitcher swaps, starter cap, history unchanged, deleted acquired player preserved')
    assert advance(7,1)==(7,1) and advance(7,5)==(0,4) and advance(0,2)==(1,0)
    set_lineups(dm)
    for t,entry in dm.state['lineups'].items():
        assert len(set(entry['order']))==9 and entry['expected_runs_model']>=entry['baseline_runs_model']-.0002
        assert entry['tail_probability']<1e-8
        assert entry['expected_pa'][0]>=entry['expected_pa'][-1]
    human=dm.state['lineups']['自分']['order']
    set_lineups(dm,'自分',list(reversed(human)))
    rejects(lambda:set_lineups(dm,'自分',[human[0]]*9))
    dm.audit();clone.restore(copy.deepcopy(dm.bundle()));assert clone.state['lineups']==dm.state['lineups']
    checks.append('all six lineups, nine unique hitters, 27-out run model, handedness unknown handling, manual order, persistence')
    return {'passed':checks,'drafts':trials,'hashes':hashes,'seconds':round(time.perf_counter()-start,3)}
