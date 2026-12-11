// 공용 타입 정의 — 백엔드 API 응답 형태와 시설 도면 위젯(window.FacilityLayout) 전역 타입

export interface Meta {
  now_used: string;
  data_range: { start: string; end: string };
  sites: { factory: string; label: string; device_n: number }[];
}

export interface DeviceInfo {
  device: string;
  factory: string;
  name: string | null;
  group: string;
}

export interface Clarification {
  options?: { label: string; question: string }[];
  reason: string;
  choices?: string[];
  followups?: string[];
}

export interface AskResponse {
  scope_label?: string;
  next_steps?: { label: string; question: string }[];
  interpretation_note?: string;
  refinement_prompt?: string;
  download?: { url: string; filename: string; rows: number; bytes: number };
  routing?: { mode: string; provider: string; model: string; decision: string };
  total_elapsed_ms?: number;
  status: "ok" | "no_data" | "needs_clarification" | "unsupported" | "error"
    | "report_offer";
  route?: string;
  question?: string;
  now_used?: string;
  // status === "report_offer" — '이 결과 보고서로'처럼 직전 결과를 가리킨 요청
  report_request?: ReportRequest;
  // 보고서 표현이 든 질문의 결과 — 표 다음에 '문서화할까요?'를 띄운다
  report_intent?: { charts: string[]; requested?: string[] | null; unavailable?: string[] };
  // 이 결과에 쓸 수 있는 차트 종류(백엔드 규칙표) — 문서화 차트 선택지
  report_charts?: ReportChartOptions;
  // '이 결과 보고서로' — 직전 결과를 재실행한 응답, 표는 다시 보이지 않음
  doc_only?: boolean;
  template_id?: string | null;
  intent?: string | null;
  summary?: string;
  rows?: Record<string, unknown>[];
  row_count?: number;
  requested_period?: { start?: string; end?: string };
  resolved?: {
    factory_cd?: string | null;
    device_cd?: string | null;
    alias_used?: string | null;
    device_factory_cd?: string | null;
    period?: { start?: string; end?: string };
  } | null;
  clarification?: Clarification;
  llm?: {
    provider?: string;
    output_columns?: { name: string; meaning: string }[];
  };
  error?: {
    code: string;
    message: string;
    report_redirect?: { factory_cd: string | null; factory_label: string | null };
  };
  caveats?: string[];
  chart_base64?: string | null;
}

// 기간 보고서(보고서 탭 계열)의 데이터 차트 키
export type ReportChart = "fire" | "outage" | "temp";

// 질의 보고서 차트 종류 선택지
export interface ReportChartOptions {
  shape: string;
  options: { key: string; label: string }[];
  default: string[];
  note?: string | null;
  scope_label?: string;   // 범위 표시명 (백엔드가 현장·장비명으로 채움)
}

export interface ReportRequest {
  factory_cd: string | null;
  device_cd: string | null;
  scope_label: string;
  scope_source: "question" | "context" | "default";
  start: string;   // YYYY-MM-DD
  end: string;     // YYYY-MM-DD (포함)
  days: number;
  period_label: string;
  period_source: "question" | "context" | "default";
  charts: ReportChart[] | null;   // null = 전부
  chart_labels: string[];
  source_question: string | null;
}

export interface OfferOutcome {
  report_id?: string;
  title?: string;
  period_text?: string;
  file_base?: string;
}

export interface QueryReportParams {
  question: string;
  charts: string[];
  session_id?: string;
}

export interface PeriodReportParams {
  factory: string | null;
  device: string | null;
  start?: string;
  end?: string;
  days?: number;
  charts: ReportChart[];
  session_id?: string;
  source_question?: string | null;
}

export interface ReportResult {
  status: "ok" | "no_data" | "error";
  report_id?: string;
  html?: string;
  factory_label?: string;
  device_label?: string;
  narrative_source?: string;
  period?: { start: string; end: string };
  labels?: { title: string; unit: string; cur: string; prev: string };
  caveats?: string[];
  error?: { code: string; message: string };
}

export interface SiteSummary {
  scope: string;
  signals_7d: Record<string, number | null>;
  fire_daily_7d: { date: string; n: number }[];
  coverage_7d?: { devices: number; full_days: number };
  temp_max_7d?: { c: number; device: string; name: string | null; at: string };
}

export interface DeviceReportData {
  device: string;
  name: string | null;
  factory: string;
  factory_label: string;
  group: string;
  signals_7d: Record<string, number | null>;
  fire_daily_7d: { date: string; n: number }[];
  coverage?: { days_with_rx: number; last_rx: string; rx_total: number };
  temp_hourly_today?: { hour: string; avg: number | null; max: number | null }[];
  battery_3d?: { last_mv: number | null; min_mv: number | null; zero_n: number };
  temp_max_7d?: { c: number; channel: string; at: string };
  error?: string;
}

// 결과 표 다음에 이어지는 '문서화할까요?' 메시지의 상태
//   ask(예/아니오) → choose(차트 선택) → done(생성 완료) | cancelled | expired(새 질문으로 닫힘)
export interface DocOffer {
  req: ReportRequest;          // 범위·기간 표시용 (답변의 조회 조건)
  question: string;            // 문서화할 질문 (재실행 → 같은 결과)
  state: "ask" | "choose" | "done" | "cancelled" | "expired";
  options: { key: string; label: string }[];   // 쓸 수 있는 차트 종류
  charts: string[];            // 선택한 차트 종류
  note?: string | null;        // 차트가 없는 결과의 안내 · 종합 현황의 데이터 선택 안내
  shape?: string;              // 결과 형태 (overview = 종합 현황: 형태 대신 데이터를 고름)
  unavailable?: string[];      // 말로 요청했지만 이 결과에 쓸 수 없는 종류
  outcome?: OfferOutcome;
}

// 채팅 메시지/세션 (세션은 브라우저 localStorage에만 저장 — 서버 전송 없음)
export type ChatMsg =
  | { kind: "user"; text: string }
  | { kind: "bot"; result: AskResponse }
  | { kind: "doc-offer"; offer: DocOffer }
  | { kind: "bot-loading" }
  | { kind: "bot-error"; text: string };

export interface ChatSession {
  id: string;
  title: string;
  messages: ChatMsg[];
}

// 시설 도면 위젯 엔트리 (local-map.js)
export interface MapEntry {
  id: string;
  name: string;
  floor: string;
  unit: string;
  type: string;
  sub?: string;
  devices?: string[];
}

declare global {
  interface Window {
    FacilityLayout: {
      mount: (el: HTMLElement, opts: Record<string, unknown>) => {
        destroy: () => void;
        select: (id: string | number) => void;
        showFloor: (fid: string) => void;
        setEntryStates: (states: Record<string, string>) => void;
      };
      RESTAURANTS_DEFAULT: MapEntry[];
      SITE_OF: (floorId: string) => string;
      SITES: Record<string, { label: string; order: string[]; home?: string }>;
    };
  }
}
