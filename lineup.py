"""Deterministic batting-order search. Ability-to-event mapping is an uncalibrated game heuristic.
Research background: JHU 2025 four-batter context windows; Kang 2026 Markov lineup search.
No player handedness is inferred when absent. No external services are used.
"""
import itertools
from management import HIT_AB
from draft_manager import TEAMS

def profile(v):
    s=v.get('stats',{});m=float(s.get('ミート') or 50);power=float(s.get('パワー') or 50);speed=float(s.get('走力') or 50)
    sa=v.get('special_abilities',[]);bonus=max(-6,min(8,sum(HIT_AB.get(a,0) for a in sa)))
    # These are model inputs, NOT measured OBP/SLG or a claim about game internals.
    hand=v.get('bats','不明');platoon={'左':.004,'右':-.002,'両':.006}.get(hand,0)
    hit=max(.14,min(.38,.14+.0018*m+.0012*bonus+platoon))
    hr=max(.005,min(.075,.004+.00055*power+.0008*max(0,bonus)))
    triple=.001+.00005*speed
    double=.025+.00025*power
    single=max(.05,hit-hr-triple-double)
    walk=max(.035,min(.14,.045+.0004*m+.0015*bonus+(.015 if '選球眼' in sa else 0)))
    probs=[1-(single+double+triple+hr+walk),walk,single,double,triple,hr]
    return {'probabilities':probs,'bats':hand,'speed':speed,'model_obp':1-probs[0],
            'model_slg':single+2*double+3*triple+4*hr,'missing_stats':not bool(v)}

def advance(base,event,fast=False):
    if event==0:return base,0
    if event==1: # forced runners on a walk
        if not base&1:return base|1,0
        if not base&2:return base|3,0
        return 7,1 if base&4 else 0
    distance=event-1
    if distance==4:return 0,base.bit_count()+1
    new=1<<(distance-1);runs=0
    for b in range(3):
        if base&(1<<b):
            target=b+distance+(1 if fast and event==2 and b>=1 else 0)
            if target>=3:runs+=1
            else:new|=1<<target
    return new,runs

def expected_game(order,profiles):
    # Each PA advances the order, including across innings; 27 outs = nine full innings.
    mass={(0,0):1.0};runs=0.;pa=[0.]*9;fast=sum(p['speed'] for p in profiles)/9>=65
    transitions={(b,e):advance(b,e,fast) for b in range(8) for e in range(6)}
    for step in range(150):
        i=step%9;rates=profiles[order[i]]['probabilities'];nxt={}
        pa[i]+=sum(mass.values())
        for (outs,base),prob in mass.items():
            for e,q in enumerate(rates):
                newbase,score=transitions[base,e];newouts=outs+(e==0);weight=prob*q
                runs+=weight*score
                if newouts==27:continue
                if e==0 and newouts%3==0:newbase=0
                key=(newouts,newbase);nxt[key]=nxt.get(key,0)+weight
        mass=nxt
        if sum(mass.values())<1e-11:break
    return runs,pa,sum(mass.values())

def optimize(names,versions):
    profiles=[profile(v) for v in versions];cache={}
    fast=sum(p['speed'] for p in profiles)/9>=65
    trans={(b,e):advance(b,e,fast) for b in range(8) for e in range(6)}
    def window(seq):
        if seq in cache:return cache[seq]
        mass={(0,0):1.};value=0.
        for idx in seq:
            nxt={}
            for (outs,base),prob in mass.items():
                for e,q in enumerate(profiles[idx]['probabilities']):
                    nb,rr=trans[base,e];no=outs+(e==0);w=prob*q;value+=w*rr
                    if no<3:nxt[no,nb]=nxt.get((no,nb),0)+w
            mass=nxt
        cache[seq]=value;return value
    def proxy(order):
        return sum((4.8-.10*i)*window(tuple(order[(i+j)%9] for j in range(4))) for i in range(9))
    baseline=list(range(9));seed=sorted(baseline,key=lambda i:profiles[i]['model_obp']+profiles[i]['model_slg'],reverse=True)
    current=seed[:];score=proxy(current)
    for _ in range(4):
        best=current;bestscore=score
        for i,j in itertools.combinations(range(9),2):
            candidate=current[:];candidate[i],candidate[j]=candidate[j],candidate[i];s=proxy(candidate)
            if s>bestscore+1e-10:best,bestscore=candidate,s
        if best==current:break
        current,score=best,bestscore
    candidates=[baseline,seed,current]
    evaluated=[(expected_game(o,profiles),o) for o in candidates]
    # Choose by full nine-inning expected runs, not the search proxy. Hand balance breaks near ties only.
    def balance(order):
        return sum(profiles[a]['bats'] in ('左','右') and profiles[b]['bats'] in ('左','右') and profiles[a]['bats']!=profiles[b]['bats'] for a,b in zip(order,order[1:]))
    top=max(x[0][0] for x in evaluated)
    result,order=max([x for x in evaluated if x[0][0]>=top-.0001],key=lambda x:balance(x[1]))
    return {'order':[names[i] for i in order],'expected_runs_model':round(result[0],4),
            'baseline_runs_model':round(evaluated[0][0][0],4),'expected_pa':[round(v,3) for v in result[1]],
            'tail_probability':result[2],'method':'4打者窓の交換探索＋9回27アウトの期待得点で選択（全順列最適の保証なし）',
            'handedness_unknown':sum(p['bats']=='不明' for p in profiles),'mode':'AI',
            'note':'能力値→打席確率は仮定。実機の年間得点予測ではありません。左右差は仮の右投手70%環境、左右の交互配置はほぼ同評価の時だけ考慮。'}

def set_lineups(dm,team=None,order=None):
    if not dm.state['completed']:raise ValueError('打順編成はドラフト終了後に利用できます。')
    if team is not None and team not in TEAMS:raise ValueError('球団が不正です。')
    if order is not None and team!='自分':raise ValueError('手動打順は自分の球団のみ変更できます。')
    for t in ([team] if team else TEAMS):
        names=[n for n,a in dm.state['acquired'].items() if a['team']==t and a['kind']=='野手']
        if len(names)!=9:raise ValueError('野手9人が必要です。')
        vs=[dm.effective_version(n) for n in names]
        if order is not None:
            if not isinstance(order,list) or len(order)!=9 or set(order)!=set(names):raise ValueError('打順には9人を重複なく指定してください。')
            ix=[names.index(n) for n in order];runs,pa,tail=expected_game(ix,[profile(v) for v in vs])
            entry={'order':order,'mode':'手動','expected_runs_model':round(runs,4),'expected_pa':[round(x,3) for x in pa],'tail_probability':tail}
        else:entry=optimize(names,vs)
        dm.state.setdefault('lineups',{})[t]=entry
