// StatList 컴포넌트 — 지표를 카드 나열 대신 '구분선 리스트'로 보여준다.
// 각 행: 지표명 | 값(+부가 설명). 경고 값만 주황 포인트로 강조한다.
// onSelect를 주면 각 행이 클릭 가능해져 아래에 상세(표)를 열 수 있다(StatGrid와 동일 패턴).
import "./StatList.css";

export interface StatItem {
  label: string;
  value: string;
  extra?: string;
  warn?: boolean;
}

interface Props {
  items: StatItem[];
  onSelect?: (label: string) => void;
  selected?: string | null;
}

export default function StatList({ items, onSelect, selected }: Props) {
  return (
    <ul className="stat-list">
      {items.map((it) => {
        const body = (
          <>
            <span className="stat-label">{it.label}</span>
            <span className="stat-right">
              <b className={it.warn ? "stat-value warn" : "stat-value"}>{it.value}</b>
              {it.extra && <span className="stat-extra">{it.extra}</span>}
            </span>
          </>
        );
        if (!onSelect) {
          return <li key={it.label} className="stat-row">{body}</li>;
        }
        return (
          <li key={it.label} className="stat-row stat-row-clickable">
            <button type="button"
              className={selected === it.label ? "stat-row-btn on" : "stat-row-btn"}
              onClick={() => onSelect(it.label)}>
              {body}
            </button>
          </li>
        );
      })}
    </ul>
  );
}
