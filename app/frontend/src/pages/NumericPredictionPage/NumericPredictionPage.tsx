// NumericPredictionPage: 온도·배터리 수치 예측과 시계열 탐색, 상세 평가는 접어서 제공.
import { useEffect, useRef, useState } from 'react';
import './NumericPredictionPage.css';
import type { NumericPreset } from '../NumericDashboardPage/NumericDashboardPage';
import NumericAssessmentReason, { assessmentLabel } from '../../components/NumericAssessmentReason/NumericAssessmentReason';
import SelectMenu from '../../components/SelectMenu/SelectMenu';
import NumericRangeIndicator from '../../components/NumericRangeIndicator/NumericRangeIndicator';
import { MotionSvg, ReplaySpeed, ReplayValue, replayMotionMs, useReplayCache } from '../../components/Replay/Replay';

type Metric = { samples: number; selected_rmse: number | null; persistence_rmse: number | null };
type Stream = { id: string; factory: string; factory_name: string; device: string; device_name: string;
  field: string; label: string; kind: string; unit: string; status: string; reason?: string;
  selected?: string; coverage: number; observed_bins: number; total_bins: number; battery_zero_minutes: number;
  metrics?: { selection: Metric; calibration: Metric; evaluation: Metric }; alert_bins?: number; scored_bins?: number };
type Meta = { streams: Stream[]; default_stream: string; evaluation_days: string[]; source_run: string;
  devices: number; channels: number; ready_channels: number; limitations: string[]; version: string };
type Point = { index: number; seconds: number; time: string; value: number | null; score: number | null;
  alert: boolean; lower: number | null; upper: number | null };
type Future = { seconds: number; time: string; value: number; lower: number; upper: number; error_lower: number; error_upper: number;
  acceptable_lower: number; acceptable_upper: number; tolerance: number; direction: 'low' | 'high' | 'within'; outside: boolean; sustained: boolean };
type Forecast = { available: boolean; reason?: string; points: Future[]; issued_at?: string;
  projected_minutes?: number | null; outside_now?: boolean };

async function get<T>(path: string, signal: AbortSignal): Promise<T> {
  const r = await fetch(path, { signal });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || `불러오지 못했습니다 (${r.status}).`);
  }
  return r.json();
}
const number = (n: number | null | undefined, battery = false) => n == null ? '-' : n.toFixed(battery ? 3 : 1);
const clock = (t: number) => `${Math.floor(t % 86400 / 3600).toString().padStart(2, '0')}:${Math.floor(t % 3600 / 60).toString().padStart(2, '0')}`;

