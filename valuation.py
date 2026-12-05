"""Transparent ability-only model. All coefficients are hypotheses, not game calibration.

Derived results are stored on the person, never in the supplied version records.
No name, career performance, team or source enters scoring.
"""
import math, re
from draft_manager import BATTER_POSITIONS as BAT, PITCHER_ROLES as PIT, OUTFIELD, expanded_slots, declared_eligible, pitcher_aptitude

MODEL='能力・代替価値v2'
DEF_WEIGHT={'捕手':.35,'一塁':.12,'二塁':.28,'三塁':.20,'遊撃':.34,'左翼':.24,'中堅':.24,'右翼':.24,'DH':0}
DEMAND={'捕手':6,'一塁':6,'二塁':6,'三塁':6,'遊撃':6,'外野手':18,'DH':6,'先発':36,'中継ぎ':30,'抑え':6}
ABS_THRESHOLDS=[(85,'S'),(75,'A'),(65,'B'),(55,'C'),(45,'D')]
VALUE_THRESHOLDS=[(15,'S'),(8,'A'),(3,'B'),(-3,'C'),(-10,'D')]
GRADE={'A':1.5,'B':.8,'C':.35,'D':0,'E':-.35,'F':-.8,'G':-1.5}
# Baseline-neutral, conditional-effect estimates. Gold replaces its ordinary ability.
HIT={'アベレージヒッター':3,'安打製造機':5,'パワーヒッター':3,'アーチスト':5,'広角打法':2,'広角砲':4,
 '流し打ち':.8,'選球眼':1.6,'粘り打ち':.7,'カット打ち':.6,'初球○':.5,'固め打ち':.5,'内野安打○':.7,
 'プルヒッター':1.4,'ラインドライブ':1.5,'チャンスメーカー':.6,'サヨナラ男':.15,'満塁男':.35,
 '恐怖の満塁男':.7,'逆境○':.25,'決勝打':.3,'渾身の決勝打':.6,'マルチ弾':.4,'ダメ押し':.2,
 'いぶし銀':.4,'対ストレート○':.6,'対変化球○':.6,'ハイボールヒッター':.6,'ローボールヒッター':.6,
 'インコースヒッター':.6,'アウトコースヒッター':.6,'悪球打ち':.25,'威圧感':2.5,'存在感':.5,
 '三振':-2,'扇風機':-4,'併殺':-1.2,'意外性':.25,'帳尻合わせ':.2,'死球集中':.25,
 'ゴジラ':5,'SHO-TIME':5}
FIELD={'守備職人':1.5,'魔術師':3,'レーザービーム':.8,'高速レーザー':1.6,'高速チャージ':.4,'エラー':-2}
CATCH={'球界の頭脳':5,'ID野球の申し子':5,'ブロッキング':.6,'ホーム死守':.25,'フレーミング○':.6,'フレーミング◎':1.2,'バズーカ送球':1}
RUN={'ヘッドスライディング':.15,'ホーム突入':.15,'かく乱':.6,'プレッシャーラン':.4}
PITCH={'キレ○':1.8,'驚異の切れ味':3.6,'奪三振':1.5,'ドクターK':3,'重い球':1,'怪物球威':2.5,
 '球持ち○':1,'低め○':.8,'精密機械':2.5,'逃げ球':1,'球速安定':.7,'リリース○':.5,'緩急○':.7,
 '内角攻め':.7,'打球反応○':.4,'牽制○':.25,'クロスファイヤー':.6,'対ランナー○':.5,'対ランナー':.5,
 'ストライク先行':.5,'闘志':.6,'ジャイロボール':1,'真っスラ':.5,'荒れ球':.3,
 '大魔神':5,'火の玉ストレート':5,'神の子':4,'負けないエース':4,
 '一発':-3,'四球':-2.5,'乱調':-2,'寸前':-1,'軽い球':-1.5,'抜け球':-1,'ボール先行':-1,
 'ナチュラルシュート':-.5,'要所○':.5,'対強打者○':.5,'ギアチェンジ':1}
FAMILIES=[('アベレージヒッター','安打製造機'),('パワーヒッター','アーチスト'),('広角打法','広角砲'),
 ('守備職人','魔術師'),('レーザービーム','高速レーザー'),('キレ○','驚異の切れ味'),('奪三振','ドクターK'),
 ('重い球','怪物球威'),('低め○','精密機械'),('フレーミング○','フレーミング◎'),('満塁男','恐怖の満塁男'),('決勝打','渾身の決勝打')]
TENDENCIES={'強振多用','ミート多用','慎重打法','積極打法','慎重盗塁','積極盗塁','積極走塁','積極守備','チームプレイ○','チームプレイ×','変化球中心','速球中心','投球位置左','投球位置右','テンポ○','ポーカーフェイス','調子安定','調子極端','勝ち運','負け運','バント○','バント職人','代打○','国際大会○','国際大会×','お祭り男','ゴロピッチャー','フライボールピッチャー','力配分'}

