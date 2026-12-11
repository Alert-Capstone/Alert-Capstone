"""세 라우터 공통 응답 보완: 특정할 조건과 실제 조회 가능한 근거를 안내한다."""
from datetime import datetime, time, timedelta
import re

from .catalog import Clarification, Resolved
from .executor import Executor
from .intent import Parse
from .service import ask, _base_result, _san
from .templates import TEMPLATES
from .timeparse import Period, PeriodClarification, PeriodError, parse_period
from .semantic_guidance import split_selection, device_candidates, scope_options, needs_scope_choice


def purpose(question):
    if re.search(r'뭐부터|무엇부터|점검\s*순서|우선\s*(?:점검|확인)', question):
        return 'inspection'
    if re.search(r'(?:정보|데이터).*(?:들어|전송)|수신|카메라', question):
        return 'coverage'
    if re.search(r'화재\s*(?:알람|경보|신호)', question):
        return 'fire_obs_list'
    if re.search(r'경고|경보\s*횟수', question):
        return 'ef_warning_obs'
    return 'signals_summary'


def explanation(question, kind):
    if kind == 'coverage':
        return '정보가 들어오는지는 마지막 수신 시각, 수신한 날짜 수, 통신 공백으로 확인할 수 있습니다.'
    if kind == 'inspection':
        return ('먼저 확인할 장비는 수신이 오래 멈춘 장비, 통신 오류가 반복된 장비, 배터리 0값이나 경고가 기록된 장비 순으로 추릴 수 있습니다. '
                '선택한 현장의 기록에서 점검 후보와 근거를 보여드리겠습니다. 이는 사고 위험도 확정 순위가 아닙니다.')
    if '환기' in question:
        return '풍량·CO₂는 수집하지 않아 환기 성능을 직접 판단할 수 없습니다. 대신 온도와 경고 기록을 관련 참고 자료로 확인할 수 있습니다.'
    if re.search(r'파손|부식', question):
        return '파손·부식은 사진이나 현장 점검이 필요합니다. 센서로 직접 확정할 수는 없지만 수신 끊김·오류·경고 기록을 점검 참고 자료로 확인할 수 있습니다.'
    if '안전 수칙' in question:
        return '직원의 행동·안전 수칙 준수 기록은 수집하지 않습니다. 같은 기간의 경고·수동격발·통신 이상은 확인할 수 있지만, 이 기록으로 직원 행동을 판단하지는 않습니다.'
    if re.search(r'삐삐|소리', question):
        return '소리 자체는 수집하지 않습니다. 어느 장비인지 선택하면 해당 기간의 경고·수동격발·통신 기록을 확인해 드릴 수 있습니다.'
    if re.search(r'늦게|지연', question):
        return '신호 발생 시각과 수신 시각의 차이를 직접 측정한 자료는 없습니다. 대신 수신 공백과 오류 기록을 보여드릴 수 있으며, 이를 전송 지연 시간으로 단정하지 않습니다.'
    if re.search(r'평소|왜|원인|심각|일시적', question):
        return '우선 기록된 신호와 수신 상태를 확인하겠습니다. 원인·심각도 판단에는 장비와 발생 시각, 비교할 정상 기간이 추가로 필요합니다.'
    return '확인된 화재, 경고·수동격발, 통신 오류와 수신 끊김 기록을 확인할 수 있습니다.'


def _scope_reason(question, kind, ext):
    lead = explanation(question, kind)
    if re.search(r'우리|저희|여기|주방|조리실', question):
        need = "이 대화에서는 어느 매장의 장비인지 아직 특정되지 않았습니다. 필요한 정보는 매장·현장 이름 또는 장비 이름입니다. 아래에서 선택해 주세요."
    elif isinstance(ext, Clarification):
        need = '같은 이름으로 여러 장비가 연결되므로 아래에서 현장 또는 장비 하나를 선택해 주세요.'
    else:
        need = '질문의 장소를 등록된 장비와 아직 연결하지 못했습니다. 아래 후보 중 현장·장비를 선택하거나 실제 매장명을 알려 주세요.'
    return lead + '\n\n' + need + ' 기간이 없으면 데이터 기준 최근 7일부터 확인합니다.'


def _period(question, now, override=None):
    if override:
        return override
    try:
        parsed = parse_period(question, now)
    except PeriodClarification:
        parsed = None
    if parsed:
        return parsed
    end = datetime.combine(now.date(), time.min) + timedelta(days=1)
    return Period(end-timedelta(days=7), end, '데이터 기준 최근 7일',
                  caveats=['기간을 특정하지 않아 데이터 마지막 날짜를 포함한 최근 7일을 먼저 확인했습니다.'])


