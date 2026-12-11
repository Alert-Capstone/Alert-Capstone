// NumericRangeIndicator: 허용 범위와 현재·예측값의 상대 위치를 같은 축으로 비교.
import { useEffect, useRef, useState } from 'react';
import './NumericRangeIndicator.css';
import { MotionSvg } from '../Replay/Replay';

export default function NumericRangeIndicator({ current, predicted, lower, upper, outside, unit = '℃', motionKey = '', duration = 0, animate = false }: {
  current: number | null; predicted: number | null; lower?: number; upper?: number; outside?: boolean; unit?: string;
  motionKey?: string; duration?: number; animate?: boolean;
}) {
  const chart = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(560);
  useEffect(() => {
    if (!chart.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width)));
    observer.observe(chart.current);
    return () => observer.disconnect();
  }, [predicted == null || lower == null || upper == null]);
  if (predicted == null || lower == null || upper == null) return <span className="nri-missing">자료 부족</span>;
  const lo = Math.min(lower, predicted, current ?? lower);
  const hi = Math.max(upper, predicted, current ?? upper);
  const pad = Math.max((hi - lo) * .15, unit === 'V' ? .005 : .5);
  const format = (value: number) => `${value.toFixed(unit === 'V' ? 3 : 1)}${unit}`;
  const x = (value: number) => 12 + (value - lo + pad) / (hi - lo + pad * 2) * (width - 24);
  const halfLabelWidth = (label: string) => [...label].reduce((size, char) => size + (char.charCodeAt(0) > 255 ? 16 : 9), 0) / 2 + 6;
  const labelX = (value: number, label: string) => {
    const half = halfLabelWidth(label);
    return Math.max(half, Math.min(width - half, x(value)));
  };
  const currentLabel = current == null ? '현재 미수신' : `현재 ${format(current)}`;
  const predictedLabel = `30분 뒤 ${format(predicted)}`;
  const lowerLabel = `하한 ${format(lower)}`;
  const upperLabel = `상한 ${format(upper)}`;
  const lowerX = labelX(lower, lowerLabel), upperX = labelX(upper, upperLabel);
  const stackedBounds = upperX - lowerX < halfLabelWidth(lowerLabel) + halfLabelWidth(upperLabel);
  const upperY = stackedBounds ? 110 : 82;
  const barY = upperY + 30;
  const motion = { motionKey: `${motionKey}/${width}/${stackedBounds}`, duration, animate };
  return <div ref={chart} className={`nri${outside ? ' nri-outside' : ''}`}>
    <svg viewBox={`0 0 ${width} ${barY + 22}`} role="img" aria-label={`허용 ${format(lower)}~${format(upper)}, ${currentLabel}, ${predictedLabel}`}>
      <MotionSvg as="text" {...motion} className="nri-label nri-current-label" x={current == null ? 8 : labelX(current, currentLabel)} y="22" textAnchor={current == null ? 'start' : 'middle'}>{currentLabel}</MotionSvg>
      {current != null && <MotionSvg as="path" {...motion} className="nri-guide nri-current-guide" d={`M${x(current)} ${upperY + 8} V${barY - 10}`} />}
      <MotionSvg as="text" {...motion} className="nri-label nri-predicted-label" x={labelX(predicted, predictedLabel)} y="52" textAnchor="middle">{predictedLabel}</MotionSvg>
      <MotionSvg as="path" {...motion} className="nri-guide nri-predicted-guide" d={`M${x(predicted)} ${upperY + 8} V${barY}`} />
      <MotionSvg as="text" {...motion} className="nri-label nri-bound-label nri-lower-label" x={lowerX} y="82" textAnchor="middle">{lowerLabel}</MotionSvg>
      <MotionSvg as="text" {...motion} className="nri-label nri-bound-label nri-upper-label" x={upperX} y={upperY} textAnchor="middle">{upperLabel}</MotionSvg>
      <line className="nri-track" x1="12" x2={width - 12} y1={barY} y2={barY} />
      <MotionSvg as="rect" {...motion} className="nri-band" x={x(lower)} y={barY - 7} width={Math.max(x(upper)-x(lower),1)} height="14" rx="2" />
      {[lower, upper].map((bound, index) => <MotionSvg as="line" {...motion} key={index} className="nri-bound-tick" x1={x(bound)} x2={x(bound)} y1={barY - 13} y2={barY + 10} />)}
      {current != null && <MotionSvg as="line" {...motion} className="nri-current" x1={x(current)} x2={x(current)} y1={barY - 11} y2={barY + 11} />}
      <MotionSvg as="circle" {...motion} className="nri-forecast" cx={x(predicted)} cy={barY} r="6" />
    </svg>
  </div>;
}