def rank(point,thresholds=ABS_THRESHOLDS):
    return next((label for bound,label in thresholds if point>=bound),'E')

def group(slot):return '外野手' if slot in OUTFIELD else slot

def ability_effects(v,kind,slot):
    abilities=set(a.strip().replace('◯','○') for a in v.get('special_abilities',[]))
    suppressed={low for low,high in FAMILIES if high in abilities and low in abilities}
    effects=[];unknown=[];neutral=[]
    for a in sorted(abilities):
        if a in suppressed:
            neutral.append(a+'：上位特能に統合');continue
        cat=None;value=0
        grade=re.fullmatch(r'(チャンス|対左投手|盗塁|走塁|送球|キャッチャー|ノビ|対ピンチ|対左打者|打たれ強さ|クイック|回復|ケガしにくさ)([A-G])',a)
        if grade:
            key,g=grade.groups();val=GRADE[g]
            if key=='ケガしにくさ':neutral.append(a+'：怪我なし');continue
            if key=='回復':
                if kind=='投手':cat='疲労・回復';value=val*({'先発':1.5,'中継ぎ':2.5,'抑え':2}[slot])
                else:neutral.append(a+'：野手疲労なし');continue
            elif kind=='野手':
                if key in ('チャンス','対左投手'):cat='打撃特能';value=val*(1 if key=='チャンス' else .6)
                elif key in ('盗塁','走塁'):cat='走塁特能';value=val*(.4 if key=='盗塁' else .65)
                elif key=='送球':cat='守備特能';value=val*(0 if slot=='DH' else .8)
                elif key=='キャッチャー':cat='捕手特能';value=val*(2 if slot=='捕手' else 0)
            else:
                mult={'ノビ':1.8,'対ピンチ':1 if slot=='先発' else 1.5,'対左打者':.6,'打たれ強さ':.6,'クイック':.4}
                if key in mult:cat='投球特能';value=val*mult[key]
            if cat is None:neutral.append(a+'：別種別の能力');continue
        elif kind=='野手':
            for table,label in ((HIT,'打撃特能'),(FIELD,'守備特能'),(CATCH,'捕手特能'),(RUN,'走塁特能')):
                if a in table:
                    cat=label;value=table[a]
                    if (label=='守備特能' and slot=='DH') or (label=='捕手特能' and slot!='捕手'):value=0
                    break
        else:
            if a in PITCH:cat='投球特能';value=PITCH[a]
            roles={'尻上がり':(1.5,0,0),'スロースターター':(-.8,-2.5,-2.5),'威圧感':(0,2.5,2.5),'緊急登板○':(0,.6,.2),'火消し':(0,.8,.3),'回またぎ○':(.2,.7,.1),'立ち上がり○':(.6,.3,.3)}
            if a in roles:cat='役割特能';value=roles[a][PIT.index(slot)]
        if cat is not None:effects.append({'能力':a,'分類':cat,'仮定点':round(value,3)})
        elif a in TENDENCIES or a.startswith(('ケガしにくさ','回復')) or a.endswith(('キラー','男')):
            neutral.append(a+'：起用・発動頻度の根拠不足のため0点')
        elif a in set(HIT)|set(FIELD)|set(CATCH)|set(RUN)|set(PITCH):neutral.append(a+'：別種別の能力')
        else:unknown.append(a)
    return effects,unknown,neutral

