// MapPage 페이지 — 지도 탭. 흰 카드 3개(현장 요약 / 시설 도면 / 선택 지점 데이터).
// 요약의 각 지표 셀을 클릭하면 해당 지표의 상세 표가 카드 아래에 열린다
// (데이터는 자연어 질의 템플릿을 그대로 사용). 도면은 탭 첫 진입 시에만 마운트.
import { useEffect, useRef, useState } from "react";
import "./MapPage.css";
import { askQuestion, fetchOverview, fetchSite } from "../../api";
import DeviceReport from "../../components/DeviceReport/DeviceReport";
import FacilityMap from "../../components/FacilityMap/FacilityMap";
import FireBars from "../../components/FireBars/FireBars";
import Progress from "../../components/Progress/Progress";
import ResultTable from "../../components/ResultTable/ResultTable";
import StatGrid from "../../components/StatGrid/StatGrid";
import type { StatItem } from "../../components/StatList/StatList";
import { fmt } from "../../format";
import type { AskResponse, DeviceInfo, MapEntry, Meta, SiteSummary } from "../../types";

const SIG = {
  fire: "확인된 화재",
  manual: "수동격발 (관측)",
  net: "네트워크 이상 (기기 단절)",
  gap: "통신 끊김 구간 (추정)",
};

// 지표 셀 → 상세 질의 (scope = 현장 별칭 또는 빈 문자열)
const DETAIL_Q: Record<string, (scope: string) => string> = {
  "확인된 화재": (s) => `최근 7일 ${s} 화재 알림 언제 있었는지 보여줘`,
  "수동격발": (s) => `최근 7일 ${s} 수동격발 있었어?`,
  "통신 끊김 구간": (s) => `최근 7일 ${s} 단절 많은 장비 상위 10개`,
  "네트워크 이상": (s) => `최근 7일 ${s} 네트워크 이상 있었던 장비 있어?`,
  "수신 장비": (s) => `최근 7일 ${s} 수신 현황`,
  "최고 온도": (s) => `최근 7일 ${s} 최고 온도`,
};

// "선택 지점 센서 데이터" 지표 행 → 상세 질의 (이 장비 하나로 스코프). 좁은
// 패널 안에 표+그래프를 다 넣기엔 비좁아 하단에 전체 너비로 펼친다.
const DEVICE_DETAIL_Q: Record<string, (name: string) => string> = {
  "확인된 화재 (7일)": (n) => `${n} 최근 7일 화재 알림 언제 있었는지 보여줘`,
  "통신 끊김 (7일)": (n) => `${n} 최근 7일 단절 목록 알려줘`,
  "네트워크 이상 (7일)": (n) => `${n} 최근 7일 네트워크 이상 있었던 장비 있어?`,
  "수신 (최근 14일)": (n) => `${n} 최근 14일 수신 현황`,
  "배터리 (최근 3일)": (n) => `${n} 최근 3일 배터리 전압 추이`,
  "최고 온도 (7일)": (n) => `${n} 최근 7일 최고 온도`,
};

interface Props {
  meta: Meta | null;
  devices: DeviceInfo[];
  active: boolean;
  onAsk: (q: string) => void;
}

