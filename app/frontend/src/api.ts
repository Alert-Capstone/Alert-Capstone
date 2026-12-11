// 백엔드 API 호출 헬퍼 — 모든 수치는 백엔드의 템플릿 질의 계층에서만 온다
import type { AskResponse, DeviceInfo, DeviceReportData, Meta, PeriodReportParams,
  QueryReportParams, ReportResult, SiteSummary } from "./types";

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  return res.json();
}

export const fetchMeta = () => getJson<Meta>("/api/meta");
export const fetchDevices = () => getJson<DeviceInfo[]>("/api/devices");
export const fetchOverview = () => getJson<SiteSummary>("/api/overview");
export const fetchSite = (factory: string) =>
  getJson<SiteSummary>(`/api/site/${encodeURIComponent(factory)}`);
export const fetchDeviceReport = (device: string) =>
  getJson<DeviceReportData>(`/api/device/${encodeURIComponent(device)}`);

export async function askQuestion(question: string,
  sessionId?: string): Promise<AskResponse> {
  const res = await fetch("/api/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, session_id: sessionId }),
  });
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  return res.json();
}

export async function generateReport(factory: string,
  llmNarrative = true, device?: string | null): Promise<ReportResult> {
  const res = await fetch("/api/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ factory, device: device || null, week: "last",
      llm_narrative: llmNarrative }),
  });
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  return res.json();
}

// 채팅 보고서 제안 카드에서 '예, 생성' — 기간·차트를 지정한 기간 보고서
export async function generatePeriodReport(p: PeriodReportParams,
  llmNarrative = true): Promise<ReportResult> {
  const res = await fetch("/api/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...p, llm_narrative: llmNarrative }),
  });
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  return res.json();
}

// 채팅 '문서화할까요?' → 예 → 차트 종류 선택 → 질문 결과 그대로 보고서
export async function generateQueryReport(p: QueryReportParams,
  llmNarrative = true): Promise<ReportResult> {
  const res = await fetch("/api/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...p, llm_narrative: llmNarrative }),
  });
  if (!res.ok) throw new Error(`요청 실패 (${res.status})`);
  return res.json();
}

export const reportHtmlUrl = (id: string) =>
  `/api/report/${encodeURIComponent(id)}/html`;
export const reportPdfUrl = (id: string) =>
  `/api/report/${encodeURIComponent(id)}/pdf`;
