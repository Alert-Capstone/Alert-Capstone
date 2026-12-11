// ReportOffer 컴포넌트 — 결과 표 다음에 오는 별도 메시지 '이 결과를 문서화할까요?'.
// 흐름: [예/아니오] → (예) 차트 종류 선택(세로 막대·선·가로 막대·묶음 막대·분포·
//       타임라인 중 이 결과에 맞는 것만, 고른 것만 넣음) → 보고서 생성 →
//       같은 메시지 안에서 미리보기·HTML·PDF 다운로드.
// 기간·장소·데이터는 질문에서 이미 정해졌으므로 다시 묻지 않는다. 상태는 대화 기록에
// 함께 저장돼 새로고침 후에도 유지되고, 새 질문을 보내면 답하지 않은 요청은 닫힌다.
import { useEffect, useState } from "react";
import "./ReportOffer.css";
import { generateQueryReport, reportHtmlUrl, reportPdfUrl } from "../../api";
import Progress from "../Progress/Progress";
import type { AskResponse, DocOffer, ReportRequest } from "../../types";

const MAX_DAYS = 92;

function addDays(dateStr: string, n: number): string {
  // 날짜 성분만 UTC로 다뤄 타임존에 따라 하루 밀리는 문제를 피한다
  const [y, m, d] = dateStr.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}

function dayDiff(a: string, b: string): number {
  return Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000);
}

function rangeText(start: string, end: string): string {
  return start === end ? start : `${start} ~ ${end}`;
}

// 답변의 조회 조건(기간·현장·장비) → 보고서 요청. 보고서는 하루 단위라
// 배타적 종료 시각(다음날 00:00)은 하루 빼서 포함 종료일로 바꾼다.
export function requestFromAnswer(r: AskResponse,
  deviceName: (code: string) => string | null,
  factoryLabel: (code: string) => string): ReportRequest | null {
  const p = r.requested_period;
  if (!p?.start || !p?.end) return null;
  const start = p.start.slice(0, 10);
  const endDate = p.end.slice(0, 10);
  const midnight = p.end.length <= 10 || p.end.slice(11, 19) === "00:00:00";
  const end = midnight ? addDays(endDate, -1) : endDate;
  const days = dayDiff(start, end) + 1;
  if (days < 1 || days > MAX_DAYS) return null;
  const dev = r.resolved?.device_cd || null;
  const fac = r.resolved?.factory_cd || r.resolved?.device_factory_cd || null;
  const name = dev ? deviceName(dev) : null;
  const scope = dev ? (name ? `${name} (${dev})` : dev)
    : fac ? factoryLabel(fac) : "전체 현장";
  return {
    factory_cd: fac, device_cd: dev, scope_label: scope, scope_source: "question",
    start, end, days, period_label: `${rangeText(start, end)} (${days}일)`,
    period_source: "question", charts: null, chart_labels: [], source_question: null,
  };
}

interface Props {
  offer: DocOffer;
  sessionId?: string;
  onChange: (o: DocOffer) => void;
}

