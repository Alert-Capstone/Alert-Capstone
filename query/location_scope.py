"""출처가 있는 소재지 + 등록 팩토리 소속으로 집합 범위를 해석한다."""
import re
from .local_metadata import load_metadata


def has_collection(scope):
    return getattr(scope, 'factory_cds', None) is not None or getattr(scope, 'device_cds', None) is not None


def resolve_location(text, cat, base):
    from .catalog import Resolved, Clarification
    if isinstance(base, Clarification) and not ('현장이 여러 개' in base.reason or ('별칭' in base.reason and '여러 현장' in base.reason)):
        # 장비 코드/명칭 충돌·없는 번호를 팩토리 전체로 확대하지 않는다.
        return None
    meta = load_metadata('location_registry.json', {'aliases': {}, 'parents': {}, 'factories': {}, 'devices': {}})
    schools = load_metadata('school_registry.json', {'schools': []})['schools']
    # 긴 정식 이름 우선. 등록 현장명의 일부를 행정구역으로 재해석하지 않는다.
    masked = text
    facs, excluded_facs, factory_labels = set(), set(), []
    for alias, spec in sorted(cat.aliases.items(), key=lambda x: -len(x[0])):
        if not isinstance(spec, dict) or spec.get('type') != 'factory':
            continue
        pat = r'\s*'.join(re.escape(c) for c in alias.replace(' ', ''))
        m = re.search(pat, masked)
        if not m:
            continue
        targets = set(spec.get('targets', [])) & cat.factories
        # 여러 팩토리를 가리키는 회사명도 전체·함께 요청이면 집합으로 처리한다.
        if len(targets) > 1 and not re.search(r'전체|모두|전부|함께|각각|별로', text):
            continue
        negative = bool(re.match(r'\s*(?:은|는|을|를)?\s*(?:제외|빼고|말고)', masked[m.end():]))
        (excluded_facs if negative else facs).update(targets)
        if not negative: factory_labels.append(alias)
        masked = masked[:m.start()] + ' ' * (m.end()-m.start()) + masked[m.end():]
    for code in cat.factories:
        if cat._code_in(code, masked.upper()):
            facs.add(code); factory_labels.append(cat.factory_label(code))
            masked = re.sub(re.escape(code), ' ', masked, flags=re.I)

    # 등록된 설치명에 포함된 방향(북쪽방향 등)은 소재지가 아니다.
    if isinstance(base, Resolved) and base.device_cd:
        for key, ds in sorted(cat._name_to_devs.items(), key=lambda x:-len(x[0])):
            if base.device_cd in ds:
                masked = re.sub(r'\s*'.join(map(re.escape,key)), ' ', masked)
    region_hits, excluded_regions = [], []
    for alias, canonical in sorted(meta['aliases'].items(), key=lambda x:-len(x[0])):
        pat = r'(?<![가-힣A-Za-z])' + re.escape(alias) + r'(?=$|\s|지역|소재|위치|에|의|내|전체|공장|매장|학교|와|과|,|[?.])'
        for m in list(re.finditer(pat, masked)):
            negative = bool(re.match(r'\s*(?:은|는|을|를)?\s*(?:제외|빼고|말고)', masked[m.end():]))
            (excluded_regions if negative else region_hits).append(canonical)
        masked = re.sub(pat, ' ', masked)
    # 등록 소재지 밖의 지역을 요청해도 전체 현장으로 해석하지 않는다.
    for m in re.finditer(r'(?<![가-힣])([가-힣]{2,}?)(?:\s*지역|시(?=\s|에|의)|군(?=\s|에|의)|구(?=\s|에|의))', masked):
        if m[1] not in ('제외','전체','모든','해당','나머지','다른','있는','위치한'):
            region_hits.append(meta['aliases'].get(m[1],m[1]))
    # 상위 지역+하위 지역이면 하위 조건으로 제한(상위 지역과 하위 지역).
    regions = set(region_hits)
    for r in list(regions):
        if any(r in meta['parents'].get(other, []) for other in regions if other != r):
            regions.discard(r)
    level = next((x for x in ('초등학교','중학교','고등학교') if re.search(r'(?<![가-힣])'+x,text)),None)
    school_only = bool(level or re.search(r'(?<![가-힣])학교(?:들|\s|전체)',text))
    if not (regions or excluded_regions or facs or excluded_facs):
        return None
    # 팩토리명만 있고 기존 해석이 특정 장비라면 구체적인 장비 조건을 유지한다.
    exact_device = base.device_cd if isinstance(base, Resolved) else None
    if not regions and not excluded_regions and not school_only and not exact_device:
        selected = (facs or cat.factories)-excluded_facs
        return Resolved(factory_cd=next(iter(selected)) if len(selected)==1 else None,
                        channels=base.channels if isinstance(base,Resolved) else [],
                        factory_cds=sorted(selected), alias_used=' · '.join(factory_labels) or '지정 팩토리 제외',
                        scope_note='지정한 팩토리에 실제 소속된 전체 장비를 조회했습니다.')

    regions_by_device = {}
    for fac, info in meta['factories'].items():
        for d, actual in cat.device_factory.items():
            if actual == fac:
                regions_by_device[d] = set(info['regions'])
    for d, info in meta['devices'].items():
        regions_by_device[d] = set(info['regions'])
    school_devices = set()
    for school in schools:
        city = school['region']
        for d in school['device_cds']:
            regions_by_device[d] = {city, *meta['parents'].get(city, [])}
            if not level or school['level']==level:
                school_devices.add(d)
    universe = set(cat.devices)
    selected = set(universe)
    if regions:
        selected &= {d for d, rs in regions_by_device.items() if rs & regions}
    if excluded_regions:
        selected -= {d for d, rs in regions_by_device.items() if rs & set(excluded_regions)}
    if facs:
        selected &= {d for d,f in cat.device_factory.items() if f in facs}
    selected -= {d for d,f in cat.device_factory.items() if f in excluded_facs}
    if school_only:
        selected &= school_devices
    if exact_device:
        selected &= {exact_device}
    label = ' · '.join(sorted(regions)) + (' 지역' if regions else '')
    if factory_labels: label += ' / ' + ' · '.join(factory_labels)
    if school_only: label += ' ' + (level or '학교')
    if exact_device: label += ' / ' + cat.device_names.get(exact_device,exact_device)
    if excluded_regions: label += ' ('+' · '.join(sorted(set(excluded_regions)))+' 제외)'
    note = '등록된 소재지와 실제 팩토리 소속을 함께 적용했습니다.'
    if regions or excluded_regions:
        unknown = universe-set(regions_by_device)
        note += f' 소재지를 확인할 수 없는 관측 장비 {len(unknown)}대는 지역 일치 장비로 간주하지 않았습니다.'
    return Resolved(device_cd=exact_device if exact_device in selected else None,
                    channels=base.channels if isinstance(base,Resolved) else [],
                    factory_cd=cat.device_factory.get(exact_device) if exact_device in selected else None,
                    device_cds=sorted(selected), alias_used=label.strip(' /'), scope_note=note)
