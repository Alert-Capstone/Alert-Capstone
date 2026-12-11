// ChatPage 페이지 — 기본 진입 화면. 자연어 질의를 iMessage 스타일 대화로 주고받는다.
// 비어 있을 땐 중앙 히어로(큰 인사말 + 추천 질문 필 버튼), 시작 후엔
// 사용자(파랑)/답변(그레이) 말풍선 흐름. 보내기는 원형 위화살표 버튼.
import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import "./ChatPage.css";
import { askQuestion } from "../../api";
import AnswerBubble from "../../components/AnswerBubble/AnswerBubble";
import Progress from "../../components/Progress/Progress";
import ReportOffer, { requestFromAnswer } from "../../components/ReportOffer/ReportOffer";
import type { AskResponse, ChatMsg, DeviceInfo, Meta } from "../../types";

const EXAMPLES = [
  "지난주 화재 알림 건수",
  "예시 장비 지난주 수신 현황",
  "이번 주 네트워크 이상 없어?",
  "어제 이상 신호 요약해줘",
  "지난주 배터리 전압 낮은 장비 알려줘",
  "지난주 단절 많은 장비 상위 5개",
];

function SendIcon() {
  // iMessage식 위 화살표 (자체 SVG)
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path d="M10 15.5v-11M5.5 9L10 4.5 14.5 9" fill="none" stroke="currentColor"
        strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

interface Props {
  sessionId: string;
  initialMessages: ChatMsg[];
  onPersist: (messages: ChatMsg[]) => void;
  pendingQuestion: string;
  onConsumePending: () => void;
  devices: DeviceInfo[];
  meta: Meta | null;
  onGoToReport: (factoryCd: string | null) => void;
}

export default function ChatPage({ sessionId, initialMessages, onPersist,
  pendingQuestion, onConsumePending, devices, meta, onGoToReport }: Props) {
  const nameByCode = new Map(devices.map((d) => [d.device, d.name]));
  const labelByFactory = new Map((meta?.sites || []).map((s2) => [s2.factory, s2.label]));
  const deviceName = (code: string) => nameByCode.get(code) || null;
  const factoryLabel = (code: string) => labelByFactory.get(code) || code;
  const [messages, setMessages] = useState<ChatMsg[]>(initialMessages);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [historyIndex, setHistoryIndex] = useState<number | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  // 방향키 위/아래로 직전에 보낸 질문들을 다시 불러온다 (터미널 히스토리 방식)
  const userHistory = messages
    .filter((m): m is { kind: "user"; text: string } => m.kind === "user")
    .map((m) => m.text);

  const recallHistory = (e: KeyboardEvent<HTMLInputElement>) => {
    if (!userHistory.length) return;
    if (e.key === "ArrowUp") {
      e.preventDefault();
      const next = historyIndex === null
        ? userHistory.length - 1 : Math.max(0, historyIndex - 1);
      setHistoryIndex(next);
      setInput(userHistory[next]);
    } else if (e.key === "ArrowDown") {
      if (historyIndex === null) return;
      e.preventDefault();
      if (historyIndex >= userHistory.length - 1) {
        setHistoryIndex(null);
        setInput("");
      } else {
        const next = historyIndex + 1;
        setHistoryIndex(next);
        setInput(userHistory[next]);
      }
    }
  };

  const scrollDown = () => {
    requestAnimationFrame(() => {
      const el = scrollRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    });
  };

  // 답변 → 화면 메시지. 문서화 여부는 질문에 '보고서'·'문서화' 같은 보고서
  // 표현이 있을 때만 묻는다 (모든 답변마다 묻지 않아 클릭·생성 소모를 줄임).
  //  - report_intent: 보고서 표현을 뗀 조회 결과 → 답변(표) 다음 새 메시지로 '문서화할까요?'
  //  - doc_only: '이 결과 보고서로' → 직전 결과 기준 '문서화할까요?'만 (표 재표시 없음)
  // 예 → 이 결과 형태에 맞는 차트 종류 선택 → 생성
  const replyMessages = (r: AskResponse): ChatMsg[] => {
    const out: ChatMsg[] = r.doc_only ? [] : [{ kind: "bot", result: r }];
    if (r.status !== "ok" || !r.report_intent) return out;
    const req = requestFromAnswer(r, deviceName, factoryLabel);
    if (!req || !r.question) return out;
    const co = r.report_charts;
    if (co?.scope_label) req.scope_label = co.scope_label;
    out.push({ kind: "doc-offer", offer: {
      req, question: r.question, state: "ask",
      options: co?.options ?? [], charts: r.report_intent.charts ?? [],
      note: co?.note ?? null, shape: co?.shape, unavailable: r.report_intent.unavailable ?? [] } });
    return out;
  };

  const send = async (qRaw: string) => {
    const q = qRaw.trim();
    if (!q || busy) return;
    setBusy(true);
    setInput("");
    setHistoryIndex(null);
    // 새 질문을 보내면 아직 답하지 않은 '문서화할까요?'는 닫는다 (버튼이 쌓이지 않게)
    setMessages((m) => [...m.map((x): ChatMsg => x.kind === "doc-offer"
      && (x.offer.state === "ask" || x.offer.state === "choose")
      ? { kind: "doc-offer", offer: { ...x.offer, state: "expired" } } : x),
      { kind: "user", text: q }, { kind: "bot-loading" }]);
    scrollDown();
    try {
      const r = await askQuestion(q, sessionId);
      setMessages((m) => [...m.slice(0, -1), ...replyMessages(r)]);
    } catch {
      setMessages((m) => [...m.slice(0, -1),
        { kind: "bot-error", text: "서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요." }]);
    }
    setBusy(false);
    scrollDown();
  };

  useEffect(() => {
    if (messages.length && !messages.some((m) => m.kind === "bot-loading")) {
      onPersist(messages);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages]);

  useEffect(() => {
    if (pendingQuestion) {
      onConsumePending();
      void send(pendingQuestion);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingQuestion]);

  const empty = messages.length === 0;

  return (
    <div className="chat-page">
      <div className="chat-scroll" ref={scrollRef}>
        {empty ? (
          <div className="chat-hero">
            <p className="hero-hi">안녕하세요.</p>
            <h1>무엇을 확인해 드릴까요?</h1>
            <p>화재 알람, 온도, 배터리, 통신 상태를<br />매장이나 장비 이름으로 바로 조회합니다.</p>
            <div className="hero-chips">
              {EXAMPLES.map((q) => (
                <button key={q} type="button" onClick={() => void send(q)}>{q}</button>
              ))}
            </div>
          </div>
        ) : (
          <div className="chat-list">
            {messages.map((m, i) => (
              m.kind === "user" ? (
                <div key={i} className="row user"><div className="bub user">{m.text}</div></div>
              ) : (
                <div key={i} className="row bot">
                  <div className="bub bot">
                    {m.kind === "bot-loading" && <Progress label="조회 중입니다" />}
                    {m.kind === "bot-error" && <p className="wait">{m.text}</p>}
                    {m.kind === "doc-offer" && (
                      <ReportOffer offer={m.offer} sessionId={sessionId}
                        // 생성/취소 상태를 그 메시지에 기록 → 대화 기록(localStorage)에 저장
                        onChange={(o) => {
                          setMessages((ms) => ms.map((x, j) =>
                            j === i ? { kind: "doc-offer", offer: o } : x));
                          // 예 → 차트 선택처럼 메시지가 길어지면 입력창에 가리지 않게
                          if (i === messages.length - 1) scrollDown();
                        }} />
                    )}
                    {m.kind === "bot" && (
                      <AnswerBubble result={m.result} onFollowup={(q) => void send(q)}
                        deviceName={deviceName} factoryLabel={factoryLabel}
                        onGoToReport={onGoToReport} />
                    )}
                  </div>
                </div>
              )
            ))}
          </div>
        )}
      </div>
      <form className="chat-input" onSubmit={(e) => { e.preventDefault(); void send(input); }}>
        <div className="chat-input-box">
          <label className="sr-only" htmlFor="chat-q">질문 입력</label>
          <input id="chat-q" value={input}
            onChange={(e) => { setInput(e.target.value); setHistoryIndex(null); }}
            onKeyDown={recallHistory}
            placeholder="매장 센서 데이터에 대해 물어보세요"
            autoComplete="off" />
          <button type="submit" disabled={busy} aria-label="보내기"><SendIcon /></button>
        </div>
      </form>
    </div>
  );
}