def score_version(v,kind,slot):
    s=v.get('stats',{});missing=[]
    def val(key,default):
        x=s.get(key)
        if isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x):return float(x)
        missing.append(key+'：計算用仮値 '+str(default)+'（DBは変更しない）');return default
    effects,unknown,neutral=ability_effects(v,kind,slot)
    sums={}
    for e in effects:sums[e['分類']]=sums.get(e['分類'],0)+e['仮定点']
    soft=lambda n:12*math.tanh(n/12)
    parts={};inputs={}
    if kind=='野手':
        m,p,sp,arm,field,catch,traj=[val(k,d) for k,d in [('ミート',50),('パワー',50),('走力',50),('肩力',50),('守備力',50),('捕球',50),('弾道',2)]]
        hit=.45*m+.42*p+.08*(traj-1)*100/3+.05*m*p/100
        defense=.5*field+.2*arm+.15*catch+.15*sp
        w=DEF_WEIGHT[slot];ow=1-w-.08
        parts={'打撃基本':ow*hit,'守備基本':w*defense,'走力基本':.08*sp,
               '打撃特能':ow*soft(sums.get('打撃特能',0)),
               '守備・捕手・走塁特能':soft(sums.get('守備特能',0)+sums.get('捕手特能',0)+sums.get('走塁特能',0))}
        inputs={'打撃換算':round(hit,4),'守備換算':round(defense,4),'打撃比率':ow,'守備比率':w,'走力比率':.08}
    else:
        speed,control,stamina,total=[val(k,d) for k,d in [('球速',145),('コントロール',50),('スタミナ',50),('総変化量',10)]]
        # The supplied field has concatenated labels: スラーブ5カットボール3.
        # Single-digit amounts only; never parse unrelated multi-digit speeds/dates.
        amounts=[int(x) for x in re.findall(r'(?<![0-9])([1-7])(?![0-9])',str(s.get('球種と変化量') or ''))]
        types=s.get('球種数') or len(amounts) or 3;maximum=s.get('最大変化量') or max(amounts,default=4)
        if not amounts and not s.get('球種数'):missing.append('球種数・最大変化量：計算用仮値3・4（球種未確定）')
        # Smooth growth avoids the old total-break>=17 saturation.
        breaking=100*(1-math.exp(-max(0,total)/12))
        break_role=.88*breaking+.12*min(100,types*20) if slot=='先発' else .9*breaking+.1*min(100,maximum*100/7)
        velocity=max(0,min(100,(speed-120)*2))
        weights={'先発':(.16,.27,.33,.24),'中継ぎ':(.24,.30,.36,.10),'抑え':(.28,.31,.33,.08)}[slot]
        parts=dict(zip(['球速基本','制球基本','変化基本','スタミナ基本'],[a*b for a,b in zip([velocity,control,break_role,stamina],weights)]))
        parts['投球・役割特能']=soft(sums.get('投球特能',0)+sums.get('役割特能',0))
        parts['疲労・回復']=soft(sums.get('疲労・回復',0))
        inputs={'球速換算':round(velocity,4),'変化換算':round(break_role,4),'球速/制球/変化/スタミナ比率':weights,'総変化量計算入力':total}
    total=sum(parts.values());point=round(max(0,min(100,total)),2)
    return {'点':point,'性能ランク':rank(point),'モデル':MODEL,'内訳':{k:round(x,4) for k,x in parts.items()},'計算入力':inputs,
            '特能明細':effects,'未定量特能':unknown,'加減点なし':neutral,'推定入力':missing,
            '適性':v.get('適性確度','不明'),'AI指名可':declared_eligible(v,slot),'投手適性段階':pitcher_aptitude(v,slot) if kind=='投手' else None,
            '注記':'実機未較正の能力モデル。守備位置別実数がない場合は共通守備値を使用。' if kind=='野手' else '実機未較正。疲労・回復の係数と登板量は実測値ではない。'}

def assignment(rows,people,points):
    """Rectangular Hungarian maximum assignment; each person used once.

    rows are role strings (including repeated slots), points[name][role] is score.
    Returns distinct-person allocation or a precise shortage error; no dummy picks.
    """
    n,m=len(rows),len(people)
    if not n:return {}
    if m<n:raise ValueError('候補不足：必要'+str(n)+'人に対して'+str(m)+'人')
    costs=[[100-points.get(name,{}).get(slot,-100000) for name in people] for slot in rows]
    u=[0]*(n+1);v=[0]*(m+1);p=[0]*(m+1);way=[0]*(m+1)
    for i in range(1,n+1):
        p[0]=i;j0=0;minv=[float('inf')]*(m+1);used=[False]*(m+1)
        while True:
            used[j0]=True;i0=p[j0];delta=float('inf');j1=0
            for j in range(1,m+1):
                if not used[j]:
                    cur=costs[i0-1][j-1]-u[i0]-v[j]
                    if cur<minv[j]:minv[j]=cur;way[j]=j0
                    if minv[j]<delta:delta=minv[j];j1=j
            for j in range(m+1):
                if used[j]:u[p[j]]+=delta;v[j]-=delta
                else:minv[j]-=delta
            j0=j1
            if p[j0]==0:break
        while True:
            j1=way[j0];p[j0]=p[j1];j0=j1
            if j0==0:break
    result={people[j-1]:rows[p[j]-1] for j in range(1,m+1) if p[j]}
    if any(s not in points.get(name,{}) for name,s in result.items()):
        detail='、'.join(s+':候補'+str(sum(s in points.get(name,{}) for name in people))+'/必要'+str(rows.count(s)) for s in dict.fromkeys(rows))
        raise ValueError('本適性・重複禁止を守る編成が成立しません。'+detail+'（複数役割の候補は同じ人物を共有）')
    return result

