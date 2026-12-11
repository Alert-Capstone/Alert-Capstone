// App 셸 — 좌측 탭(질문/지도)과 현재 페이지를 전환하는 최상위 레이아웃.
// 대화 세션을 관리한다: 세션 목록·새 채팅, 브라우저 localStorage에 저장
// (기기 내 보관, 서버 전송 없음). 메타/장비 목록은 한 번 불러와 공유한다.
import { useEffect, useState } from "react";
import "./App.css";
import { fetchDevices, fetchMeta } from "./api";
import Sidebar from "./components/Sidebar/Sidebar";
import ChatPage from "./pages/ChatPage/ChatPage";
import MapPage from "./pages/MapPage/MapPage";
import DashboardPage from "./pages/DashboardPage/DashboardPage";
import PredictionPage from "./pages/PredictionPage/PredictionPage";
import NumericPredictionPage from "./pages/NumericPredictionPage/NumericPredictionPage";
import NumericDashboardPage, { type NumericPreset } from "./pages/NumericDashboardPage/NumericDashboardPage";
import ReportPage from "./pages/ReportPage/ReportPage";
import type { ChatMsg, ChatSession, DeviceInfo, Meta } from "./types";

export type ViewName = "dashboard" | "chat" | "map" | "report" | "prediction" | "numeric-prediction" | "numeric-dashboard";

const STORE_KEY = "iot-chat-sessions";
const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 6);

