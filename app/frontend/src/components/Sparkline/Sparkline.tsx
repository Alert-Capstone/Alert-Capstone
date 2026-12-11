// Sparkline 컴포넌트 — 시간대별 평균(파랑)/최고(주황) 두 선의 간단 추이 그래프
import "./Sparkline.css";

export interface SparkPoint {
  avg: number | null;
  max: number | null;
}

interface Props {
  points: SparkPoint[];
  unit: string;
  title: string;
}

export default function Sparkline({ points, unit, title }: Props) {
  const w = 320, h = 72, pad = 6;
  const vals = points.flatMap((p) => [p.avg, p.max]).filter((v): v is number => v != null);
  if (!vals.length) return null;
  const mn = Math.min(...vals);
  const mx = Math.max(...vals);
  const span = Math.max(1e-6, mx - mn);
  const px = (i: number) => pad + (i * (w - 2 * pad)) / Math.max(1, points.length - 1);
  const py = (v: number) => h - pad - ((v - mn) * (h - 2 * pad)) / span;
  const line = (key: keyof SparkPoint) =>
    points.map((p, i) => (p[key] == null ? null : `${px(i).toFixed(1)},${py(p[key] as number).toFixed(1)}`))
      .filter(Boolean).join(" ");
  return (
    <div className="spark">
      <p className="spark-title">{title}</p>
      <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img"
        aria-label={`${title}: 최저 ${mn.toFixed(1)}${unit}, 최고 ${mx.toFixed(1)}${unit}`}>
        <polyline fill="none" stroke="var(--orange)" strokeWidth="1.6" points={line("max")} />
        <polyline fill="none" stroke="var(--blue)" strokeWidth="2" points={line("avg")} />
      </svg>
      <p className="spark-note">
        파란선 = 시간 평균 · 주황선 = 시간 최고 ({unit}) · {mn.toFixed(1)} ~ {mx.toFixed(1)}
      </p>
    </div>
  );
}
