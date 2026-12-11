// NumericDashboardPage: 현황 필터와 온도·허용 범위 비교를 한 목록으로 제공.
import { useEffect, useMemo, useState } from 'react';
import './NumericDashboardPage.css';
import NumericForecastMap from '../../components/NumericForecastMap/NumericForecastMap';
import { assessmentLabel } from '../../components/NumericAssessmentReason/NumericAssessmentReason';
import SelectMenu from '../../components/SelectMenu/SelectMenu';

type Assessment = { lower: number; upper: number; acceptable_lower: number; acceptable_upper: number; tolerance: number; outside: boolean; direction: 'low' | 'high' | 'within'; deviation: number; sustained: boolean };
type Channel = { id: string; field: string; label: string; current: number | null;
  predictions: number[] | null; assessments: Assessment[] | null; status: string; reason: string };
type Device = { factory: string; factory_name: string; device: string; device_name: string; channels: Channel[] };
type Snapshot = { index: number; day: string; as_of: string; target_times: string[]; devices: Device[]; horizons: number[] };
export type NumericPreset = { streamId: string; day: string; index: number };

const shown = (v: number) => Math.round(v * 10) / 10;
const temperature = (v: number | null | undefined) => v == null ? '미수신' : `${shown(v).toFixed(1)}℃`;
const outlook = assessmentLabel;
const isNotReceiving = (channel: Channel) => channel.current === null && channel.status !== 'error';

