"""Field-guarded migration of legacy saves; never infers pitcher grades."""
import copy,json
from pathlib import Path
from draft_manager import PITCHER_ROLES,pitcher_aptitude

def migrate_aptitudes(db,base):
    from management import fingerprint
    from valuation import score_version
    spec=json.loads(Path('aptitude_migrations.json').read_text(encoding='utf8'))
    profiles={(r['name'],r['version']):set(r['legacy_aptitude_signatures']) for r in spec['profiles']}
    verified={(p['name'],v['version']):v for p in base['players'] for v in p['versions'] if v['評価']['種別']=='投手'}
    applied=[];held=[]
    for p in db['players']:
        for v in p['versions']:
            if v['評価']['種別']!='投手' or 'pitcher_aptitudes' in v:continue
            key=p['name'],v['version'];target=verified.get(key)
            signature=fingerprint({k:v.get(k) for k in spec['fields']})
            if not target or signature not in profiles.get(key,set()) or not target.get('pitcher_aptitude_evidence'):
                held.append({'name':p['name'],'version':v['version'],'reason':'確認済み収録版・旧適性構造と一致しないため未確認のまま保持'});continue
            levels=target.get('pitcher_aptitudes',{})
            if not all(levels.get(s) in ('本適性','小適性','適性なし') for s in PITCHER_ROLES):continue
            v['pitcher_aptitudes']=copy.deepcopy(levels)
            v['pitcher_aptitude_evidence']=copy.deepcopy(target['pitcher_aptitude_evidence'])
            v['slots']=copy.deepcopy(target['slots']);v['role']=target['role']
            for s in PITCHER_ROLES:
                ratings=v['評価']['配置別']
                if s not in ratings:ratings[s]={'点':score_version(v,'投手',s)['点']}
                ratings[s]['適性']='適性外・未掲載' if levels[s]=='適性なし' else '既存確認記録から移行'
            v['aptitude_migration']={'schema':1,'legacy_signature':signature,'method':'旧適性構造を照合し、配布版の確認済み適性のみ移行。能力値・既存評価点は保持。'}
            applied.append({'name':p['name'],'version':v['version']})
    if applied or 'aptitude_migration_result' not in db:
        db['aptitude_migration_result']={'schema':1,'applied':applied,'held':held}
    return db
