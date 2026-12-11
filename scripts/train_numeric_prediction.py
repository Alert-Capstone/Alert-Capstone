"""Build sensor forecasts from the immutable CURRENT snapshot, without altering inputs."""
from __future__ import annotations
import argparse
import hashlib
import math
import json
from datetime import datetime,timedelta
from pathlib import Path
import sys
import numpy as np
import duckdb

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from query.catalog import Catalog
from query.executor import resolve_marts_dir
from prediction.numeric_model import train,STEP,TEST_START,HORIZON

FIELDS=[('temp'+c,'온도 '+c,'temperature','℃',1) for c in ['A1','A2','A3','A4','B1','B2','B3','B4']]
FIELDS += [('batt_mv','배터리 전압','battery','V',1000)]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--marts',type=Path,default=ROOT/'data_out')
    parser.add_argument('--output',type=Path,default=ROOT/'data_out/numeric_prediction')
    args=parser.parse_args()
    source,run_id,_=resolve_marts_dir(args.marts)
    parquet=source/'fact_sensor_minute.parquet'
    digest=hashlib.sha256(parquet.read_bytes()).hexdigest()
    catalog=Catalog.from_marts_dir(args.marts)
    con=duckdb.connect()
    start,end,rows=con.execute('select min(minute),max(minute),count(*) from read_parquet(?)',[str(parquet)]).fetchone()
    if start is None:
        raise ValueError('No numeric observations')
    origin = start.replace(hour=0, minute=0, second=0, microsecond=0)
    n = math.floor((end - origin).total_seconds() / STEP) + 1
    if n * STEP < TEST_START + HORIZON * STEP:
        raise ValueError('Provide enough data for the evaluation period after the 12-day fit and calibration window')
    recording_end = origin + timedelta(seconds=n * STEP)
    first_day = (origin + timedelta(seconds=TEST_START - 1)).date()
    last_day = (recording_end - timedelta(seconds=1)).date()
    evaluation_days = [(first_day + timedelta(days=i)).isoformat()
                       for i in range((last_day - first_day).days + 1)]
    expressions=[]
    for field,_,kind,_,divisor in FIELDS:
        condition=f'{field}_n>0 AND isfinite({field}_avg)'
        if kind=='battery':
            condition+=' AND batt_zero_n=0 AND batt_mv_avg>0'
        expressions.append(f'''CASE WHEN count(*) FILTER(WHERE {condition})>=3 THEN
          sum({field}_avg*{field}_n) FILTER(WHERE {condition}) /
          sum({field}_n) FILTER(WHERE {condition}) / {divisor} ELSE NULL END AS {field}''')
    sql=f'''SELECT factory_cd,device_cd,
      (floor(epoch(minute)/300)*300+300-epoch(CAST(? AS TIMESTAMP)))::BIGINT AS seconds,
      {','.join(expressions)}, count(*) FILTER(WHERE batt_zero_n>0) AS zero_minutes
      FROM read_parquet(?) GROUP BY 1,2,3 ORDER BY 1,2,3'''
    table=con.execute(sql,[origin,str(parquet)]).fetchnumpy()
    con.close()
    args.output.mkdir(parents=True,exist_ok=True)
    times=np.arange(1,n+1,dtype=np.int64)*300
    keys=np.array([str(f)+'|'+str(d) for f,d in zip(table['factory_cd'],table['device_cd'])])
    unique,offsets,counts=np.unique(keys,return_index=True,return_counts=True)
    streams=[]
    for device_index,(_,offset,count) in enumerate(zip(unique,offsets,counts)):
        sl=slice(offset,offset+count)
        factory,device=str(table['factory_cd'][offset]),str(table['device_cd'][offset])
        ids=table['seconds'][sl]//300-1
        for field,label,kind,unit,_ in FIELDS:
            observed=np.ma.filled(table[field][sl],np.nan).astype(float)
            if not np.isfinite(observed).any():
                continue
            values=np.full(n,np.nan)
            values[ids]=observed
            stream_id=hashlib.sha256((factory+'|'+device+'|'+field).encode()).hexdigest()[:16]
            info={'id':stream_id,'factory':factory,'factory_name':catalog.factory_label(factory),
                  'device':device,'device_name':catalog.device_names.get(device,device),
                  'field':field,'label':label,'kind':kind,'unit':unit,
                  'coverage':round(float(np.isfinite(values).mean()),4),
                  'observed_bins':int(np.isfinite(values).sum()),'total_bins':n,
                  'battery_zero_minutes':int(np.sum(table['zero_minutes'][sl])) if kind=='battery' else 0}
            try:
                model,score,flags,metrics,train_windows=train(values,times,kind)
                info.update(status='ready',selected=str(model['selected']),metrics=metrics,train_windows=train_windows,
                            alert_bins=int(flags.sum()),scored_bins=int(np.isfinite(score).sum()))
            except ValueError as e:
                model={}
                score=np.full(n,np.nan);flags=np.zeros(n,bool)
                info.update(status='insufficient',reason=str(e))
            np.savez_compressed(args.output/(stream_id+'.npz'),values=values,times=times,score=score,flags=flags,**model)
            streams.append(info)
        if (device_index+1)%25==0:
            print(f'Processed {device_index+1}/{len(unique)} devices, {len(streams)} channels',flush=True)
    if hashlib.sha256(parquet.read_bytes()).hexdigest()!=digest:
        raise ValueError('Snapshot changed during training')
    ready=[s for s in streams if s['status']=='ready']
    default=next((s['id'] for s in ready if s['field']=='tempA1' and s['coverage']>.98),ready[0]['id'] if ready else None)
    manifest={'version':'numeric-ar6-v1','source_run':run_id,'source_sha256':digest,'source_rows':rows,
              'origin':str(origin),'recording_end':str(recording_end),
              'step_minutes':5,'horizon_minutes':30,'evaluation_days':evaluation_days,
              'default_stream':default,'devices':len(unique),'channels':len(streams),
              'ready_channels':len(ready),'ridge_channels':sum(s['selected']=='ridge' for s in ready),
              'persistence_channels':sum(s['selected']=='persistence' for s in ready),
              'splits':{'train':'days 1–8','selection':'days 9–10','calibration':'days 11–12','evaluation':'day 13 onward'},
              'normal_labels_verified':False,'streams':streams,
              'limitations':['평소 범위는 학습 자료의 시간대별 분포이며 안전 기준이 아닙니다.',
                             '정상·사고 라벨이 없어 화재 확률과 탐지 정확도를 계산하지 않습니다.',
                             '수신 부족·누락은 보간하지 않으며 예측을 보류합니다.',
                             '배터리 0값의 의미가 미확정이므로 해당 분을 예측에서 제외합니다.'],
              'references':['https://otexts.com/fpp3/accuracy.html','https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm']}
    (args.output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps({k:v for k,v in manifest.items() if k not in ('streams','limitations','references')},ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