export default function MapPage({ meta, devices, active, onAsk }: Props) {
  const [summary, setSummary] = useState<SiteSummary | null>(null);
  const [scopeLabel, setScopeLabel] = useState("전체 현장");
  const [scopeAlias, setScopeAlias] = useState("");   // 질의에 넣을 현장 별칭
  const [selected, setSelected] = useState<MapEntry | null>(null);
  const [shouldMount, setShouldMount] = useState(false);
  const [detailLabel, setDetailLabel] = useState<string | null>(null);
  const [detail, setDetail] = useState<AskResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [deviceDetailLabel, setDeviceDetailLabel] = useState<string | null>(null);
  const [deviceDetail, setDeviceDetail] = useState<AskResponse | null>(null);
  const [deviceDetailLoading, setDeviceDetailLoading] = useState(false);
  const loadedRef = useRef(false);
  const deviceDetailRef = useRef<HTMLDivElement>(null);

  const nameByCode = new Map(devices.map((d) => [d.device, d.name]));
  const labelByFactory = new Map((meta?.sites || []).map((s2) => [s2.factory, s2.label]));
  const deviceName = (code: string) => nameByCode.get(code) || null;
  const factoryLabel = (code: string) => labelByFactory.get(code) || code;

  useEffect(() => {
    if (active && !loadedRef.current && devices.length) {
      loadedRef.current = true;
      setShouldMount(true);
      fetchOverview().then(setSummary).catch(() => undefined);
    }
  }, [active, devices]);

  const onSiteChange = (factory: string) => {
    const label = labelByFactory.get(factory) || factory;
    setScopeLabel(label);
    setScopeAlias(label);
    setDetailLabel(null);
    setDetail(null);
    fetchSite(factory).then(setSummary).catch(() => undefined);
  };

  const openDetail = (label: string) => {
    if (detailLabel === label) {   // 같은 셀 재클릭 = 닫기
      setDetailLabel(null);
      setDetail(null);
      return;
    }
    const build = DETAIL_Q[label];
    if (!build) return;
    setDetailLabel(label);
    setDetail(null);
    setDetailLoading(true);
    askQuestion(build(scopeAlias).replace(/\s+/g, " "))
      .then(setDetail)
      .catch(() => setDetail(null))
      .finally(() => setDetailLoading(false));
  };

  // 다른 도면 지점을 새로 선택하면 이전 지점의 하단 상세는 닫는다
  useEffect(() => {
    setDeviceDetailLabel(null);
    setDeviceDetail(null);
  }, [selected]);

  // 하단 상세가 열리면(지표 행 클릭) 그쪽으로 확대되며 스크롤
  useEffect(() => {
    if (deviceDetailLabel) {
      deviceDetailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [deviceDetailLabel]);

  const openDeviceDetail = (label: string, deviceLabel: string) => {
    if (deviceDetailLabel === label) {   // 같은 지표 재클릭 = 닫기
      setDeviceDetailLabel(null);
      setDeviceDetail(null);
      return;
    }
    const build = DEVICE_DETAIL_Q[label];
    if (!build) return;
    setDeviceDetailLabel(label);
    setDeviceDetail(null);
    setDeviceDetailLoading(true);
    askQuestion(build(deviceLabel).replace(/\s+/g, " "))
      .then(setDeviceDetail)
      .catch(() => setDeviceDetail(null))
      .finally(() => setDeviceDetailLoading(false));
  };

  const g = summary?.signals_7d || {};
  const items: StatItem[] = summary ? [
    { label: "확인된 화재", value: g[SIG.fire] == null ? "조회 불가" : g[SIG.fire] === 0 ? "없음" : `${fmt(g[SIG.fire])}건`,
      extra: "센서 상태·테스트 제외", warn: (g[SIG.fire] || 0) > 0 },
    { label: "수동격발", value: `${fmt(g[SIG.manual])}건`, warn: (g[SIG.manual] || 0) > 0 },
    { label: "통신 끊김 구간", value: `${fmt(g[SIG.gap])}건`, extra: "180초 초과 공백 추정" },
    { label: "네트워크 이상", value: `${fmt(g[SIG.net])}건`,
      extra: "기기 단절 신호", warn: (g[SIG.net] || 0) > 0 },
    ...(summary.coverage_7d ? [{
      label: "수신 장비", value: `${fmt(summary.coverage_7d.devices)}대`,
      extra: `7일 전일 수신 ${fmt(summary.coverage_7d.full_days)}대`,
    }] : []),
    ...(summary.temp_max_7d ? [{
      label: "최고 온도", value: `${summary.temp_max_7d.c}℃`,
      extra: summary.temp_max_7d.name || summary.temp_max_7d.device,
      warn: summary.temp_max_7d.c >= 100,
    }] : []),
  ] : [];

  return (
    <div className="map-page">
      <div className="mp-inner">
        <section className="mp-card mp-facility">
          <h2>시설 도면 <span className="mp-hint">센서 지점을 클릭하면 아래에 측정 데이터가 표시됩니다</span></h2>
          {shouldMount && (
            <FacilityMap devices={devices} onSelect={setSelected} onSiteChange={onSiteChange} />
          )}
        </section>
      <div className="mp-split">
      <section className="mp-card mp-summary">
        <h2>{scopeLabel} 요약 · 최근 7일</h2>
        {summary ? (
          <div className="mp-summary-body">
            <StatGrid items={items} onSelect={openDetail} selected={detailLabel} />
            {detailLabel && (
              <div className="mp-detail">
                <div className="mp-detail-head">
                  <h3>{scopeLabel} · {detailLabel} 상세</h3>
                  <button type="button" onClick={() => openDetail(detailLabel)}>닫기</button>
                </div>
                {detailLoading && <Progress label="상세 데이터를 불러오는 중" />}
                {!detailLoading && detail && (
                  <>
                    <p className="mp-detail-sum">{detail.summary || ""}</p>
                    {detail.chart_base64 && (
                      <img className="mp-detail-chart" alt="조회 결과 그래프"
                        src={`data:image/png;base64,${detail.chart_base64}`} />
                    )}
                    {(detail.row_count || 0) > 0 ? (
                      <ResultTable rows={detail.rows || []} total={detail.row_count || 0}
                        maxRows={10} deviceName={deviceName} factoryLabel={factoryLabel} />
                    ) : null}
                  </>
                )}
                {!detailLoading && !detail && (
                  <p className="mp-detail-sum">상세 데이터를 불러오지 못했습니다.</p>
                )}
              </div>
            )}
            <FireBars days={summary.fire_daily_7d || []} />
          </div>
        ) : <Progress label="요약을 불러오는 중" />}
      </section>
        <section className="mp-card">
          <h2>선택 지점 센서 데이터</h2>
          <DeviceReport entry={selected} onAsk={onAsk}
            onSelectStat={openDeviceDetail} selectedStat={deviceDetailLabel} />
        </section>
      </div>
      {deviceDetailLabel && (
        <section className="mp-card mp-device-detail" ref={deviceDetailRef}>
          <div className="mp-detail-head">
            <h3>{selected?.name} · {deviceDetailLabel} 상세</h3>
            <button type="button" onClick={() => openDeviceDetail(deviceDetailLabel, selected?.name || "")}>닫기</button>
          </div>
          {deviceDetailLoading && <Progress label="상세 데이터를 불러오는 중" />}
          {!deviceDetailLoading && deviceDetail && (
            <>
              <p className="mp-detail-sum">{deviceDetail.summary || ""}</p>
              {deviceDetail.chart_base64 && (
                <img className="mp-detail-chart" alt="조회 결과 그래프"
                  src={`data:image/png;base64,${deviceDetail.chart_base64}`} />
              )}
              {(deviceDetail.row_count || 0) > 0 ? (
                <ResultTable rows={deviceDetail.rows || []} total={deviceDetail.row_count || 0}
                  maxRows={10} deviceName={deviceName} factoryLabel={factoryLabel} />
              ) : null}
            </>
          )}
          {!deviceDetailLoading && !deviceDetail && (
            <p className="mp-detail-sum">상세 데이터를 불러오지 못했습니다.</p>
          )}
        </section>
      )}
      </div>
    </div>
  );
}
