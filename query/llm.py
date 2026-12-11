"""LLM 공급자 인터페이스 (3-B).

- 공급자는 교체 가능: Fake(외부 호출 없음) / Anthropic / Gemini / OpenAI (공식 SDK).
- SQL 제안과 보고서 서술은 같은 complete_structured 인터페이스를 쓰되
  입출력 계약(JSON 스키마)은 호출 측에서 분리해 전달한다.
- 키·모델명은 환경변수로 주입한다 (코드 하드코딩 금지):
    ANTHROPIC_API_KEY  — Anthropic 공급자 사용 시 필수
    GEMINI_API_KEY     — Gemini 공급자 사용 시 필수
    OPENAI_API_KEY     — OpenAI 공급자 사용 시 필수
    LLM_MODEL          — 선택, 공급자별 기본값 있음
    LLM_PROVIDER       — 선택, anthropic(기본) | gemini | openai | fake
    LLM_REASONING_EFFORT — 선택(OpenAI 추론 모델): minimal|low|medium|high.
                         모든 용도에 공통 적용 (용도별 값보다 우선순위 낮음)
    LLM_REASONING_EFFORT_NARRATIVE / LLM_REASONING_EFFORT_SQL — 선택, 용도별 강도.
                         둘 다 비우면 용도별 기본값(PURPOSE_EFFORT_DEFAULTS)을 쓴다.
                         "default"로 두면 effort를 보내지 않음(모델 기본값 = medium).
- 토큰 사용량: 모든 호출의 입력·출력·추론·캐시 토큰과 소요 시간을
  provider.usage_log에 남긴다 (호출 측이 보고서·질의 기록에 첨부 → 최적화 비교 근거).
- 재시도: SDK 전송 재시도(기본 2회) + 호출측 형식 오류 재요청 1회 — 무제한 금지.
- LLM은 숫자 계산·사고 판정에 쓰지 않는다 (D33).
"""
from __future__ import annotations

import importlib
import json
import os
import time


class LLMError(Exception):
    """구조화 오류: code ∈ provider_not_configured | provider_error |
    provider_timeout | provider_rate_limited | bad_llm_output"""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


class BaseProvider:
    name = "base"
    configured = False
    model: str | None = None

    def complete_structured(self, system: str, user: str, schema: dict) -> dict:
        raise NotImplementedError

    # ---- 토큰 사용량 기록 ----
    @property
    def usage_log(self) -> list[dict]:
        if "_usage_log" not in self.__dict__:
            self.__dict__["_usage_log"] = []
        return self.__dict__["_usage_log"]

    def _record_usage(self, t0: float, input_tokens=None, output_tokens=None,
                      reasoning_tokens=None, cached_tokens=None, **extra) -> None:
        self.usage_log.append({
            "provider": self.name, "model": self.model,
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens, "cached_tokens": cached_tokens,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000), **extra})


def usage_summary(entries: list[dict]) -> dict:
    """여러 호출의 사용량 합계 (None은 0으로)."""
    keys = ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens",
            "elapsed_ms")
    out = {k: sum((e.get(k) or 0) for e in entries) for k in keys}
    out["calls"] = len(entries)
    return out