function loadSessions(): ChatSession[] {
  try {
    const raw = localStorage.getItem(STORE_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

// 저장 용량 관리: 결과 행은 표에 보이는 만큼만 보관
function slim(messages: ChatMsg[]): ChatMsg[] {
  return messages
    .filter((m) => m.kind === "user" || m.kind === "bot" || m.kind === "bot-error"
      || m.kind === "doc-offer")
    .map((m) => m.kind === "bot"
      ? { ...m, result: { ...m.result, rows: (m.result.rows || []).slice(0, 30) } }
      : m);
}

export default function App() {
  const [view, setView] = useState<ViewName>(() => window.location.hash === '#numeric-dashboard' ? 'numeric-dashboard' : window.location.hash === '#numeric-prediction' ? 'numeric-prediction' : window.location.hash === '#prediction' ? 'prediction' : 'dashboard');
  const [numericPreset, setNumericPreset] = useState<NumericPreset | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  const [loadError, setLoadError] = useState("");
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [reportPresetFactory, setReportPresetFactory] = useState<string | null>(null);
  const [sessions, setSessions] = useState<ChatSession[]>(loadSessions);
  const [curId, setCurId] = useState<string>(() => newId());
  // 좁은 화면(모바일)에서는 사이드바가 기본으로 접혀 본문을 가리지 않게 한다
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth > 980);

  useEffect(() => {
    Promise.all([fetchMeta(), fetchDevices()])
      .then(([m, d]) => { setMeta(m); setDevices(d); })
      .catch(() => setLoadError("서버에 연결하지 못했습니다."));
  }, []);

  // 브라우저 창을 실시간으로 늘리고 줄일 때도(새로고침 없이) 데스크톱↔태블릿
  // 경계(980px)를 넘나들 때마다 사이드바를 그 폭에 맞는 기본값으로 맞춘다 —
  // 마운트 시 한 번만 읽으면 창을 줄였을 때 오버레이가 계속 펼쳐진 채로
  // 남아 있거나, 다시 늘렸을 때 사이드바가 안 돌아오는 문제가 생긴다.
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 980px)");
    const apply = (e: MediaQueryList | MediaQueryListEvent) => setSidebarOpen(!e.matches);
    apply(mq);
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(sessions.slice(0, 20)));
    } catch { /* 저장 실패는 무시 (용량 초과 등) */ }
  }, [sessions]);

  const current = sessions.find((s) => s.id === curId);

  // ChatPage가 메시지를 갱신할 때마다 세션을 저장/갱신한다
  const persist = (messages: ChatMsg[]) => {
    const kept = slim(messages);
    if (!kept.length) return;
    const firstUser = kept.find((m) => m.kind === "user");
    const title = firstUser && firstUser.kind === "user"
      ? firstUser.text.slice(0, 40) : "새 대화";
    setSessions((prev) => {
      const rest = prev.filter((s) => s.id !== curId);
      return [{ id: curId, title, messages: kept }, ...rest];
    });
  };

  const newChat = () => {
    setCurId(newId());
    setView("chat");
  };

  const openSession = (id: string) => {
    setCurId(id);
    setView("chat");
  };

  const deleteSession = (id: string) => {
    setSessions((prev) => prev.filter((s) => s.id !== id));
    if (id === curId) setCurId(newId());
  };

  const askFromMap = (q: string) => {
    setPendingQuestion(q);
    setView("chat");
  };

  const goToReport = (factoryCd: string | null) => {
    setReportPresetFactory(factoryCd);
    setView("report");
  };

  const toggleSidebar = () => setSidebarOpen((o) => !o);
  const openNumericDashboard = () => { setNumericPreset(null); setView('numeric-dashboard'); };
  const openNumericDetail = (preset?: NumericPreset) => { setNumericPreset(preset || null); setView('numeric-prediction'); };

  return (
    <div className="app-shell">
      <Sidebar view={view} onChange={setView} meta={meta} deviceCount={devices.length}
        sessions={sessions} currentSession={curId}
        onNewChat={newChat} onOpenSession={openSession} onDeleteSession={deleteSession}
        open={sidebarOpen} onToggle={toggleSidebar} />
      {sidebarOpen && <div className="app-scrim" onClick={toggleSidebar} />}
      <main className="app-main">
        {!sidebarOpen && (
          <button type="button" className="app-sidebar-open" onClick={toggleSidebar}
            aria-label="사이드바 열기">
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M3 5.5h14M3 10h14M3 14.5h14" fill="none" stroke="currentColor"
                strokeWidth="1.7" strokeLinecap="round" />
            </svg>
          </button>
        )}
        {!sidebarOpen && (
          <button type="button" className="app-sidebar-reopen" onClick={toggleSidebar}
            aria-label="사이드바 열기">
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M8 4.5l5 5.5-5 5.5M4 4.5l5 5.5-5 5.5" fill="none" stroke="currentColor"
                strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        )}
        {loadError && <p className="app-error" role="alert">{loadError}</p>}
        <div className={view === "dashboard" ? "app-view on" : "app-view"}>
          <DashboardPage active={view === "dashboard"} onAsk={askFromMap} />
        </div>
        <div className={view === "prediction" ? "app-view on" : "app-view"}>
          <PredictionPage active={view === "prediction"} />
        </div>
        <div className={view === "numeric-prediction" ? "app-view on" : "app-view"}>
          <NumericPredictionPage active={view === "numeric-prediction"} preset={numericPreset} onDashboard={openNumericDashboard} />
        </div>
        <div className={view === "numeric-dashboard" ? "app-view on" : "app-view"}>
          <NumericDashboardPage active={view === "numeric-dashboard"} onDetail={openNumericDetail} />
        </div>
        <div className={view === "chat" ? "app-view on" : "app-view"}>
          <ChatPage
            key={curId}
            sessionId={curId}
            initialMessages={current?.messages || []}
            onPersist={persist}
            pendingQuestion={pendingQuestion}
            onConsumePending={() => setPendingQuestion("")}
            devices={devices}
            meta={meta}
            onGoToReport={goToReport}
          />
        </div>
        <div className={view === "map" ? "app-view on" : "app-view"}>
          <MapPage meta={meta} devices={devices} active={view === "map"} onAsk={askFromMap} />
        </div>
        <div className={view === "report" ? "app-view on" : "app-view"}>
          <ReportPage meta={meta} devices={devices} active={view === "report"}
            presetFactory={reportPresetFactory}
            onConsumePreset={() => setReportPresetFactory(null)} />
        </div>
      </main>
    </div>
  );
}
