// AnswerBubble 컴포넌트 — 자연어 질의 응답 말풍선 본문.
// 요약 문장(크게) + 조회 기간 + 접이식 상세 표/참고 사항 + 되묻기 후속 질문 버튼
import "./AnswerBubble.css";
import { fmt } from "../../format";
import type { AskResponse } from "../../types";
import ResultTable from "../ResultTable/ResultTable";

interface Props {
  result: AskResponse;
  onFollowup: (q: string) => void;
  deviceName?: (code: string) => string | null;
  factoryLabel?: (code: string) => string;
  onGoToReport?: (factoryCd: string | null) => void;
}

// 메시지 안 URL(예: 안내 링크)을 실제 클릭 가능한 링크로
// 보여준다 — 그냥 텍스트로 두면 URL이어도 클릭이 안 된다
const URL_RE = /(https?:\/\/[^\s)]+)/g;
function linkify(text: string) {
  // split()의 캡처 그룹 덕분에 홀수 인덱스가 항상 URL이지만, startsWith로
  // 명시적으로 판별한다(전역 정규식의 lastIndex 상태에 기대지 않기 위해)
  return text.split(URL_RE).map((part, i) =>
    part.startsWith("http://") || part.startsWith("https://")
      ? <a key={i} href={part} target="_blank" rel="noopener noreferrer">{part}</a>
      : part);
}

// signals_summary 행 클릭 시 "어느 장비에서 몇 시에?"를 보여줄 세부 질의 —
// 같은 기간·현장 범위를 유지한 채, 순위(집계)가 아니라 실제 시각이 찍히는
// 목록 템플릿으로 다시 묻는다(존재하는 경우). 경고알람은 시각별 목록
// 템플릿이 없어 장비별 건수(위치)까지만 제공한다.
const SIGNAL_DRILLDOWN: Record<string, string> = {
  "확인된 화재": "화재 사건 목록",
  "경고알람 (관측)": "경고알람 건수",
  "수동격발 (관측)": "수동격발 목록",
  "통신장애 보고 (error_code=7)": "통신장애 목록",
  "네트워크 이상 (기기 단절)": "네트워크 이상 있었던 장비",
  "통신 끊김 구간 (추정)": "단절 목록",
};

function dayBefore(dateStr: string): string {
  // 로컬 타임존으로 파싱해 toISOString()(UTC)으로 빼면 UTC+대한민국처럼
  // 양수 오프셋 지역에서 하루가 밀린다 — Date.UTC로 날짜 성분만 다뤄 피한다
  const [y, m, d] = dateStr.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d - 1)).toISOString().slice(0, 10);
}

function drilldownQuestion(r: AskResponse, signalType: string): string | null {
  const drill = SIGNAL_DRILLDOWN[signalType];
  if (!drill) return null;
  const p = r.resolved?.period;
  // requested_period.end는 배타적(다음날 00:00) — 하루 빼서 명시 범위로 되돌림
  const range = p?.start && p?.end
    ? `${p.start.slice(0, 10)} ~ ${dayBefore(p.end.slice(0, 10))}` : "";
  const scope = r.resolved?.alias_used || "";
  return [range, scope, drill, "알려줘"].filter(Boolean).join(" ");
}

