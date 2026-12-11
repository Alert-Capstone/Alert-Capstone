"""Read-only numeric forecast endpoints, restricted to registered snapshot channels."""
from __future__ import annotations
import csv
import io
import json
import os
import re
from functools import lru_cache
from datetime import datetime,timedelta
from pathlib import Path
import numpy as np
from fastapi import APIRouter,HTTPException,Query
from fastapi.responses import Response
from prediction.numeric_model import infer,TEST_START

router=APIRouter(prefix='/api/numeric-prediction',tags=['numeric-prediction'])


def root():
    return Path(os.environ.get('NUMERIC_PREDICTION_DIR',str(Path(os.environ.get('MARTS_DIR','data_out'))/'numeric_prediction')))


@lru_cache(maxsize=3)
def read_manifest(path,stamp):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def manifest():
    path=root()/'manifest.json'
    try:
        return read_manifest(str(path),path.stat().st_mtime_ns)
    except (OSError,ValueError):
        raise HTTPException(503,'수치 예측 자료가 준비되지 않았습니다.')


def stream_info(stream_id):
    if not re.fullmatch(r'[a-f0-9]{16}',stream_id):
        raise HTTPException(404,'등록된 항목이 아닙니다.')
    info=next((s for s in manifest()['streams'] if s['id']==stream_id),None)
    if info is None:
        raise HTTPException(404,'등록된 항목이 아닙니다.')
    return info


@lru_cache(maxsize=32)
def read_arrays(path,stamp):
    with np.load(path,allow_pickle=False) as file:
        return {k:file[k] for k in file.files}


def arrays(stream_id):
    stream_info(stream_id)
    path=root()/(stream_id+'.npz')
    try:
        return read_arrays(str(path),path.stat().st_mtime_ns)
    except (OSError,ValueError):
        raise HTTPException(503,'해당 항목의 예측 자료를 읽지 못했습니다.')


def number(value):
    return round(float(value),5) if np.isfinite(value) else None


def stamp(seconds):
    return str(datetime.fromisoformat(manifest()['origin'])+timedelta(seconds=int(seconds)))


def assess_forecast(data, seconds, predicted, kind='temperature'):
    """Allow forecast error, a minimum margin, and temperature operating variability."""
    minimum={'temperature':2.0,'battery':0.02}[kind]
    assessments=[]
    run=0
    previous='within'
    projected=None
    for h, raw in enumerate(predicted):
        target=int(seconds+300*(h+1))
        hour=target%86400//3600
        value=number(raw)
        lower,upper=number(data['lower'][hour]),number(data['upper'][hour])
        if value is None or lower is None or upper is None or lower>upper:
            raise ValueError('Invalid sensor reference range')
        error=number(data['error_band'][h])
        if error is None or error<0:
            raise ValueError('Invalid calibrated forecast error')
        # A wider historical operating range warrants more temperature flexibility.
        # Voltage keeps its own unit-specific margin; no site or device exceptions.
        operating_margin=(upper-lower)*0.5 if kind=='temperature' else 0.0
        tolerance=number(max(minimum,error,operating_margin))
        acceptable_lower,acceptable_upper=number(lower-tolerance),number(upper+tolerance)
        direction='low' if value<acceptable_lower else 'high' if value>acceptable_upper else 'within'
        distance=max(acceptable_lower-value,value-acceptable_upper,0)
        # A dimensionless distance ranks both low and high deviations, not hot devices.
        deviation=distance/max(acceptable_upper-acceptable_lower,1e-8)
        run=(run+1 if direction==previous else 1) if direction!='within' else 0
        previous=direction
        if run>=3 and projected is None:
            projected=(h+1)*5
        assessments.append({'seconds':target,'value':value,'lower':lower,'upper':upper,
                            'acceptable_lower':acceptable_lower,'acceptable_upper':acceptable_upper,
                            'tolerance':tolerance,
                            'outside':direction!='within','direction':direction,
                            'deviation':round(deviation,5),'sustained':run>=3})
    return assessments,projected


def point(data,index):
    t=int(data['times'][index])
    hour=t%86400//3600
    return {'index':index,'seconds':t,'time':stamp(t),'value':number(data['values'][index]),
            'score':number(data['score'][index]),'alert':bool(data['flags'][index]),
            'lower':number(data['lower'][hour]) if 'lower' in data else None,
            'upper':number(data['upper'][hour]) if 'upper' in data else None}


def day_indices(data,day):
    meta=manifest()
    if day not in meta['evaluation_days']:
        raise HTTPException(422,'평가 날짜를 선택해 주세요.')
    lo=(datetime.fromisoformat(day)-datetime.fromisoformat(meta['origin'])).total_seconds()
    return np.flatnonzero((data['times']>lo)&(data['times']<=lo+86400))


@router.get('/meta')
def metadata():
    return manifest()


