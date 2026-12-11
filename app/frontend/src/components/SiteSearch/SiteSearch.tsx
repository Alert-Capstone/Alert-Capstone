// SiteSearch 컴포넌트 — 이름 검색 + 자동완성 드롭다운.
// 원래는 현장(사이트) 전용이었지만, 모바일에서 3D 도면 없이도 매장(장비)
// 단위로 보고서 범위를 고를 수 있어야 해서 범용 검색창으로 일반화했다
// (items: {id, label, meta}). 방향키로 후보 이동, Enter로 선택, 선택 시
// onPick(id) 호출.
import { useEffect, useMemo, useState, type KeyboardEvent } from "react";
import "./SiteSearch.css";

interface SearchItem {
  id: string;
  label: string;
  meta?: string;
}

interface Props {
  items: SearchItem[];
  onPick: (id: string) => void;
  placeholder: string;
  // items가 바뀌면(예: 다른 현장을 선택해 매장 목록이 바뀜) 입력창 문구를
  // 비워 이전 선택 흔적이 남지 않게 한다
  resetKey?: string;
}

export default function SiteSearch({ items, onPick, placeholder, resetKey }: Props) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState(0);

  useEffect(() => {
    setQ("");
  }, [resetKey]);

  const matches = useMemo(() => {
    const term = q.trim().toLowerCase();
    const pool = term
      ? items.filter((it) => it.label.toLowerCase().includes(term)
          || it.id.toLowerCase().includes(term))
      : items;
    return pool.slice(0, 8);
  }, [q, items]);

  const pick = (it: SearchItem) => {
    setQ(it.label);
    setOpen(false);
    onPick(it.id);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (!open || !matches.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIdx((i) => Math.min(i + 1, matches.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIdx((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(matches[activeIdx] ?? matches[0]);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  };

  return (
    <div className="site-search">
      <svg className="ss-ico" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="8.3" cy="8.3" r="5.3" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d="M12.6 12.6l4 4" fill="none" stroke="currentColor" strokeWidth="1.6"
          strokeLinecap="round" />
      </svg>
      <input
        type="text"
        className="ss-input"
        value={q}
        placeholder={placeholder}
        onChange={(e) => { setQ(e.target.value); setOpen(true); setActiveIdx(0); }}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={onKeyDown}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls="ss-listbox"
      />
      {open && matches.length > 0 && (
        <ul className="ss-list" id="ss-listbox" role="listbox">
          {matches.map((it, i) => (
            <li key={it.id} role="option" aria-selected={i === activeIdx}
              className={i === activeIdx ? "ss-opt on" : "ss-opt"}
              onMouseEnter={() => setActiveIdx(i)}
              onMouseDown={(e) => { e.preventDefault(); pick(it); }}>
              <span className="ss-label">{it.label}</span>
              {it.meta && <span className="ss-count">{it.meta}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
