"""의미 라우터의 실행 가능한 대안과 실제 카탈로그 선택지.

후속 질문은 원래 요청을 보존하고 선택한 조회 범위만 명시한다.
질의 의도/템플릿 선택은 LLM에서 수행하며 이 모듈은 범위 검증만 담당한다.
"""
import re
from difflib import SequenceMatcher
from .catalog import Clarification, Resolved
from .intent import _LOOKS_LIKE_QUERY_RE


POLICY = '''
사용자 응대 정책(기존의 모호성 되묻기보다 우선):
- 사고/문제/이상처럼 포괄적인 질문도 데이터 요청이다. answer로 사건이 없다거나 정상이라고 단정하지 말고 실제 조회한다.
- 장소 외의 질문 모호성은 조회를 막는 이유가 아니다. 가장 관련 있는 지표로 먼저 조회하고 approximation에 해석과 한계를 한 문장으로 적는다.
- 큰 사고/별일/장비 문제 => signals_summary 또는 overview. 경고 신호 => ef_warning_obs. 반복 문제 => outage_top 또는 복합 SQL. 수신 여부 => coverage. 지연 여부는 수신/통신 공백을 참고로 제공하되 실제 전송 지연 측정과 다르다고 명시한다.
- 최근/근래/요즘은 최근 7일, 기간 생략은 전체 보유 기간. 데이터에 없는 물리적 파손/행동/환기 판단은 직접 확인할 수 없다고 설명하고 요청이 점검 목적이면 관련 수신·경고·온도 자료를 먼저 보여줄 수 있다.
- 질문에 부정/제외/비교 조건이 있으면 유지한다. 없는 데이터나 발생 사실을 지어내지 않는다. 근거 없는 정상/무사고 단정 금지.
- scope_text: 질문에 실제로 등장한 장소/시설/장비 명칭만 원문 그대로 복사한다. 장소 언급이 없으면 빈 문자열. 장비/신호/기록 같은 일반 지표 단어는 장소가 아니다. 장소 언급 없는 반복 문제·기록 증가·신호 심각성 질문은 all로 먼저 조회한다. 일상 대화도 scope_mode=all, scope_text는 빈 문자열.
- scope_mode: all=특정 장소 없는 일반 전체 조회, resolved=등록 현장/장비로 확정, choose=장소가 불명확하여 선택 필요.
- '우리 가게/여기 매장/주방/지하 1층'이나 여러 장비가 맞는 직원식당/튀김기는 장소가 정해지지 않았다. scope_mode=choose. 전체 장애로 임의 확대하지 않는다.
- 정확히 모르는 학교/매장명도 없다고 단정하지 말고 scope_mode=choose. 제공된 device_candidates와 scope_hint에 실제 장비가 있으니 현장(factory) 이름 목록만 보고 없다고 답하지 마라.
- 장비 후보가 유일하고 정확히 일치하면 그 device_cd와 실제 소속 factory_cd를 사용한다. 개별 장비 요청의 조회 범위를 전체 현장으로 확대하지 않는다.
- 여러 학교/장비를 함께 요청하면 관련 현장 요약을 우선 제공하고 approximation에 해당 현장 전체임을 밝히거나 SQL로 정확히 필터링한다. 한 장비로 임의 축소하지 않는다.
- selected_scope가 있으면 사용자가 버튼으로 고른 최우선 범위다. 이전 문장의 우리 가게/미등록명/위치와 충돌해도 선택 범위로 실행한다.
- clarify는 장소 선택이 필요한 경우에만. template_id에는 선택 후 실행할 가장 관련 있는 템플릿도 반드시 넣는다. 그 밖에는 template/sql로 관련 데이터를 먼저 제공한다.
- approximation: 대체 지표, 기본 기간, 범위 제한 등 추정 해석을 한국어로 설명. 정확한 조회면 빈 문자열.
- answer는 집에 가고 싶다/정의 설명 등 실제 조회를 요청하지 않는 일반 대화에만 사용한다. 짧게 자연스럽게 답한다.
- export_format=xlsx는 사용자가 파일을 요청했을 때만. 파일 요청이 없으면 none.
'''


def split_selection(question, cat):
    m = re.search(r'\n조회 대상: ([^\n]+)$', question)
    if not m:
        return question, None
    text = m.group(1)
    if text == '전체 현장':
        return question[:m.start()], {'factory_cd': '', 'device_cd': '', 'label': text}
    code = re.search(r'\[([^\[\]]+)\]$', text)
    if not code:
        return question, None
    value = code.group(1)
    if value in cat.devices:
        return question[:m.start()], {'device_cd': value, 'factory_cd': cat.device_factory[value],
                                    'label': cat.device_names.get(value, value)}
    if value in cat.factories:
        return question[:m.start()], {'device_cd': '', 'factory_cd': value, 'label': cat.factory_label(value)}
    return question, None


