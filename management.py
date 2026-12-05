"""Local database editing and roster management; standard library only."""
import copy, hashlib, json, math, re
from draft_manager import TEAMS, BATTER_POSITIONS as BAT, PITCHER_ROLES as PIT, declared_eligible, expanded_slots, OUTFIELD, PITCH_LEVELS, pitcher_aptitude, aptitude_adjustment, position_rating

def validate_pitcher_levels(v):
    levels=v.get('pitcher_aptitudes',{})
    if not isinstance(levels,dict) or any(s not in PIT or level not in (*PITCH_LEVELS,None) for s,level in levels.items()):
        raise ValueError('投手適性は適性なし・小適性・本適性（不明はnull）で設定してください。')
    for s,level in levels.items():
        if level is not None and ((level!='適性なし') != (s in v.get('slots',[]))):
            raise ValueError('投手の適性段階と登録適性が一致していません。')

BAT_STATS = {'弾道':(1,4),'ミート':(0,100),'パワー':(0,100),'走力':(0,100),'肩力':(0,100),'守備力':(0,100),'捕球':(0,100)}
PIT_STATS = {'球速':(80,175),'コントロール':(0,100),'スタミナ':(0,100),'総変化量':(0,42)}
HIT_AB = {'アベレージヒッター':3,'安打製造機':5,'パワーヒッター':3,'アーチスト':5,'広角打法':2,'広角砲':4,'威圧感':3,'選球眼':1.5,'粘り打ち':1,'初球○':.7,'固め打ち':.6,'チャンスA':2,'チャンスB':1,'チャンスE':-1,'チャンスF':-2,'三振':-2,'扇風機':-4,'併殺':-1,'対左投手A':1.5,'対左投手B':.8,'対左投手F':-1,'ゴジラ':5,'SHO-TIME':5,'インコースヒッター':1,'アウトコースヒッター':1,'悪球打ち':.5,'満塁男':.5,'サヨナラ男':.3}
DEF_AB = {'守備職人':2,'魔術師':4,'送球A':1.5,'送球B':.7,'送球F':-1.5,'レーザービーム':1,'高速レーザー':2}
CATCH_AB = {'キャッチャーA':4,'キャッチャーB':2,'キャッチャーF':-3,'球界の頭脳':6,'ID野球の申し子':6}
PITCH_AB = {'ノビA':3,'ノビB':1.5,'ノビF':-2,'キレ○':2,'驚異の切れ味':4,'奪三振':2,'ドクターK':4,'対ピンチA':2,'対ピンチB':1,'対ピンチF':-2,'打たれ強さA':1,'打たれ強さF':-1,'重い球':1,'怪物球威':3,'球持ち○':1,'低め○':1,'精密機械':3,'逃げ球':1,'一発':-3,'四球':-2,'乱調':-2,'寸前':-1,'スロースターター':-1,'威圧感':3,'球速安定':1,'大魔神':5,'火の玉ストレート':5,'神の子':4,'負けないエース':4,'対左打者A':1,'対左打者F':-1}
KNOWN = set(HIT_AB)|set(DEF_AB)|set(CATCH_AB)|set(PITCH_AB)|{'回復A','回復B','回復C','回復D','回復E','回復F','回復G','強振多用','ミート多用','慎重打法','積極打法','盗塁A','盗塁B','走塁A','走塁B'}

def canonical(obj):
    # JavaScript JSON round trips turn e.g. 50.0 into 50. Hash their numeric value consistently.
    def stable(x):
        if isinstance(x,float) and math.isfinite(x) and x.is_integer():return int(x)
        if isinstance(x,dict):return {k:stable(v) for k,v in x.items()}
        if isinstance(x,list):return [stable(v) for v in x]
        return x
    return json.dumps(stable(obj),ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)