@lru_cache(maxsize=8)
def overview_snapshot(folder,manifest_stamp,index):
    """A common as-of timestamp for every channel; never substitute an older reading."""
    meta=read_manifest(str(Path(folder)/'manifest.json'),manifest_stamp)
    origin=datetime.fromisoformat(meta['origin'])
    devices={}
    seconds=(index+1)*300
    for s in meta['streams']:
        if s['kind']!='temperature':
            continue
        key=(s['factory'],s['device'])
        device=devices.setdefault(key,{'factory':s['factory'],'factory_name':s['factory_name'],
                                      'device':s['device'],'device_name':s['device_name'],'channels':[]})
        channel={'id':s['id'],'field':s['field'],'label':s['label'],'current':None,
                 'predictions':None,'assessments':None,'status':'unavailable','reason':''}
        path=Path(folder)/(s['id']+'.npz')
        try:
            data=read_arrays(str(path),path.stat().st_mtime_ns)
            if index>=len(data['times']) or int(data['times'][index])!=seconds:
                raise ValueError('Mismatched time grid')
            channel['current']=number(data['values'][index])
            if s['status']!='ready':
                channel.update(status='insufficient',reason=s['reason'])
            else:
                pred=infer(data,data['values'],data['times'],index)
                if pred is None:
                    channel.update(status='missing' if channel['current'] is None else 'gap',reason='연속 관측 부족')
                else:
                    assessments,projected=assess_forecast(data,seconds,pred,s['kind'])
                    channel.update(status='ready',predictions=[p['value'] for p in assessments],
                                   assessments=assessments,projected_minutes=projected)
        except (OSError,ValueError,KeyError):
            channel.update(status='error',reason='자료 확인 필요')
        device['channels'].append(channel)
    return {'index':index,'as_of':str(origin+timedelta(seconds=seconds)),
            'day':str(origin+timedelta(seconds=seconds-1))[:10],
            'target_times':[str(origin+timedelta(seconds=seconds+300*h)) for h in range(1,7)],
            'devices':list(devices.values())}


@router.get('/overview')
def overview(index:int|None=Query(default=None,ge=0)):
    meta=manifest()
    max_index=int((datetime.fromisoformat(meta['recording_end'])-datetime.fromisoformat(meta['origin'])).total_seconds()/300)-1
    min_index=TEST_START//300-1
    current=max_index if index is None else index
    if current<min_index or current>max_index:
        raise HTTPException(422,'모델 평가 기간의 기준 시각을 선택해 주세요.')
    data=overview_snapshot(str(root()),(root()/'manifest.json').stat().st_mtime_ns,current)
    return {**data,'min_index':min_index,'max_index':max_index,'origin':meta['origin'],
            'source_run':meta['source_run'],'horizons':[5,10,15,20,25,30]}


@router.get('/streams/{stream_id}/series')
def series(stream_id:str,day:str|None=None):
    day = day or manifest()['evaluation_days'][-1]
    info=stream_info(stream_id)
    data=arrays(stream_id)
    ids=day_indices(data,day)
    return {'stream':info,'points':[point(data,int(i)) for i in ids]}


@router.get('/streams/{stream_id}/forecast')
def forecast(stream_id:str,index:int=Query(ge=0)):
    info=stream_info(stream_id)
    data=arrays(stream_id)
    if index>=len(data['times']):
        raise HTTPException(404,'해당 관측 시점이 없습니다.')
    if info['status']!='ready':
        return {'available':False,'reason':info['reason'],'points':[]}
    if data['times'][index]<TEST_START:
        return {'available':False,'reason':'모델 선택·보정이 끝난 평가 시점부터 예측합니다.','points':[]}
    predicted=infer(data,data['values'],data['times'],index)
    if predicted is None:
        return {'available':False,'reason':'최근 30분의 수신이 부족합니다. 연속 관측이 쌓이면 예측합니다.','points':[]}
    assessments,projected=assess_forecast(data,int(data['times'][index]),predicted,info['kind'])
    future=[{**a,'time':stamp(a['seconds']),
             'error_lower':number(predicted[h]-data['error_band'][h]),
             'error_upper':number(predicted[h]+data['error_band'][h])} for h,a in enumerate(assessments)]
    current=point(data,index)
    return {'available':True,'issued_at':current['time'],'selected':info['selected'],'points':future,
            'projected_minutes':projected,
            'outside_now':bool(current['value']<current['lower'] or current['value']>current['upper'])}


@router.get('/streams/{stream_id}/export')
def export(stream_id:str,day:str|None=None):
    day = day or manifest()['evaluation_days'][-1]
    info=stream_info(stream_id)
    data=arrays(stream_id)
    ids=day_indices(data,day)
    out=io.StringIO(newline='')
    writer=csv.writer(out)
    writer.writerow(['time','device','metric','unit','value','forecast_30m','score','alert','reference_lower','reference_upper','selected_method'])
    for i in ids:
        p=point(data,int(i))
        pred=infer(data,data['values'],data['times'],int(i)) if info['status']=='ready' and data['times'][i]>=TEST_START else None
        writer.writerow([p['time'],info['device'],info['field'],info['unit'],p['value'],number(pred[-1]) if pred is not None else None,
                         p['score'],p['alert'],p['lower'],p['upper'],info.get('selected','unavailable')])
    return Response('\ufeff'+out.getvalue(),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':f'attachment; filename="numeric-{stream_id}-{day}.csv"'})
