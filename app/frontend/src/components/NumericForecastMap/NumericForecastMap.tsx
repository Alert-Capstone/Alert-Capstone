// NumericForecastMap: 기존 시설 도면에 매장별 수치 예측 상태를 표시하고 상세 예측으로 연결.
import { useEffect, useMemo, useRef, useState } from 'react';
import type { MapEntry } from '../../types';
import './NumericForecastMap.css';
import SelectMenu from '../SelectMenu/SelectMenu';

type MapDevice = { device: string; device_name: string; factory: string; factory_name: string;
  high: boolean; category: string; predicted: number | null; ready: number;
  representative: { id: string; label: string; current: number | null };
  assessment?: { acceptable_lower: number; acceptable_upper: number; direction: string } };
type Place = { entry: MapEntry; devices: MapDevice[]; state: string; factory: string };
const number = (v: number | null) => v == null ? '보류' : `${v.toFixed(1)}℃`;

export default function NumericForecastMap({ devices, factory, minutes, onFactory, onDetail }: {
  devices: MapDevice[]; factory: string; minutes: number;
  onFactory: (factory: string) => void; onDetail: (streamId: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const controls = useRef<HTMLDivElement>(null);
  const handle = useRef<ReturnType<Window['FacilityLayout']['mount']> | null>(null);
  const [floor, setFloor] = useState('');
  const [selected, setSelected] = useState('');
  const selectedRef = useRef('');
  const CC = window.FacilityLayout;
  const places = useMemo<Place[]>(() => {
    if (!CC) return [];
    const byCode = new Map(devices.map(d => [d.device, d]));
    return CC.RESTAURANTS_DEFAULT.flatMap(entry => {
      const members = [...new Set([entry.id, ...(entry.devices || [])])].flatMap(code => byCode.has(code) ? [byCode.get(code)!] : []);
      if (!members.length) return [];
      return [{ entry, devices: members, factory: members[0].factory,
        state: members.some(d => d.high) ? 'outside' : members.some(d => d.category === 'communication') ? 'communication'
          : members.some(d => d.category === 'withheld') ? 'withheld' : 'within' }];
    });
  }, [CC, devices]);
  const topology = places.map(p => p.entry.id).join('|');
  const placesRef = useRef(places); placesRef.current = places;
  const factoryRef = useRef(factory); factoryRef.current = factory;
  useEffect(() => {
    if (!host.current || !CC || !placesRef.current.length) return;
    const list = placesRef.current;
    const candidates = list.filter(p => !factoryRef.current || p.factory === factoryRef.current);
    const initial = candidates.find(p => p.state === 'outside') || candidates[0] || list[0];
    handle.current = CC.mount(host.current, {
      theme: 'light', tour: false, report: false, initial: initial.entry.id, initialZoom: 1.25,
      restaurants: list.map(p => p.entry),
      entryStates: Object.fromEntries(list.map(p => [p.entry.id, p.state])),
      onSelect: (entry: MapEntry) => { selectedRef.current = entry.id; setSelected(entry.id); },
      onSelectShop: () => setSelected('unmonitored'),
      onFloorChange: (fid: string) => setFloor(fid),
    });
    const toolbar = host.current.querySelector('.ccw-bar');
    if (toolbar && controls.current) controls.current.appendChild(toolbar);
    return () => { toolbar?.remove(); handle.current?.destroy(); handle.current = null; };
  }, [CC, topology]);
  useEffect(() => { handle.current?.setEntryStates(Object.fromEntries(places.map(p => [p.entry.id, p.state]))); }, [places]);
  useEffect(() => {
    if (!factory) return;
    const candidates = placesRef.current.filter(p => p.factory === factory);
    const chosen = candidates.find(p => p.entry.id === selectedRef.current) || candidates.find(p => p.state === 'outside') || candidates[0];
    if (chosen) handle.current?.select(chosen.entry.id);
  }, [factory, topology]);

  const mapped = new Set(places.flatMap(p => p.devices.map(d => d.device)));
  const unmapped = devices.filter(d => !mapped.has(d.device) && (!factory || d.factory === factory));
  const floorPlaces = places.filter(p => p.entry.floor === floor);
  const chosen = selected === 'unmonitored' ? undefined : floorPlaces.find(p => p.entry.id === selected) || floorPlaces[0];
  const currentSite = floor && CC ? CC.SITE_OF(floor) : '';
  const sites = [...new Map(places.map(p => {
    const key = CC.SITE_OF(p.entry.floor);
    return [key, CC.SITES[key]?.label || p.devices[0].factory_name];
  })).entries()];
  const outside = places.filter(p => p.state === 'outside' && (!factory || p.factory === factory));
  const mappedFactory = !factory || places.some(p => p.factory === factory);
  const jump = (p: Place) => { handle.current?.select(p.entry.id); };
  const labels: Record<string, string> = { outside: '이탈 예상', within: '허용 범위 내', communication: '통신 이상', withheld: '예측 보류' };

  return <section className="nfm" aria-label="수치 예측 지도">
    <header className="nfm-heading"><div><h2>매장별 예측 지도 <span>{minutes}분 뒤</span></h2><p>이탈이 예상되는 매장·설비를 빨간색으로 표시합니다.</p></div>
      <div className="nfm-legend"><span className="nfm-red">{labels.outside}</span><span className="nfm-blue">{labels.within}</span><span className="nfm-gray">{labels.communication} · {labels.withheld}</span></div></header>
    <div className="nfm-tools"><label>지도 현장 <SelectMenu label="지도 현장" value={mappedFactory ? currentSite : factory} onChange={value => {
      const place = places.find(p => CC.SITE_OF(p.entry.floor) === value);
      if (place) { jump(place); onFactory(place.factory); }
    }} options={[...(!mappedFactory ? [{ value: factory, label: '도면 미등록 현장' }] : []), ...sites.map(([value, label]) => ({ value, label }))]} /></label>
      <div className="nfm-alert-links">{outside.map(p => <button className="nfm-jump" key={p.entry.id} onClick={() => jump(p)}>{p.entry.name} · 이탈 예상</button>)}</div></div>
    {!CC && <p role="status">시설 도면을 불러오지 못했습니다. 아래 장비 목록에서 예측을 확인해 주세요.</p>}
    {!mappedFactory && <p role="status">이 현장의 등록된 도면 위치가 없습니다. 아래 미등록 장비에서 예측을 확인할 수 있습니다.</p>}
    <div className="nfm-layout" hidden={!mappedFactory || !places.length}>
      <div className="nfm-map-area">
        <div className="nfm-canvas" ref={host} />
        <div className="nfm-map-controls" ref={controls} aria-label="지도 보기 설정" />
      </div>
      <aside className="nfm-selection" aria-live="polite">
        {chosen ? <><span className={`nfm-state nfm-${chosen.state}`}>{labels[chosen.state]}</span><h3>{chosen.entry.name}</h3>
          <p>{chosen.devices[0].factory_name}</p>
          {chosen.devices.map(d => <div className="nfm-device" key={d.device}>
            <strong>{d.device_name}</strong><span>{d.representative.label}</span>
            <dl><div><dt>현재</dt><dd>{number(d.representative.current)}</dd></div><div><dt>{minutes}분 뒤</dt><dd className={d.high ? 'nfm-red' : ''}>{number(d.predicted)}</dd></div></dl>
            {!d.assessment && <p>{labels[d.category]}</p>}
            <button onClick={() => onDetail(d.representative.id)}>상세 예측 보기</button>
          </div>)}</> : <p>예측 자료가 연결된 매장을 선택해 주세요. 색이 없는 매장은 수치 예측 대상이 아닙니다.</p>}
      </aside>
    </div>
    {mappedFactory && <div className="nfm-place-list" aria-label="현재 층 매장 선택">{floorPlaces.map(p => <button key={p.entry.id} className={`nfm-place nfm-${p.state}`} aria-pressed={chosen?.entry.id === p.entry.id} onClick={() => jump(p)}>{p.entry.name}<span>{labels[p.state]}</span></button>)}</div>}
    {unmapped.length > 0 && <details className="nfm-unmapped"><summary>도면 위치 미등록 {unmapped.length}대{unmapped.some(d => d.high) ? ` · 이탈 예상 ${unmapped.filter(d => d.high).length}대` : ''}</summary>
      {unmapped.map(d => <button key={d.device} className={d.high ? 'nfm-red' : ''} onClick={() => onDetail(d.representative.id)}>{d.factory_name} · {d.device_name} · {labels[d.category]}</button>)}</details>}
  </section>;
}