function SensorChart({ points, future, at, unit, scoreMode, motionKey, duration, animate }: {
  points: Point[]; future: Future[]; at: number; unit: string; scoreMode: boolean;
  motionKey: string; duration: number; animate: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(900);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(240, Math.floor(entry.contentRect.width))));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  const compact = width < 600;
  const motion = { motionKey: `${motionKey}/${scoreMode}/${width}`, duration, animate };
  const history = points.filter(p => p.seconds >= at - 10800 && p.seconds <= at);
  const observed = history.map(p => ({ seconds: p.seconds, value: scoreMode ? p.score : p.value }));
  const projected = !scoreMode && future.length ? [observed[observed.length - 1], ...future] : [];
  const range = !scoreMode ? [...history, ...future].filter(p => p.lower != null && p.upper != null) : [];
  const values = [...observed, ...projected].map(p => p.value).filter((v): v is number => v != null);
  const all = [...values, ...range.flatMap(p => [p.lower!, p.upper!]), ...(scoreMode ? [0, 1] : [])];
  const min = all.length ? Math.min(...all) : 0;
  const max = all.length ? Math.max(...all) : 1;
  const pad = Math.max((max - min) * .12, unit === 'V' ? .01 : 1);
  const lo = scoreMode ? 0 : min - pad, hi = max + pad;
  const left = 68, right = width - 22;
  const x = (t: number) => left + (t - (at - 10800)) / 12600 * (right - left);
  const y = (v: number) => 218 - (v - lo) / (hi - lo) * 180;
  const path = (list: { seconds: number; value: number | null }[]) => list.map((p, i) => p.value == null ? '' :
    `${!i || list[i - 1].value == null || p.seconds - list[i - 1].seconds > 300 ? 'M' : 'L'}${x(p.seconds)},${y(p.value)}`).join(' ');
  const ticks = compact ? [at - 10800, at - 5400, at + 1800] : [at - 10800, at - 7200, at - 3600, at, at + 1800];
  return <div className="numeric-chart" ref={ref}>
    <svg viewBox={`0 0 ${width} 260`} role="img" aria-label={scoreMode ? '수치 변화 점수 그래프' : '수치 관측과 30분 예측 그래프'}>
      <title>{scoreMode ? '과거 예측 오차의 누적 변화' : `과거 3시간 관측과 향후 30분 예측 (${unit})`}</title>
      {[0, .5, 1].map(f => <g key={f}>
        <MotionSvg as="line" {...motion} className="numeric-grid" x1={left} x2={right} y1={y(lo + f * (hi - lo))} y2={y(lo + f * (hi - lo))} />
        <MotionSvg as="text" {...motion} x={left - 8} y={y(lo + f * (hi - lo)) + 5} textAnchor="end">{(lo + f * (hi - lo)).toFixed(unit === 'V' && !scoreMode ? 2 : 1)}</MotionSvg>
      </g>)}
      {range.length > 1 && <MotionSvg as="polygon" {...motion} className="numeric-band" points={[...range.map(p => `${x(p.seconds)},${y(p.upper!)}`),
        ...[...range].reverse().map(p => `${x(p.seconds)},${y(p.lower!)}`)].join(' ')} />}
      {scoreMode && <MotionSvg as="line" {...motion} className="numeric-threshold" x1={left} x2={right} y1={y(1)} y2={y(1)} />}
      <MotionSvg as="line" {...motion} className="numeric-now" x1={x(at)} x2={x(at)} y1="38" y2="218" />
      <MotionSvg as="path" {...motion} className="numeric-observed" d={path(observed)} />
      <MotionSvg as="path" {...motion} className="numeric-future" d={path(projected)} />
      {ticks.map((t, i) => <text key={i} x={x(t)} y="246" textAnchor={i === 0 ? 'start' : i === ticks.length - 1 ? 'end' : 'middle'}>{t > at ? '+30분' : clock(t)}</text>)}
    </svg>
  </div>;
}