export default function NumericDashboardPage({ active, onDetail }: {
  active: boolean; onDetail: (preset?: NumericPreset) => void;
}) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [minutes, setMinutes] = useState(30);
  const [query, setQuery] = useState('');
  const [factory, setFactory] = useState('');
  const [status, setStatus] = useState<'all' | 'outside' | 'within' | 'communication' | 'withheld'>('all');
  const resetScope = () => { setFactory(''); setQuery(''); setStatus('all'); };
  const chooseFactory = (value: string) => { setFactory(value); setQuery(''); setStatus('all'); };
  useEffect(() => { if (active) resetScope(); }, [active]);
  useEffect(() => {
    if (!active) return;
    const ctl = new AbortController();
    setLoading(true); setError('');
    fetch('/api/numeric-prediction/overview', { signal: ctl.signal }).then(async response => {
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || '대시보드를 불러오지 못했습니다.');
      setData(body);
    }).catch(e => { if (!ctl.signal.aborted) setError(e.message); })
      .finally(() => { if (!ctl.signal.aborted) setLoading(false); });
    return () => ctl.abort();
  }, [active, retry]);

  const horizon = minutes / 5 - 1;
  const rows = useMemo(() => (data?.devices || []).map(device => {
    const ready = device.channels.filter(c => c.predictions != null && c.assessments != null);
    // Rank relative deviations in either direction; show the same sensor's current value.
    const representative = [...ready].sort((a, b) => Number(b.assessments![horizon].outside) - Number(a.assessments![horizon].outside) ||
      b.assessments![horizon].deviation - a.assessments![horizon].deviation || a.field.localeCompare(b.field))[0]
      || device.channels[0];
    const predicted = representative?.predictions?.[horizon] ?? null;
    const assessment = representative?.assessments?.[horizon];
    const high = assessment?.outside === true;
    const communication = device.channels.some(isNotReceiving);
    return { ...device, representative, predicted, assessment, ready: ready.length, high,
      category: high ? 'outside' : communication ? 'communication' : ready.length < device.channels.length ? 'withheld' : 'within' };
  }), [data, horizon]);
  const factoryRows = rows.filter(r => !factory || r.factory === factory);
  const scope = factoryRows.filter(r =>
    `${r.factory_name} ${r.device_name} ${r.device}`.toLocaleLowerCase().includes(query.toLocaleLowerCase().trim()));
  const filtered = scope.filter(r => status === 'all' || r.category === status).sort((a, b) => Number(b.high) - Number(a.high) ||
    (b.assessment?.deviation ?? -Infinity) - (a.assessment?.deviation ?? -Infinity) || a.device.localeCompare(b.device));
  const highCount = factoryRows.filter(r => r.high).length;
  const missingCount = factoryRows.filter(r => r.category === 'withheld').length;
  const communicationCount = factoryRows.filter(r => r.category === 'communication').length;
  const withinCount = factoryRows.filter(r => r.category === 'within').length;
  const factories = [...new Map(rows.map(r => [r.factory, r.factory_name])).entries()];
  const open = (channel: Channel) => data && onDetail({ streamId: channel.id, day: data.day, index: data.index });

  return <section className="numeric-dashboard"><div className="nd-inner">
    <header className="nd-heading"><div><h1>온도 예측 대시보드</h1>{data && <p>기록 기준 {data.as_of.slice(0, 16)}</p>}</div>
      <button className="nd-refresh" onClick={() => setRetry(v => v + 1)} disabled={loading}>새로고침</button></header>
    <nav className="nd-nav" aria-label="수치 예측 화면"><button aria-current="page" onClick={resetScope}>전체 대시보드</button><button onClick={() => onDetail()}>개별 예측</button></nav>
    {error && <p className="nd-error" role="alert">{error} <button onClick={() => setRetry(v => v + 1)}>다시 불러오기</button></p>}
    {loading && <p role="status">전체 온도 예측을 불러오는 중입니다.</p>}
    {data && <>
      <div className="nd-summary" role="group" aria-label="장비 상태 필터">
        {([{ key: 'all', label: '전체 장비', count: factoryRows.length }, { key: 'outside', label: '이탈 예상', count: highCount },
          { key: 'within', label: '허용 범위 내', count: withinCount }, { key: 'communication', label: '통신 이상', count: communicationCount },
          { key: 'withheld', label: '예측 보류', count: missingCount }] as const).map(item =>
          <button key={item.key} className={item.key === 'outside' ? 'nd-red' : ''} aria-label={`${item.label} 보기`} aria-pressed={status === item.key} onClick={() => setStatus(item.key)}>
            <span>{item.label}</span><strong>{item.count}<small>대</small></strong>
          </button>)}
      </div>
      <div className="nd-filters"><label><span className="nd-sr">현장</span><SelectMenu label="현장 필터" value={factory} onChange={chooseFactory} options={[{ value: '', label: '전체 현장' }, ...factories.map(([value, label]) => ({ value, label }))]} /></label>
        <input type="search" aria-label="장비 검색" placeholder="현장·장비 검색" value={query} onChange={e => setQuery(e.target.value)} />
        <label className="nd-horizon">예측 시간<SelectMenu label="예측 시간" value={String(minutes)} onChange={v => setMinutes(Number(v))} options={[5, 10, 15, 20, 25, 30].map(m => ({ value: String(m), label: `${m}분 뒤` }))} /></label>
      </div>
      <NumericForecastMap devices={rows} factory={factory} minutes={minutes} onFactory={chooseFactory}
        onDetail={streamId => onDetail({ streamId, day: data.day, index: data.index })} />
      <div className="nd-list-caption"><span>{status === 'all' ? '전체 장비' : status === 'outside' ? '이탈 예상 장비' : status === 'within' ? '허용 범위 내 장비' : status === 'communication' ? '통신 이상 장비' : '예측 보류 장비'} <strong>{filtered.length}대</strong> · 이탈 우선</span></div>
      <div className="nd-list-head"><span>현장 / 장비</span><span>현재</span><span>{minutes}분 뒤</span><span>상태</span></div>
      <div className="nd-device-list">
        {filtered.map(row => <details className={`nd-device${row.high ? ' nd-high' : ''}`} key={`${row.factory}/${row.device}`}>
          <summary>
            <div className="nd-device-name"><strong>{row.device_name}</strong><span>{row.factory_name}</span><small>{row.representative.label} · 예측 {row.ready}/{row.channels.length}채널</small></div>
            <div className="nd-value"><span className="nd-mobile-label">현재</span><strong>{temperature(row.representative.current)}</strong></div>
            <div className="nd-value nd-predicted"><span className="nd-mobile-label">{minutes}분 뒤</span><strong>{row.predicted === null ? '보류' : temperature(row.predicted)}</strong>
              {row.predicted != null && row.representative.current != null && <small>{shown(row.predicted - row.representative.current) === 0 ? '변화 없음' : `${row.predicted > row.representative.current ? '+' : ''}${shown(row.predicted - row.representative.current).toFixed(1)}℃`}</small>}</div>
            <div className="nd-state"><span className="nd-status-label">{row.high ? outlook(row.assessment, row.representative.current) : row.category === 'communication' ? '통신 이상' : row.ready === 0 ? '예측 보류' : row.ready < row.channels.length ? '일부 채널 보류' : outlook(row.assessment)}</span><span className="nd-chevron" aria-hidden="true" /></div>
          </summary>
          <div className="nd-channels"><div className="nd-channel-head"><span>채널</span><span>현재</span><span>{minutes}분 뒤</span><span>상세</span></div>
            {row.channels.map(c => {
              const prediction = c.predictions?.[horizon] ?? null;
              const assessment = c.assessments?.[horizon];
              return <div className={`nd-channel${assessment?.outside ? ' nd-channel-high' : ''}`} key={c.id}>
                <span>{c.label}</span><strong>{temperature(c.current)}</strong><strong title={c.reason || undefined}>{prediction === null ? (isNotReceiving(c) ? '통신 이상' : '예측 보류') : temperature(prediction)}</strong><button onClick={() => open(c)} aria-label={`${row.device_name} ${c.label} 상세 예측`}>보기</button>
              </div>;
            })}</div>
        </details>)}
      </div>
      {filtered.length === 0 && <p className="nd-empty">{status === 'outside' ? '허용 범위를 벗어나는 예측이 없습니다.' : '이 조건에 해당하는 장비가 없습니다.'}<button onClick={() => { setStatus('all'); setFactory(''); setQuery(''); }}>전체 보기</button></p>}
      <details className="nd-guide"><summary>판정 기준</summary><p>센서별 학습 범위에 예측 오차와 최소 ±2℃ 여유를 반영합니다. 허용 범위에서 가장 크게 벗어나는 채널이 대표로 표시됩니다.</p><p>통신 이상은 기준 시각에 값이 들어오지 않은 채널이 있는 상태입니다. 수신값이 있어도 예측에 필요한 자료가 부족하면 예측 보류로 표시합니다. 이탈 예측은 현장 점검에 참고하는 신호입니다.</p></details>
    </>}
  </div></section>;
}
