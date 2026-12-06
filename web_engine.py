"""Browser adapter and validated state machine for the supplied DraftManager.
No third party Python packages. The supplied scorer and secrets lottery are retained.
"""
import copy
import hashlib
import json
import os
from draft_manager import DraftManager, TEAMS, AI_TEAMS, BATTER_POSITIONS, PITCHER_ROLES, declared_eligible
from management import ManagementMixin, fingerprint, validate_catalog, PoolShortage

DB = 'allstar_2026_improved_database_v3.json'


class WebDraft(ManagementMixin, DraftManager):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.base_database = copy.deepcopy(self.db)
        self.refresh_database()
        self.pressure = {}

    def init_new_draft(self):
        super().init_new_draft()
        self.state['external_verified'] = {}
        self.state['position_changes'] = []
        self.state['lineups'] = {}
        self.state['pitcher_plan'] = {'先発':6,'中継ぎ':5,'抑え':1}
        if hasattr(self, 'remaining'):
            self.remaining = {n: p for n, p in self.players_by_name.items() if self.is_available(n)}

    def is_available(self, player_name):
        return super().is_available(player_name) and not self.players_by_name.get(player_name,{}).get('disabled',False)

    def reset_progress(self,database=None):
        """Clear only draft progress, even when no complete strict roster exists."""
        if database is not None:
            from save_migration import migrate_aptitudes
            self.db=migrate_aptitudes(validate_catalog(database,self.base_database),self.base_database)
        self.init_new_draft()
        self.refresh_database()

    def prepare_for_ui(self):
        try:
            self.prepare()
            return None
        except PoolShortage as exc:
            return str(exc)

    def candidate_summary(self):
        from draft_manager import pitcher_aptitude
        summary={}
        for role,target in [('先発',6),('中継ぎ',5),('抑え',1)]:
            pool=[p for p in self.db['players'] if not p.get('disabled') and p['name'] not in self.excluded]
            eligible=[p for p in pool if any(declared_eligible(v,role) for v in p['versions'] if v['評価']['種別']=='投手')]
            summary[role]={'registered_people':len(eligible),'available_people':sum(p['name'] not in self.state['acquired'] for p in eligible),
               'eligible_versions':sum(declared_eligible(v,role) for p in pool for v in p['versions'] if v['評価']['種別']=='投手'),
               'unknown_versions':sum(pitcher_aptitude(v,role)=='未確認' for p in pool for v in p['versions'] if v['評価']['種別']=='投手'),
               'remaining_slots':sum(max(0,target-len(self.state['rosters'][t][role])) for t in TEAMS)}
        return summary

    def pitcher_roles(self, team):
        r=self.state['rosters'][team];count=self.team_counts(team)[1]
        if count>=12:return []
        target={'先発':6,'中継ぎ':5,'抑え':1}
        deficits={s:max(0,n-len(r[s])) for s,n in target.items()}
        allowed=[]
        for s in PITCHER_ROLES:
            if s=='先発' and len(r[s])>=6:continue
            after=sum(max(0,n-len(r[k])-(k==s)) for k,n in target.items())
            if after<=11-count:allowed.append(s)
        # Existing saves / explicit manual changes can violate the base plan. Fill what remains.
        if not allowed:
            allowed=[s for s in PITCHER_ROLES if deficits[s]==max(deficits.values()) and (s!='先発' or len(r[s])<6)]
        return allowed

    def active_teams(self):
        if self.state['completed']:
            return []
        return [t for t in TEAMS if self.team_counts(t)[2] < self.state['round']]

    def validate_pick(self, team, player_name, kind=None, slot=None):
        if team not in TEAMS:
            return False, '球団が不正です。'
        if player_name in self.players_by_name:
            p = self.players_by_name[player_name]
            if p.get('disabled'):
                return False, 'この選手は指名対象から除外されています。'
            if p.get('eligibility') not in ('現役', '2021以降引退', '指定OB'):
                return False, '資格未確認です。'
            if p.get('eligibility') == '指定OB' and player_name not in self.allowlist:
                return False, '指定OB許可リスト外です。'
            actual = self.player_kind[player_name]
            if kind and kind != actual:
                return False, '選手の野手／投手区分と一致しません。'
            kind = actual
            if actual=='投手' and slot in PITCHER_ROLES and slot not in self.pitcher_roles(team):
                ok,payload,_=self.verify_and_reveal_commit()
                frozen=payload.get('picks',{}).get(team,{}) if ok else {}
                if frozen.get('player')!=player_name or frozen.get('slot')!=slot:
                    return False, '先発6・中継ぎ5・抑え1を埋めるため、別の投手役割を選んでください。'
            if slot is not None:
                if slot not in p['用途別最高版']:
                    return False, 'この選手の登録可能な配置ではありません。'
                if kind == '野手' and self.state['rosters'][team]['野手'].get(slot):
                    return False, 'その守備位置は埋まっています。別の配置を選んでください。'
        else:
            verified = self.state.get('external_verified', {}).get(player_name)
            if not verified or verified['kind'] != kind:
                return False, '登録外選手は収録・日本人資格・種別の確認記録が必要です。'
            if slot != kind + '未配置':
                return False, '能力未取得の登録外選手は未配置で登録します。'
        return super().validate_pick(team, player_name, kind, slot)

    def normalize_pick(self, team, pk):
        pk = copy.deepcopy(pk)
        name = pk['player']
        if name in self.players_by_name:
            p = self.players_by_name[name]
            kind = self.player_kind[name]
            if pk.get('kind') not in (None, kind):
                raise ValueError('野手／投手区分が一致しません。')
            pk['kind'] = kind
            options = [s for s in p['用途別最高版'] if self.validate_pick(team, name, kind, s)[0]]
            if not options:
                raise ValueError('この選手を入れられる枠がありません。')
            slot = pk.get('slot') or max(options, key=lambda s: p['用途別最高版'][s]['点'])
            version = pk.get('version') or p['用途別最高版'].get(slot, {}).get('版')
            v = next((v for v in p['versions'] if v['version'] == version), None)
            if not declared_eligible(v, slot):
                raise ValueError('この版では指名できません。投手は選んだ役割の本適性のみ可。小適性・適性なし・未確認は対象外です。')
            pk.update(slot=slot, version=version)
        else:
            pk.setdefault('slot', str(pk.get('kind')) + '未配置')
            pk.setdefault('version', '製品版（登録外・能力未取得）')
        ok, msg = self.validate_pick(team, name, pk.get('kind'), pk.get('slot'))
        if not ok:
            raise ValueError(msg)
        return pk

    def register_external(self, name, kind, source, eligibility):
        name = name.strip()
        if not name or len(name) > 80 or name in self.excluded or name in self.players_by_name:
            raise ValueError('名前が空、既存選手、または除外選手です。')
        if kind not in ('野手', '投手') or eligibility not in ('日本人現役', '2021年以降引退の日本人', '指定OB'):
            raise ValueError('資格・種別を確認してください。')
        if eligibility == '指定OB' and name not in self.allowlist:
            raise ValueError('指定OB許可リスト外です。')
        if not source.startswith(('https://', 'http://')):
            raise ValueError('本人の本作収録・資格を確認した資料URLを入力してください。')
        self.state.setdefault('external_verified', {})[name] = dict(kind=kind, source=source, eligibility=eligibility)
        self.save_state()

    def decide_ai_picks(self, teams_to_pick=None):
        # Only public, already acquired information is used. No current pick lookahead.
        from valuation import group
        self.pressure = {}
        for pos in BATTER_POSITIONS+PITCHER_ROLES:
            if pos in PITCHER_ROLES:
                targets={'先発':6,'中継ぎ':5,'抑え':1}
                demand=sum(max(0,targets[pos]-len(self.state['rosters'][t][pos])) for t in TEAMS)
            else:demand=sum(sum(group(s)==group(pos) for s in self.missing_batter_positions(t)) for t in TEAMS)
            pts=sorted([p['用途別最高版'][pos]['点'] for p in self.remaining.values() if pos in p['用途別最高版']],reverse=True)
            gap=pts[0]-pts[min(demand,len(pts)-1)] if pts and demand else 0
            self.pressure[pos]=min(3.0,max(0.0,gap*.15))
        return super().decide_ai_picks(teams_to_pick)

    def _candidate_score_for_team(self, team, p, rng):
        if self.player_kind[p['name']]=='投手':
            p=dict(p,用途別最高版={s:u for s,u in p['用途別最高版'].items() if s in self.pitcher_roles(team)})
        c = super()._candidate_score_for_team(team, p, rng)
        if c:
            c['score'] += self.pressure.get(c['slot'], 0)
        return c

    def _assign_player(self, *args, **kwargs):
        result = super()._assign_player(*args, **kwargs)
        a=self.state['acquired'][args[1]]
        a['draft_slot']=a['slot']
        # Preserve source versions, not redundant recomputable score explanations.
        player=self.players_by_name.get(args[1])
        a['player_snapshot']=copy.deepcopy({k:v for k,v in player.items() if k!='版別評価'}) if player else None
        if hasattr(self, 'remaining'):
            self.remaining.pop(args[1], None)
        return result

    def commit_ai_picks(self, ai_picks, round_num=None, attempt=None):
        if self.state.get('pending_commit_hash'):
            raise ValueError('公開済みの事前固定を上書きできません。')
        if set(ai_picks) != set(self.active_teams()) - {'自分'}:
            raise ValueError('指名に参加する球団が一致しません。')
        if round_num not in (None, self.state['round']) or attempt not in (None, self.state['attempt']):
            raise ValueError('巡・試行が一致しません。')
        for t, pk in ai_picks.items():
            self.normalize_pick(t, pk)
        return super().commit_ai_picks(ai_picks, round_num, attempt)

    def resolve_attempt(self, human_pick=None, expected_hash=None):
        ok, payload, raw = self.verify_and_reveal_commit(expected_hash)
        if not ok:
            raise ValueError(raw)
        if expected_hash != self.state['pending_commit_hash']:
            raise ValueError('画面のハッシュが現在の事前固定と一致しません。')
        if payload['round'] != self.state['round'] or payload['attempt'] != self.state['attempt']:
            raise ValueError('古い事前固定は再利用できません。')
        active = self.active_teams()
        if ('自分' in active) != (human_pick is not None) or set(payload['picks']) != set(active) - {'自分'}:
            raise ValueError('当該試行の参加球団が一致しません。')
        if human_pick is not None:
            human_pick = self.normalize_pick('自分', human_pick)
        for t, pk in payload['picks'].items():
            self.normalize_pick(t, pk)
        result = super().resolve_attempt(human_pick, expected_hash)
        self.state['history'][-1]['raw_commit_json'] = raw
        self.save_state()
        return result

    def prepare(self):
        # On reload keep the published commitment byte-for-byte, including empty AI picks.
        if self.pending_aptitude_issues():
            return
        if not self.state['completed']:self.ensure_pool()
        while not self.state['completed']:
            active = self.active_teams()
            if not self.state['pending_commit_hash']:
                self.commit_ai_picks(self.decide_ai_picks([t for t in active if t != '自分']))
            if '自分' in active:
                break
            self.resolve_attempt(expected_hash=self.state['pending_commit_hash'])

    def pending_aptitude_issues(self):
        """Old commitments remain readable but cannot resolve an ineligible nomination."""
        if not self.state.get('pending_commit_hash'):
            return []
        ok, payload, _ = self.verify_and_reveal_commit()
        if not ok:
            return []  # audit still rejects corrupt commitments
        issues=[]
        for team, pk in payload.get('picks', {}).items():
            p=self.players_by_name.get(pk.get('player'))
            if p:
                v=next((v for v in p['versions'] if v['version']==pk.get('version')),None)
                if not declared_eligible(v,pk.get('slot')):
                    issues.append({'team':team,'player':pk.get('player'),'version':pk.get('version'),'slot':pk.get('slot')})
        return issues

    def bundle(self):
        raw = open(self.commit_path, encoding='utf8').read() if os.path.exists(self.commit_path) else None
        return dict(schema=2, database_sha256=fingerprint(self.db),database=self.db,state=self.state, secret=raw)

    def restore(self, bundle):
        schema=bundle.get('schema')
        if schema not in (1,2):
            raise ValueError('保存形式またはDBが異なります。')
        if schema==1 and bundle.get('database_sha256')!=hashlib.sha256(open(self.db_path,'rb').read()).hexdigest():
            raise ValueError('旧保存データのDBが異なります。')
        if schema==2 and fingerprint(bundle.get('database'))!=bundle.get('database_sha256'):
            raise ValueError('保存DBのハッシュが一致しません。')
        newdb=validate_catalog(bundle['database'],self.base_database) if schema==2 else copy.deepcopy(self.base_database)
        from save_migration import migrate_aptitudes
        migrate_aptitudes(newdb,self.base_database)
        old = copy.deepcopy(self.bundle())
        try:
            self.db=newdb
            self.state = copy.deepcopy(bundle['state'])
            for n,a in self.state['acquired'].items():
                a.setdefault('draft_slot',a['slot'])
                a.setdefault('player_snapshot',copy.deepcopy(next((p for p in self.db['players'] if p['name']==n),None)))
            self.state.setdefault('position_changes',[])
            self.state.setdefault('lineups',{})
            self.state.setdefault('pitcher_plan',{'先発':6,'中継ぎ':5,'抑え':1})
            self.refresh_database()
            secret = bundle.get('secret')
            if secret is not None:
                with open(self.commit_path, 'w', encoding='utf8') as f:
                    f.write(secret)
            elif os.path.exists(self.commit_path):
                os.remove(self.commit_path)
            self.audit()
            self.remaining = {n:p for n,p in self.players_by_name.items() if self.is_available(n)}
            self.save_state()
        except Exception as exc:
            self.db=old['database']
            self.state = old['state']
            self.refresh_database()
            if old['secret'] is not None:
                with open(self.commit_path, 'w', encoding='utf8') as f:
                    f.write(old['secret'])
            elif os.path.exists(self.commit_path):
                os.remove(self.commit_path)
            raise ValueError('保存データを復元できません: ' + str(exc)) from exc

    def audit(self):
        s = self.state
        assert set(s['rosters']) == set(TEAMS)
        assert 1 <= s['round'] <= 21 and 1 <= s['attempt'] <= 6
        seen = []
        for t in TEAMS:
            b,p,total = self.team_counts(t)
            assert b <= 9 and p <= 12 and self.starter_count(t) <= 6
            assert total in (s['round']-1, s['round'])
            if s['completed']:
                assert (b,p,total) == (9,12,21)
            roster = s['rosters'][t]
            for slot in BATTER_POSITIONS + PITCHER_ROLES + ['野手未配置','投手未配置']:
                ns = [roster['野手'][slot]] if slot in BATTER_POSITIONS else roster[slot]
                for n in filter(None, ns):
                    seen.append(n)
                    a = s['acquired'][n]
                    assert a['team'] == t and a['slot'] == slot and n not in self.excluded
                    if n in self.players_by_name:
                        assert a['kind'] == self.player_kind[n]
                        v = next(v for v in self.players_by_name[n]['versions'] if v['version']==a['version'])
                        assert slot in (BATTER_POSITIONS+['野手未配置'] if a['kind']=='野手' else PITCHER_ROLES+['投手未配置'])
                    else:
                        assert n in s['external_verified'] and slot in (BATTER_POSITIONS+['野手未配置'] if a['kind']=='野手' else PITCHER_ROLES+['投手未配置'])
        assert len(seen) == len(set(seen)) and set(seen) == set(s['acquired'])
        won = {}
        expected_round, expected_attempt = 1, 1
        round_done = set()
        for h in s['history']:
            assert (h['round'], h['attempt']) == (expected_round, expected_attempt)
            raw = h['raw_commit_json']
            assert hashlib.sha256(raw.encode()).hexdigest() == h['commit_hash']
            pay = json.loads(raw)
            assert pay['round'] == h['round'] and pay['attempt'] == h['attempt']
            assert pay['picks'] == {t:p for t,p in h['picks'].items() if t!='自分'}
            assert set(h['picks']) == set(TEAMS)-round_done
            groups = {}
            for t,pk in h['picks'].items():
                groups.setdefault(pk['player'], []).append(t)
            assert set(h['winners']) == set(h['picks'])-set(h['losers'])
            assert len(h['winners']) == len(groups)
            contested = {l['player']: l for l in h['lotteries']}
            assert set(contested) == {n for n,ts in groups.items() if len(ts)>1}
            for n, ts in groups.items():
                winners = [t for t,w in h['winners'].items() if w['player']==n]
                assert len(winners)==1 and winners[0] in ts
                if n in contested:
                    assert set(contested[n]['contenders'])==set(ts) and contested[n]['winner']==winners[0]
            for t,w in h['winners'].items():
                assert w['player'] not in won
                pk = h['picks'][t]
                assert all(w[k]==pk[k] for k in ('player','version','slot'))
                a = s['acquired'][w['player']]
                assert a['round']==h['round'] and a['version']==w['version'] and a.get('draft_slot',a['slot'])==w['slot']
                won[w['player']] = t
            round_done.update(h['winners'])
            if len(round_done)==6:
                expected_round+=1
                expected_attempt=1
                round_done=set()
            else:
                expected_attempt+=1
        assert s['completed'] == (expected_round==22)
        if not s['completed']:
            assert (s['round'],s['attempt']) == (expected_round,expected_attempt)
        assert won == {n:a['team'] for n,a in s['acquired'].items()}
        positions={n:a.get('draft_slot',a['slot']) for n,a in s['acquired'].items()}
        for move in s.get('position_changes',[]):
            for c in move['changes']:
                assert positions[c['player']]==c['from'] and s['acquired'][c['player']]['team']==move['team']
                positions[c['player']]=c['to']
        assert positions=={n:a['slot'] for n,a in s['acquired'].items()}
        for t,entry in s.get('lineups',{}).items():
            assert set(entry['order'])=={n for n,a in s['acquired'].items() if a['team']==t and a['kind']=='野手'} and len(entry['order'])==9
        if s['pending_commit_hash']:
            ok, pay, _ = self.verify_and_reveal_commit()
            assert ok and pay['round']==s['round'] and pay['attempt']==s['attempt']
            assert set(pay['picks']) == set(self.active_teams())-{'自分'}
            for t,pk in pay['picks'].items():
                # Preserve historical pending bytes for explicit recovery; resolve_attempt
                # always performs strict validation. No old winner or hash is rewritten.
                if t not in {x['team'] for x in self.pending_aptitude_issues()}:
                    self.normalize_pick(t, pk)


