// DashboardPage: 데이터 마지막 수신 시각 기준 전체 현장과 매장·설치 지점 상태.
import { useEffect, useState } from "react";
import Progress from "../../components/Progress/Progress";
import "./DashboardPage.css";

type Status = "abnormal" | "normal" | "disconnected";
type Point = { id: string; name: string; status: Status; status_label: string;
  devices: { device: string; last_rx: string | null; reason: string }[] };
type Site = { factory: string; name: string; status: Status; status_label: string;
  stores: Point[]; counts: Record<Status, number> };
type Data = { as_of: string; counts: Record<Status, number>; store_count: number;
  factory_count: number; device_count: number; sites: Site[] };
const STATES: [Status, string][] = [["abnormal", "이상"], ["normal", "정상"], ["disconnected", "끊김"]];

export default function DashboardPage({ active, onAsk }: { active: boolean; onAsk: (q: string) => void }) {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<Status | null>(null);
  const [search, setSearch] = useState("");
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    fetch("/api/dashboard", { signal: controller.signal }).then(r => {
      if (!r.ok) throw new Error("데이터를 불러오지 못했습니다.");
      return r.json();
    }).then(setData).catch(e => { if (e.name !== "AbortError") setError(e.message); });
    return () => controller.abort();
  }, [active]);
  if (error) return <div className="dashboard-page"><p role="alert">{error}</p></div>;
  if (!data) return <div className="dashboard-page"><Progress label="전체 현장 상태를 확인하는 중" /></div>;
  const sites = data.sites.map(site => ({ ...site, stores: site.stores.filter(store =>
    (!filter || store.status === filter) && (!search || `${site.name} ${store.name}`.toLowerCase().includes(search.toLowerCase())))
  })).filter(site => site.stores.length);
  return <div className="dashboard-page">
    <div className="dashboard-inner">
    <header className="dashboard-heading">
      <div className="dashboard-titlebar">
        <h1>전체 현장 대시보드</h1>
        <label className="dashboard-search" htmlFor="dashboard-search">현장·매장 검색
          <span className="dashboard-search-field">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 4.5 4.5" /></svg>
            <input id="dashboard-search" type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="현장 또는 매장 이름" />
          </span>
        </label>
      </div>
      <div className="dashboard-metadata">
        <p>현장 {data.factory_count}곳 · 매장·설치 지점 {data.store_count}곳 · 장비 {data.device_count}대</p>
        <p className="dashboard-asof">데이터 기준 시각 <strong>{data.as_of}</strong></p>
      </div>
    </header>
    <div className="dashboard-totals" aria-label="매장·설치 지점 상태별 수">
      {STATES.map(([key, label]) => <button key={key} className={`dashboard-total ${key} ${filter === key ? "selected" : ""}`}
        aria-pressed={filter === key} onClick={() => setFilter(filter === key ? null : key)}>
        <span className="dashboard-state-label">{label}</span><strong>{data.counts[key]}<small>곳</small></strong>
      </button>)}
    </div>
    {filter && <div className="dashboard-tools"><button onClick={() => setFilter(null)}>전체 상태 보기</button></div>}
    {sites.map(site => <section className="dashboard-site" key={site.factory}>
      <header><h2>{site.name}</h2><span className={`dashboard-status ${site.status}`}>{site.status_label}</span>
        <p>{STATES.map(([key, label]) => `${label} ${site.counts[key] || 0}`).join(" · ")}</p></header>
      <div className="dashboard-points">{site.stores.map(store => <details key={store.id} className={`dashboard-point ${store.status}`}>
        <summary><span className="dashboard-dot" /><span>{store.name}</span><strong>{store.status_label}</strong></summary>
        <div className="dashboard-point-detail">{store.devices.map(d => <p key={d.device}>{d.device}<br />{d.reason}<br />마지막 수신 {d.last_rx || "없음"}</p>)}
          <button onClick={() => onAsk(`${store.devices[0].device} 최근 7일 종합 현황`)}>상세 데이터 조회</button></div>
      </details>)}</div>
    </section>)}
    {!sites.length && <p>해당 조건의 매장·설치 지점이 없습니다.</p>}
    </div>
  </div>;
}