def feasible(rows,people,points):
    """Unweighted matching for repeated remaining-pool checks (not valuation)."""
    choices={slot:[n for n in people if slot in points.get(n,{})] for slot in set(rows)}
    ordered=sorted(rows,key=lambda s:len(choices[s]));used={}
    def match(i,seen):
        for name in choices[ordered[i]]:
            if name in seen:continue
            seen.add(name)
            if name not in used or match(used[name],seen):used[name]=i;return True
        return False
    if not all(match(i,set()) for i in range(len(ordered))):
        raise ValueError('本適性・重複禁止で充足不可：'+'、'.join(s+' 候補'+str(len(choices[s]))+'/必要'+str(rows.count(s)) for s in dict.fromkeys(rows))+'。同一人物は複数枠を兼任できません。')
    return True

def revalue(db):
    db['rules'].update(roster_per_team=21,投手=12,投手内訳={'先発':6,'中継ぎ':5,'抑え':1},投手AI適性='選択版の本適性のみ')
    active=[p for p in db['players'] if not p.get('disabled') and p['name'] not in db.get('excluded',[])]
    for p in db['players']:
        best={};details={}
        for ver in p['versions']:
            kind=ver['評価']['種別'];scored={}
            for slot in (expanded_slots(ver) if kind=='野手' else PIT):
                e=score_version(ver,kind,slot);scored[slot]=e
                if not e['AI指名可']:continue
                if slot not in best or (e['点'],ver['version'])>(best[slot]['点'],best[slot]['版']):
                    best[slot]={'点':e['点'],'AI比較点':e['点'],'適性補正':0,'版':ver['version'],'適性':e['適性'],'性能ランク':e['性能ランク'],'投手適性段階':e['投手適性段階']}
            details[ver['version']]=scored
        p['用途別最高版']=best;p['版別評価']=details
    points={p['name']:{group(s):b['点'] for s,b in p['用途別最高版'].items()} for p in active}
    allocated={};shortages=[]
    for kind in ('野手','投手'):
        roles=[s for s in DEMAND if (s in PIT)==(kind=='投手')]
        rows=[s for s in roles for _ in range(DEMAND[s])]
        people=sorted(p['name'] for p in active if p['versions'][0]['評価']['種別']==kind)
        try:allocated.update(assignment(rows,people,points))
        except ValueError as exc:shortages.append(str(exc))
    layers={}
    for role,demand in DEMAND.items():
        pool=sorted([(pts[role],name) for name,pts in points.items() if role in pts],key=lambda x:(-x[0],x[1]))
        free=[(pt,n) for pt,n in pool if n not in allocated]
        replacement=free[0][0] if free else (pool[-1][0] if pool else 0)
        ranks={name:1+sum(pt2>pt for pt2,_ in pool) for pt,name in pool}
        layers[role]={'必要人数':demand,'候補人数':len(pool),'代替点':replacement,'代替候補':free[0][1] if free else None,'注記':'全球団の同時割当後に残る最良候補。将来の指名結果を予測するものではない。'}
        for p in db['players']:
            for slot,b in p['用途別最高版'].items():
                if group(slot)!=role:continue
                diff=round(b['点']-replacement,2)
                b.update(順位=ranks.get(p['name']),母数=len(pool),代替水準差=diff,ドラフト価値ランク=rank(diff,VALUE_THRESHOLDS))
            for version,positions in p['版別評価'].items():
                for slot,e in positions.items():
                    if group(slot)!=role:continue
                    diff=round(e['点']-replacement,2)
                    active_eligible=e['AI指名可'] and p['name'] in ranks
                    e.update(代替点=replacement,代替水準差=diff,ドラフト価値ランク=rank(diff,VALUE_THRESHOLDS) if active_eligible else '対象外',順位=(1+sum(pt>e['点'] for pt,name in pool if name!=p['name'])) if active_eligible else None,母数=len(pool))
    for p in db['players']:
        best=p['用途別最高版']
        p['推奨配置']=max(best,key=lambda s:(best[s]['代替水準差'],best[s]['点'])) if best else None
        ps=max(best,key=lambda s:best[s]['点']) if best else None
        p['性能総合']={'配置':ps,'点':best[ps]['点'] if ps else 0,'ランク':best[ps]['性能ランク'] if ps else '対象外'}
        p['ドラフト価値']={'ランク':best[p['推奨配置']]['ドラフト価値ランク'] if best else '対象外','代替水準差':best[p['推奨配置']]['代替水準差'] if best else 0}
    db['valuation']={'model':MODEL,'absolute_thresholds':ABS_THRESHOLDS,'value_thresholds':VALUE_THRESHOLDS,'replacement':layers,'shortages':shortages,
       'settings':'DHあり・野手疲労なし・投手疲労あり・怪我なし。21人=野手9+投手12(6/5/1)。',
       'validation':'独自式の整合性検証。実機CPUペナントでの強さ・勝率は未検証。','legacy':'元の版別評価と能力・適性を保存し、新しい評価は人物の版別評価へ分離。'}
    db['editor_model']=MODEL+'（全版共通・実機未較正）'
    return db