def fingerprint(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()

def number(value, low, high, label):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
        raise ValueError(f'{label} は {low}～{high} の数値にしてください。')
    return float(value)

def validate_partial_saved_version(v,kind,original):
    """Restore known incomplete legacy records without inventing stats or rescoring.

    A corrected aptitude baseline must not make an otherwise valid old edited save
    unreadable. Only fields already missing in that known base version may be absent.
    New/edited database imports still use the regular recalculation path.
    """
    if not isinstance(v.get('version'),str) or not 1<=len(v['version'].strip())<=120:raise ValueError('収録版名が不正です。')
    for k,limits in (BAT_STATS if kind=='野手' else PIT_STATS).items():
        value=v.get('stats',{}).get(k)
        if value is None and original.get('stats',{}).get(k) is None:continue
        number(value,*limits,k)
    slots=v.get('slots');allowed=BAT+['外野手'] if kind=='野手' else PIT
    if not isinstance(slots,list) or not slots or any(s not in allowed for s in slots):raise ValueError('保存された適性が不正です。')
    abilities=v.get('special_abilities',[])
    if not isinstance(abilities,list) or len(abilities)>100 or any(not isinstance(a,str) or len(a)>80 for a in abilities):raise ValueError('特殊能力が不正です。')
    if v.get('bats','不明') not in ('右','左','両','不明'):raise ValueError('打席が不正です。')
    return copy.deepcopy(v)

def evaluate_version(v,kind):
    """Explicit editable heuristic, not a calibrated game simulator or hidden original formula."""
    v=copy.deepcopy(v)
    if not isinstance(v.get('version'),str) or not 1<=len(v['version'].strip())<=120:
        raise ValueError('収録版名は1～120文字で入力してください。')
    v['version']=v['version'].strip().replace('\u00a0',' ')
    stats=v.get('stats',{})
    ranges=BAT_STATS if kind=='野手' else PIT_STATS
    s={k:number(stats.get(k),*limits,k) for k,limits in ranges.items()}
    abilities=v.get('special_abilities',[])
    if not isinstance(abilities,list) or len(abilities)>100 or any(not isinstance(a,str) or len(a)>80 for a in abilities):
        raise ValueError('特殊能力は100個以内の文字列一覧にしてください。')
    abilities=list(dict.fromkeys(a.strip().replace('◯','○') for a in abilities if a.strip()))
    v['special_abilities']=abilities
    slots=v.get('slots',[])
    if not isinstance(slots,list) or not slots or any(x not in (BAT+['外野手'] if kind=='野手' else PIT) for x in slots):
        raise ValueError('種別に合ったポジション適性を1つ以上設定してください。')
    if kind=='投手':validate_pitcher_levels(v)
    if kind=='野手' and any(s in OUTFIELD for s in slots):
        slots=[s for s in slots if s not in OUTFIELD]+(['外野手'] if '外野手' not in slots else [])
    if v.get('role') in OUTFIELD:v['role']='外野手'
    v['slots']=list(dict.fromkeys(slots))
    if kind=='野手' and 'DH' not in v['slots']:v['slots'].append('DH')
    v['role']=v.get('role') if v.get('role') in v['slots'] else v['slots'][0]
    if v.get('bats','不明') not in ('右','左','両','不明'):raise ValueError('打席は右・左・両・不明から選択してください。')
    v['bats']=v.get('bats','不明')
    bonus=lambda table,lo=-8,hi=10:max(lo,min(hi,sum(table.get(a,0) for a in abilities)))
    positions={}
    if kind=='野手':
        hit=.56*s['ミート']+.44*s['パワー']
        power=.83*s['パワー']+.17*25*s['弾道']
        offense=.72*hit+.28*power+bonus(HIT_AB)
        defense=.52*s['守備力']+.25*s['肩力']+.23*s['捕球']+bonus(DEF_AB)
        dw=dict(zip(BAT,[.40,.12,.31,.22,.37,.17,.32,.22,0]))
        for slot in expanded_slots(v):
            sub=0 if slot==v['role'] or (slot in OUTFIELD and v['role']=='外野手') else 5
            point=(1-dw[slot]-.06)*offense+dw[slot]*(defense-sub)+.06*s['走力']
            if slot=='捕手':point+=bonus(CATCH_AB)
            positions[slot]={'点':round(point,2),'適性':'ユーザー設定'}
    else:
        # Imported textual pitch descriptions may contain the original per-pitch amounts.
        amounts=[int(n) for n in re.findall(r'\d+',str(stats.get('球種と変化量','')))]
        types=number(stats.get('球種数',len(amounts) or 3),1,8,'球種数')
        maximum=number(stats.get('最大変化量',max(amounts,default=min(7,s['総変化量']))),0,7,'最大変化量')
        speed=max(0,min(100,(s['球速']-125)*2.5))
        for slot,weights in zip(PIT,[(.19,.30,.22,.29),(.22,.35,.30,.13),(.32,.37,.30,.01)]):
            breaking=min(100,35+4*s['総変化量']+(1.5*max(0,min(3,types-2)) if slot=='先発' else 3*max(0,maximum-4)))
            point=sum(x*w for x,w in zip([speed,s['コントロール'],breaking,s['スタミナ']],weights))+bonus(PITCH_AB)
            outside=slot not in v['slots']
            positions[slot]={'点':round(point-(4 if outside else 0),2),'適性':'適性外・未掲載' if outside else 'ユーザー設定'}
        v['stats'].update(球種数=types,最大変化量=maximum)
    v['評価']={'種別':kind,'配置別':positions,'確度':'編集評価v1・実機未較正'}
    if kind=='投手' and isinstance(v.get('batting'),dict) and all(v['batting'].get(k) is not None for k in BAT_STATS):
        batting=evaluate_version({'version':v['version'],'stats':v['batting'],'slots':['DH'],'role':'DH','special_abilities':abilities},'野手')
        v['評価']['二刀流打撃参考評価']={'DH換算点':batting['評価']['配置別']['DH']['点'],'注記':'打撃能力から編集評価v1で再計算。投手1枠。'}
    v['適性確度']='ユーザー設定'
    v['unscored_abilities']=[a for a in abilities if a not in KNOWN]
    return v

def reindex(db):
    # Person-level best version; ranks never create duplicate-person candidates.
    players=[p for p in db['players'] if not p.get('disabled') and p['name'] not in db['excluded']]
    all_best={}
    for p in db['players']:
        best={}
        for v in p['versions']:
            for slot in dict.fromkeys([*v['評価']['配置別'],*expanded_slots(v)]):
                if not declared_eligible(v, slot):continue
                e=position_rating(v,slot)
                comparison=e['点']+aptitude_adjustment(v,slot)
                if slot not in best or comparison>best[slot]['AI比較点']:
                    best[slot]={'点':e['点'],'AI比較点':comparison,'適性補正':aptitude_adjustment(v,slot),'版':v['version'],
                                '適性':e.get('適性',v.get('適性確度','不明')),'投手適性段階':pitcher_aptitude(v,slot) if slot in PIT else None}
        all_best[p['name']]=best
    for slot in BAT+PIT:
        candidates=sorted([(all_best[p['name']][slot]['AI比較点'],p['name']) for p in players if slot in all_best[p['name']]],reverse=True)
        # Seven teams' first choice for batters; new 36/30/6 league pitcher base demand.
        demand={'先発':36,'中継ぎ':30,'抑え':6}.get(slot,6)
        replacement=candidates[min(demand,len(candidates)-1)][0] if candidates else 0
        ranks={n:i+1 for i,(_,n) in enumerate(candidates)}
        for p in db['players']:
            b=all_best[p['name']].get(slot)
            if b is None:continue
            rank=ranks.get(p['name'],len(candidates)+1);diff=b['AI比較点']-replacement
            perf=next((label for threshold,label in [(.04,'S'),(.14,'A'),(.35,'B'),(.65,'C'),(.85,'D')] if rank/max(1,len(candidates))<=threshold),'E')
            val=next((label for threshold,label in [(11,'S'),(7,'A'),(3,'B'),(0,'C'),(-5,'D')] if diff>=threshold),'E')
            b.update(順位=rank,母数=len(candidates),性能ランク=perf,代替水準差=round(diff,2),ドラフト価値ランク=val)
    for p in db['players']:
        best=all_best[p['name']];p['用途別最高版']=best
        if not best:
            p['推奨配置']=None
            p['性能総合']={'配置':None,'点':0}
            p['ドラフト価値']={'ランク':'E','代替水準差':0}
            continue
        p['推奨配置']=max(best,key=lambda k:best[k]['代替水準差'])
        p['性能総合']={'配置':max(best,key=lambda k:best[k]['点']),'点':max(b['点'] for b in best.values())}
        p['ドラフト価値']={'ランク':best[p['推奨配置']]['ドラフト価値ランク'],'代替水準差':best[p['推奨配置']]['代替水準差']}
    db['editor_model']='編集評価v1（変更した版のみ再採点）、代替水準は位置別必要人数の次位。実機未較正。'
    return db

def validate_catalog(db,base,recalculate=False):
    if not isinstance(db,dict) or not isinstance(db.get('players'),list) or not 1<=len(db['players'])<=3000:
        raise ValueError('DBのplayersは1～3000人の配列が必要です。')
    d=copy.deepcopy(db);seen=set()
    # These eligibility rules cannot be weakened by an imported file.
    d['rules']=copy.deepcopy(base['rules']);d['excluded']=list(base['excluded']);d['named_allowlist']=list(base['named_allowlist'])
    for p in d['players']:
        n=p.get('name')
        if not isinstance(n,str) or not n.strip() or len(n)>80 or n in seen:raise ValueError('選手名が不正または重複しています。')
        p['name']=n.strip()
        if p['name'] in seen:raise ValueError('選手名が重複しています。')
        seen.add(p['name'])
        if p.get('eligibility') not in ('現役','2021以降引退','指定OB'):raise ValueError(n+' の資格が不正です。')
        if p['eligibility']=='指定OB' and n not in d['named_allowlist']:raise ValueError(n+' は指定OB許可リスト外です。')
        vs=p.get('versions');names=set();kind=None
        if not isinstance(vs,list) or not 1<=len(vs)<=50:raise ValueError('版は1～50個が必要です。')
        for i,v in enumerate(vs):
            k=v.get('評価',{}).get('種別',p.get('kind'))
            if k not in ('野手','投手') or (kind and kind!=k) or (n=='大谷翔平' and k!='投手'):raise ValueError('同一人物の種別は統一してください。大谷翔平は投手です。')
            kind=k
            original=next((x for bp in base['players'] if bp['name']==n for x in bp['versions'] if x['version']==v.get('version')),None)
            if k=='投手':validate_pitcher_levels(v)
            unchanged=original is not None and all(v.get(key)==original.get(key) for key in ('stats','special_abilities','slots','role','bats','pitcher_aptitudes'))
            # The supplied database contains documented missing values with estimated evaluations.
            # Retain those official-input estimates; new or edited versions require complete numeric inputs.
            legacy=any(x['name']==n and x['version']==v.get('version') and
                       x['before_sha256']==fingerprint(v) for x in base.get('aptitude_patches',[]))
            if unchanged or legacy:evaluated=copy.deepcopy(v if legacy else original)
            elif not recalculate and original and any(original.get('stats',{}).get(key) is None for key in (BAT_STATS if k=='野手' else PIT_STATS)):
                evaluated=validate_partial_saved_version(v,k,original)
            else:evaluated=evaluate_version(v,k)
            if evaluated['version'] in names:raise ValueError('同一人物の版名が重複しています。')
            names.add(evaluated['version'])
            if recalculate:vs[i]=evaluated
            else:
                for slot,e in v['評価']['配置別'].items():
                    if slot not in (BAT if k=='野手' else PIT):raise ValueError('評価の配置が不正です。')
                    number(e.get('点'),-100,200,'評価点')
    if recalculate:reindex(d)
    return d

class ManagementMixin:
    def refresh_database(self):
        # Rebuild only derived choices/ranks. Version stats, scores and user edits stay intact.
        reindex(self.db)
        self.excluded=set(self.db.get('excluded',[]));self.allowlist=set(self.db.get('named_allowlist',[]))
        self.players_by_name={p['name']:p for p in self.db['players']}
        # Deleting a drafted player removes future eligibility, not historical acquisitions.
        for n,a in self.state.get('acquired',{}).items():
            if n not in self.players_by_name and a.get('player_snapshot'):
                p=copy.deepcopy(a['player_snapshot']);p['disabled']=True;self.players_by_name[n]=p
        self.player_kind={n:p['versions'][0]['評価']['種別'] for n,p in self.players_by_name.items()}
        self.remaining={n:p for n,p in self.players_by_name.items() if self.is_available(n)}

    def invalidate_commit(self,reason):
        if self.state.get('pending_commit_hash'):
            self.state.setdefault('invalidated_commits',[]).append({'hash':self.state['pending_commit_hash'],'round':self.state['round'],'attempt':self.state['attempt'],'reason':reason})
            self.state['pending_commit_hash']=None;self.state['pending_teams']=[]

    def move_player(self,team,name,target,swap=None,confirm_outside=False):
        a=self.state['acquired'].get(name)
        if not a or a['team']!=team:raise ValueError('この球団の獲得済み選手を選んでください。')
        kind=a['kind'];source=a['slot'];r=self.state['rosters'][team]
        if target not in (BAT if kind=='野手' else PIT):raise ValueError('野手・投手の区分は変更できません。')
        if source==target:return
        other=r['野手'].get(target) if kind=='野手' else swap
        if other:
            o=self.state['acquired'].get(other)
            if not o or o['team']!=team or o['kind']!=kind or o['slot']!=target:raise ValueError('入れ替え相手が不正です。')
        if kind=='投手' and target=='先発' and len(r['先発'])>=6 and not other:raise ValueError('先発は最大6人です。先発選手との入れ替えを選んでください。')
        outside=[]
        for n,slot in [(name,target)]+([(other,source)] if other else []):
            item=self.state['acquired'][n];p=self.players_by_name.get(n)
            v=next((v for v in p['versions'] if v['version']==item['version']),None) if p else None
            if not v or slot not in expanded_slots(v) or (slot in PIT and pitcher_aptitude(v,slot)=='適性なし'):outside.append(n+' → '+slot)
        if outside and not confirm_outside:raise ValueError('適性外配置の確認が必要です：'+'、'.join(outside))
        changes=[(name,source,target)]+([(other,target,source)] if other else [])
        for n,fr,to in changes:
            if fr in BAT:r['野手'][fr]=None
            else:r[fr].remove(n)
        for n,fr,to in changes:
            if to in BAT:r['野手'][to]=n
            else:r[to].append(n)
            self.state['acquired'][n]['slot']=to
        self.state.setdefault('position_changes',[]).append({'team':team,'changes':[{'player':n,'from':fr,'to':to} for n,fr,to in changes],'outside':outside,'round':self.state['round']})
        self.invalidate_commit('配置変更')
        self.state.get('lineups',{}).pop(team,None)

    def edit_database(self,action,**args):
        d=copy.deepcopy(self.db)
        if action=='aptitudes':
            applied=[];skipped=[]
            for patch in self.base_database.get('aptitude_patches',[]):
                p=next((p for p in d['players'] if p['name']==patch['name']),None)
                v=next((v for v in p['versions'] if v['version']==patch['version']),None) if p else None
                if v is None or fingerprint(v)!=patch['before_sha256']:
                    skipped.append({'name':patch['name'],'version':patch['version']});continue
                for key,value in patch['changes'].items():v[key]=copy.deepcopy(value)
                applied.append({'name':patch['name'],'version':patch['version']})
            d['aptitude_update_result']={'applied':applied,'skipped':skipped,
                'note':'編集済み・削除済み・反映済みの版は上書きしません。既存評価点・獲得履歴は保持。'}
            reindex(d)
        elif action=='import':
            d=validate_catalog(args['database'],self.base_database,recalculate=True)
        else:
            name=args.get('name','').strip();p=next((p for p in d['players'] if p['name']==name),None)
            if action=='save':
                data=args['player'];name=data['name'].strip()
                if not name or len(name)>80:raise ValueError('正式名を入力してください。')
                p=next((p for p in d['players'] if p['name']==name),None)
                kind=data['kind']
                oldv=next((x for x in p['versions'] if x['version']==args.get('original_version')),None) if p else None
                v=evaluate_version({**(oldv or {}),**data['version']},kind)
                if p:
                    if p['versions'][0]['評価']['種別']!=kind:raise ValueError('既存選手の野手・投手区分は変更できません。')
                    old=args.get('original_version')
                    if old:
                        if old!=v['version'] and any(x['version']==v['version'] for x in p['versions']):raise ValueError('同名の版が存在します。')
                        if name in self.state['acquired'] and self.state['acquired'][name]['version']==old and old!=v['version']:raise ValueError('獲得済み版の名前は変更できません。別版として追加してください。')
                        idx=next((i for i,x in enumerate(p['versions']) if x['version']==old),None)
                        if idx is None:raise ValueError('編集元の版が見つかりません。')
                        p['versions'][idx]=v
                    else:
                        if any(x['version']==v['version'] for x in p['versions']):raise ValueError('同名の版が存在します。既存版を選んで編集してください。')
                        p['versions'].append(v)
                else:
                    p={'name':name,'versions':[v],'eligibility':data['eligibility']};d['players'].append(p)
                p['eligibility']=data['eligibility'];p['disabled']=bool(data.get('disabled',False))
                p['user_verified']=bool(data.get('verified'))
                if not p['user_verified']:raise ValueError('収録・日本人資格を確認してください。')
            elif action=='delete':
                if not p:raise ValueError('選手が見つかりません。')
                d['players']=[x for x in d['players'] if x['name']!=name]
            elif action=='toggle':
                if not p:raise ValueError('選手が見つかりません。')
                p['disabled']=not p.get('disabled',False)
            else:raise ValueError('DB操作が不明です。')
            d=validate_catalog(d,self.base_database)
            reindex(d)
        # Never change a drafted person's accounting kind or silently replace their version.
        for n,a in self.state['acquired'].items():
            p=next((p for p in d['players'] if p['name']==n),None)
            if p and (p['versions'][0]['評価']['種別']!=a['kind'] or not any(v['version']==a['version'] for v in p['versions'])):
                raise ValueError(n+' の獲得済み種別・版は保持してください。')
        self.db=d;self.refresh_database();self.ensure_pool()
        self.state['database_revision']=self.state.get('database_revision',0)+1
        self.state['lineups']={}
        self.invalidate_commit('選手DB変更')

    def ensure_pool(self):
        # Feasibility on the current remaining pool, across all six teams.
        slots=[(t,s) for t in TEAMS for s in self.missing_batter_positions(t)]
        used={};pool=[p for p in self.remaining.values() if self.player_kind[p['name']]=='野手']
        def match(i,seen):
            for p in pool:
                n=p['name']
                if n in seen or slots[i][1] not in p['用途別最高版']:continue
                seen.add(n)
                if n not in used or match(used[n],seen):used[n]=i;return True
            return False
        # Unknown unassigned batters already occupy a batter count, so do not require extra picks for those slots.
        if not any(self.state['rosters'][t]['野手未配置'] for t in TEAMS) and not all(match(i,set()) for i in range(len(slots))):
            raise ValueError('この変更では残りの野手枠を6球団分埋められません。候補を追加してから変更してください。')
        if sum(self.player_kind[n]=='投手' for n in self.remaining)<sum(12-self.team_counts(t)[1] for t in TEAMS):
            raise ValueError('残りの投手候補が不足します。')
        fresh=[p for p in self.db['players'] if not p.get('disabled') and p['name'] not in self.excluded]
        if sum(p['versions'][0]['評価']['種別']=='投手' for p in fresh)<72:
            raise ValueError('新規ドラフトに必要な投手72人を残してください。')
        slots=[(t,s) for t in TEAMS for s in BAT];used={}
        pool=[p for p in fresh if p['versions'][0]['評価']['種別']=='野手']
        if not all(match(i,set()) for i in range(54)):
            raise ValueError('新規ドラフトの野手54枠を充足できる候補を残してください。')

    def effective_version(self,name):
        a=self.state['acquired'][name];p=self.players_by_name.get(name)
        return next((v for v in p['versions'] if v['version']==a['version']),{}) if p else {}