def device_candidates(question, cat, ext):
    """선택지 후보를 찾는다. 부분·유사 일치는 자동 확정하지 않는다."""
    compact = re.sub(r'\s+', '', question)
    tokens = re.findall(r'[가-힣A-Za-z0-9]{2,}', question)
    tokens = [t for t in tokens if not re.match(r'화재|알람|경고|신호|확인|기록|최근|지난|지금|요즘|정상|통신|데이터|발생|보고|이상|있었|싶어|안전|현재|상태|어제|소화', t)]
    choices = getattr(ext, 'choices', [])
    exact_device = getattr(ext, 'device_cd', None)
    factory = getattr(ext, 'factory_cd', None)
    ranked = []
    for code, name in cat.device_names.items():
        short = re.sub(r'\s+', '', name)
        score = 0
        if code == exact_device or code in choices or name in choices:
            score = 100
        else:
            for token in tokens:
                # 지역/기기명 등 2글자 이상 일치 후보와 오탈자 근접 후보를 제안.
                match = SequenceMatcher(None, token, short).find_longest_match()
                if match.size >= 2:
                    score = max(score, match.size)
            if short in compact:
                score = max(score, 50)
        if score >= 2 and (not factory or cat.device_factory[code] == factory):
            ranked.append((score, code, name))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [{'device_cd': code, 'name': name, 'factory_cd': cat.device_factory[code]}
            for _, code, name in ranked[:16]]


def scope_options(question, cat, ext, candidates, reason=None):
    base, _ = split_selection(question, cat)
    options = []
    for item in candidates:
        code = item['device_cd']
        label = f"{item['name']} · {cat.factory_label(item['factory_cd'])}"
        options.append({'label': label, 'question': f'{base}\n조회 대상: {label} [{code}]'})
    # 후보에 없으면 모든 등록 현장을 고를 수 있다. 전체 조회도 명시적으로 선택한다.
    for code in sorted(cat.factories, key=cat.factory_label):
        label = cat.factory_label(code)
        options.append({'label': label + ' 전체', 'question': f'{base}\n조회 대상: {label} [{code}]'})
    options.append({'label': '전체 현장 조회', 'question': f'{base}\n조회 대상: 전체 현장'})
    return {'reason': reason or '조회할 장소를 선택해 주세요. 관련 장비와 등록된 현장을 준비했습니다.',
            'choices': [o['label'] for o in options], 'followups': [o['question'] for o in options],
            'options': options}


def needs_scope_choice(question, ext, plan, selected):
    if selected is not None:
        return False
    from .location_scope import has_collection
    if has_collection(ext):
        return False
    if plan.get('route') == 'answer' and not _LOOKS_LIKE_QUERY_RE.search(question):
        return False
    if isinstance(ext, Clarification):
        return True
    # 모델이 '선택이 필요하다'고 설명하면서 all/빈 scope_text를 내보내더라도
    # 사용자가 언급한 미확정 장소를 전체 현장으로 바꾸지는 않는다.
    known = isinstance(ext, Resolved) and (ext.factory_cd or ext.device_cd)
    place_mention = re.search(
        r'주방|조리실|직원\s*식당|지하\s*\d+\s*층|튀김기|가마솥|'
        r'[가-힣A-Za-z0-9]+(?:초등학교|중학교|어린이집|휴게소|공장|매장)', question)
    if place_mention and not known:
        return True
    if plan.get('scope_mode') == 'choose':
        scope_text = re.sub(r'\s+', '', plan.get('scope_text', ''))
        explicit = scope_text and scope_text in re.sub(r'\s+', '', question)
        generic = scope_text in ('장비','기기','센서','신호','기록','데이터','지금','최근','전체','전매장')
        if explicit and not generic:
            return not (isinstance(ext, Resolved) and (ext.device_cd or ext.factory_cd))
    # 사용자 소유/현재 위치는 임의 현장으로 해석하지 않는다.
    if re.search(r'우리\s*(?:가게|매장)|저희\s*(?:가게|매장)|여기\s*(?:가게|매장)', question):
        return not (isinstance(ext, Resolved) and (ext.factory_cd or ext.device_cd))
    return False
