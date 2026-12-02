"""Browser adapter and validated state machine for the supplied DraftManager.
No third party Python packages. The supplied scorer and secrets lottery are retained.
"""
import copy
import hashlib
import json
import os
from draft_manager import DraftManager, TEAMS, AI_TEAMS, BATTER_POSITIONS, PITCHER_ROLES

DB = 'allstar_2026_improved_database_v3.json'


class WebDraft(DraftManager):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.remaining = {n: p for n, p in self.players_by_name.items() if self.is_available(n)}
        self.pressure = {}

    def init_new_draft(self):
        super().init_new_draft()
        self.state['external_verified'] = {}
        if hasattr(self, 'remaining'):
            self.remaining = {n: p for n, p in self.players_by_name.items() if self.is_available(n)}

    def active_teams(self):
        if self.state['completed']:
            return []
        return [t for t in TEAMS if self.team_counts(t)[2] < self.state['round']]

    def validate_pick(self, team, player_name, kind=None, slot=None):
        if team not in TEAMS:
            return False, '球団が不正です。'
        if player_name in self.players_by_name:
            p = self.players_by_name[player_name]
            if p.get('eligibility') not in ('現役', '2021以降引退', '指定OB'):
                return False, '資格未確認です。'
            if p.get('eligibility') == '指定OB' and player_name not in self.allowlist:
                return False, '指定OB許可リスト外です。'
            actual = self.player_kind[player_name]
            if kind and kind != actual:
                return False, '選手の野手／投手区分と一致しません。'
            kind = actual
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
            if not v or slot not in v['評価']['配置別']:
                raise ValueError('版と配置の組合せが存在しません。')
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
        self.pressure = {}
        for pos in BATTER_POSITIONS:
            pts = sorted([p['用途別最高版'][pos]['点'] for p in self.remaining.values()
                          if pos in p['用途別最高版'] and self.player_kind[p['name']] == '野手'], reverse=True)
            demand = sum(pos in self.missing_batter_positions(t) for t in TEAMS)
            gap = pts[0] - pts[min(demand, len(pts)-1)] if pts else 0
            self.pressure[pos] = min(5.0, max(0.0, gap * .3))
        return super().decide_ai_picks(teams_to_pick)

    def _candidate_score_for_team(self, team, p, rng):
        c = super()._candidate_score_for_team(team, p, rng)
        if c:
            c['score'] += self.pressure.get(c['slot'], 0)
        return c

    def _assign_player(self, *args, **kwargs):
        result = super()._assign_player(*args, **kwargs)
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
        while not self.state['completed']:
            active = self.active_teams()
            if not self.state['pending_commit_hash']:
                self.commit_ai_picks(self.decide_ai_picks([t for t in active if t != '自分']))
            if '自分' in active:
                break
            self.resolve_attempt(expected_hash=self.state['pending_commit_hash'])

    def bundle(self):
        raw = open(self.commit_path, encoding='utf8').read() if os.path.exists(self.commit_path) else None
        return dict(schema=1, database_sha256=hashlib.sha256(open(self.db_path, 'rb').read()).hexdigest(),
                    state=self.state, secret=raw)

    def restore(self, bundle):
        if bundle.get('schema') != 1 or bundle.get('database_sha256') != self.bundle()['database_sha256']:
            raise ValueError('保存形式またはDBが異なります。')
        old = self.bundle()
        try:
            self.state = copy.deepcopy(bundle['state'])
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
            self.state = old['state']
            if old['secret'] is not None:
                with open(self.commit_path, 'w', encoding='utf8') as f:
                    f.write(old['secret'])
            elif os.path.exists(self.commit_path):
                os.remove(self.commit_path)
            raise ValueError('保存データを復元できません: ' + str(exc)) from exc

    def audit(self):
        s = self.state
        assert set(s['rosters']) == set(TEAMS)
        assert 1 <= s['round'] <= 22 and 1 <= s['attempt'] <= 6
        seen = []
        for t in TEAMS:
            b,p,total = self.team_counts(t)
            assert b <= 9 and p <= 13 and self.starter_count(t) <= 6
            assert total in (s['round']-1, s['round'])
            if s['completed']:
                assert (b,p,total) == (9,13,22)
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
                        assert slot in v['評価']['配置別']
                    else:
                        assert n in s['external_verified'] and slot == a['kind']+'未配置'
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
                assert a['round']==h['round'] and a['version']==w['version'] and a['slot']==w['slot']
                won[w['player']] = t
            round_done.update(h['winners'])
            if len(round_done)==6:
                expected_round+=1
                expected_attempt=1
                round_done=set()
            else:
                expected_attempt+=1
        assert s['completed'] == (expected_round==23)
        if not s['completed']:
            assert (s['round'],s['attempt']) == (expected_round,expected_attempt)
        assert won == {n:a['team'] for n,a in s['acquired'].items()}
        if s['pending_commit_hash']:
            ok, pay, _ = self.verify_and_reveal_commit()
            assert ok and pay['round']==s['round'] and pay['attempt']==s['attempt']
            assert set(pay['picks']) == set(self.active_teams())-{'自分'}
            for t,pk in pay['picks'].items():
                self.normalize_pick(t, pk)


dm = None


def _dispatch(request):
    global dm
    op = request['op']
    if dm is None:
        dm = WebDraft()
    if op == 'init':
        if request.get('bundle'):
            dm.restore(request['bundle'])
        dm.prepare()
    elif op == 'pick':
        dm.resolve_attempt(request['pick'], request['hash'])
        dm.prepare()
    elif op == 'reset':
        dm.init_new_draft()
        dm.prepare()
    elif op == 'restore':
        dm.restore(request['bundle'])
        dm.prepare()
    elif op == 'external':
        dm.register_external(**request['player'])
    elif op == 'recover':
        # Explicit recovery only. The previous hash is recorded, never silently replaced.
        dm.state.setdefault('invalidated_commits', []).append(dm.state['pending_commit_hash'])
        dm.state['pending_commit_hash'] = None
        dm.state['pending_teams'] = []
        dm.prepare()
    else:
        raise ValueError('未知の操作です。')
    dm.audit()
    return json.dumps({'state':dm.state, 'bundle':dm.bundle()}, ensure_ascii=False)


def dispatch(request):
    """A UI operation either succeeds as a whole or restores its preceding state."""
    previous = copy.deepcopy(dm.bundle()) if dm is not None else None
    try:
        return _dispatch(request)
    except Exception:
        if previous is not None:
            dm.state = previous['state']
            if previous['secret'] is not None:
                with open(dm.commit_path, 'w', encoding='utf8') as f:
                    f.write(previous['secret'])
            elif os.path.exists(dm.commit_path):
                os.remove(dm.commit_path)
            dm.remaining = {n:p for n,p in dm.players_by_name.items() if dm.is_available(n)}
            dm.save_state()
        raise