class FakeProvider(BaseProvider):
    """외부 호출 없는 테스트/오프라인 공급자. 응답 큐 또는 핸들러 주입."""

    name = "fake"
    configured = True

    def __init__(self, responses: list | None = None, handler=None):
        self.responses = list(responses or [])
        self.handler = handler
        self.calls: list[dict] = []   # 호출 감사용 (템플릿 경로 무호출 검증)

    def complete_structured(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append({"system_len": len(system), "system": system, "user": user})
        self._record_usage(time.perf_counter(), 0, 0, 0, 0)
        if self.handler:
            return self.handler(system, user, schema)
        if not self.responses:
            raise LLMError("provider_error", "FakeProvider 응답 큐가 비었습니다")
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class AnthropicProvider(BaseProvider):
    """공식 anthropic SDK 어댑터. 구조화 출력은 output_config.format(json_schema)."""

    name = "anthropic"

    def __init__(self, model: str | None = None, timeout_s: float = 60.0):
        self.model = model or os.environ.get("LLM_MODEL", "claude-opus-4-8")
        self.timeout_s = timeout_s
        self.configured = bool(os.environ.get("ANTHROPIC_API_KEY"))

    def complete_structured(self, system: str, user: str, schema: dict) -> dict:
        if not self.configured:
            raise LLMError(
                "provider_not_configured",
                "ANTHROPIC_API_KEY가 설정되지 않았습니다. "
                "환경변수 설정 후 재시도하거나 --llm-provider fake를 사용하세요")
        try:
            import anthropic
        except ImportError:
            raise LLMError("provider_not_configured",
                           "anthropic SDK 미설치 — pip install anthropic")
        client = anthropic.Anthropic(timeout=self.timeout_s, max_retries=2)
        t0 = time.perf_counter()
        try:
            resp = client.messages.create(
                model=self.model,
                max_tokens=4000,
                thinking={"type": "adaptive"},
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.AuthenticationError as e:
            raise LLMError("provider_not_configured", f"인증 실패: {e.message}")
        except anthropic.RateLimitError as e:
            raise LLMError("provider_rate_limited",
                           f"속도 제한 — 잠시 후 재시도: {e.message}")
        except anthropic.APITimeoutError:
            raise LLMError("provider_timeout",
                           f"공급자 응답 시간 초과 ({self.timeout_s}s)")
        except anthropic.APIConnectionError as e:
            raise LLMError("provider_error", f"네트워크 오류: {e}")
        except anthropic.APIStatusError as e:
            raise LLMError("provider_error",
                           f"공급자 오류 ({e.status_code}): {e.message}")
        u = getattr(resp, "usage", None)
        self._record_usage(t0, getattr(u, "input_tokens", None),
                           getattr(u, "output_tokens", None), None,
                           getattr(u, "cache_read_input_tokens", None))
        if getattr(resp, "stop_reason", None) == "refusal":
            raise LLMError("provider_error", "공급자가 요청을 거부했습니다 (refusal)")
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise LLMError("bad_llm_output",
                           "응답이 max_tokens에서 절단됨 — 구조화 출력 불완전")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError("bad_llm_output", f"구조화 출력 파싱 실패: {e}")


def _gemini_schema(node):
    """Gemini response_schema는 OpenAPI 서브셋 — JSON Schema의
    additionalProperties 등 미지원 키워드를 재귀적으로 제거한다."""
    if isinstance(node, dict):
        return {k: _gemini_schema(v) for k, v in node.items()
                if k not in ("additionalProperties", "$schema")}
    if isinstance(node, list):
        return [_gemini_schema(x) for x in node]
    return node


class GeminiProvider(BaseProvider):
    """공식 google-genai SDK 어댑터. 구조화 출력은 response_schema(JSON Schema)."""

    name = "gemini"

    def __init__(self, model: str | None = None, timeout_s: float = 60.0):
        self.model = model or os.environ.get("LLM_MODEL", "gemini-flash-latest")
        self.timeout_s = timeout_s
        self.configured = bool(os.environ.get("GEMINI_API_KEY"))

    def complete_structured(self, system: str, user: str, schema: dict) -> dict:
        if not self.configured:
            raise LLMError(
                "provider_not_configured",
                "GEMINI_API_KEY가 설정되지 않았습니다. "
                "환경변수 설정 후 재시도하거나 --llm-provider fake를 사용하세요")
        try:
            from google import genai
            from google.genai import types
        except ImportError:
            raise LLMError("provider_not_configured",
                           "google-genai SDK 미설치 — pip install google-genai")
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        try:
            t0 = time.perf_counter()
            resp = client.models.generate_content(
                model=self.model,
                contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_schema=_gemini_schema(schema),
                    http_options=types.HttpOptions(timeout=int(self.timeout_s * 1000)),
                ),
            )
        except genai.errors.ClientError as e:
            code = getattr(e, "code", None)
            if code == 401 or code == 403:
                raise LLMError("provider_not_configured", f"인증 실패: {e}")
            if code == 429:
                raise LLMError("provider_rate_limited", f"속도 제한 — 잠시 후 재시도: {e}")
            raise LLMError("provider_error", f"공급자 오류: {e}")
        except genai.errors.ServerError as e:
            raise LLMError("provider_error", f"공급자 오류: {e}")
        except TimeoutError:
            raise LLMError("provider_timeout",
                           f"공급자 응답 시간 초과 ({self.timeout_s}s)")
        um = getattr(resp, "usage_metadata", None)
        self._record_usage(t0, getattr(um, "prompt_token_count", None),
                           getattr(um, "candidates_token_count", None),
                           getattr(um, "thoughts_token_count", None),
                           getattr(um, "cached_content_token_count", None))
        text = getattr(resp, "text", None)
        if not text:
            raise LLMError("bad_llm_output", "응답이 비어있습니다")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError("bad_llm_output", f"구조화 출력 파싱 실패: {e}")



#   narrative: 수치는 앱이 채우고 LLM은 문장만 쓴다 → minimal (출력 -85%, 품질 동등)
#   sql: minimal은 의미 오류 관측(1/6) → low (출력 -51%, 오류 미관측)
PURPOSE_EFFORT_DEFAULTS = {"narrative": "minimal", "sql": "low"}
_EFFORTS = ("minimal", "low", "medium", "high")


def _supports_effort(model: str) -> bool:
    """reasoning_effort를 받는 OpenAI 모델(gpt-5 계열, o 시리즈)만 기본값 적용."""
    m = (model or "").lower()
    return m.startswith("gpt-5") or (len(m) > 1 and m[0] == "o" and m[1].isdigit())


def resolve_effort(model: str, purpose: str | None,
                   explicit: str | None = None) -> str | None:
    """우선순위: 인자 > 용도별 환경변수 > 공통 환경변수 > 용도별 기본값.
    "default" = effort를 보내지 않음. 지원하지 않는 모델에는 기본값을 붙이지 않는다."""
    env_purpose = (os.environ.get(f"LLM_REASONING_EFFORT_{purpose.upper()}")
                   if purpose else None)
    val = (explicit or env_purpose or os.environ.get("LLM_REASONING_EFFORT")
           or (PURPOSE_EFFORT_DEFAULTS.get(purpose) if _supports_effort(model) else None))
    if not val or val.lower() == "default":
        return None
    val = val.lower()
    if val not in _EFFORTS:
        raise LLMError("provider_not_configured",
                       f"알 수 없는 추론 강도: {val} (minimal|low|medium|high|default)")
    return val


class OpenAIProvider(BaseProvider):
    """공식 openai SDK 어댑터. 구조화 출력은 response_format(json_schema, strict)."""

    name = "openai"

    def __init__(self, model: str | None = None, timeout_s: float = 60.0,
                 reasoning_effort: str | None = None, purpose: str | None = None):
        self.model = model or os.environ.get("LLM_MODEL", "gpt-5")
        self.timeout_s = timeout_s
        self.configured = bool(os.environ.get("OPENAI_API_KEY"))
        self.purpose = purpose
        # 추론 모델의 보이지 않는 추론 토큰(출력 요금)을 용도별로 조절
        self.reasoning_effort = resolve_effort(self.model, purpose, reasoning_effort)

    def complete_structured(self, system: str, user: str, schema: dict) -> dict:
        if not self.configured:
            raise LLMError(
                "provider_not_configured",
                "OPENAI_API_KEY가 설정되지 않았습니다. "
                "환경변수 설정 후 재시도하거나 --llm-provider fake를 사용하세요")
        try:
            import openai
        except ImportError:
            raise LLMError("provider_not_configured",
                           "openai SDK 미설치 — pip install openai")
        client = openai.OpenAI(timeout=self.timeout_s, max_retries=2)
        extra = {}
        if self.reasoning_effort:
            extra["reasoning_effort"] = self.reasoning_effort
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                response_format={"type": "json_schema", "json_schema": {
                    "name": "structured_output", "schema": schema, "strict": True}},
                **extra,
            )
        except openai.AuthenticationError as e:
            raise LLMError("provider_not_configured", f"인증 실패: {e}")
        except openai.RateLimitError as e:
            raise LLMError("provider_rate_limited", f"속도 제한 — 잠시 후 재시도: {e}")
        except openai.APITimeoutError:
            raise LLMError("provider_timeout",
                           f"공급자 응답 시간 초과 ({self.timeout_s}s)")
        except openai.APIConnectionError as e:
            raise LLMError("provider_error", f"네트워크 오류: {e}")
        except openai.APIStatusError as e:
            raise LLMError("provider_error",
                           f"공급자 오류 ({e.status_code}): {e.message}")
        u = getattr(resp, "usage", None)
        ctd = getattr(u, "completion_tokens_details", None)
        ptd = getattr(u, "prompt_tokens_details", None)
        self._record_usage(t0, getattr(u, "prompt_tokens", None),
                           getattr(u, "completion_tokens", None),
                           getattr(ctd, "reasoning_tokens", None),
                           getattr(ptd, "cached_tokens", None),
                           reasoning_effort=self.reasoning_effort or "default",
                           purpose=self.purpose)
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            raise LLMError("bad_llm_output",
                           "응답이 max_tokens에서 절단됨 — 구조화 출력 불완전")
        text = choice.message.content or ""
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError("bad_llm_output", f"구조화 출력 파싱 실패: {e}")