export default function ReportOffer({ offer, sessionId, onChange }: Props) {
  const { req, state, outcome } = offer;
  // 이전 버전에서 저장된 대화 기록에는 options·charts가 없을 수 있다 (방어)
  const options = offer.options ?? [];
  const charts = offer.charts ?? [];
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [preview, setPreview] = useState(false);
  const [pdfLoading, setPdfLoading] = useState(false);
  const period = rangeText(req.start, req.end);

  useEffect(() => {
    if (!preview) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setPreview(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [preview]);

  const set = (patch: Partial<DocOffer>) => onChange({ ...offer, ...patch });

  const toggleChart = (k: string) => set({
    charts: charts.includes(k) ? charts.filter((x) => x !== k)
      : options.map((o) => o.key).filter((x) => x === k || charts.includes(x)),
  });

  const create = async () => {
    setLoading(true);
    setErr("");
    try {
      const rep = await generateQueryReport({
        question: offer.question, charts, session_id: sessionId,
      });
      if (rep.status === "ok" && rep.report_id) {
        const title = rep.labels?.title || "보고서";
        set({ state: "done", outcome: {
          report_id: rep.report_id, title, period_text: period,
          file_base: `${req.scope_label}_${title}`.replace(/[\\/:*?"<>|\s]+/g, "_"),
        } });
      } else if (rep.status === "no_data") {
        setErr("이 기간에는 보고서로 만들 데이터가 없습니다.");
      } else {
        setErr(rep.error?.message || "보고서를 만들지 못했습니다. 잠시 후 다시 시도해 주세요.");
      }
    } catch {
      setErr("서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    }
    setLoading(false);
  };

  const downloadPdf = async () => {
    if (!outcome?.report_id) return;
    setPdfLoading(true);
    setErr("");
    try {
      const res = await fetch(reportPdfUrl(outcome.report_id));
      if (!res.ok) throw new Error();
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `${outcome.file_base || "report"}_${outcome.report_id}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setErr("PDF 변환에 실패했습니다. 잠시 후 다시 시도해 주세요.");
    }
    setPdfLoading(false);
  };

  const scopeLine = <p className="ro-note">범위 {req.scope_label} · 기간 {period}</p>;

  if (state === "cancelled") {
    return <p className="ro-lead">알겠습니다. 문서화하지 않았습니다.</p>;
  }
  if (state === "expired") {
    return <p className="ro-muted">새 질문으로 넘어가 이 문서화 요청은 닫혔습니다.</p>;
  }

  if (state === "ask") {
    return (
      <div>
        <p className="ro-lead">이 결과를 문서화할까요?</p>
        {scopeLine}
        <div className="ro-actions">
          <button type="button" className="ro-btn ro-btn-primary"
            onClick={() => set({ state: "choose" })}>예</button>
          <button type="button" className="ro-btn"
            onClick={() => set({ state: "cancelled" })}>아니오</button>
        </div>
      </div>
    );
  }

  if (state === "done" && outcome?.report_id) {
    const id = outcome.report_id;
    return (
      <div>
        <p className="ro-lead">{req.scope_label} {outcome.title}를 만들었습니다.</p>
        <p className="ro-note">보고 기간 {outcome.period_text}</p>
        <div className="ro-actions">
          <button type="button" className="ro-btn ro-btn-primary"
            onClick={() => setPreview(true)}>미리보기</button>
          <a className="ro-btn" href={reportHtmlUrl(id)}
            download={`${outcome.file_base || "report"}_${id}.html`}>HTML 다운로드</a>
          <button type="button" className="ro-btn" onClick={downloadPdf}
            disabled={pdfLoading}>{pdfLoading ? "PDF 변환 중…" : "PDF 다운로드"}</button>
        </div>
        {err && <p className="ro-error" role="alert">{err}</p>}
        {preview && (
          <div className="ro-backdrop" onClick={() => setPreview(false)}>
            <div className="ro-modal" role="dialog" aria-modal="true"
              aria-label={`${req.scope_label} ${outcome.title} 미리보기`}
              onClick={(e) => e.stopPropagation()}>
              <div className="ro-modal-head">
                <h3>{req.scope_label} {outcome.title}</h3>
                <button type="button" onClick={() => setPreview(false)}>닫기</button>
              </div>
              <iframe className="ro-iframe" src={reportHtmlUrl(id)}
                title={`${req.scope_label} ${outcome.title}`} />
            </div>
          </div>
        )}
      </div>
    );
  }

  // state === "choose" — 차트 종류 선택 (이 결과 형태에 맞는 종류만 제공)
  const noChart = options.length === 0;
  const overview = offer.shape === "overview";
  return (
    <div>
      <p className="ro-lead">
        {noChart ? "이 결과로 보고서를 만듭니다."
          : overview ? "보고서에 넣을 데이터 차트를 골라 주세요."
          : "어떤 형태의 차트로 정리할까요?"}
      </p>
      {scopeLine}
      {overview && offer.note && <p className="ro-sub">{offer.note}</p>}
      {noChart ? (
        <p className="ro-sub">{offer.note || "이 결과는 표로 정리됩니다."}</p>
      ) : (
        <>
          <div className="ro-toggles ro-chart-pick" role="group" aria-label="차트 종류 선택">
            {options.map((c) => (
              <button key={c.key} type="button" aria-pressed={charts.includes(c.key)}
                className={charts.includes(c.key) ? "ro-toggle on" : "ro-toggle"}
                onClick={() => toggleChart(c.key)} disabled={loading}>{c.label}</button>
            ))}
          </div>
          <p className="ro-sub">
            {charts.length === 0
              ? (overview ? "데이터를 하나 이상 골라 주세요." : "차트 종류를 하나 이상 골라 주세요.")
              : `선택한 ${overview ? "데이터" : "종류"}만 보고서에 들어갑니다 (${charts.length}개).`}
          </p>
          {(offer.unavailable || []).length > 0 && (
            <p className="ro-sub">말씀하신 형태 중 이 결과에 맞지 않는 차트는 제외했습니다.</p>
          )}
        </>
      )}
      {loading ? (
        <Progress label="실데이터를 집계하고 보고서를 작성하는 중 (최대 1분)" />
      ) : (
        <div className="ro-actions">
          <button type="button" className="ro-btn ro-btn-primary" onClick={create}
            disabled={!noChart && charts.length === 0}>보고서 생성</button>
          <button type="button" className="ro-btn"
            onClick={() => set({ state: "cancelled" })}>취소</button>
        </div>
      )}
      {err && <p className="ro-error" role="alert">{err}</p>}
    </div>
  );
}
