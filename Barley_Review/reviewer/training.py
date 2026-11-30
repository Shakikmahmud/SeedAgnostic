from __future__ import annotations

from collections import Counter,defaultdict
import hashlib
import json
from pathlib import Path
import shutil

import numpy as np

from .features import FEATURE_NAMES
from .naming import STATES,clock_seconds
from .store import dump,now,uid


def softmax(values):
    shifted=values-np.max(values,axis=1,keepdims=True)
    exp=np.exp(shifted)
    return exp/np.sum(exp,axis=1,keepdims=True)


def classification_metrics(y,probabilities):
    predicted=np.argmax(probabilities,axis=1);matrix=np.zeros((3,3),int)
    for expected,actual in zip(y,predicted):matrix[int(expected),int(actual)]+=1
    by_class=[]
    for i,state in enumerate(STATES):
        tp=int(matrix[i,i]);p=tp/max(1,int(matrix[:,i].sum()));r=tp/max(1,int(matrix[i].sum()))
        by_class.append({'state':state,'precision':round(p,5),'recall':round(r,5),'f1':round(2*p*r/(p+r),5) if p+r else 0.,'support':int(matrix[i].sum())})
    return {'accuracy':round(float(np.mean(predicted==y)),5),'macro_f1':round(float(np.mean([x['f1'] for x in by_class])),5),
            'balanced_accuracy':round(float(np.mean([x['recall'] for x in by_class])),5),'classes':list(STATES),
            'confusion_matrix':matrix.tolist(),'by_class':by_class,'validation_images':len(y),
            'confidence_calibrated':False,'scope':'Held-out seeds from this local collection; not an independent biological validation.'}


def build_survival(raw_samples,trays):
    """Delayed-entry Kaplan–Meier for time to first *observed* confirmed germination.

    Events use the observation interval's upper endpoint. No time is invented
    for a left-censored seed or for a cohort without adequate observed events.
    """
    by_seed=defaultdict(list)
    for sample in raw_samples:by_seed[sample['seed_group']].append(sample)
    records=[];excluded=Counter()
    starts={t['tray_id']:t.get('start_clock') for t in trays}
    for seed,values in by_seed.items():
        values=sorted(values,key=lambda x:x['axis_seconds']);start=starts.get(values[0]['tray_id'])
        if not start:excluded['tray_start_unknown']+=1;continue
        baseline=clock_seconds(start)/3600
        values=[v for v in values if v['axis_seconds']/3600>=baseline]
        if len(values)<2:excluded['insufficient_followup']+=1;continue
        first_positive=next((i for i,v in enumerate(values) if v['state']=='germinated'),None)
        if first_positive==0:excluded['already_germinated_at_first_review']+=1;continue
        if first_positive is not None:
            if any(v['state']!='germinated' for v in values[first_positive+1:]):excluded['reversed_germination_label']+=1;continue
            record={'entry':values[0]['axis_seconds']/3600-baseline,'stop':values[first_positive]['axis_seconds']/3600-baseline,'event':True,
                    'interval_start':values[first_positive-1]['axis_seconds']/3600-baseline}
        else:record={'entry':values[0]['axis_seconds']/3600-baseline,'stop':values[-1]['axis_seconds']/3600-baseline,'event':False}
        if record['stop']<=record['entry']:continue
        records.append(record)
    events=sum(r['event'] for r in records)
    if events<5 or len(records)<8:
        return {'available':False,'reason':'Timing needs tray start times, at least 8 training-seed trajectories and 5 observed not-yet-germinated → germinated transitions.',
                'eligible_seeds':len(records),'observed_events':events,'excluded':dict(excluded)}
    survival=1.;curve=[]
    for event_time in sorted({r['stop'] for r in records if r['event']}):
        risk=sum(r['entry']<=event_time<=r['stop'] for r in records)
        deaths=sum(r['event'] and r['stop']==event_time for r in records)
        survival*=1-deaths/risk
        curve.append({'hours':round(event_time,6),'survival':round(survival,8),'at_risk':risk,'events':deaths})
    return {'available':True,'method':'delayed_entry_kaplan_meier','target':'First reviewer-confirmed germination at an observation time',
            'event_interval_convention':'Upper endpoint; exact biological onset lies between the preceding negative and first positive review.',
            'conditional_on_image':False,'eligible_seeds':len(records),'observed_events':events,'right_censored':len(records)-events,
            'maximum_followup_hours':max(r['stop'] for r in records),'curve':curve,'excluded':dict(excluded)}


