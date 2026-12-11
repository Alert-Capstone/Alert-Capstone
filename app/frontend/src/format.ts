// 표시용 포맷 헬퍼 — 숫자·시간 표기와 결과 표의 한국어 컬럼명 사전
export const fmt = (n: unknown): string =>
  n == null ? "-" : Number(n).toLocaleString("ko-KR");

export function dur(secIn: unknown): string {
  const sec = Math.round(Number(secIn) || 0);
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}일 ${h}시간`;
  if (h) return `${h}시간 ${m}분`;
  return `${m}분 ${sec % 60}초`;
}

export const COLMAP: Record<string, string> = {
  incident_id: "사건 ID", source: "확인 근거", test_n: "테스트 건수",
  factory_cd: "위치", device_cd: "장비", signal: "신호", episode_start_n: "확인된 화재 건수",
  obs_n: "기록 수", date: "날짜", bucket: "시각", max_c: "최고 온도(℃)",
  temp_min_c: "최저 온도(℃)", temp_avg_c: "평균 온도(℃)", channel: "채널",
  at_minute: "기록 분", min_avg_c: "최저 평균(℃)", temp_wavg_c: "평균 온도(℃)",
  over_minutes: "해당 분 수", outage_seconds_in_period: "끊김 누적",
  outage_seconds_est: "끊김", outage_n: "끊김 구간 수", last_seen_ts: "마지막 수신",
  next_seen_ts: "다음 수신", gap_seconds: "공백(초)", days_with_rx: "수신일수",
  rx_total: "수신 레코드", first_rx: "첫 수신", last_rx: "마지막 수신",
  device_group: "장비 그룹", batt_mv_avg: "전압 평균(mV)", batt_mv_max: "전압 최대(mV)",
  batt_mv_min_avg: "최저 전압(mV)", batt_mv_n: "관측 수", batt_zero_n: "전압 0 관측",
  neterr_obs_n: "네트워크 이상 신호", neterr_minutes: "발생 분 수",
  signal_type: "신호 유형", count_n: "건수", start_ts: "시작", end_ts: "종료",
  end_observed: "종료 관측", reg_dt: "기록 시각", last_minute: "마지막 수신 분",
  device_n: "장비 수", error7_n: "통신장애 건수", obs_ts: "기록 시각",
  first_seen: "첫 발생", last_seen: "마지막 발생", mixed_second_n: "혼합 초",
  open_end_n: "종료 미관측", start_censored_n: "시작 절단",
  split_by_gap_n: "공백 분리", coverage_seconds: "수신 시간(초)",
  interval_n: "구간 수", over_minutes_total: "총 분",
  temp_max_c2: "최고 온도(℃)",
};

// COLMAP에 없는 컬럼명(주로 LLM 폴백이 즉석에서 지은 영문 스네이크케이스)을
// 그대로 보여주지 않고 "Days With Error"처럼 읽기 쉽게 다듬는다
export function humanizeCol(c: string): string {
  const known = COLMAP[c];
  if (known) return known;
  return c.replace(/_/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
}

// 결과 표에서 숨길 진단용 컬럼 (일반 사용자에게 불필요)
export const HIDDEN_COLS = new Set([
  "start_censored_n", "split_by_gap_n", "mixed_second_n", "open_end_n",
  "device_group", "coverage_seconds", "batt_mv_n", "neterr_minutes",
  "end_observed", "outage_n", "ord",
]);

// 시각 문자열 간결화: "2030-01-05 00:00:00" → "10-05" 또는 "10-05 09:30"
export function fmtTime(v: string): string {
  const m = v.match(/^\d{4}-(\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/);
  if (!m) return v;
  if (!m[2] || m[2] === "00:00") return m[1].replace("-", ".");
  return m[1].replace("-", ".") + " " + m[2];
}