def _inspection(question, period, scope, now, marts_dir, cat):
    """점검 참고 순위. 실제 관측 기반, 물리적 사고/고장 판정과 분리."""
    with Executor(marts_dir, scope=scope) as ex:
        sql = '''SELECT factory_cd, device_cd, max(last_rx) AS last_rx,
          sum(rx_n) AS rx_total, count(*) FILTER(WHERE rx_n>0) AS days_with_rx,
          sum(error7_obs_n) AS error7_n, sum(batt_zero_n) AS batt_zero_n,
          sum(warn_obs_n) AS warning_n, sum(outage_seconds_est) AS outage_seconds,
          max(temp_max_c) AS temp_max_c
          FROM agg_daily WHERE date>=? AND date<?
          AND (? IS NULL OR factory_cd=?) AND (? IS NULL OR device_cd=?)
          GROUP BY 1,2'''
        raw = ex.run(sql, [period.start.date(),period.end.date(),scope.factory_cd,scope.factory_cd,
                           scope.device_cd,scope.device_cd])
    rows = [dict(zip(raw['columns'], row)) for row in raw['rows']]
    for row in rows:
        age = max(0, (period.end-row['last_rx']).total_seconds()) if row['last_rx'] else float('inf')
        row['_sort'] = (age>=180, age if age>=180 else 0, row['error7_n'],row['batt_zero_n'],row['warning_n'],row['outage_seconds'])
        reasons = []
        if age>=180:
            reasons.append('조회 종료 시점 기준 3분 이상 수신 공백 후보')
        for key,label in [('error7_n','통신 오류'),('batt_zero_n','배터리 0값'),('warning_n','경고')]:
            if row[key]: reasons.append(f'{label} {row[key]}회 관측')
        if row['outage_seconds']: reasons.append('기간 중 통신 공백 기록')
        row['check_reason'] = ', '.join(reasons) or '선정 기준의 이상 기록 없음 — 정기 점검 참고'
    rows.sort(key=lambda row: row['_sort'],reverse=True)
    for row in rows: row.pop('_sort')
    count=len(rows); rows=rows[:10]
    r=_base_result(question,now)
    r.update(status='ok',template_id='inspection_candidates',intent='점검 참고 장비',rows=rows,row_count=len(rows),
        summary=f'조회된 장비 {count}대 중 먼저 기록을 확인할 후보 {len(rows)}대를 정리했습니다. 고장·사고를 확정한 순위는 아닙니다.',
        requested_period=period.as_dict(),resolved=dict(factory_cd=scope.factory_cd,device_cd=scope.device_cd,period=period.as_dict()),
        route='reference_query',llm={'output_columns':[{'name':'check_reason','meaning':'점검 참고 근거'},
          {'name':'error7_n','meaning':'통신 오류 관측 수'}, {'name':'warning_n','meaning':'경고 관측 수'},
          {'name':'last_rx','meaning':'마지막 수신'}, {'name':'outage_seconds','meaning':'누적 통신 공백'},
          {'name':'temp_max_c','meaning':'최고 온도 (℃)'}, {'name':'batt_zero_n','meaning':'배터리 0값 관측 수'}]},
        caveats=['수신 공백은 가동시간·통신 일정 때문에 생길 수 있으며 실제 기기 정지와 동일하지 않습니다.',
                 '최근 수신 공백 → 통신 오류 → 배터리 0값 → 경고 → 누적 공백 순으로 정렬했습니다. 물리적 파손·화재 위험도는 판정하지 않습니다.'])
    r['resolved'].update(factory_cds=scope.factory_cds, device_cds=scope.device_cds)
    return r