def forecast_from_survival(model,current_hours):
    if not model or not model.get('available'):return {'available':False,'reason':(model or {}).get('reason','No timing model was trained.')}
    if current_hours is None or current_hours<0:return {'available':False,'reason':'Set this tray\'s Day 1 moistening/start time to interpret elapsed hours.'}
    horizon=model['maximum_followup_hours']
    if current_hours>=horizon:return {'available':False,'reason':'This observation is beyond the timing model\'s observed follow-up. No extrapolation was made.'}
    def survival(t):
        return next((p['survival'] for p in reversed(model['curve']) if p['hours']<=t),1.)
    current=survival(current_hours)
    if current<=0:return {'available':False,'reason':'The training cohort has no remaining observed survival probability at this time.'}
    quantiles={}
    for name,probability in [('lower_hours',.25),('median_hours',.5),('upper_hours',.75)]:
        match=next((p for p in model['curve'] if p['hours']>current_hours and 1-p['survival']/current>=probability),None)
        quantiles[name]=round(match['hours']-current_hours,2) if match else None
    return {'available':True,**quantiles,'probability_next_24h':round(1-survival(current_hours+24)/current,5) if current_hours+24<=horizon else None,
            'supported_future_hours':round(horizon-current_hours,2),'eligible_training_seeds':model['eligible_seeds'],
            'method':'Cohort timing baseline','conditional_on_image':False,
            'note':'Population estimate from training-seed review histories; not an image-specific germination-time model. Null quantiles were not reached during follow-up.'}


def prepare_plan(store,study_id,progress=None):
    study=store.study(study_id)
    if not study['protocol'].get('confirmed'):raise ValueError('Confirm your three label definitions and germination criterion in Settings before preparing training.')
    revision=store.revision()
    rows=store.rows('''select o.*,l.state,a.sha256,a.pixel_sha,a.id as rgb_id from labels l join observations o on o.id=l.observation_id
        join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 where o.study_id=? and l.image_sha=a.sha256 order by o.id''',(study_id,))
    samples=[];excluded=Counter()
    for index,row in enumerate(rows):
        observation=store.observation(row['id'],False)
        if observation['conflict']:excluded['unresolved_image_conflict']+=1;continue
        if not store.blob_ok(observation['selected']['rgb']):excluded['missing_or_corrupt_local_image']+=1;continue
        try:features=store.features(row['id'],observation)
        except (ValueError,OSError):excluded['invalid_features']+=1;continue
        if not features.get('valid'):excluded['invalid_features']+=1;continue
        sample={k:row[k] for k in ['id','tray_id','row_no','column_no','day','clock','axis_seconds','state','sha256','pixel_sha','rgb_id']}
        sample['seed_group']=f"{row['tray_id']}:{row['row_no']}:{row['column_no']}";sample['vector']=features['vector']
        sample['mask_sha256']=observation['selected'].get('mask',{}).get('sha256')
        samples.append(sample)
        if progress and index%25==0:progress((index+1)/max(1,len(rows))*.6,f'Checking reviewed local images {index+1:,} / {len(rows):,}')
    by_seed=defaultdict(list)
    for sample in samples:by_seed[sample['seed_group']].append(sample)
    reversed_seeds=set()
    for seed,items in by_seed.items():
        positive=False
        for sample in sorted(items,key=lambda x:x['axis_seconds']):
            if positive and sample['state']!='germinated':reversed_seeds.add(seed)
            positive=positive or sample['state']=='germinated'
    if reversed_seeds:
        excluded['reversed_seed_trajectories']=len(reversed_seeds);samples=[s for s in samples if s['seed_group'] not in reversed_seeds]
    by_hash=defaultdict(list)
    for sample in samples:by_hash[sample['pixel_sha']].append(sample)
    ambiguous={sha for sha,items in by_hash.items() if len({i['state'] for i in items})>1}
    excluded['identical_pixels_with_different_labels']=sum(len(by_hash[h]) for h in ambiguous)
    samples=[s for s in samples if s['pixel_sha'] not in ambiguous]
    if not samples:raise ValueError('No eligible reviewed images are available. Review seeds and resolve image/label conflicts first.')
    # Seed sequences and identical images form connected groups before splitting.
    # This prevents both temporal leakage and duplicate-content leakage.
    parents={s['seed_group']:s['seed_group'] for s in samples}
    def root(value):
        while parents[value]!=value:parents[value]=parents[parents[value]];value=parents[value]
        return value
    first={}
    for sample in samples:
        sha=sample['pixel_sha'];seed=sample['seed_group']
        if sha in first:parents[root(seed)]=root(first[sha])
        else:first[sha]=seed
    for sample in samples:sample['split_group']=root(sample['seed_group'])
    unique={}
    for sample in samples:unique.setdefault(sample['pixel_sha'],sample)
    unique=list(unique.values());excluded['duplicate_training_images']=len(samples)-len(unique)
    counts=Counter(s['state'] for s in unique)
    if any(counts[s]<8 for s in STATES):raise ValueError('Training needs at least 8 distinct reviewed images in each state, including held-out examples. Current counts: '+', '.join(f'{s}: {counts[s]}' for s in STATES))
    groups=sorted({s['split_group'] for s in unique})
    if len(groups)<6:raise ValueError('Training needs at least 6 independent seed/content groups. More hourly images of the same seeds do not create new groups.')
    found=None
    for attempt in range(250):
        rng=np.random.default_rng(2026+attempt);shuffled=np.array(groups,dtype=object);rng.shuffle(shuffled)
        held=set(shuffled[:max(2,round(len(groups)*.25))])
        train=[s for s in unique if s['split_group'] not in held];validation=[s for s in unique if s['split_group'] in held]
        tc=Counter(s['state'] for s in train);vc=Counter(s['state'] for s in validation)
        if min(tc[s] for s in STATES)>=6 and min(vc[s] for s in STATES)>=2:found=(train,validation,held);break
    if not found:raise ValueError('A seed-separated holdout with all three states is not possible yet. Review more seeds in every state; the app will not fall back to a leaking random-image split.')
    train,validation,held=found
    rng=np.random.default_rng(2026);capped=[]
    per_group=defaultdict(list)
    for sample in train:per_group[(sample['seed_group'],sample['state'])].append(sample)
    for items in per_group.values():
        indices=rng.permutation(len(items))[:24];capped.extend(items[int(i)] for i in indices)
    balanced_count=min(sum(s['state']==state for s in capped) for state in STATES)
    if balanced_count<6:raise ValueError('Too few independent examples remain after per-seed capping. Review more seeds.')
    balanced=[]
    for state in STATES:
        items=[s for s in capped if s['state']==state]
        balanced.extend(items[int(i)] for i in rng.permutation(len(items))[:balanced_count])
    train_groups={s['split_group'] for s in balanced}
    timing_samples=[s for s in samples if s['split_group'] not in held]
    identifier=uid();plan={'id':identifier,'study_id':study_id,'revision':revision,'created':now(),'classes':list(STATES),
        'adapter':'numpy_softmax_v1','architecture':'From-scratch feature baseline (not the final CNN)',
        'train':balanced,'validation':validation,'timing_samples':timing_samples,'available_counts':dict(counts),
        'train_counts':{s:balanced_count for s in STATES},'validation_counts':{s:sum(x['state']==s for x in validation) for s in STATES},
        'train_seed_groups':len({s['seed_group'] for s in balanced}),'validation_seed_groups':len({s['seed_group'] for s in validation}),
        'excluded':dict(excluded),'protocol':study['protocol'],'feature_names':list(FEATURE_NAMES),'sampling_seed':2026,
        'split':'Seed/content-connected groups; validation keeps its natural class distribution; only training is balanced.',
        'maximum_per_seed_per_class':24,'training_origin':'own_reviewed_data','approval_required':True}
    if store.revision()!=revision:raise ValueError('The dataset changed while preparing it. Prepare a fresh training request.')
    with store.connect() as c:c.execute('insert into plans values(?,?,?,?,?)',(identifier,study_id,revision,dump(plan),now()))
    if progress:progress(1,'Balanced training request ready for your approval')
    return plan_public(plan)


