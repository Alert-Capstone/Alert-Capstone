"""현장·장비·채널 카탈로그와 별칭 해석.

- 카탈로그는 허용 마트(agg_daily)의 factory_cd·device_cd에서 구성한다.
- 장비 코드 가운데 토큰으로 현장을 추정하지 않는다(EF_DEMO_A_002 사례) —
  소속은 agg_daily의 factory_cd 컬럼 기준.
- 별칭은 aliases.json에서 관리: kind=company(기업 확정)|dev(개발 편의).
- 오탈자·유사 매칭은 후보 제안까지만 — 자동 선택하지 않는다.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
from .local_metadata import load_metadata

def flex_sub(text: str, key: str, repl: str) -> str:
    """key(공백 변형 허용)를 repl로 1회 치환 — 후속 질문 자동 생성용."""
    pat = r"\s*".join(re.escape(ch) for ch in re.sub(r"\s+", "", key))
    return re.sub(pat, repl, text, count=1)


CHANNELS = ("A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4")
# 질문 텍스트 매칭에서 제외할 장비명 — 일반 단어라 오탐 위험
_NAME_MATCH_BLOCKLIST = {"테스트"}

# 장비 그룹 공식 명칭 (data_in/sensor_profile.csv DEVICE_GROUP 컬럼)
# — 긴 이름 우선 매칭. 설치 위치별 개별 장비명은 미제공이라 '그룹명 + N번'으로 해석
GROUP_NAMES = {
    "자동소화장치": "EF",
    "소화장치": "EF",
    "화재감지센서": "RS",
    "화재센서": "RS",
    "온도센서": "FX",
    "전력모니터링": "GM",
    "전력 모니터링": "GM",
}



@dataclass
class Clarification:
    reason: str
    choices: list = field(default_factory=list)
    followups: list = field(default_factory=list)   # 클릭해 바로 실행할 완성 질문

    def as_dict(self):
        return {"reason": self.reason, "choices": self.choices,
                "followups": self.followups}


@dataclass
class Resolved:
    factory_cd: str | None = None
    device_cd: str | None = None
    channels: list = field(default_factory=list)
    alias_used: str | None = None
    factory_cds: list[str] | None = None
    device_cds: list[str] | None = None
    scope_note: str | None = None


class Catalog:
    def __init__(self, factories: set[str], device_factory: dict[str, str],
                 aliases: dict | None = None,
                 device_names: dict | None = None):
        self.factories = set(factories)
        self.device_factory = dict(device_factory)   # device_cd -> factory_cd
        self.devices = set(device_factory)
        if aliases is None:
            aliases = load_metadata("aliases.json", {})
        self.aliases = aliases   # 별칭 -> {"targets":[코드...], "type":..., "kind":...}
        if device_names is None:
            device_names = load_metadata("device_names.json", {})
        # 장비명(기업 매핑표) — 카탈로그에 있는 장비만, 설치 장소명으로 질의 가능
        self.device_names = {d: n for d, n in (device_names or {}).items()
                             if d in self.devices}
        # 공백 제거 명칭 -> 장비 코드 목록. 자연 호칭 변형도 등록:
        # '1. 예시어린이집'→번호 접두 제거, 'B1F 예시매장 1B/T'→층·B/T 표기 제거('예시매장')
        # 같은 변형이 여러 장비와 겹치면 되묻기 대상 (extract에서 처리)
        self._name_to_devs: dict[str, list[str]] = {}
        brand_aliases = load_metadata("brand_aliases.json", {})
        for d, n in self.device_names.items():
            base = re.sub(r"^\d+\.\s*", "", n)
            variants = {n, base}
            nofloor = re.sub(r"^(?:B\d+F|\d+F|지하\s*\d*층?|\d+층)\s*", "", base)
            variants.add(nofloor)
            nobt = re.sub(r"\s+\d*\s*B/?T\b.*$", "", nofloor).strip()
            variants.add(nobt)
            for abbr, full in brand_aliases.items():
                if any(full in v for v in variants):
                    variants.add(abbr)
            for v in variants:
                k = re.sub(r"\s+", "", v)
                if len(k) >= 2 and k not in _NAME_MATCH_BLOCKLIST:
                    devs = self._name_to_devs.setdefault(k, [])
                    if d not in devs:
                        devs.append(d)
        # 현장 코드 -> 대표(가장 긴 company) 별칭 — 후속 질문 문구용
        self.factory_labels: dict[str, str] = {}
        for alias, spec in sorted(self.aliases.items(), key=lambda kv: -len(kv[0])):
            if not isinstance(spec, dict) or spec.get("kind") != "company":
                continue
            targets = spec.get("targets", [])
            if len(targets) == 1 and targets[0] in self.factories:
                self.factory_labels.setdefault(targets[0], alias)

    def factory_label(self, code: str) -> str:
        return self.factory_labels.get(code, code)

    @classmethod
    def from_marts_dir(cls, marts_dir: str | Path,
                       aliases: dict | None = None) -> "Catalog":
        # 스냅샷 모드면 CURRENT → runs/<id>에서 읽는다 — flat 의존 금지 (3-A F-1)
        from .executor import QueryError, resolve_marts_dir
        resolved, _, _ = resolve_marts_dir(marts_dir)
        agg = resolved / "agg_daily.parquet"
        if not agg.is_file():
            raise QueryError("config_error", f"agg_daily.parquet 없음: {agg}")
        con = duckdb.connect()
        try:
            rows = con.execute(
                "SELECT DISTINCT factory_cd, device_cd FROM read_parquet(?)",
                [agg.as_posix()]).fetchall()
        except duckdb.Error as e:
            raise QueryError("broken_mart", f"카탈로그 로드 실패: {e}")
        finally:
            con.close()
        return cls({f for f, _ in rows}, {d: f for f, d in rows}, aliases)

    def device_group(self, device_cd: str) -> str:
        return device_cd.split("_", 1)[0]

    def strip_device_names(self, text: str) -> str:
        """의도 분류용: 질문 속 장비명을 '장비'로 치환 — 장비명에 포함된
        '화재'·'온도' 같은 단어가 지표 키워드로 오인되지 않게 한다.
        (extract와 같은 긴 이름 우선 순서로 첫 매칭 1건만 치환)"""
        for k in sorted(self._name_to_devs, key=len, reverse=True):
            pat = r"\s*".join(re.escape(ch) for ch in k)
            new = re.sub(pat, " 장비 ", text, count=1)
            if new != text:
                return new
        return text

    @staticmethod
    def _code_in(code: str, upper_text: str) -> bool:
        """경계를 고려한 코드 일치 — 짧은 코드가 긴 코드에 오인 매칭되지 않게 한다."""
        pat = rf"(?<![A-Z0-9_]){re.escape(code.upper())}(?![A-Z0-9_])"
        return re.search(pat, upper_text) is not None

    # ---------- 질문 텍스트에서 추출 ----------

    # 장비·현장 충돌 되묻기에서 사용자가 고른 선택지 — "(X 기준으로)"/
    # "(Y 전체 기준으로)"가 질문 끝에 그대로 붙어 돌아온다. 이걸 무시하고 같은
    # 텍스트를 다시 분석하면 충돌이 또 감지되어 "(기준으로) (기준으로)"처럼
    # 선택지가 무한히 누적된다 — 먼저 떼어내 '이미 고른 쪽'으로 기억한다.
    _SCOPE_SUFFIX_RE = re.compile(r"\s*\(([^()]+?)\s*(전체\s*)?기준으로\)\s*$")

    def extract(self, text: str) -> Resolved | Clarification:
        base = self._extract_single(text)
        from .location_scope import resolve_location
        return resolve_location(text, self, base) or base

    def _extract_single(self, text: str) -> Resolved | Clarification:
        forced_scope = None   # ("device", token) | ("factory", token)
        m_scope = self._SCOPE_SUFFIX_RE.search(text)
        if m_scope:
            forced_scope = ("factory" if m_scope.group(2) else "device",
                            m_scope.group(1).strip())
            text = text[:m_scope.start()].rstrip()
        up = text.upper()

        # 장비: 카탈로그 정확 일치 (긴 코드 우선 — 부분 코드 오인 방지)
        device = None
        for d in sorted(self.devices, key=len, reverse=True):
            if self._code_in(d, up):
                device = d
                break
        if device is None:
            # 장비 코드 형태인데 카탈로그에 없으면 유사 후보 제안만
            # (한글 조사가 붙어도 인식되도록 뒤 경계는 영숫자 부정 룩어헤드)
            m = re.search(r"\b[A-Za-z]{2,3}_[A-Za-z0-9_]{2,}(?![A-Za-z0-9_])", text)
            if m:
                token = m.group(0).upper()
                cands = difflib.get_close_matches(
                    token, sorted(self.devices), n=5, cutoff=0.6)
                return Clarification(
                    f"'{m.group(0)}'은(는) 카탈로그에 없는 장비 코드입니다. "
                    "유사한 후보 중에서 선택해 주세요.", cands or ["(유사 후보 없음)"],
                    followups=[text.replace(m.group(0), c) for c in cands[:3]])

        # 현장: 코드 정확 일치 + 별칭
        fac_hits: dict[str, str | None] = {}   # factory_cd -> alias(또는 None=코드 직접)
        for f in self.factories:
            if self._code_in(f, up):
                fac_hits.setdefault(f, None)
        alias_used = None
        text_nospace = text.replace(" ", "")
        matched_aliases: list[str] = []
        # 긴 별칭 우선 — '원주JC'가 매칭되면 그 부분 문자열 '원주'는 건너뛴다 (P-5)
        for alias, spec in sorted(self.aliases.items(), key=lambda kv: -len(kv[0])):
            # 공백 변형('예시 현장')도 인식 — 둘 다 공백 제거 후 대조 (2-A M1)
            if not alias or alias.replace(" ", "") not in text_nospace:
                continue
            if any(alias.replace(" ", "") in m.replace(" ", "")
                   for m in matched_aliases):
                continue
            matched_aliases.append(alias)
            if isinstance(spec, dict):
                targets = list(spec.get("targets", []))
                typ = spec.get("type", "factory")
            else:
                targets, typ = [spec], "factory"
            if typ != "factory":
                continue
            if len(targets) > 1:
                return Clarification(
                    f"별칭 '{alias}'이(가) 여러 현장과 매칭됩니다. 하나를 선택해 주세요.",
                    targets,
                    followups=[flex_sub(text, alias, self.factory_label(tg))
                               for tg in targets])
            if targets and targets[0] in self.factories:
                fac_hits.setdefault(targets[0], alias)
                alias_used = alias

        # 장비 코드 문자열 안에 포함된 현장 코드는 별도 지정으로 취급하지 않음
        if device is not None:
            fac_hits = {f: a for f, a in fac_hits.items()
                        if not (a is None and f.upper() in device.upper())}

        if len(fac_hits) > 1:
            names = sorted(fac_hits)
            anchors = {f: (fac_hits[f] or f) for f in names}
            fu = []
            for keep in names:
                cleaned = text
                for other in names:
                    if other == keep:
                        continue
                    cleaned = flex_sub(cleaned, anchors[other], "")
                cleaned = re.sub(r"\s*(?:랑|이랑|와|과|하고)\s*", " ", cleaned)
                fu.append(" ".join(cleaned.split()))
            return Clarification(
                "질문에서 현장이 여러 개 인식됐습니다. 하나를 선택해 주세요.",
                names, followups=fu)
        factory = next(iter(fac_hits), None)

        # 장비·현장 충돌: 소속은 factory_cd 컬럼 기준 (가운데 토큰 아님)
        if device is not None and factory is not None \
                and self.device_factory[device] != factory:
            if forced_scope == ("device", device):
                factory = None
            elif forced_scope is not None and forced_scope[0] == "factory":
                device = None
            else:
                return Clarification(
                    f"장비 {device}의 소속 현장은 {self.device_factory[device]}인데 "
                    f"질문의 현장은 {factory}입니다. 어느 쪽 기준인지 선택해 주세요.",
                    [f"장비 {device} 기준", f"현장 {factory} 전체 기준"],
                    followups=[f"{text} ({device} 기준으로)",
                               f"{text} ({self.factory_label(factory)} 전체 기준으로)"])

        # 장비명(설치 장소명) → 장비 코드 (기업 매핑표 '디바이스명' 기반)
        if device is None and self._name_to_devs:
            hit_key = None
            for k in sorted(self._name_to_devs, key=len, reverse=True):
                if k in text_nospace:
                    hit_key = k
                    break
            if hit_key:
                cands = self._name_to_devs[hit_key]
                if factory is not None:
                    scoped = [d for d in cands
                              if self.device_factory[d] == factory]
                    if cands and not scoped:
                        if forced_scope == ("device", cands[0]):
                            scoped = [cands[0]]
                            factory = None
                        elif forced_scope is not None and forced_scope[0] == "factory":
                            scoped = []   # 장비명 매칭 포기 — 현장 전체 기준 유지
                        else:
                            return Clarification(
                                f"장비 '{hit_key}'의 소속 현장은 "
                                f"{self.device_factory[cands[0]]}인데 질문의 현장은 "
                                f"{factory}입니다. 어느 쪽 기준인지 선택해 주세요.",
                                [f"장비 {cands[0]} 기준", f"현장 {factory} 전체 기준"],
                                followups=[f"{text} ({cands[0]} 기준으로)",
                                           f"{text} ({self.factory_label(factory)} "
                                           "전체 기준으로)"])
                    cands = scoped
                if len(cands) == 1:
                    device = cands[0]
                elif len(cands) > 1:
                    return Clarification(
                        f"장비명 '{hit_key}'이(가) 여러 장비와 매칭됩니다. "
                        "하나를 선택해 주세요.", sorted(cands),
                        followups=[flex_sub(text, hit_key, self.device_names[d])
                                   for d in sorted(cands)[:5]])
                # len(cands) == 0: 현장 전체 기준 선택으로 장비명 매칭을 포기한
                # 경우(forced_scope) — device는 None 유지, 아래 단계로 진행

        # 장비 그룹명 + N번 → 장비 코드 (sensor_profile 공식 그룹명 기반)
        if device is None:
            grp = gname = None
            for name, g in sorted(GROUP_NAMES.items(), key=lambda kv: -len(kv[0])):
                if name.replace(" ", "") in text_nospace:
                    grp, gname = g, name
                    break
            m = re.search(r"(\d{1,3})\s*번(?!째)", text) \
                if grp else re.search(r"장비\s*(\d{1,3})\s*번(?!째)|(\d{1,3})\s*번\s*장비", text)
            if m:
                num = int(next(g for g in m.groups() if g))
                label = f"{gname or '장비'} {num}번"
                if factory is None:
                    fac_opts = sorted(self.factories)[:10]
                    return Clarification(
                        f"'{label}'의 소속 현장을 알 수 없습니다. 같은 번호가 여러 "
                        "현장에 있어 현장명을 함께 말씀해 주세요.",
                        fac_opts,
                        followups=[f"{self.factory_label(f)} {text}"
                                   for f in fac_opts])
                cands = sorted(
                    d for d in self.devices
                    if self.device_factory[d] == factory
                    and (grp is None or self.device_group(d) == grp)
                    and d.rsplit("_", 1)[-1].isdigit()
                    and int(d.rsplit("_", 1)[-1]) == num)
                if len(cands) == 1:
                    device = cands[0]
                elif len(cands) > 1:
                    return Clarification(
                        f"{factory}의 '{label}'에 해당하는 장비가 여러 대입니다. "
                        "하나를 선택해 주세요.", cands,
                        followups=[flex_sub(text, m.group(0), c) for c in cands])
                else:
                    pool = sorted(
                        d for d in self.devices
                        if self.device_factory[d] == factory
                        and (grp is None or self.device_group(d) == grp))
                    key = f"{gname or '장비'} {num}번" if gname else m.group(0)
                    return Clarification(
                        f"{factory}에 '{label}' 장비가 없습니다. "
                        "아래 장비 중에서 선택해 주세요.",
                        [f"{d} ({self.device_names.get(d, '이름 없음')})"
                         for d in pool[:10]] or ["(해당 그룹 장비 없음)"],
                        followups=[flex_sub(text, key, self.device_names.get(d, d))
                                   for d in pool[:4] if d in self.device_names])
            elif grp is not None and gname is not None and "전체" not in text:
                if factory is None:
                    # 현장을 전혀 안 밝힌 채 장비 목록부터 보여주면 정렬 순서상
                    # 우연히 한 현장(예: '우리 가게'처럼 미등록 장소라 현장이
                    # None으로 남은 경우)에 쏠린 장비만 보여주게 된다 — 먼저
                    # 현장부터 물어야 한다.
                    facs = sorted(self.factories)
                    return Clarification(
                        f"'{gname}'의 현장을 알 수 없습니다 — 어느 현장인가요? "
                        "또는 '전체에서'를 선택하면 전체로 답합니다.",
                        [self.factory_label(f) for f in facs[:9]]
                        + ["전체에서 (장비 구분 없이)"],
                        followups=[f"{self.factory_label(f)} {text}"
                                   for f in facs[:9]] + [f"전체에서 {text}"])
                # 그룹명만 있고 번호가 없으면 — 그룹 전체 필터는 미지원이라 명시 안내.
                # "전체"라고 특정했으면 장비를 하나로 좁히라고 되묻지 않고 그냥
                # 진행한다(아래 classify()가 장비 없이도 답하는 템플릿으로 보낸다).
                pool = sorted(
                    d for d in self.devices
                    if (factory is None or self.device_factory[d] == factory)
                    and self.device_group(d) == grp)
                return Clarification(
                    f"'{gname}'는 장비 종류명입니다. 몇 번 장비인지 번호를 붙이거나 "
                    "아래 장비명으로 질문해 주세요 — 또는 '전체에서'를 선택하면 "
                    "장비 구분 없이 전체로 답합니다.",
                    [f"{d} ({self.device_names.get(d, '이름 없음')})"
                     for d in pool[:10]] + ["전체에서 (장비 구분 없이)"]
                    or ["(해당 종류 장비 없음)"],
                    followups=[flex_sub(text, gname, self.device_names.get(d, d))
                               for d in pool[:4] if d in self.device_names]
                    + [f"전체에서 {text}"])

        # 상호명 오탈자 — 정확히 일치하는 상호/현장이 전혀 없을 때만, 질문 속
        # 단어와 등록된 상호명을 유사도로 비교해 "혹시 이거?" 후보를 제시한다.
        # 틀린 추측으로 조용히 답하지 않고 항상 선택지로 확인받는다(기존 장비
        # 코드 오탈자 제안과 같은 방식).
        if device is None and factory is None and self._name_to_devs:
            canon = sorted({n for n in self.device_names.values()})
            for tok in re.findall(r"[가-힣A-Za-z0-9]{2,}", text):
                cands = [c for c in difflib.get_close_matches(
                    tok, canon, n=3, cutoff=0.72) if c != tok]
                if cands:
                    return Clarification(
                        f"'{tok}'와 일치하는 등록 상호가 없습니다 — 혹시 이 중 "
                        "하나를 말씀하신 건가요?", cands,
                        followups=[text.replace(tok, c, 1) for c in cands])

        # 채널: 허용목록만. 'B1 층' 오탐 방지 — '채널' 언급 또는 장비 지정 시에만 (2-A M2)
        chs = []
        if "채널" in text or device is not None:
            for m in re.finditer(r"\b([ABab][1-4])\b", text):
                c = m.group(1).upper()
                if c in CHANNELS and c not in chs:
                    chs.append(c)
        return Resolved(factory, device, chs, alias_used)

    @staticmethod
    def _jamo(s: str) -> str:
        """한글 음절을 자모로 분해 — '예시매쟝'↔'예시매장'처럼 받침·모음 한 글자
        오탈자의 유사도를 글자 비교보다 민감하게 잡는다."""
        out = []
        for ch in s:
            o = ord(ch)
            if 0xAC00 <= o <= 0xD7A3:
                o -= 0xAC00
                out.append(chr(0x1100 + o // 588))
                out.append(chr(0x1161 + (o % 588) // 28))
                t = o % 28
                if t:
                    out.append(chr(0x11A7 + t))
            else:
                out.append(ch)
        return "".join(out)

    def fuzzy_suggest(self, text: str, stopwords: set, cutoff: float = 0.78,
                      factory: str | None = None) -> list[tuple[str, str]]:
        """미해석 질문에서 현장·장비명과 '비슷한' 토큰을 찾아 (토큰, 제안 명칭) 반환.

        - 토큰이 명칭의 부분 문자열(길이 3+)이면 그대로 제안 ('교육청' → 충남/경남)
        - 아니면 difflib 유사도(글자 cutoff 또는 자모 분해 0.8) 이상만 제안
          (오탈자: '예시현쟝', '예시매쟝')
        - factory 지정 시 해당 현장 장비명으로 후보를 한정
        자동 선택은 하지 않는다 — 후속 질문 옵션 생성용.
        """
        pool: list[tuple[str, str]] = []   # (nospace key, 표시 명칭)
        if factory is None:
            for code, label in self.factory_labels.items():
                pool.append((re.sub(r"\s+", "", label), label))
        for k, devs in self._name_to_devs.items():
            if factory is not None and not any(
                    self.device_factory.get(d) == factory for d in devs):
                continue
            disp = self.device_names[devs[0]] if len(devs) == 1 else k
            pool.append((k, disp))
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for tok in re.findall(r"[가-힣A-Za-z0-9]{3,}", text):
            if tok in stopwords or tok.isdigit():
                continue
            # 이미 정확히 매칭 가능한 토큰이면 extract가 처리했을 것 — 건너뜀
            subs = [disp for k, disp in pool if tok in k and tok != k]
            if subs:
                for d in subs[:3]:
                    if d not in seen:
                        seen.add(d)
                        out.append((tok, d))
                continue
            best, best_r = None, cutoff
            tj = self._jamo(tok)
            for k, disp in pool:
                r = difflib.SequenceMatcher(None, tok, k).ratio()
                rj = difflib.SequenceMatcher(None, tj, self._jamo(k)).ratio()
                score = max(r, rj - 0.02)   # 자모 비교는 임계 0.8 상당으로 보정
                if score >= best_r:
                    best, best_r = disp, score
            if best and best not in seen:
                seen.add(best)
                out.append((tok, best))
        return out[:3]

    def suggest_factory(self, token: str) -> list[str]:
        pool = sorted(self.factories) + sorted(self.aliases)
        return difflib.get_close_matches(token, pool, n=5, cutoff=0.5)