export default function AnswerBubble({ result: r, onFollowup,
  deviceName, factoryLabel, onGoToReport }: Props) {
  const st = r.status;

  if (st === "needs_clarification") {
    const c = r.clarification;
    // 백엔드가 항상 choices/followups를 함께 보장하진 않는다(t2sql.py의
    // 일부 경로는 followups 없이 choices만 보냄) — 없을 때 .length로 죽지
    // 않도록 항상 배열로 방어한다.
    const choices = c?.choices ?? [];
    const followups = c?.followups ?? [];
    return (
      <div>
        <p className="ab-lead">{c?.reason || "조회할 현장·장비 이름 또는 조회 시작일과 종료일을 알려 주세요."}</p>
        {followups.length > 0 && (
          <>
            <p>아래에서 골라 누르시면 바로 조회합니다.</p>
            <div className={c?.options?.length ? "ab-chips ab-scope-options" : "ab-chips"}>
              {(c?.options?.length ? c.options : followups.map(f => ({ label: f, question: f }))).map((option) => (
                <button key={option.question} type="button" className="ab-chip"
                  onClick={() => onFollowup(option.question)}>{option.label}</button>
              ))}
            </div>
          </>
        )}
        {followups.length === 0 && choices.length > 0 && (
          <ul className="ab-list">
            {choices.map((ch) => <li key={ch}>{ch}</li>)}
          </ul>
        )}
      </div>
    );
  }

  if (st === "unsupported") {
    const redirect = r.error?.report_redirect;
    return (
      <div>
        <p className="ab-lead">{linkify(r.error?.message || "요청을 처리하지 못했습니다.")}</p>
        {redirect && (
          <div className="ab-chips">
            <button type="button" className="ab-chip ab-chip-primary"
              onClick={() => onGoToReport?.(redirect.factory_cd)}>
              {redirect.factory_label
                ? `보고서 탭으로 이동 (${redirect.factory_label} 선택됨)`
                : "보고서 탭으로 이동"}
            </button>
          </div>
        )}
      </div>
    );
  }

  // status === "error"는 설정/네트워크/제공자 오류 등 진짜 시스템 오류다 —
  // 서버 쪽 메시지(제공자 오류 코드·SQL 사유 등 구현 세부사항)를 그대로
  // 노출하지 않고, 사용자가 이해할 수 있는 짧은 안내만 보여준다.
  if (st === "error") {
    return <p className="ab-lead">오류가 발생했습니다. 잠시 후 다시 시도해 주세요.</p>;
  }

  const fireAlert = st === "ok" && (r.template_id || "").startsWith("fire_episode")
    && /총 [1-9]/.test(r.summary || "");
  // LLM 폴백(t2sql)은 컬럼명을 즉석에서 영문으로 짓는다 — COLMAP에 없는
  // 컬럼은 LLM이 같이 보낸 한글 설명(output_columns)으로 보여준다
  const columnMeta = Object.fromEntries(
    (r.llm?.output_columns || []).map((c) => [c.name, c.meaning]));
  const period = r.requested_period || {};
  const caveats = (r.caveats || []).filter((c) => !c.includes("조건과 겹치는"));
  return (
    <div>
      {r.scope_label && <p className="ab-note">조회 대상: {r.scope_label}</p>}
      <p className={fireAlert ? "ab-lead ab-alert" : "ab-lead"}>
        {r.summary || "조회했습니다."}
      </p>
      <p className="ab-note">
        조회 기간 {(period.start || "").slice(0, 10)} ~ {period.end && /[ T]00:00(?::00)?$/.test(period.end) ? dayBefore(period.end.slice(0, 10)) : (period.end || "").slice(0, 10)}
      </p>
      {r.routing && <p className="ab-note">{r.routing.model} · {((r.total_elapsed_ms || 0)/1000).toFixed(1)}초</p>}
      {r.download && <p className="ab-download"><a href={r.download.url} download={r.download.filename}>
        엑셀 다운로드 · {r.download.rows.toLocaleString("ko-KR")}행</a></p>}
      {r.chart_base64 && (
        <img className="ab-chart" alt="조회 결과 그래프"
          src={`data:image/png;base64,${r.chart_base64}`} />
      )}
      {r.template_id === "overview" && (r.row_count || 0) > 0 ? (
        // 종합 현황: 지표마다 단위가 달라 값은 표시 문자열 그대로. 값이 있는
        // 행은 눌러서 그 지표의 상세 조회로 이어진다 (같은 범위·기간)
        <>
          <table className="ab-signal-table">
            <thead><tr><th>항목</th><th className="num">값</th></tr></thead>
            <tbody>
              {(r.rows || []).filter(row => row.fact_id !== "fire_test_total" && row.signal_type !== "화재 테스트").map((row, i) => {
                const q = row.followup ? String(row.followup) : null;
                return (
                  <tr key={i} className={q ? "ab-signal-row-clickable" : ""}
                    onClick={q ? () => onFollowup(q) : undefined}>
                    <td>{String(row.item ?? "")}</td>
                    <td className="num">{String(row.value ?? "")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="ab-note">항목을 누르면 같은 범위와 기간으로 상세 조회합니다.</p>
        </>
      ) : r.template_id === "signals_summary" && (r.row_count || 0) > 0 ? (
        <table className="ab-signal-table">
          <thead><tr><th>신호 유형</th><th className="num">건수</th></tr></thead>
          <tbody>
            {(r.rows || []).filter(row => row.fact_id !== "fire_test_total" && row.signal_type !== "화재 테스트").map((row, i) => {
              const signalType = String(row.signal_type ?? "");
              const countN = row.count_n == null ? null : Number(row.count_n);
              const q = countN != null && countN > 0 ? drilldownQuestion(r, signalType) : null;
              return (
                <tr key={i} className={q ? "ab-signal-row-clickable" : ""}
                  onClick={q ? () => onFollowup(q) : undefined}>
                  <td>{signalType}</td>
                  <td className="num">{signalType === "확인된 화재" && !countN ? "없음" : countN == null ? "-" : fmt(countN)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : ((r.row_count || 0) > 1 || (["coverage", "inspection_candidates", "school_alarm_group"].includes(r.template_id || "") && (r.row_count || 0) > 0) || (r.route === "t2sql" && (r.row_count || 0) > 0)) && (
        // LLM 폴백(t2sql) 응답은 "N건의 결과를 찾았습니다"처럼 요약 문장이
        // 수치를 직접 설명해 주지 않으므로, 1행이어도(다른 템플릿과 달리)
        // 표를 숨기지 않는다 — 안 그러면 "찾았다"고만 하고 내용이 안 보인다.
        <ResultTable rows={r.rows || []} total={r.row_count || 0}
          deviceName={deviceName} factoryLabel={factoryLabel} columnMeta={columnMeta} />
      )}
      {r.refinement_prompt && <p className="ab-refinement">{r.refinement_prompt}</p>}
      {r.next_steps && r.next_steps.length > 0 && <div className="ab-chips">
        {r.next_steps.map(option => <button type="button" className="ab-chip" key={option.question}
          onClick={() => onFollowup(option.question)}>{option.label}</button>)}
      </div>}
      {caveats.length > 0 && (
        <details className="ab-caveats" lang="ko">
          <summary>참고 사항 보기</summary>
          <ul className="ab-list">
            {caveats.map((c) => <li key={c}>{c}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}