def plan_public(plan):
    return {k:v for k,v in plan.items() if k not in {'train','validation','timing_samples'}}|{'train_images':len(plan['train']),'validation_images':len(plan['validation'])}


def load_plan(store,plan_id):
    row=store.one('select * from plans where id=?',(plan_id,))
    if not row:raise ValueError('Prepare a balanced dataset first.')
    return json.loads(row['manifest'])


def materialize_dataset(store,plan):
    target=store.root/'exports'/'training'/plan['id'];target.mkdir(parents=True,exist_ok=True)
    exported=[]
    for split in ['train','validation']:
        for sample in plan[split]:
            observation=store.observation(sample['id'],False)
            if observation['selected'].get('rgb',{}).get('sha256')!=sample['sha256']:raise ValueError('An image changed after training approval. Prepare a new request.')
            if observation['selected'].get('mask',{}).get('sha256')!=sample.get('mask_sha256'):raise ValueError('A mask changed after preparation. Prepare a new request.')
            paths={}
            for kind in ['rgb','mask']:
                asset=observation['selected'].get(kind)
                if not asset:continue
                if not store.blob_ok(asset):raise ValueError('A required local image is missing or corrupt. Re-import or sync it before training.')
                basename=f"{sample['tray_id']}_{sample['row_no']}x{sample['column_no']}_Day{sample['day']}_{sample['clock']}{asset['ext']}"
                destination=target/split/sample['state']/kind/basename;destination.parent.mkdir(parents=True,exist_ok=True)
                if not destination.exists():shutil.copyfile(store.blob_path(asset['sha256'],asset['ext']),destination)
                paths[kind]=destination.relative_to(target).as_posix()
            exported.append({k:v for k,v in sample.items() if k!='vector'}|{'split':split,'paths':paths})
    (target/'dataset.json').write_text(dump({'plan':plan_public(plan),'images':exported}),encoding='utf-8')
    import csv
    with (target/'labels.csv').open('w',newline='',encoding='utf-8') as f:
        writer=csv.writer(f);writer.writerow(['split','state','tray','row','column','day','time_hhmmss','seed_group','split_group','sha256','rgb_path','mask_path'])
        for sample in exported:writer.writerow([sample['split'],sample['state'],sample['tray_id'],sample['row_no'],sample['column_no'],sample['day'],sample['clock'],sample['seed_group'],sample['split_group'],sample['sha256'],sample['paths'].get('rgb',''),sample['paths'].get('mask','')])
    return target


