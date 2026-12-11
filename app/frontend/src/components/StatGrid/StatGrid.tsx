// StatGrid 컴포넌트 — 요약 지표를 가로 그리드로 보여준다 (애플 스펙 표 방식).
// 셀 사이는 세로 헤어라인으로만 구분. onSelect를 주면 각 셀이 클릭 가능한
// 버튼이 되어 지표 상세(표/그래프)를 열 수 있다.
import "./StatGrid.css";
import type { StatItem } from "../StatList/StatList";

interface Props {
  items: StatItem[];
  onSelect?: (label: string) => void;
  selected?: string | null;
}

export default function StatGrid({ items, onSelect, selected }: Props) {
  return (
    <div className="stat-grid">
      {items.map((it) => {
        const body = (
          <>
            <span className="sg-label">{it.label}</span>
            <b className={it.warn ? "sg-value warn" : "sg-value"}>{it.value}</b>
            <span className="sg-extra">{it.extra || " "}</span>
            {onSelect && <span className="sg-more">자세히 보기</span>}
          </>
        );
        if (!onSelect) {
          return <div key={it.label} className="sg-cell">{body}</div>;
        }
        return (
          <button key={it.label} type="button"
            className={selected === it.label ? "sg-cell sg-btn on" : "sg-cell sg-btn"}
            onClick={() => onSelect(it.label)}>
            {body}
          </button>
        );
      })}
    </div>
  );
}
