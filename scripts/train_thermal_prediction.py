"""Reproducible offline training from delivered CSVs; originals are never modified."""
from __future__ import annotations
import argparse
import base64
import csv
import hashlib
import io
import json
from datetime import datetime, time, timedelta
from pathlib import Path
import sys

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from prediction.model import fit, evaluate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT/'data_out/thermal_prediction')
    parser.add_argument('--train-end', type=time.fromisoformat, required=True)
    parser.add_argument('--calibration-end', type=time.fromisoformat, required=True)
    parser.add_argument('--encoding', default='utf-8-sig')
    args = parser.parse_args()
    def seconds_of_day(value):
        return value.hour * 3600 + value.minute * 60 + value.second
    train_end = seconds_of_day(args.train_end)
    cal_start = train_end + 30
    cal_end = seconds_of_day(args.calibration_end)
    test_start = cal_end + 30
    if train_end <= 0 or cal_start >= cal_end or test_start >= 86400:
        parser.error('Confirm increasing split times within one recording day')
    paths = sorted(args.source.rglob('*_FRAME.csv'))
    if not paths:
        raise ValueError('No *_FRAME.csv camera inputs found')
    args.output.mkdir(parents=True, exist_ok=True)
    cameras = []
    sources = []
    origin = None
    for source_index, path in enumerate(paths, 1):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        groups, raw_count = {}, 0
        device_name = None
        camera_id = f'camera-{source_index}'
        for row in csv.DictReader(path.read_text(encoding=args.encoding).splitlines()):
            stamp = datetime.fromisoformat(row['update_dt'])
            if origin is None:
                origin = datetime.combine(stamp.date(), time())
            if stamp.date() != origin.date():
                raise ValueError('All inputs must be from one recording day')
            current_id = str(row['device'])
            if not current_id or (device_name is not None and current_id != device_name):
                raise ValueError('Invalid or mixed camera ID')
            device_name = current_id
            end = stamp.replace(second=stamp.second//5*5, microsecond=0)+timedelta(seconds=5)
            content = base64.b64decode(row['frame'], validate=True)
            with Image.open(io.BytesIO(content)) as im:
                if im.size != (80,62) or im.format != 'JPEG':
                    raise ValueError('Unexpected frame format')
                feature = np.array(im.convert('RGB').resize((4,3), Image.Resampling.BOX), dtype=float).reshape(-1)/255
            group = groups.setdefault(end, {'features': [], 'latest': stamp, 'jpeg': content})
            group['features'].append(feature)
            if stamp >= group['latest']:
                group.update(latest=stamp, jpeg=content)
            raw_count += 1
        times = sorted(groups)
        if not times:
            raise ValueError(f'No observations in {path.name}')
        seconds = np.array([(t-origin).total_seconds() for t in times], dtype=np.int64)
        x = np.array([np.mean(groups[t]['features'],axis=0) for t in times])
        model, train_windows = fit(x, seconds, train_end)
        result = evaluate(model, x, seconds, cal_start, cal_end, test_start)
        folder = args.output / camera_id
        folder.mkdir(exist_ok=True)
        frame_dir = folder/'frames'
        frame_dir.mkdir(exist_ok=True)
        for i,t in enumerate(times):
            (frame_dir/f'{i}.jpg').write_bytes(groups[t]['jpeg'])
        reference_distance = np.sqrt(np.mean(((x-model['center'])/model['scale'])**2,axis=1))
        reference_mask = (seconds>=cal_start) & (seconds<=cal_end)
        reference_limit = max(float(np.quantile(reference_distance[reference_mask],.99)),1e-6)
        np.savez_compressed(folder/'model.npz', **model, band=result['band'], reference_limit=reference_limit)
        np.savez_compressed(folder/'series.npz', x=x, seconds=seconds,
                            score=result['score'], residual=result['residual'], flags=result['flags'])
        def finite(v):
            return round(float(v),6) if np.isfinite(v) else None
        points = [{'index':i, 'time':t.isoformat(sep=' '), 'seconds':int(seconds[i]),
                   'frame_time':groups[t]['latest'].isoformat(sep=' '),
                   'frames':len(groups[t]['features']), 'brightness':round(float(x[i].mean()*255),3),
                   'score':finite(result['score'][i]), 'residual':finite(result['residual'][i]),
                   'alert':bool(result['flags'][i]),
                   'phase':'train' if seconds[i]<=train_end else 'calibration' if cal_start<=seconds[i]<=cal_end else 'evaluation' if seconds[i]>=test_start else 'gap'}
                  for i,t in enumerate(times)]
        (folder/'series.json').write_text(json.dumps(points,ensure_ascii=False,allow_nan=False),encoding='utf-8')
        starts = [p for i,p in enumerate(points) if p['alert'] and (i==0 or not points[i-1]['alert'])]
        info = {'id':camera_id,'name':path.stem.replace('_FRAME',''), 'raw_frames':raw_count,
                'bins':len(x), 'missing_bins':int((seconds[-1]-seconds[0])//5+1-len(x)),
                'start':str(times[0]),'end':str(times[-1]),'train_windows':train_windows,
                'threshold':result['threshold'], 'reference_limit':reference_limit, 'metrics':result['metrics'],
                'alert_episodes':len(starts),'first_alert':starts[0]['time'] if starts else None,
                'alert_bins':int(result['flags'].sum()),'scored_bins':int(np.isfinite(result['score']).sum()),
                'source_sha256':digest}
        cameras.append(info)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError('Source changed during processing')
        sources.append({'file':path.name,'sha256':digest,'frames':raw_count})
        print(json.dumps(info,ensure_ascii=False),flush=True)
    manifest = {'version':'thermal-ridge-ewma-v1', 'date':origin.date().isoformat(),'mode':'recorded_trial_replay',
                'model':'Direct Ridge AR(6) + forecast residual EWMA', 'ridge_alpha':50,
                'step_seconds':5,'horizon_seconds':30,'lag_bins':6,'feature_dimensions':36,
                'ewma_alpha':.3,'threshold_quantile':.99,'sustained_bins':3,
                'train_end':str(timedelta(seconds=train_end)),
                'calibration_start':str(timedelta(seconds=cal_start)),
                'calibration_end':str(timedelta(seconds=cal_end)),
                'evaluation_start':str(timedelta(seconds=test_start)),
                'normal_labels_verified':False, 'events':[],
                'limitations':['정상 운전 라벨과 독립 시험이 없어 정확도·오탐률·화재 확률은 산출하지 않습니다.',
                               'RGB 영상 특징을 예측합니다. 온도(℃)나 화재 발생 시각 예측이 아닙니다.',
                               '카메라 팔레트·자동 감도·움직임도 점수를 변화시킬 수 있습니다.',
                               '영상 사건 표기는 참고 시각이며 장비 시계 오차와 카메라 대응 관계가 미확정입니다.'],
                'sources':sources,'cameras':cameras,
                'references':['https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm',
                              'https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html']}
    (args.output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')


if __name__ == '__main__':
    main()
