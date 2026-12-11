"""Read-only prediction API. Only registered IDs can address model artifacts."""
from __future__ import annotations
import csv
import io
import json
import os
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timedelta

import numpy as np
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response
from prediction.model import forecast

router = APIRouter(prefix='/api/prediction', tags=['prediction'])


def root():
    return Path(os.environ.get('PREDICTION_DIR', str(Path(os.environ.get('MARTS_DIR','data_out'))/'thermal_prediction')))


def manifest():
    try:
        return json.loads((root()/'manifest.json').read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        raise HTTPException(503, '예측 자료가 준비되지 않았습니다. 학습 자료를 생성한 뒤 다시 시도해 주세요.')


def camera(camera_id):
    meta = manifest()
    match = next((c for c in meta['cameras'] if c['id']==camera_id),None)
    if match is None or not camera_id.startswith('camera-') or not camera_id[7:].isdigit():
        raise HTTPException(404, '등록된 카메라가 아닙니다.')
    return match


@lru_cache(maxsize=6)
def load_artifacts(folder, version_stamp):
    path = Path(folder)
    with np.load(path/'model.npz', allow_pickle=False) as data:
        model = {k:data[k] for k in data.files}
    with np.load(path/'series.npz', allow_pickle=False) as data:
        arrays = {k:data[k] for k in data.files}
    points = json.loads((path/'series.json').read_text(encoding='utf-8'))
    return model, arrays, points


def artifacts(camera_id):
    camera(camera_id)
    folder = root()/camera_id
    try:
        return load_artifacts(str(folder), (root()/'manifest.json').stat().st_mtime_ns)
    except (OSError, ValueError, KeyError):
        raise HTTPException(503, '예측 자료를 읽을 수 없습니다. 학습 결과를 확인해 주세요.')


@router.get('/meta')
def metadata():
    return manifest()


@router.get('/cameras/{camera_id}/series')
def series(camera_id: str):
    _, _, points = artifacts(camera_id)
    return {'camera':camera(camera_id), 'points':points}


@router.get('/cameras/{camera_id}/forecast')
def prediction(camera_id: str, index: int = Query(ge=0)):
    model, arrays, points = artifacts(camera_id)
    if index >= len(points):
        raise HTTPException(404, '해당 관측 시점이 없습니다.')
    point = points[index]
    # Retrospective model fitting must never masquerade as an available past forecast.
    if point['phase'] != 'evaluation':
        return {'available':False,'reason':'학습과 보정이 끝난 평가 구간에서 예측을 제공합니다.','points':[]}
    p = forecast(model, arrays['x'], arrays['seconds'], index)
    if p is None:
        return {'available':False,'reason':'연속된 관측 6개가 필요합니다. 수신 공백 뒤에는 다시 누적합니다.','points':[]}
    out = []
    projected_run = 0
    projected_change_seconds = None
    for h, vector in enumerate(p):
        value = float(vector.mean()*255)
        width = float(model['band'][h])
        reference_ratio = float(np.sqrt(np.mean(((vector-model['center'])/model['scale'])**2))/model['reference_limit'])
        projected_run = projected_run+1 if reference_ratio>1 else 0
        if projected_run >= 3 and projected_change_seconds is None:
            projected_change_seconds = (h+1)*5
        out.append({'seconds':point['seconds']+(h+1)*5,
                    'time':str(datetime.fromisoformat(point['time'])+timedelta(seconds=(h+1)*5)),
                    'brightness':round(value,3),'lower':round(max(0,value-width),3),
                    'upper':round(min(255,value+width),3),'reference_ratio':round(reference_ratio,6)})
    current_reference_ratio = float(np.sqrt(np.mean(((arrays['x'][index]-model['center'])/model['scale'])**2))/model['reference_limit'])
    return {'available':True,'issued_at':point['time'],'points':out,
            'projected_change_seconds':projected_change_seconds,
            'current_reference_ratio':round(current_reference_ratio,6),
            'band_label':'보정 구간 밝기 절대오차의 90백분위 범위 (보장된 신뢰구간 아님)'}


@router.get('/cameras/{camera_id}/frames/{index}')
def frame(camera_id: str, index: int):
    _, _, points = artifacts(camera_id)
    if index < 0 or index >= len(points):
        raise HTTPException(404, '해당 프레임이 없습니다.')
    path = root()/camera_id/'frames'/f'{index}.jpg'
    if not path.is_file():
        raise HTTPException(404,'프레임 파일이 없습니다.')
    return FileResponse(path,media_type='image/jpeg')


@router.get('/cameras/{camera_id}/export')
def export(camera_id: str):
    _, _, points = artifacts(camera_id)
    out = io.StringIO(newline='')
    fields = ['time','frame_time','frames','phase','brightness','score','alert']
    writer = csv.DictWriter(out,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    writer.writerows(points)
    return Response('\ufeff'+out.getvalue(),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':f'attachment; filename="{camera_id}-prediction.csv"'})
