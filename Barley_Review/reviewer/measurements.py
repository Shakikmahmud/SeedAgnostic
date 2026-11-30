"""Native-unit comparisons and completion reports from actual reviewed observations."""
from collections import Counter,defaultdict
import json
import math

from .features import FEATURE_VERSION
from .naming import STATES,clock_label

METRICS=(
    {'id':'area_pixels','label':'Foreground area','unit':'px','digits':0},
    {'id':'foreground_percent','label':'Foreground coverage','unit':'%','digits':2,'maximum':100},
    {'id':'aspect_ratio','label':'Aspect ratio','unit':'ratio','digits':3},
    {'id':'red','label':'Mean red','unit':'0–255','digits':1,'maximum':255},
    {'id':'green','label':'Mean green','unit':'0–255','digits':1,'maximum':255},
    {'id':'blue','label':'Mean blue','unit':'0–255','digits':1,'maximum':255},
    {'id':'brightness','label':'Brightness','unit':'%','digits':2,'maximum':100},
    {'id':'saturation','label':'Saturation','unit':'%','digits':2,'maximum':100},
    {'id':'whiteness','label':'Whiteness','unit':'%','digits':2,'maximum':100},
    {'id':'edge_density','label':'Edge density','unit':'%','digits':2,'maximum':100},
    {'id':'extent_percent','label':'Bounding-box occupancy','unit':'%','digits':2,'maximum':100},
    {'id':'width','label':'Crop width','unit':'px','digits':0},
    {'id':'height','label':'Crop height','unit':'px','digits':0},
)


def values(feature):
    if not feature or not feature.get('valid'):return {}
    result={k:feature.get(k) for k in ['area_pixels','aspect_ratio','brightness','saturation','whiteness','edge_density','width','height']}
    result['foreground_percent']=feature.get('foreground_fraction',0)*100
    result['extent_percent']=feature.get('extent',0)*100
    rgb=feature.get('mean_rgb',[])
    for i,key in enumerate(['red','green','blue']):result[key]=rgb[i] if len(rgb)>i else None
    return {key:float(value) for key,value in result.items() if value is not None and math.isfinite(float(value))}


def compare(current,previous=None,previous_day=None):
    c,p,d=(values((o or {}).get('features')) for o in [current,previous,previous_day])
    result=[]
    for spec in METRICS:
        key=spec['id'];left=p.get(key);right=c.get(key)
        delta=right-left if right is not None and left is not None else None
        result.append({**spec,'previous':left,'current':right,'previous_day':d.get(key),'change':delta,
                       'relative_change_percent':delta/abs(left)*100 if delta is not None and left else None})
    return result


def tray_report(store,study_id,tray_id):
    tray=store.one('select * from trays where study_id=? and tray_id=?',(study_id,str(tray_id)))
    if not tray:raise ValueError('Tray not found.')
    rows=store.rows('''select o.*,a.sha256,a.id as rgb_id,l.state,l.image_sha,f.signature,f.value as features,
        (select m.sha256 from assets m where m.observation_id=o.id and m.kind='mask' and m.active=1) as mask_sha
        from observations o join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1
        left join labels l on l.observation_id=o.id left join features f on f.observation_id=o.id
        where o.study_id=? and o.tray_id=? and o.row_no>0 order by o.axis_seconds,o.row_no,o.column_no''',(study_id,str(tray_id)))
    seeds={(r['row_no'],r['column_no']) for r in rows};reviewed=sum(r['state'] in STATES and r['image_sha']==r['sha256'] for r in rows)
    conflicts=store.one('''select count(*) as n from (select a.observation_id,a.kind from assets a join observations o on o.id=a.observation_id
        where o.study_id=? and o.tray_id=? group by a.observation_id,a.kind having count(*)>1
        and coalesce(json_extract(o.metadata,'$.resolved_assets.'||a.kind),'')!=max(case when a.active=1 then a.sha256 else '' end))''',(study_id,str(tray_id)))['n']
    expected=tray['rows']*tray['columns'];ready=bool(rows) and reviewed==len(rows) and len(seeds)==expected and conflicts==0
    report={'study_id':study_id,'tray_id':str(tray_id),'tray_name':tray['name'],'ready':ready,'observations':len(rows),'reviewed':reviewed,
            'seeds':len(seeds),'expected_seeds':expected,'conflicts':conflicts,'metrics':METRICS,
            'note':'Completion means every imported seed observation is reviewed, all configured seed positions are present, and image conflicts are resolved. Missing capture hours are not invented.',
            'points':[],'latest_states':{s:0 for s in STATES},'completed_seeds':0}
    by_seed=defaultdict(list)
    for row in rows:by_seed[(row['row_no'],row['column_no'])].append(row)
    report['completed_seeds']=sum(all(r['state'] in STATES and r['image_sha']==r['sha256'] for r in items) for items in by_seed.values())
    if not ready:return report
    grouped=defaultdict(list);latest={};invalid=0
    for row in rows:
        latest[(row['row_no'],row['column_no'])]=row
        signature=f"{FEATURE_VERSION}:{row['sha256']}:{row['mask_sha'] or ''}"
        try:feature=json.loads(row['features']) if row['features'] and row['signature']==signature else store.features(row['id'])
        except (ValueError,OSError):feature={}
        point=values(feature)
        if not point:invalid+=1
        grouped[row['axis_seconds']].append((row,point))
    first_germinated={}
    for row in rows:
        seed=(row['row_no'],row['column_no'])
        if row['state']=='germinated':first_germinated.setdefault(seed,row['axis_seconds'])
    for axis,items in sorted(grouped.items()):
        r=items[0][0];states=Counter(v[0]['state'] for v in items)
        mean={};counts={}
        for spec in METRICS:
            numbers=[v[1][spec['id']] for v in items if spec['id'] in v[1]]
            mean[spec['id']]=sum(numbers)/len(numbers) if numbers else None;counts[spec['id']]=len(numbers)
        report['points'].append({'axis_seconds':axis,'day':r['day'],'clock':r['clock'],'time':clock_label(r['clock']),
            'states':{s:states[s] for s in STATES},'observed_seeds':len(items),'metric_counts':counts,'means':mean,
            'first_germination_count':sum(at<=axis for at in first_germinated.values())})
    report['latest_states']=dict(Counter(r['state'] for r in latest.values()));report['invalid_measurements']=invalid
    return report
