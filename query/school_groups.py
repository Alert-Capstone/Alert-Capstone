"""지역·학교급 조건은 집합으로 조회한다. 무수신 장비와 알람 0을 구분한다."""
import re
from datetime import datetime, time, timedelta
from .local_metadata import load_metadata

from .executor import Executor
from .service import _base_result, _san
from .timeparse import Period, parse_period


def match_school_group(question):
    if not re.search(r'학교', question) or not re.search(r'알람|경보', question):
        return None
    registry = load_metadata('school_registry.json', {'schools': []})['schools']
    regions = [r for r in sorted({s['region'] for s in registry})
               if re.search(re.escape(r) + r'(?:시|군)?(?=\s|에|의|지역|소재|내)', question)]
    if not regions:
        return None
    level = next((v for v in ('초등학교', '중학교', '고등학교') if v in question), None)
    # 고유 학교명은 기존 개별 학교 해석에 맡긴다.
    if not re.search(r'(?<![가-힣])(?:초등학교|중학교|고등학교|학교)', question):
        return None
    schools = [s for s in registry if s['region'] in regions and (not level or s['level'] == level)]
    return {'label': '·'.join(regions) + ' 지역 ' + (level or '학교') + ' 전체', 'schools': schools}


def answer_school_group(question, now, marts_dir, group, period_override=None):
    schools = group['schools']
    devices = sorted({d for s in schools for d in s['device_cds']})
    with Executor(marts_dir) as ex:
        lo, hi = ex.data_available_range()
        available = Period(datetime.combine(lo, time.min), datetime.combine(hi, time.min)+timedelta(days=1), '보유 기간 전체')
        wanted = period_override or parse_period(question, now) or available
        start, end = max(wanted.start, available.start), min(wanted.end, available.end)
        r = _base_result(question, now)
        r.update(template_id='school_alarm_group', intent='지역 학교 전체 알람 이력', route='reference_query',
                 scope_label=group['label'], requested_period=wanted.as_dict(),
                 data_available_range=available.as_dict(),
                 resolved={'factory_cd': None, 'device_cd': None, 'device_cds': devices, 'schools': [s['school'] for s in schools]},
                 marts_used=['agg_daily', 'fact_event_obs', 'fact_fire_incident'], data_version=ex.version)
        if start >= end:
            r.update(status='no_data', summary=f'요청 기간은 보유 기간 {lo} ~ {hi}와 겹치지 않습니다. 같은 학교들의 보유 기간 기록을 아래에서 조회할 수 있습니다.',
                     next_steps=[{'label': f'보유 기간 {lo} ~ {hi} 조회', 'question': f'{question}\n조회 기간: {lo} ~ {hi}'}])
            return _san(r)
        if not devices:
            r.update(status='ok', summary=f'{group["label"]}에 해당하는 등록 장비가 매핑표에 없습니다. 이 조건의 학교를 다른 지역 학교로 바꾸어 조회하지 않았습니다.')
            return _san(r)
        effective = Period(start, end, wanted.label)
        binds = [devices, start, end]
        observations = ex.run('''SELECT device_cd,
            count(*) FILTER (WHERE item_cd_norm IN ('fire','ESystemFire') AND value_num=1) AS alarm_obs,
            count(*) FILTER (WHERE item_cd_norm='eSystemWarning' AND value_num=1) AS warning_obs,
            min(reg_dt) FILTER (WHERE item_cd_norm IN ('fire','ESystemFire') AND value_num=1) AS first_alarm,
            max(reg_dt) FILTER (WHERE item_cd_norm IN ('fire','ESystemFire') AND value_num=1) AS last_alarm
            FROM fact_event_obs WHERE device_cd IN (SELECT unnest(?)) AND reg_dt>=? AND reg_dt<? GROUP BY 1''', binds)
        obs = {v[0]: dict(zip(observations['columns'], v)) for v in observations['rows']}
        coverage = ex.run('''SELECT device_cd, sum(rx_n), min(first_rx), max(last_rx)
            FROM agg_daily WHERE device_cd IN (SELECT unnest(?)) AND date>=CAST(? AS DATE) AND date<CAST(? AS DATE)
            GROUP BY 1''', binds)
        received = {v[0]: v for v in coverage['rows'] if v[1] > 0}
        incidents = ex.run('''SELECT device_cd, count(DISTINCT incident_id) FROM fact_fire_incident
            WHERE device_cd IN (SELECT unnest(?)) AND start_ts>=? AND start_ts<?
            AND classification='confirmed_fire' GROUP BY 1''', binds)
        confirmed = dict(incidents['rows'])
    rows = []
    for school in schools:
        ds = school['device_cds']; seen = [d for d in ds if d in received]; missing = [d for d in ds if d not in received]
        alarm = sum(obs.get(d, {}).get('alarm_obs', 0) for d in ds)
        warning = sum(obs.get(d, {}).get('warning_obs', 0) for d in ds)
        first = [obs[d]['first_alarm'] for d in ds if obs.get(d, {}).get('first_alarm')]
        last = [obs[d]['last_alarm'] for d in ds if obs.get(d, {}).get('last_alarm')]
        rows.append({'school': school['school'], 'registered_devices': len(ds), 'observed_devices': len(seen),
            'alarm_result': '기록 있음' if alarm else '수신 자료에서 기록 없음' if seen else '수신 자료 없어 확인 불가',
            'alarm_observations': alarm if seen or alarm else None,
            'warning_observations': warning if seen or warning else None,
            'confirmed_fire_records': sum(confirmed.get(d, 0) for d in ds),
            'first_alarm': min(first) if first else None, 'last_alarm': max(last) if last else None,
            'missing_devices': ', '.join(missing) or '없음'})
    alarms = sum(x['alarm_observations'] or 0 for x in rows)
    warnings = sum(x['warning_observations'] or 0 for x in rows)
    missing_count = len(devices)-len(received)
    summary = (f'등록된 {group["label"]} {len(schools)}곳({", ".join(s["school"] for s in schools)})의 장비 {len(devices)}대를 대상으로 '
               f'{start.date()} ~ {(end-timedelta(days=1)).date()} 기록을 조회했습니다. '
               f'수신 자료가 있는 장비 {len(received)}대에서 화재 감지·기동 알람 활성 기록 {alarms}개, 일반 경고알람 활성 기록 {warnings}개가 확인됐습니다. ')
    if missing_count:
        summary += f'나머지 {missing_count}대는 이 기간 수신 자료가 없어 알람 발생 여부를 확인할 수 없습니다. '
    summary += '이는 알람 상태 수신 기록 수이며 실제 화재 사건 수가 아닙니다.'
    r.update(status='ok', summary=summary, rows=rows, row_count=len(rows), effective_period=effective.as_dict(),
             partial_period=start!=wanted.start or end!=wanted.end,
             interpretation_note='지역과 학교급을 함께 적용해 등록 학교 전체를 조회했습니다. 중학교·다른 지역 학교는 해당 조건과 일치할 때만 포함합니다.',
             metric={'name': '학교별 화재 감지·기동 알람 활성 기록', 'unit': '수신 기록', 'definition': 'fire=1 또는 ESystemFire=1; eSystemWarning=1은 별도 표시'},
             caveats=['조회 범위는 제공된 매핑표에 등록된 학교·장비입니다. 해당 지역 전체 학교에 장비가 설치되어 있다는 뜻은 아닙니다.',
                      '화재 알람 활성 기록과 일반 경고알람을 분리했습니다. 반복 전송·ON/OFF를 실제 화재 건수로 세지 않습니다.',
                      '수신 자료가 없는 장비는 알람 없음으로 판정하지 않습니다. 수신 자료가 있어도 공백 중 발생 여부까지 보증하지 않습니다.',
                      '확인된 화재는 별도 사건 원장에 해당 장비로 연결된 확인 기록만 집계합니다.'],
             llm={'output_columns': [{'name': k, 'meaning': v} for k,v in {
                 'school':'학교', 'registered_devices':'등록 장비', 'observed_devices':'수신 장비',
                 'alarm_result':'화재 알람 조회 결과', 'alarm_observations':'화재 알람 활성 수신 기록',
                 'warning_observations':'일반 경고알람 수신 기록', 'confirmed_fire_records':'확인된 화재 기록',
                 'first_alarm':'첫 알람', 'last_alarm':'마지막 알람', 'missing_devices':'수신 자료 없는 장비'}.items()]})
    if r['partial_period']:
        r['caveats'].append(f'요청 기간과 보유 기간의 교집합 {start.date()} ~ {(end-timedelta(days=1)).date()}만 조회했습니다.')
    return _san(r)
