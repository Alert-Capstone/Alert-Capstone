// FacilityMap 컴포넌트 — 시설 도면 위젯(local-map.js)을 React 안에 마운트.
// - 실데이터 장비 엔트리만 사용 (집계형 바로가기 제외)
// - 센서 엔트리가 없는 층(배치도 등)은 사이트의 층 목록에서 제거
//   (예: 학교는 조리실 층만 노출)
// - 장비가 1대뿐인 시설은 사이트 선택 즉시 그 장비를 자동 선택해 데이터 표시
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import "./FacilityMap.css";
import type { DeviceInfo, MapEntry } from "../../types";

interface Props {
  devices: DeviceInfo[];
  onSelect: (entry: MapEntry) => void;
  onSiteChange: (factory: string) => void;
}

// 외부(검색바 등)에서 사이트 선택 드롭다운을 프로그램적으로 바꿀 수 있게
// 노출하는 핸들 — 위젯 자체 API에는 '현장 코드로 전환'이 없어, 위젯이
// 만든 <select class="ccw-site-sel">의 값을 바꾸고 change를 수동 발생시킨다.
export interface FacilityMapHandle {
  selectSite: (factory: string) => void;
}

const FacilityMap = forwardRef<FacilityMapHandle, Props>(function FacilityMap(
  { devices, onSelect, onSiteChange }, ref) {
  const hostRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(false);
  const siteKeyByFactoryRef = useRef<Map<string, string>>(new Map());

  useImperativeHandle(ref, () => ({
    selectSite(factory: string) {
      const siteKey = siteKeyByFactoryRef.current.get(factory);
      const sel = hostRef.current?.querySelector<HTMLSelectElement>(".ccw-site-sel");
      if (!siteKey || !sel || sel.value === siteKey) return;
      sel.value = siteKey;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    },
  }));

  useEffect(() => {
    if (mountedRef.current || !hostRef.current || !devices.length) return;
    mountedRef.current = true;
    const CC = window.FacilityLayout;
    const real = new Set(devices.map((d) => d.device));
    const byCode = new Map(devices.map((d) => [d.device, d]));

    // 실제 장비 엔트리만 (id가 장비 코드인 것 — '급식동' 같은 집계 지점 제외)
    const entries = CC.RESTAURANTS_DEFAULT.filter((e) => real.has(e.id));

    // 센서 엔트리가 없는 층은 각 사이트의 층 목록에서 제거
    const floorsWithSensors = new Set(entries.map((e) => e.floor));
    for (const key of Object.keys(CC.SITES)) {
      const site = CC.SITES[key];
      const kept = site.order.filter((f) => floorsWithSensors.has(f));
      if (kept.length) {
        site.order = kept;
        if (!site.home || !kept.includes(site.home)) site.home = kept[0];
      }
    }
    const allowedSites = new Set(entries.map((e) => CC.SITE_OF(e.floor)));

    const handle = CC.mount(hostRef.current, {
      theme: "light",
      tour: false,
      restaurants: entries,
      loadReport: async () => ({ occupancy: 0, visitors: 0, stayMin: 0, tempC: 0,
        humidity: 0, powerKw: 0, peak: "-", week: [0, 0, 0, 0, 0, 0, 0],
        updatedAt: new Date(), source: "" }),
      onSelect: (entry: MapEntry) => onSelect(entry),
    });

    const sel = hostRef.current.querySelector<HTMLSelectElement>(".ccw-site-sel");
    if (sel) {
      sel.querySelectorAll("option").forEach((o) => {
        if (!allowedSites.has(o.value)) o.remove();
      });
      sel.querySelectorAll("optgroup").forEach((g) => {
        if (!g.children.length) g.remove();
      });
      const siteFactory = new Map<string, string>();
      for (const e of entries) {
        const siteKey = CC.SITE_OF(e.floor);
        const dev = (e.devices || []).find((d) => real.has(d)) || e.id;
        if (!siteFactory.has(siteKey)) {
          siteFactory.set(siteKey, byCode.get(dev)!.factory);
        }
      }
      siteKeyByFactoryRef.current = new Map(
        [...siteFactory.entries()].map(([siteKey, factory]) => [factory, siteKey]));
      sel.addEventListener("change", () => {
        const f = siteFactory.get(sel.value);
        if (f) onSiteChange(f);
        // 시설로 이동하면 바로 그 시설의 첫 센서 장비를 선택해 데이터를 표시
        // (센서 1대뿐인 학교·터미널 등은 클릭 없이도 즉시 데이터가 보인다)
        const siteEntries = entries.filter((e) => CC.SITE_OF(e.floor) === sel.value);
        if (siteEntries.length) handle.select(siteEntries[0].id);
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [devices]);

  return <div className="facility-map" ref={hostRef} />;
});

export default FacilityMap;
