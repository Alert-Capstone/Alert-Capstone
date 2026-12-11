// Sidebar 컴포넌트 — 좌측 탭(질문/지도) 내비게이션과 데이터 범위·운영 주체 표기.
// 로고·아이콘은 전부 자체 제작 인라인 SVG (외부 아이콘 라이브러리·이모지 미사용)
import "./Sidebar.css";
import type { ViewName } from "../../App";
import type { ChatSession, Meta } from "../../types";

function Mark() {
  // 로고 마크: 서비스 아이콘(방패 + 센서 펄스) 이미지
  return <span className="sb-mark" aria-hidden="true">◈</span>;
}

function ChatIcon() {
  return (
    <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M3 4.5h14v9H8l-4 3v-3H3z" fill="none" stroke="currentColor"
        strokeWidth="1.7" strokeLinejoin="round" />
    </svg>
  );
}

function MapIcon() {
  return (
    <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M3 5l4.5-1.5L12 5l4.5-1.5v11L12 16l-4.5-1.5L3 16zM7.5 3.5v11M12 5v11"
        fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
    </svg>
  );
}

function ReportIcon() {
  return (
    <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M5 2.5h7l3 3v12H5z" fill="none" stroke="currentColor" strokeWidth="1.6"
        strokeLinejoin="round" />
      <path d="M7.5 9h5M7.5 12h5M7.5 15h3" fill="none" stroke="currentColor"
        strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

interface Props {
  view: ViewName;
  onChange: (v: ViewName) => void;
  meta: Meta | null;
  deviceCount: number;
  sessions: ChatSession[];
  currentSession: string;
  onNewChat: () => void;
  onOpenSession: (id: string) => void;
  onDeleteSession: (id: string) => void;
  open: boolean;
  onToggle: () => void;
}

function CollapseIcon() {
  // 꺾쇠 두 개(≪) — 접을 수 있다는 걸 분명히 표현
  return (
    <svg className="sb-collapse-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M12 4.5l-5 5.5 5 5.5M16 4.5l-5 5.5 5 5.5" fill="none" stroke="currentColor"
        strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor"
        strokeWidth="1.9" strokeLinecap="round" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg className="sb-hist-del-ico" viewBox="0 0 20 20" aria-hidden="true">
      <path d="M4.5 6h11M8 6V4.5h4V6M6 6l.6 9.2a1 1 0 0 0 1 .8h4.8a1 1 0 0 0 1-.8L14 6M8.3 9v4M11.7 9v4"
        fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function Sidebar({ view, onChange, meta, deviceCount,
  sessions, currentSession, onNewChat, onOpenSession, onDeleteSession,
  open, onToggle }: Props) {
  return (
    <aside className={open ? "sidebar" : "sidebar closed"}>
      <button type="button" className="sb-collapse" onClick={onToggle}
        aria-label="사이드바 닫기" title="사이드바 닫기">
        <CollapseIcon />
      </button>
      {/* sb-content가 접힘 애니메이션 중 텍스트만 클리핑한다 — overflow:hidden을
          aside 자체에 두면 가장자리 밖으로 내민 접기 버튼까지 잘려버린다 */}
      <div className="sb-content">
        <div className="sb-brand">
          <Mark />IoT 안전<br />모니터링
        </div>
        <nav className="sb-menu" aria-label="주 메뉴">
          <button type="button" className={view === "dashboard" ? "on" : ""}
            onClick={() => onChange("dashboard")}>
            <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
              <path d="M3 3h5v5H3zM12 3h5v5h-5zM3 12h5v5H3zM12 12h5v5h-5z" fill="none" stroke="currentColor" strokeWidth="1.5" />
            </svg>대시보드
          </button>
          <button type="button" className={view === "prediction" ? "on" : ""}
            onClick={() => onChange("prediction")}>
            <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
              <path d="M2 15h16M3 12l4-4 4 2 6-7M13 3h4v4" fill="none" stroke="currentColor" strokeWidth="1.6" />
            </svg>이상 예측
          </button>
          <button type="button" className={view === "numeric-prediction" || view === "numeric-dashboard" ? "on" : ""}
            onClick={() => onChange("numeric-dashboard")}>
            <svg className="sb-ico" viewBox="0 0 20 20" aria-hidden="true">
              <path d="M3 3v14h14M5 13l3-5 3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.6" />
            </svg>수치 예측
          </button>
          <button type="button" className={view === "chat" ? "on" : ""}
            onClick={() => onChange("chat")}>
            <ChatIcon />질문
          </button>
          <button type="button" className={view === "map" ? "on" : ""}
            onClick={() => onChange("map")}>
            <MapIcon />지도
          </button>
          <button type="button" className={view === "report" ? "on" : ""}
            onClick={() => onChange("report")}>
            <ReportIcon />보고서
          </button>
        </nav>
        <button type="button" className="sb-new" onClick={onNewChat}>
          <PlusIcon />새 채팅
        </button>
        {sessions.length > 0 && (
          <div className="sb-hist">
            <p className="sb-hist-title">대화 기록</p>
            <div className="sb-hist-list">
              {sessions.slice(0, 12).map((s2) => (
                <div key={s2.id} className="sb-hist-row">
                  <button type="button" className={"sb-hist-item" +
                    (view === "chat" && s2.id === currentSession ? " on" : "")}
                    onClick={() => onOpenSession(s2.id)} title={s2.title}>
                    {s2.title}
                  </button>
                  <button type="button" className="sb-hist-del" title="대화 삭제"
                    aria-label="대화 삭제"
                    onClick={(e) => { e.stopPropagation(); onDeleteSession(s2.id); }}>
                    <TrashIcon />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
        <div className="sb-foot">
          {meta && (
            <p>
              <span className="sb-k">데이터 기간</span>
              {meta.data_range.start} ~<br />{meta.data_range.end}
            </p>
          )}
          {meta && (
            <p>
              <span className="sb-k">관제 범위</span>
              현장 {meta.sites.length}곳 · 장비 {deviceCount.toLocaleString("ko-KR")}대
            </p>
          )}
          <p className="sb-org">
            미리알림<br />IoT 안전 모니터링
          </p>
        </div>
      </div>
    </aside>
  );
}