export default function NumericPredictionPage({ active, preset, onDashboard }: {
  active: boolean; preset?: NumericPreset | null; onDashboard?: () => void;
}) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [streamId, setStreamId] = useState('');
  const [day, setDay] = useState('');
  const [series, setSeries] = useState<{ key: string; points: Point[] } | null>(null);
  const [cursor, setCursor] = useState(0);
  const [result, setResult] = useState<{ key: string; seriesKey: string; cursor: number; forecast: Forecast } | null>(null);
  const [error, setError] = useState('');
  const [forecastError, setForecastError] = useState('');
  const [retry, setRetry] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [motionEpoch, setMotionEpoch] = useState(0);
  const [scoreMode, setScoreMode] = useState(false);
  const seriesKey = `${streamId}/${day}`;
  const points = series?.key === seriesKey ? series.points : [];
  const requestedPoint = points[cursor];
  const requestKey = `${seriesKey}/${requestedPoint?.index}`;
  const displayCursor = result?.seriesKey === seriesKey ? result.cursor : cursor;
  const point = points[displayCursor];
  const forecast = result?.seriesKey === seriesKey ? result.forecast : null;
  const stream = meta?.streams.find(s => s.id === streamId);
  const interval = 600 / rate;
  const duration = replayMotionMs(interval);
  const motionKey = `${seriesKey}/${motionEpoch}`;
  const cache = useReplayCache<Forecast>(`${seriesKey}/${retry}`, (i, signal) =>
    get<Forecast>(`/api/numeric-prediction/streams/${streamId}/forecast?index=${points[i].index}`, signal));

  useEffect(() => {
    if (preset) { setStreamId(preset.streamId); setDay(preset.day); }
  }, [preset]);

  useEffect(() => {
    if (!active) { setPlaying(false); return; }
    const ctl = new AbortController();
    setError('');
    get<Meta>('/api/numeric-prediction/meta', ctl.signal).then(m => {
      setMeta(m); setStreamId(old => old || m.default_stream); setDay(old => old || m.evaluation_days[m.evaluation_days.length - 1] || '');
    }).catch(e => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [active, retry]);

  useEffect(() => {
    if (!active || !streamId || !day) return;
    const ctl = new AbortController();
    setError(''); setPlaying(false); setSeries(null); setResult(null);
    get<{ points: Point[] }>(`/api/numeric-prediction/streams/${streamId}/series?day=${day}`, ctl.signal).then(r => {
      const wanted = preset?.streamId === streamId && preset.day === day ? r.points.findIndex(p => p.index === preset.index) : -1;
      setCursor(wanted >= 0 ? wanted : r.points.length - 1); setSeries({ key: seriesKey, points: r.points });
    }).catch(e => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [active, streamId, day, retry, preset]);

  useEffect(() => {
    if (!active || !requestedPoint) return;
    const ctl = new AbortController();
    setForecastError('');
    cache.read(cursor)
      .then(f => { if (!ctl.signal.aborted) setResult({ key: requestKey, seriesKey, cursor, forecast: f }); })
      .catch(e => { if (!ctl.signal.aborted) { setForecastError(e.message); setPlaying(false); } });
    return () => ctl.abort();
  }, [active, requestKey, retry, cache]);

  useEffect(() => {
    if (!active || !playing || result?.key !== requestKey) return;
    for (const i of [cursor + 1, cursor + 2]) if (i < points.length) void cache.read(i).catch(() => {});
  }, [active, playing, result?.key, requestKey, cursor, points.length, cache]);

  useEffect(() => {
    if (!active || !playing || result?.key !== requestKey) return;
    const timer = window.setTimeout(() => setCursor(i => Math.min(i + 1, points.length - 1)), interval);
    return () => window.clearTimeout(timer);
  }, [active, playing, points.length, result, requestKey, interval]);
  useEffect(() => { if (cursor >= points.length - 1) setPlaying(false); }, [cursor, points.length]);

  const choose = (list: Stream[]) => {
    const target = list.find(s => s.field === stream?.field && s.status === 'ready') || list.find(s => s.status === 'ready') || list[0];
    if (target) { setStreamId(target.id); setPlaying(false); }
  };
  const factories = [...new Map(meta?.streams.map(s => [s.factory, s.factory_name])).entries()];
  const devices = [...new Map(meta?.streams.filter(s => s.factory === stream?.factory).map(s => [s.device, s.device_name])).entries()];
  const channels = meta?.streams.filter(s => s.factory === stream?.factory && s.device === stream?.device) || [];
  const battery = stream?.kind === 'battery';
  const projected = forecast?.available ? forecast.points[5].value : null;
  const target = forecast?.available ? forecast.points[5] : null;
  const outlook = !forecast ? '예측 중' : !forecast.available ? '예측 보류'
    : `30분 뒤 ${assessmentLabel(target, point?.value)}`;
  const episodes = points.filter((p, i) => i <= displayCursor && p.alert && (!i || !points[i - 1].alert));
  const move = (i: number) => { setPlaying(false); setMotionEpoch(n => n + 1); setCursor(i); };
  const togglePlayback = () => {
    if (playing) { setPlaying(false); setCursor(displayCursor); return; }
    if (cursor === points.length - 1) { setCursor(0); setMotionEpoch(n => n + 1); }
    setPlaying(true);
  };

  return <section className="numeric-page"><div className="numeric-inner">
    <header className="numeric-heading"><div><h1>수치 이상 예측</h1></div><span>{meta?.evaluation_days.join(' · ')}</span></header>
    <nav className="numeric-view-nav" aria-label="수치 예측 화면"><button onClick={onDashboard}>전체 대시보드</button><button aria-current="page">개별 예측</button></nav>
    {error && <div role="alert" className="numeric-error">{error} <button onClick={() => setRetry(n => n + 1)}>다시 불러오기</button></div>}
    {!meta && !error && <p role="status">모델 정보를 불러오는 중입니다.</p>}
    {meta && stream && <>
      <div className="numeric-filters">
        <label>현장<SelectMenu label="현장" value={stream.factory} onChange={value => choose(meta.streams.filter(s => s.factory === value))} options={factories.map(([value, label]) => ({ value, label }))} /></label>
        <label>장비<SelectMenu label="장비" value={stream.device} onChange={value => choose(meta.streams.filter(s => s.factory === stream.factory && s.device === value))} options={devices.map(([value, label]) => ({ value, label }))} /></label>
        <label>항목<SelectMenu label="항목" value={streamId} onChange={setStreamId} options={channels.map(s => ({ value: s.id, label: s.label + (s.status !== 'ready' ? ' · 자료 부족' : '') }))} /></label>
      </div>
      {!point && !error && <p role="status">기록을 불러오는 중입니다.</p>}
      {point && <>
        <div className="numeric-toolbar"><label>조회일<SelectMenu label="조회일" value={day} onChange={setDay} options={meta.evaluation_days.map(value => ({ value, label: value }))} /></label>
          <a href={`/api/numeric-prediction/streams/${streamId}/export?day=${day}`} download>CSV 저장</a></div>
        <div className="numeric-reading">
          <div className="numeric-asof"><span>{stream.label}</span><time>{point.time.slice(5, 16).replace('-', '.')}</time></div>
          <div className="numeric-values"><div><span>현재</span><strong><ReplayValue text={number(point.value, battery)} duration={duration} animate={playing} /><small>{stream.unit}</small></strong></div>
            <svg viewBox="0 0 32 20" aria-hidden="true"><path d="M2 10h26m-7-7 7 7-7 7" /></svg>
            <div><span>30분 뒤 예측</span><strong className={`numeric-value-future${target?.outside ? ' numeric-deviation' : ''}`}><ReplayValue text={number(projected, battery)} duration={duration} animate={playing} /><small>{stream.unit}</small></strong></div></div>
          <div className="numeric-outlook"><strong className={target?.outside ? 'flagged' : ''}>{outlook}</strong><span>{point.alert ? '현재 지속 변화 감지' : point.score != null ? `현재 변화 점수 ${point.score.toFixed(2)}` : '변화 점수 누적 중'}</span></div>
          <NumericAssessmentReason assessment={target} current={point.value} predicted={projected} minutes={30} unit={stream.unit} detailed persistence={stream.selected === 'persistence'} />
          {target && <div className="numeric-range-explanation">
            <div className="numeric-range-heading"><strong>허용 범위와 현재·예측값</strong>
              <span className="numeric-range-legend"><span className="current">현재</span><span className="predicted">30분 뒤</span><span className="allowed">허용 범위</span></span>
            </div>
            <NumericRangeIndicator current={point.value} predicted={projected} lower={target.acceptable_lower} upper={target.acceptable_upper} outside={target.outside} unit={stream.unit}
              motionKey={motionKey} duration={duration} animate={playing} />
          </div>}
          {forecast && !forecast.available && <p role="status">{forecast.reason}</p>}
          {forecastError && <p role="alert">{forecastError} <button onClick={() => setRetry(n => n + 1)}>다시 불러오기</button></p>}
        </div>
        <section className="numeric-plot"><div className="numeric-chart-head"><div role="group" aria-label="그래프 선택">
          <button aria-pressed={!scoreMode} onClick={() => setScoreMode(false)}>수치 예측</button><button aria-pressed={scoreMode} onClick={() => setScoreMode(true)}>변화 점수</button></div>
          <div className="numeric-legend"><span>관측</span><span className="future">{scoreMode ? '기준 1' : '예측'}</span>{!scoreMode && <span className="band">학습 범위</span>}</div></div>
          <SensorChart points={points} future={forecast?.available ? forecast.points : []} at={point.seconds} unit={stream.unit} scoreMode={scoreMode}
            motionKey={motionKey} duration={duration} animate={playing} />
          <p className="numeric-chart-note">{scoreMode ? '기준 1을 3구간 연속 초과하면 지속 변화 표시' : `5분 평균 · ${stream.unit} · 음영은 학습 범위 · 판정은 별도 허용 오차 반영`}</p>
        </section>
        <div className="numeric-controls"><button onClick={() => move(Math.max(0, cursor - 1))} disabled={cursor === 0} aria-label="이전 시점">이전</button>
          <button className="numeric-play" onClick={togglePlayback}>{playing ? '정지' : '재생'}</button>
          <button onClick={() => move(Math.min(points.length - 1, cursor + 1))} disabled={cursor === points.length - 1} aria-label="다음 시점">다음</button>
          <ReplaySpeed value={rate} onChange={setRate} />
          <input type="range" aria-label="예측 기준 시각" min="0" max={points.length - 1} value={displayCursor} aria-valuetext={point.time} onChange={e => move(Number(e.target.value))} />
          <button onClick={() => move(points.length - 1)}>마지막</button></div>
        <details className="numeric-fold"><summary>감지 이력 <span>{episodes.length}</span></summary>
          {episodes.length ? <ul className="numeric-events">{episodes.map(p => <li key={p.index}><button onClick={() => move(points.indexOf(p))}>{p.time.slice(11, 16)}</button><span>지속 변화</span><strong>{p.score?.toFixed(2)}</strong></li>)}</ul> : <p>이 시각까지 감지 이력이 없습니다.</p>}</details>
        <details className="numeric-fold numeric-detail"><summary>모델 정보·평가</summary><div className="numeric-detail-body">
          <p>{stream.device_name} · {stream.device} · {stream.label}</p>
          {stream.metrics ? <><p>선택된 예측: <strong>{stream.selected === 'ridge' ? 'Ridge 시계열 모델' : '현재값 유지'}</strong>. 선택 구간의 오차로 결정했으며 평가 결과는 선택에 사용하지 않았습니다.</p>
            <div className="numeric-table-wrap"><table><thead><tr><th>구간</th><th>건수</th><th>선택 예측</th><th>현재값 유지</th></tr></thead><tbody>{(['selection', 'calibration', 'evaluation'] as const).map(k => <tr key={k}><th>{{ selection: '선택', calibration: '보정', evaluation: '평가' }[k]}</th><td>{stream.metrics![k].samples}</td><td>{number(stream.metrics![k].selected_rmse, battery)}</td><td>{number(stream.metrics![k].persistence_rmse, battery)}</td></tr>)}</tbody></table></div>
            <p>30분 예측 RMSE ({stream.unit}) · 낮을수록 오차가 작습니다.</p>
            <p>{stream.metrics.evaluation.samples === 0 ? '평가 가능한 연속 관측이 없습니다.' : (stream.metrics.evaluation.selected_rmse ?? 0) < (stream.metrics.evaluation.persistence_rmse ?? 0) ? '이 항목의 평가 구간에서는 선택 모델의 오차가 더 작았습니다.' : stream.selected === 'persistence' ? '선택 구간에서 현재값 유지가 유리해 이 방법을 사용합니다.' : '이 항목의 평가 구간에서는 현재값 유지의 오차가 더 작았습니다.'}</p></> : <p>{stream.reason}</p>}
          <p>학습 10/01~08 · 선택 10/09~10 · 보정 10/11~12 · 평가 10/13~14</p>
          <p>관측 {stream.observed_bins.toLocaleString()} / {stream.total_bins.toLocaleString()}구간 · 배터리 0값 제외 {stream.battery_zero_minutes}분</p>
          <p>현재 변화는 30분 전 예측의 오차를 누적합니다. 온도의 허용 여유는 보정 예측 오차의 90백분위, 최소2℃, 해당 시간대 학습 범위 폭의50% 중 큰 값입니다. 이 여유를 학습 하한·상한 양쪽으로 더해 판단하며, 같은 방향으로 3구간 연속 이탈하면 지속 전망을 표시합니다. 전압은 보정 오차와 최소0.02V 중 큰 여유를 사용합니다. 예측 오차 범위는 API에 별도 제공하는 경험적 범위입니다.</p>
          <ul>{meta.limitations.map(t => <li key={t}>{t}</li>)}</ul>
          <p>5분 중 유효 관측이 3분 미만이면 결측 처리합니다. 미설치·전체 미수신 채널과 상태 플래그는 수치 예측 대상에서 제외합니다.</p>
          <p>{meta.devices}대 · {meta.ready_channels}/{meta.channels}항목 학습 완료 · {meta.version}</p>
        </div></details>
      </>}
    </>}
  </div></section>;
}