def complete_answer(question, result, now, marts_dir, cat, context=None):
    """라우터가 실제 답한 결과를 보완한다. 정상 응답의 조회 의미는 유지한다."""
    if result.get('route') == 'dashboard_detail':
        return result
    r = result
    original = question
    period_override = None
    match = re.search(r'\n조회 기간: (\d{4}-\d{2}-\d{2}) ~ (\d{4}-\d{2}-\d{2})$',question)
    if match:
        period_override=Period(datetime.fromisoformat(match[1]),datetime.fromisoformat(match[2])+timedelta(days=1),'선택한 조회 기간')
        question=question[:match.start()]
    question, selected=split_selection(question,cat)
    kind=purpose(question)
    domain=bool(re.search(r'장비|기기|센서|알람|화재|경고|주방|조리실|통신|매장|사고|문제|이상|경보|신호|데이터|정보|카메라|파손|부식|안전|수신|장애|온도|배터리|전압|현황',question))
    if not domain:
        return r
    # 지역+학교급은 선택 후보가 아니라 집합 조건이다. 한 학교 선택을 요구하지 않는다.
    from .school_groups import match_school_group, answer_school_group
    group = match_school_group(question) if selected is None else None
    # 복합 지역/팩토리·제외 조건은 공통 집합 해석을 사용한다.
    if group and (re.search(r'제외|빼고|말고',question) or any(
            isinstance(spec,dict) and spec.get('type')=='factory' and alias.replace(' ','') in question.replace(' ','')
            for alias,spec in cat.aliases.items())):
        group=None
    if group:
        try:
            grouped = answer_school_group(question, now, marts_dir, group, period_override)
        except (PeriodClarification, PeriodError):
            grouped = None  # 기존 날짜 확인 경로로 전달
        if grouped is not None:
            for key in ('routing', 'llm_usage', 'total_elapsed_ms'):
                if r.get(key) is not None:
                    grouped[key] = r[key]
            return grouped
    ext=cat.extract(question)
    from .location_scope import has_collection
    collection = has_collection(ext)
    if collection and (ext.device_cds == [] or ext.factory_cds == []):
        r = _base_result(original,now)
        r.update(status='no_data',scope_label=ext.alias_used, resolved=vars(ext),
                 summary=f'{ext.alias_used} 조건에 일치하는 관측 장비를 등록된 소재지·소속 정보에서 찾지 못했습니다. 지역과 팩토리를 함께 지정했다면 두 조건에 모두 맞는 장비만 조회합니다. 소재지가 등록되지 않은 장비는 포함하지 않았습니다.',
                 caveats=[ext.scope_note or '다른 지역의 자료로 범위를 바꾸지 않았습니다.'])
        return _san(r)
    candidates=device_candidates(question,cat,ext)
    if selected is None and not collection and context and re.search(r'우리|저희|여기',question):
        dev=context.get('device_cd');fac=context.get('factory_cd')
        if dev in cat.devices:
            selected={'factory_cd':cat.device_factory[dev],'device_cd':dev,'label':cat.device_names.get(dev,dev)}
        elif fac in cat.factories:
            selected={'factory_cd':fac,'device_cd':'','label':cat.factory_label(fac)}
    scope_needed=needs_scope_choice(question,ext,{'route':'template'},selected)
    if selected is None and not collection and re.search(r'초등학교|중학교|어린이집',question) and not (isinstance(ext,Resolved) and (ext.factory_cd or ext.device_cd)):
        scope_needed=True
    existing=r.get('clarification') or {}
    if not selected and (scope_needed or (existing.get('options') and not collection)):
        reason=_scope_reason(question,kind,ext)
        r.update(status='needs_clarification',summary=reason,clarification=scope_options(question,cat,ext,candidates,reason),
                 guidance_kind='scope',next_steps=[])
        return _san(r)
    if selected:
        scope=Resolved(selected['factory_cd'] or None,selected['device_cd'] or None,[],selected['label'])
    elif isinstance(ext,Resolved):
        scope=ext
    else:
        scope=Resolved()
    try:
        wanted=_period(question,now,period_override)
    except PeriodError as exc:
        r.update(status='needs_clarification',clarification={'reason':f'날짜를 확인해야 합니다: {exc}. 시작일과 종료일을 YYYY-MM-DD로 적어 주세요.',
            'choices':[],'followups':[]},summary='날짜의 시작·끝을 확인해야 합니다.')
        return _san(r)
    with Executor(marts_dir) as ex: lo,hi=ex.data_available_range()
    available_start=datetime.combine(lo,time.min);available_end=datetime.combine(hi,time.min)+timedelta(days=1)
    if collection and not period_override:
        try:
            if parse_period(question,now) is None:
                wanted=Period(available_start,available_end,'보유 데이터 전체 기간')
        except PeriodClarification:
            pass
    if wanted.end<=available_start or wanted.start>=available_end:
        message=(f'요청한 {wanted.start.date()} ~ {(wanted.end-timedelta(days=1)).date()}는 보유 기간과 겹치지 않습니다. '
                 f'현재 조회 가능한 기간은 {lo} ~ {hi}입니다. 요청 기간의 발생 여부는 이 자료로 확인할 수 없습니다. '
                 '아래 버튼으로 같은 대상의 보유 기간 기록을 확인할 수 있습니다.')
        r.update(status='no_data',summary=message,rows=[],row_count=0,requested_period=wanted.as_dict(),
                 next_steps=[{'label':f'보유 기간 {lo} ~ {hi} 조회','question':f'{original}\n조회 기간: {lo} ~ {hi}'}])
        return _san(r)
    effective=Period(max(wanted.start,available_start),min(wanted.end,available_end),wanted.label,caveats=wanted.caveats)
    failed=r.get('status') in ('needs_clarification','unsupported','error')
    hourly = bool(re.search(r'시간대|시간별|시각별',question))
    preserve_hourly = hourly and r.get('status')=='ok' and r.get('route')=='t2sql'
    should_run=bool(selected or period_override or (kind in ('coverage','inspection') and not preserve_hourly) or failed)
    if kind=='fire_obs_list' and (r.get('template_id') or '').startswith('fire_episode'):
        should_run=True
    returned_scope = r.get('resolved') or {}
    if collection and any(returned_scope.get(k)!=getattr(ext,k) for k in ('factory_cds','device_cds')):
        should_run=True
    if r.get('route')=='answer' and not r.get('rows'):
        should_run=True
    if should_run:
        old=r
        if kind=='inspection':
            r=_inspection(question,effective,scope,now,marts_dir,cat)
        else:
            tid=kind if kind in TEMPLATES else 'signals_summary'
            parsed = None
            if collection and kind not in ('coverage','fire_obs_list'):
                from .intent import parse_question
                parsed = parse_question(f'{question} {effective.start.date()} ~ {(effective.end-timedelta(days=1)).date()}',now,cat)
                if parsed.status=='ok' and parsed.template_id in TEMPLATES:
                    tid=parsed.template_id
                else:
                    parsed=None
            if parsed is None:
                parsed=Parse('ok',template_id=tid,intent=TEMPLATES[tid].title,resolved=scope,period=effective)
            parsed.resolved=scope; parsed.period=effective
            r=ask(question,now,marts_dir=marts_dir,catalog=cat,make_chart=False,
                  parsed_override=parsed)
        for key in ('routing','llm_usage','total_elapsed_ms'):
            if old.get(key) is not None:r[key]=old[key]
        if failed:r['recovered_from']=old.get('status')
        r['question']=original
        r['interpretation_note']=explanation(question,kind)
        r['requested_period']=wanted.as_dict();r['effective_period']=effective.as_dict()
        r['partial_period']=wanted.start<available_start or wanted.end>available_end
    if r.get('status')=='ok':
        label=scope.alias_used or (cat.device_names.get(scope.device_cd,scope.device_cd) if scope.device_cd else cat.factory_label(scope.factory_cd) if scope.factory_cd else '전체 현장')
        if kind=='coverage' and r.get('template_id')=='coverage':
            if hourly:
                r['interpretation_note']='시간대별 상세 분석 대신 장비별 수신일수·마지막 수신·누적 공백을 먼저 제공합니다. 특정 장비와 비교할 시간대를 알려 주시면 범위를 좁힐 수 있습니다.'
            rows=r.get('rows') or []
            last=max((str(x.get('last_rx')) for x in rows if x.get('last_rx')),default='기록 없음')
            days=(effective.end.date()-effective.start.date()).days
            full=sum((x.get('days_with_rx') or 0)>=days for x in rows)
            r['summary']=(f'{label}의 수신 기록을 확인했습니다. 조회된 장비 {len(rows)}대 중 {full}대가 조회 기간의 모든 날짜에 수신 기록이 있습니다. '
                          f'마지막 수신 기록은 {last}입니다. 아래 표에서 장비별 수신일수와 공백을 확인할 수 있습니다. '
                          '이는 보유 데이터 기간의 기록이며 현재 실시간 연결을 보증하지 않습니다.')
        r['scope_label']=label
        r['refinement_prompt']='다른 내용이 필요하면 매장·장비 이름, 확인할 항목(수신·경고·온도·배터리), 기간 중 바꿀 조건을 말씀해 주세요.'
        r.setdefault('interpretation_note',explanation(question,kind))
        if collection:
            r['caveats']=list(dict.fromkeys(r.get('caveats',[])+[scope.scope_note]))
        r['caveats']=list(dict.fromkeys(r.get('caveats',[])+wanted.caveats))
        if wanted.start<available_start or wanted.end>available_end:
            r['caveats'].append(f'요청 기간 중 보유 자료 {effective.start.date()} ~ {(effective.end-timedelta(days=1)).date()}만 조회했습니다.')
    return _san(r)
