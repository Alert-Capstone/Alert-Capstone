// FireBars 컴포넌트 — 최근 7일 일별 확인된 화재 막대그래프.
// 가로 눈금선 + 왼쪽 y축 값이 있는 차트 형식. 막대 위 값 표기,
// 최다일만 진한 파랑. 눈금은 1/2/2.5/5 단위의 보기 좋은 간격으로 계산한다.
import "./FireBars.css";
import { fmt } from "../../format";

interface Props {
  days: { date: string; n: number }[];
}

const PLOT_H = 132;   // 막대 영역 높이(px) — CSS .fb-barsarea와 일치

function niceStep(raw: number): number {
  const pow = 10 ** Math.floor(Math.log10(Math.max(1, raw)));
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (raw <= m * pow) return m * pow;
  }
  return 10 * pow;
}

export default function FireBars({ days }: Props) {
  if (!days.length) return null;
  const mx = Math.max(1, ...days.map((d) => d.n));
  const total = days.reduce((a, d) => a + d.n, 0);
  if (total === 0) return <div className="firebars"><p>확인된 화재 없음</p></div>;
  const step = niceStep(mx / 3);
  const top = Math.max(step, Math.ceil(mx / step) * step);
  const ticks: number[] = [];
  for (let v = 0; v <= top; v += step) ticks.push(v);
  const barPx = (n: number) =>
    n === 0 ? 2 : Math.max(4, Math.round((PLOT_H * n) / top));

  return (
    <div className="firebars" role="img"
      aria-label={"일별 확인된 화재: " + days.map((d) => `${d.date} ${d.n}건`).join(", ")}>
      <div className="fb-head">
        <span>일별 확인된 화재</span>
        <span className="fb-total">7일 합계 {fmt(total)}건</span>
      </div>
      <div className="fb-canvas">
        <div className="fb-yaxis">
          {ticks.map((t) => (
            <span key={t} className="fb-tick"
              style={{ bottom: `${(t / top) * PLOT_H}px` }}>{fmt(t)}</span>
          ))}
        </div>
        <div className="fb-barsarea">
          {ticks.map((t) => (
            <div key={t} className={t === 0 ? "fb-gl base" : "fb-gl"}
              style={{ bottom: `${(t / top) * PLOT_H}px` }} />
          ))}
          <div className="fb-cols">
            {days.map((d) => {
              const isMax = d.n === mx && mx > 0;
              return (
                <div key={d.date} className="fb-col" title={`${d.date} · ${d.n}건`}>
                  <span className={isMax ? "fb-val max" : "fb-val"}>{fmt(d.n)}</span>
                  <div className={isMax ? "fb-bar max" : "fb-bar"}
                    style={{ height: `${barPx(d.n)}px` }} />
                </div>
              );
            })}
          </div>
        </div>
      </div>
      <div className="fb-dates">
        {days.map((d) => (
          <span key={d.date}>
            {Number(d.date.slice(5, 7))}.{Number(d.date.slice(8, 10))}
          </span>
        ))}
      </div>
    </div>
  );
}
