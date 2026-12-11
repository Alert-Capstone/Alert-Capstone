// ResultTable 컴포넌트 — 질의 결과 표. 일반 사용자 가독성 우선:
// 장비·현장 코드를 이름으로 치환, 진단용 컬럼 숨김, 시각 간결화("10.05 09:30"),
// 숫자 우측 정렬. 행 구분은 테두리 없이 중간선으로만 한다.
import "./ResultTable.css";
import { dur, fmt, fmtTime, HIDDEN_COLS, humanizeCol } from "../../format";

interface Props {
  rows: Record<string, unknown>[];
  total: number;
  maxRows?: number;
  deviceName?: (code: string) => string | null;
  factoryLabel?: (code: string) => string;
  // LLM 폴백 응답의 output_columns(name→한글 설명) — COLMAP에 없는 컬럼명을
  // 영어 그대로/임의 변형 대신 LLM이 직접 붙인 한글 설명으로 보여준다
  columnMeta?: Record<string, string>;
}

const TIME_COLS = new Set(["date", "bucket", "at_minute", "start_ts", "end_ts",
  "reg_dt", "last_seen_ts", "next_seen_ts", "first_rx", "last_rx",
  "last_minute", "obs_ts", "first_seen", "last_seen"]);
const TEMP_COLS = /(_c|_avg|_max)$/;

const CH_RE = /^temp[AB][1-4]_(avg|max|n)$/;

// 채널별 온도 컬럼(최대 24열)은 '평균/최고' 2열로 축약 — 가로 스크롤 방지
function compactChannels(rows: Record<string, unknown>[]) {
  const cols = Object.keys(rows[0]);
  if (cols.filter((c) => CH_RE.test(c)).length < 6) return rows;
  return rows.map((r) => {
    const out: Record<string, unknown> = {};
    const avgs: number[] = [];
    let mx: number | null = null;
    for (const [k, v] of Object.entries(r)) {
      if (!CH_RE.test(k)) { out[k] = v; continue; }
      if (v == null) continue;
      if (k.endsWith("_avg")) avgs.push(Number(v));
      if (k.endsWith("_max")) mx = mx == null ? Number(v) : Math.max(mx, Number(v));
    }
    out["temp_avg_c"] = avgs.length
      ? Math.round((avgs.reduce((a, b) => a + b, 0) / avgs.length) * 10) / 10 : null;
    out["temp_max_c2"] = mx;
    return out;
  });
}

export default function ResultTable({ rows: rawRows, total, maxRows = 12,
  deviceName, factoryLabel, columnMeta }: Props) {
  if (!rawRows.length) return null;
  const rows = compactChannels(rawRows);
  // 숨김 컬럼과 전부 비어 있는 컬럼 제외. 장비 열이 있으면 현장 열을
  // '위치'로 장비 바로 옆에 배치한다 (매핑표 현장명으로 치환됨)
  let cols = Object.keys(rows[0]).filter((c) =>
    !HIDDEN_COLS.has(c) && rows.some((r) => r[c] != null && r[c] !== ""));
  if (cols.includes("device_cd") && cols.includes("factory_cd")) {
    cols = ["device_cd", "factory_cd",
      ...cols.filter((c) => c !== "device_cd" && c !== "factory_cd")];
  }
  const shown = rows.slice(0, maxRows);

  const cell = (c: string, v: unknown): { text: string; num: boolean } => {
    if (v == null) return { text: c === "count_n" ? "확인 필요" : "", num: false };
    if (c === "device_cd" && deviceName) {
      const n = deviceName(String(v));
      return { text: n || String(v), num: false };
    }
    if (c === "factory_cd" && factoryLabel) {
      return { text: factoryLabel(String(v)), num: false };
    }
    if (c === "signal" || c === "item_cd_norm") {
      const SIGNAL_KO: Record<string, string> = {
        fire: "센서 감지 상태", ESystemFire: "소화장치 기동 상태",
        confirmed_fire: "확인된 화재", test: "화재 테스트",
        eSystemWarning: "경고알람", eSystemManualA: "수동격발 A",
        eSystemManualB: "수동격발 B",
      };
      return { text: SIGNAL_KO[String(v)] || String(v), num: false };
    }
    if (c.includes("seconds")) return { text: dur(v), num: true };
    if (TIME_COLS.has(c)) return { text: fmtTime(String(v)), num: true };
    if (typeof v === "number") {
      if (TEMP_COLS.test(c) && !Number.isInteger(v)) {
        return { text: v.toFixed(1), num: true };
      }
      return { text: fmt(v), num: true };
    }
    return { text: String(v), num: false };
  };

  // 숫자 컬럼은 헤더도 우측 정렬 — 값과 헤더가 어긋나 보이지 않게
  const numCols = new Set(cols.filter((c) => {
    const sample = rows.find((r) => r[c] != null && r[c] !== "");
    return sample ? cell(c, sample[c]).num : false;
  }));

  return (
    <div className="rtable-wrap">
      <table className="rtable">
        <thead>
          <tr>{cols.map((c) => (
            <th key={c} className={numCols.has(c) ? "num" : ""}
              title={columnMeta?.[c]}>
              {columnMeta?.[c] || humanizeCol(c)}
            </th>
          ))}</tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={i}>
              {cols.map((c) => {
                const { text, num } = cell(c, r[c]);
                return <td key={c} className={num ? "num" : ""}>{text}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {total > maxRows && (
        <p className="rtable-more">상위 {maxRows}행 표시 · 전체 {fmt(total)}행</p>
      )}
    </div>
  );
}
