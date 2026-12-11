// PredictionPage: 실제 열화상 기록의 재생, 영상 예측, 변화 점수와 검증 결과.
import { useEffect, useState } from 'react';
import './PredictionPage.css';
import SelectMenu from '../../components/SelectMenu/SelectMenu';
import { MotionSvg, ReplayFrame, ReplaySpeed, ReplayValue, replayMotionMs, useReplayCache } from '../../components/Replay/Replay';

type Point = { index: number; time: string; seconds: number; frame_time: string; frames: number;
  brightness: number; score: number | null; residual: number | null; alert: boolean; phase: string };
type Metrics = { samples: number; ridge_rmse: number; persistence_rmse: number };
type Camera = { id: string; name: string; raw_frames: number; bins: number; missing_bins: number;
  start: string; end: string; train_windows: number; first_alert: string | null; alert_episodes: number;
  alert_bins: number; scored_bins: number; metrics: { calibration: Metrics; evaluation: Metrics } };
type Meta = { version: string; date: string; train_end: string; calibration_start: string; calibration_end: string; evaluation_start: string; cameras: Camera[]; limitations: string[];
  events: { time: string; seconds: number; label: string }[] };
type Forecast = { available: boolean; reason?: string; band_label?: string;
  projected_change_seconds?: number | null; current_reference_ratio?: number;
  points: { time: string; seconds: number; brightness: number; lower: number; upper: number; reference_ratio: number }[] };
type XY = { seconds: number; value: number | null };

async function get<T>(url: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `자료를 불러오지 못했습니다 (${response.status}).`);
  }
  return response.json();
}
const clock = (s: number) => `${Math.floor(s / 3600).toString().padStart(2, '0')}:${Math.floor(s % 3600 / 60).toString().padStart(2, '0')}:${Math.floor(s % 60).toString().padStart(2, '0')}`;
const num = (n: number | null, digits = 2) => n === null ? '준비 중' : n.toFixed(digits);
function preloadFrame(url: string, signal: AbortSignal): Promise<boolean> {
  return new Promise(resolve => {
    if (signal.aborted) { resolve(false); return; }
    const img = new Image();
    let finished = false;
    const finish = (ok: boolean) => { if (finished) return; finished = true; img.onload = null; img.onerror = null; signal.removeEventListener('abort', abort); resolve(ok); };
    const abort = () => { finish(false); img.src = ''; };
    img.onload = () => { img.decode().then(() => finish(true), () => finish(false)); };
    img.onerror = () => finish(false);
    signal.addEventListener('abort', abort, { once: true });
    img.src = url;
  });
}