_PROVIDERS = {
    "fake": FakeProvider,
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
    "openai": OpenAIProvider,
}

_PROVIDER_SDK_MODULE = {
    "anthropic": "anthropic",
    "gemini": "google.genai",
    "openai": "openai",
}

_PROVIDER_API_KEY_ENV = {
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
}


def get_provider(name: str | None = None, *, purpose: str | None = None,
                 **kw) -> BaseProvider:
    """purpose: "narrative"(보고서 서술) | "sql"(text-to-SQL) — 용도별 추론 강도 선택.
    추론 강도를 지원하지 않는 공급자는 purpose를 무시한다."""
    name = (name or os.environ.get("LLM_PROVIDER", "anthropic")).lower()
    cls = _PROVIDERS.get(name)
    if cls is None:
        raise LLMError("provider_not_configured", f"알 수 없는 공급자: {name}")
    if cls is OpenAIProvider:
        kw["purpose"] = purpose
    return cls(**kw)


def _sdk_version(modname: str) -> str | None:
    try:
        mod = importlib.import_module(modname)
    except ImportError:
        return None
    return getattr(mod, "__version__", "unknown")


def llm_status() -> dict:
    """키 값은 절대 출력하지 않는다 — 설정 여부만."""
    current = os.environ.get("LLM_PROVIDER", "anthropic").lower()
    providers = {}
    for pname, modname in _PROVIDER_SDK_MODULE.items():
        sdk = _sdk_version(modname)
        key_configured = bool(os.environ.get(_PROVIDER_API_KEY_ENV[pname]))
        providers[pname] = {
            "sdk_installed": sdk is not None,
            "sdk_version": sdk,
            "api_key_configured": key_configured,
            "fallback_ready": sdk is not None and key_configured,
        }
    return {
        "provider": current,
        "model": os.environ.get("LLM_MODEL"),
        "providers": providers,
        "fallback_ready": providers.get(current, {}).get("fallback_ready", False),
        "note": "키가 없어도 템플릿 질의·결정적 보고서·Fake 검증은 동작합니다",
    }