def train_baseline(store,plan_id,approved=False,progress=None):
    if approved is not True:raise ValueError('Training needs your explicit approval for the prepared dataset.')
    plan=load_plan(store,plan_id)
    if store.revision()!=plan['revision']:raise ValueError('Images, labels or protocol changed after preparation. Prepare and approve a fresh request.')
    if progress:progress(.02,'Copying the approved train/validation images into a local dataset')
    dataset=materialize_dataset(store,plan)
    x=np.array([s['vector'] for s in plan['train']],np.float64);y=np.array([STATES.index(s['state']) for s in plan['train']])
    mean=x.mean(axis=0);scale=x.std(axis=0);scale[scale<1e-6]=1
    x=np.clip((x-mean)/scale,-8,8);targets=np.eye(3)[y]
    weights=np.zeros((x.shape[1],3));bias=np.zeros(3);losses=[]
    for epoch in range(450):
        probability=softmax(x@weights+bias);error=probability-targets
        weights-=.12*(x.T@error/len(x)+.003*weights);bias-=.12*error.mean(axis=0)
        if epoch%50==0:
            loss=float(-np.log(np.maximum(probability[np.arange(len(y)),y],1e-12)).mean());losses.append({'epoch':epoch,'loss':round(loss,6)})
            if progress:progress(.10+.70*(epoch/450),f'Training from your reviewed images: pass {epoch+1} / 450')
    val=np.array([s['vector'] for s in plan['validation']],float);vy=np.array([STATES.index(s['state']) for s in plan['validation']])
    probabilities=softmax(np.clip((val-mean)/scale,-8,8)@weights+bias);metrics=classification_metrics(vy,probabilities)
    timing=build_survival(plan['timing_samples'],store.rows('select * from trays where study_id=?',(plan['study_id'],)))
    identifier=uid();model={'format':'barley-review-model/1','adapter':'numpy_softmax_v1','name':'Own-data baseline '+now()[:16],
        'classes':list(STATES),'feature_names':list(FEATURE_NAMES),'mean':mean.tolist(),'scale':scale.tolist(),'weights':weights.tolist(),'bias':bias.tolist(),
        'study_id':plan['study_id'],'training_origin':'own_reviewed_data','pretrained_weights':False,'created':now(),
        'training':{'tray_ids':sorted({s['tray_id'] for part in ['train','validation','timing_samples'] for s in plan[part]},key=int),'approved_at':now(),'plan_id':plan_id,'dataset_revision':plan['revision'],'train_counts':plan['train_counts'],
                    'validation_counts':plan['validation_counts'],'train_seed_groups':plan['train_seed_groups'],'validation_seed_groups':plan['validation_seed_groups'],
                    'dataset_fingerprint':hashlib.sha256(dump([s['sha256']+':'+(s.get('mask_sha256') or '')+':'+s['state'] for s in plan['train']+plan['validation']]).encode()).hexdigest(),
                    'train_pixel_hashes':sorted({s['pixel_sha'] for s in plan['train']}),
                    'validation_pixel_hashes':sorted({s['pixel_sha'] for s in plan['validation']}),
                    'loss_history':losses,'split':plan['split'],'protocol':plan['protocol']},'metrics':metrics,'timing_model':timing,
        'confidence':{'type':'softmax_score','calibrated':False},'limitations':'Small feature baseline for workflow testing. Not the final CNN; held-out seeds are from the same collection.'}
    folder=store.root/'models'/identifier;folder.mkdir();(folder/'model.json').write_text(dump(model),encoding='utf-8')
    with store.connect() as c:c.execute('insert into models values(?,?,?,?,?,?,?)',(identifier,model['name'],model['adapter'],dump(model),str(folder),0,now()))
    if progress:progress(1,'Model trained. Review its holdout results, then activate it for predictions.')
    return {'model_id':identifier,'name':model['name'],'metrics':metrics,'timing_model':timing,'dataset_path':str(dataset),'requires_activation':True,'plan':plan_public(plan)}