function Chart({ title, data, future = [], band = [], at, threshold, events, fixedMax, motionKey, duration, animate }: {
  title: string; data: XY[]; future?: XY[]; band?: Forecast['points']; at: number;
  threshold?: number; events: Meta['events']; fixedMax?: number;
  motionKey: string; duration: number; animate: boolean;
}) {
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 720px)').matches);
  useEffect(() => {
    const media = window.matchMedia('(max-width: 720px)');
    const update = () => setCompact(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  const width = compact ? 360 : 900;
  const motion = { motionKey: `${motionKey}/${title}/${width}`, duration, animate };
  const left = compact ? 42 : 58;
  const right = compact ? 342 : 858;
  const minX = at - 300, maxX = at + 35;
  const values = [...data, ...future].map(p => p.value ?? 0);
  const maxY = fixedMax ?? Math.max(1.5, ...values) * 1.15;
  const x = (t: number) => left + (t - minX) / (maxX - minX) * (right - left);
  const y = (v: number) => 210 - v / maxY * 170;
  const path = (points: XY[]) => points.map((p, i) => p.value === null ? '' :
    `${i === 0 || points[i - 1].value === null || p.seconds - points[i - 1].seconds > 5 ? 'M' : 'L'}${x(p.seconds)},${y(p.value)}`).join(' ');
  return <div className={compact ? 'prediction-chart compact' : 'prediction-chart'}>
    <svg viewBox={`0 0 ${width} 260`} role="img" aria-label={title}>
      <title>{title}</title>
      {[0, .5, 1].map(f => <g key={f}>
        <MotionSvg as="line" {...motion} className="chart-grid" x1={left} x2={right} y1={y(f * maxY)} y2={y(f * maxY)} />
        <MotionSvg as="text" {...motion} x={left - 10} y={y(f * maxY) + 5} textAnchor="end">{(f * maxY).toFixed(fixedMax ? 0 : 1)}</MotionSvg>
      </g>)}
      {(compact ? [minX, at - 150, at + 30] : [minX, at - 150, at, at + 30]).map((t, i) => <text key={i} x={x(t)} y="240" textAnchor={compact && t === minX ? 'start' : compact && t > at ? 'end' : 'middle'}>{t > at ? '+30초' : clock(t)}</text>)}
      {threshold !== undefined && <MotionSvg as="line" {...motion} className="chart-limit" x1={left} x2={right} y1={y(threshold)} y2={y(threshold)} />}
      {events.filter(e => e.seconds >= minX && e.seconds <= maxX).map(e => <g key={e.time}>
        <MotionSvg as="line" {...motion} className="chart-event" x1={x(e.seconds)} x2={x(e.seconds)} y1="40" y2="210" />
        {!compact && <MotionSvg as="text" {...motion} x={x(e.seconds) + (x(e.seconds) < 250 ? 5 : -5)} y="22" textAnchor={x(e.seconds) < 250 ? 'start' : 'end'}>{e.label.replace('영상 표기 ', '')}</MotionSvg>}
      </g>)}
      {band.length > 0 && <MotionSvg as="polygon" {...motion} className="chart-band" points={[...band.map(p => `${x(p.seconds)},${y(p.upper)}`),
        ...[...band].reverse().map(p => `${x(p.seconds)},${y(p.lower)}`)].join(' ')} />}
      <MotionSvg as="line" {...motion} className="chart-cursor" x1={x(at)} x2={x(at)} y1="40" y2="210" />
      <MotionSvg as="path" {...motion} className="chart-observed" d={path(data)} />
      <MotionSvg as="path" {...motion} className="chart-forecast" d={path(future)} />
    </svg>
  </div>;
}

export default function PredictionPage({ active }: { active: boolean }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [cameraId, setCameraId] = useState('');
  const [points, setPoints] = useState<Point[]>([]);
  const [index, setIndex] = useState(0);
  const [frame, setFrame] = useState<{ cameraId: string; index: number; forecast: Forecast; imageReady: boolean } | null>(null);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [motionEpoch, setMotionEpoch] = useState(0);
  const [error, setError] = useState('');
  const [forecastError, setForecastError] = useState('');
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [chartView, setChartView] = useState<'forecast' | 'score'>('forecast');
  const interval = 500 / rate;
  const duration = replayMotionMs(interval);
  const motion = { motionKey: `${cameraId}/${motionEpoch}`, duration, animate: playing };
  const cache = useReplayCache<{ forecast: Forecast; imageReady: boolean }>(`${cameraId}/${retry}`, async (i, signal) => {
    const [forecast, imageReady] = await Promise.all([
      get<Forecast>(`/api/prediction/cameras/${cameraId}/forecast?index=${i}`, signal),
      preloadFrame(`/api/prediction/cameras/${cameraId}/frames/${i}`, signal),
    ]);
    if (!imageReady) throw new Error('영상을 불러오지 못했습니다. 다시 불러오기를 눌러 주세요.');
    return { forecast, imageReady };
  });

  useEffect(() => {
    if (!active) { setPlaying(false); return; }
    const ctl = new AbortController();
    setError('');
    get<Meta>('/api/prediction/meta', ctl.signal).then(m => {
      setMeta(m); setCameraId(old => old || m.cameras[m.cameras.length - 1]?.id || '');
    }).catch(e => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [active, retry]);

  useEffect(() => {
    if (!active || !cameraId) return;
    const ctl = new AbortController();
    setPlaying(false); setLoading(true); setPoints([]); setFrame(null); setError('');
    get<{ points: Point[] }>(`/api/prediction/cameras/${cameraId}/series`, ctl.signal).then(r => {
      setPoints(r.points);
      const initial = r.points.findIndex(p => p.phase === 'evaluation');
      setIndex(Math.max(0, initial));
    }).catch(e => { if (!ctl.signal.aborted) setError(e.message); })
      .finally(() => { if (!ctl.signal.aborted) setLoading(false); });
    return () => ctl.abort();
  }, [active, cameraId, retry]);

  useEffect(() => {
    if (!active || !cameraId || !points.length) return;
    const ctl = new AbortController();
    setForecastError('');
    cache.read(index).then(({ forecast, imageReady }) => { if (!ctl.signal.aborted) {
      setFrame({ cameraId, index, forecast, imageReady });
      if (!imageReady) setPlaying(false);
    } }).catch(e => { if (!ctl.signal.aborted) { setForecastError(e.message); setPlaying(false); } });
    return () => ctl.abort();
  }, [active, cameraId, index, points, retry, cache]);

  useEffect(() => {
    if (!playing || !active || frame?.cameraId !== cameraId || frame.index !== index) return;
    for (const i of [index + 1, index + 2]) if (i < points.length) void cache.read(i).catch(() => {});
  }, [playing, active, frame, cameraId, index, points.length, cache]);

  useEffect(() => {
    if (!playing || !active || frame?.cameraId !== cameraId || frame.index !== index) return;
    const timer = window.setTimeout(() => setIndex(i => Math.min(i + 1, points.length - 1)), interval);
    return () => window.clearTimeout(timer);
  }, [playing, active, points.length, frame, cameraId, index, interval]);
  useEffect(() => { if (index >= points.length - 1) setPlaying(false); }, [index, points.length]);

  const camera = meta?.cameras.find(c => c.id === cameraId);
  const displayEvents = meta?.events ?? [];
  const displayIndex = frame?.cameraId === cameraId ? frame.index : index;
  const forecast = frame?.cameraId === cameraId ? frame.forecast : null;
  const point = points[displayIndex];
  const minIndex = Math.max(0, points.findIndex(p => p.phase === 'evaluation'));
  const jump = (seconds: number) => {
    const found = points.findIndex(p => p.seconds >= seconds);
    if (found >= 0) { setPlaying(false); setMotionEpoch(n => n + 1); setIndex(found); }
  };
  const visible = point ? points.filter(p => p.seconds >= point.seconds - 300 && p.seconds <= point.seconds) : [];
  const episodes = points.filter((p, i) => p.alert && i <= displayIndex && (i === 0 || !points[i - 1].alert));
  const move = (i: number) => { setPlaying(false); setMotionEpoch(n => n + 1); setIndex(i); };
  const togglePlayback = () => {
    if (playing) { setPlaying(false); setIndex(displayIndex); return; }
    if (index === points.length - 1) { setIndex(minIndex); setMotionEpoch(n => n + 1); }
    setPlaying(true);
  };

  return <section className="prediction-page">
    <div className="prediction-inner">
      <header className="prediction-heading">
        <div><h1>이상 예측</h1></div>
        <span className="prediction-date">{meta ? meta.date + ' · 기록 재생' : '기록 재생'}</span>
      </header>
      {error && <div role="alert" className="prediction-error">{error} <button onClick={() => setRetry(v => v + 1)}>다시 불러오기</button></div>}
      {!meta && !error && <p role="status">불러오는 중입니다.</p>}
      {meta && <>
        <div className="prediction-toolbar">
          <label><span className="prediction-sr-only">카메라</span><SelectMenu label="카메라" value={cameraId} onChange={setCameraId} options={meta.cameras.map(c => ({ value: c.id, label: c.name }))} /></label>
          <a href={'/api/prediction/cameras/' + cameraId + '/export'} download aria-label="전체 분석 CSV 다운로드">
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 3v9m-4-4 4 4 4-4M4 13v4h12v-4" /></svg>CSV 저장
          </a>
        </div>
        {loading && <p role="status">영상을 불러오는 중입니다.</p>}
        {point && camera && <>
          <div className="prediction-player">
            <div className="prediction-frame">
              {frame?.cameraId !== cameraId ? <p role="status">이미지를 불러오는 중입니다.</p> : !frame.imageReady ? <p role="alert">이미지를 불러오지 못했습니다.</p> :
                <ReplayFrame key={cameraId} src={'/api/prediction/cameras/' + cameraId + '/frames/' + displayIndex}
                  duration={duration} animate={playing} alt={camera.name + ', ' + point.frame_time + '의 원본 열화상'} />}
              <p>열화상 <time>{point.frame_time.slice(11)}</time></p>
            </div>
            <div className="prediction-reading">
              <div className="prediction-status-head"><span>현재 상태</span><time className="prediction-asof">{point.time.slice(11)}</time></div>
              <h2 className={point.alert ? 'prediction-state flagged' : 'prediction-state'}>
                {point.score === null ? '분석 중' : point.alert ? '지속 변화 감지' : point.score > 1 ? '이상 징후 확인 중' : '이상 징후 없음'}
              </h2>
              <div className="prediction-score"><span>변화 점수</span><strong><ReplayValue text={num(point.score)} duration={duration} animate={playing} /></strong><span>기준 1.00</span></div>
              <div className="prediction-outlook">
                <span>앞으로 30초</span>
                <strong>{!forecast ? '예측 중' : !forecast.available ? '분석 중'
                  : forecast.projected_change_seconds == null ? '이상 징후 예상 없음'
                  : '이상 징후 예상'}</strong>
              </div>
              {forecast && !forecast.available && <p role="status">{forecast.reason}</p>}
              {forecastError && <p role="alert">{forecastError} <button onClick={() => setRetry(v => v + 1)}>다시 불러오기</button></p>}
            </div>
          </div>
          <div className="prediction-controls">
            <button className="prediction-step" aria-label="이전 관측" title="이전 관측" onClick={() => move(Math.max(minIndex, index - 1))} disabled={index === minIndex}>
              <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 4v12m10-12-8 6 8 6z" /></svg>
            </button>
            <button className="prediction-play" aria-label={playing ? '일시 정지' : '재생'} onClick={togglePlayback}>
              <svg viewBox="0 0 20 20" aria-hidden="true">{playing ? <path d="M7 4v12m6-12v12" /> : <path d="m6 4 10 6-10 6z" />}</svg>{playing ? '정지' : '재생'}
            </button>
            <button className="prediction-step" aria-label="다음 관측" title="다음 관측" onClick={() => move(Math.min(points.length - 1, index + 1))} disabled={index === points.length - 1}>
              <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M15 4v12M5 4l8 6-8 6z" /></svg>
            </button>
            <ReplaySpeed value={rate} onChange={setRate} />
            <label className="prediction-slider"><span className="prediction-sr-only">기준 시각</span>
              <input type="range" min={minIndex} max={points.length - 1} value={displayIndex} onChange={e => move(Number(e.target.value))} aria-label="분석 기준 시각" aria-valuetext={point.time} />
            </label>
            <time className="prediction-playtime">{point.time.slice(11)}</time>
          </div>
          {displayEvents.length > 0 && <div className="prediction-jumps"><span>영상 속 사건</span>
            {displayEvents.map(e => <button key={e.time} aria-label={e.label + ' ' + e.time} onClick={() => jump(e.seconds)}>{e.label} <time>{e.time}</time></button>)}
          </div>}
          <section className="prediction-section prediction-plot">
            <div className="prediction-section-head">
              <div className="prediction-chart-tabs" role="group" aria-label="그래프 선택">
                <button aria-pressed={chartView === 'forecast'} onClick={() => setChartView('forecast')}>영상 밝기 예측</button>
                <button aria-pressed={chartView === 'score'} onClick={() => setChartView('score')}>변화 점수</button>
              </div>
              <div className="prediction-legend"><span className="legend-observed">측정값</span><span className="legend-forecast">{chartView === 'forecast' ? '예측값' : '기준 1'}</span></div>
            </div>
            {chartView === 'forecast' ? <>
              <Chart {...motion} title="과거 5분 영상 밝기와 향후 30초 예측" data={visible.map(p => ({ seconds: p.seconds, value: p.brightness }))}
                future={forecast?.available ? [{ seconds: point.seconds, value: point.brightness }, ...forecast.points.map(p => ({ seconds: p.seconds, value: p.brightness }))] : []}
                band={forecast?.available ? forecast.points : []} at={point.seconds} events={displayEvents} fixedMax={255} />
              <p className="prediction-chart-note">밝기 0~255 · 색칠된 영역: 예측 오차 범위</p>
            </> : <>
              <Chart {...motion} title="과거 5분의 누적 변화 점수와 기준 1" data={visible.map(p => ({ seconds: p.seconds, value: p.score }))} at={point.seconds} events={displayEvents} threshold={1} />
              <p className="prediction-chart-note">5초마다 계산한 점수가 3번 연속 1을 넘으면 이상 징후 표시</p>
            </>}
          </section>
          <details className="prediction-fold">
            <summary><span>감지 이력 <span className="prediction-count">{episodes.length}</span></span><span className="prediction-fold-sign" aria-hidden="true" /></summary>
            {episodes.length ? <ul className="prediction-events">{episodes.map(p => <li key={p.index}>
              <button onClick={() => move(p.index)}>{p.time.slice(11)}</button><span>이상 징후 관측</span><strong>{num(p.score)}</strong>
            </li>)}</ul> : <p>이 시각까지 감지 이력이 없습니다.</p>}
          </details>
          <details className="prediction-fold prediction-detail">
            <summary><span>예측 방법과 성능</span><span className="prediction-fold-sign" aria-hidden="true" /></summary>
            <div className="prediction-detail-body">
              <h3>예측 오차 비교</h3>
              <p>30초 예측 RMSE · 낮을수록 오차가 작습니다.</p>
              <div className="prediction-table-wrap"><table><thead><tr><th>구간</th><th>건수</th><th>Ridge</th><th>현재값 유지</th></tr></thead>
                <tbody>{(['calibration', 'evaluation'] as const).map(key => <tr key={key}>
                  <th>{key === 'calibration' ? '보정' : '평가'}</th><td>{camera.metrics[key].samples}</td>
                  <td>{num(camera.metrics[key].ridge_rmse)}</td><td>{num(camera.metrics[key].persistence_rmse)}</td>
                </tr>)}</tbody></table></div>
              <p className="prediction-result">{camera.metrics.evaluation.ridge_rmse > camera.metrics.evaluation.persistence_rmse
                ? '평가 구간에서 현재값 유지의 오차가 더 작았습니다. 모델의 예측 우위는 확인되지 않았습니다.'
                : '이 평가 구간에서는 모델의 오차가 더 작았습니다. 다른 환경의 검증은 필요합니다.'}</p>
              <h3>분석 기준</h3>
              <ul><li>영상 특징 36개로 5~30초 뒤를 예측합니다. 밝기는 온도가 아닙니다.</li>
                <li>변화 점수는 실제 영상과 예측의 차이를 누적한 값입니다. 앞으로 30초는 영상 특징이 기준 범위를 계속 벗어날지 보여줍니다.</li>
                <li>음영은 보정 절대오차의 90백분위이며 미래 포함률을 보장하지 않습니다.</li></ul>
              <p>학습 ~{meta.train_end} · 보정 {meta.calibration_start}~{meta.calibration_end} · 평가 {meta.evaluation_start} 이후</p>
              <p>{camera.raw_frames.toLocaleString()}프레임 · 빈 구간 {camera.missing_bins}개 · {meta.version}</p>
              <ul>{meta.limitations.map(s => <li key={s}>{s}</li>)}</ul>
            </div>
          </details>
        </>}
      </>}
    </div>
  </section>;
}