dm = None


def _dispatch(request):
    global dm
    op = request['op']
    setup_issue=None
    if dm is None:
        dm = WebDraft()
    if op == 'init':
        if request.get('bundle'):
            dm.restore(request['bundle'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'pick':
        dm.resolve_attempt(request['pick'], request['hash'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'reset':
        dm.reset_progress(request.get('database'))
        setup_issue=dm.prepare_for_ui()
    elif op == 'database_recovery':
        # A broken draft must not prevent inspection of an independently verified DB.
        # The UI keeps the original save and only persists this preview on confirmation.
        saved=request['bundle']
        if saved.get('schema')!=2 or fingerprint(saved.get('database'))!=saved.get('database_sha256'):
            raise ValueError('保存DBの整合性を確認できないため、自動復旧・上書きしません。')
        dm.reset_progress(saved['database'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'restore':
        dm.restore(request['bundle'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'external':
        dm.register_external(**request['player'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'move':
        dm.move_player(**request['move'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'database':
        dm.edit_database(**request['edit'])
        setup_issue=dm.prepare_for_ui()
    elif op == 'lineup':
        from lineup import set_lineups
        set_lineups(dm,request.get('team'),request.get('order'))
    elif op == 'recover':
        # Explicit recovery only. The previous hash is recorded, never silently replaced.
        dm.state.setdefault('invalidated_commits', []).append(dm.state['pending_commit_hash'])
        dm.state['pending_commit_hash'] = None
        dm.state['pending_teams'] = []
        setup_issue=dm.prepare_for_ui()
    else:
        raise ValueError('未知の操作です。')
    dm.audit()
    dm.save_state()
    return json.dumps({'state':dm.state, 'bundle':dm.bundle(),'database':dm.db,
                       'aptitude_issues':dm.pending_aptitude_issues(),'setup_issue':setup_issue,'candidate_summary':dm.candidate_summary()}, ensure_ascii=False)


def dispatch(request):
    """A UI operation either succeeds as a whole or restores its preceding state."""
    previous = copy.deepcopy(dm.bundle()) if dm is not None else None
    try:
        return _dispatch(request)
    except Exception:
        if previous is not None:
            dm.db=previous['database']
            dm.state = previous['state']
            if previous['secret'] is not None:
                with open(dm.commit_path, 'w', encoding='utf8') as f:
                    f.write(previous['secret'])
            elif os.path.exists(dm.commit_path):
                os.remove(dm.commit_path)
            dm.refresh_database()
            dm.save_state()
        raise
