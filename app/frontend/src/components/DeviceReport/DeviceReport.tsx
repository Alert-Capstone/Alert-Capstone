// DeviceReport 컴포넌트 — 도면에서 클릭한 센서 지점(장비)의 실측 데이터 패널.
// 지표는 구분선 리스트(StatList)로, EF 장비는 시간대별 온도 Sparkline을 함께 보여준다.
// 지표 행을 클릭하면 상세(표+그래프)는 이 좁은 패널 안이 아니라 페이지 하단에
// 크게 펼쳐진다 — onSelectStat으로 상위(MapPage)에 알리기만 한다.
import { useEffect, useState } from "react";
import "./DeviceReport.css";
import { fetchDeviceReport } from "../../api";
import { fmt } from "../../format";
import type { DeviceReportData, MapEntry } from "../../types";
import Progress from "../Progress/Progress";
import Sparkline from "../Sparkline/Sparkline";
import StatList, { StatItem } from "../StatList/StatList";

const SIG_NET = "네트워크 이상 (기기 단절)";
const SIG_GAP = "통신 끊김 구간 (추정)";

interface Props {
  entry: MapEntry | null;
  onAsk: (q: string) => void;
  onSelectStat: (label: string, deviceName: string) => void;
  selectedStat: string | null;
}

export default function DeviceReport({ entry, onAsk, onSelectStat, selectedStat }: Props) {
  const [data, setData] = useState<DeviceReportData | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!entry) return;
    setLoading(true);
    fetchDeviceReport(entry.id)
      .then(setData)
      .catch(() => setData(null))
      .finally(() => setLoading(false));
  }, [entry]);

  if (!entry) {
    return <p className="dr-empty">도면에서 점멸 중인 센서 지점을 클릭하세요.</p>;
  }
  if (loading) {
    return <div className="dr-empty"><Progress label="측정 데이터를 불러오는 중" /></div>;
  }
  if (!data || data.error) {
    return <p className="dr-empty">데이터를 불러오지 못했습니다.</p>;
  }

  const g = data.signals_7d || {};
  const fire7 = g["확인된 화재"];
  const items: StatItem[] = [
    { label: "확인된 화재 (7일)", value: fire7 == null ? "조회 불가" : fire7 === 0 ? "없음" : `${fmt(fire7)}건`,
      extra: "센서 상태·테스트 제외", warn: (fire7 || 0) > 0 },
    { label: "통신 끊김 (7일)", value: `${fmt(g[SIG_GAP])}건` },
    { label: "네트워크 이상 (7일)", value: `${fmt(g[SIG_NET])}건`, warn: (g[SIG_NET] || 0) > 0 },
  ];
  if (data.coverage) {
    items.push({ label: "수신 (최근 14일)", value: `${data.coverage.days_with_rx}일`,
      warn: data.coverage.days_with_rx < 14 });
  }
  if (data.battery_3d) {
    items.push({ label: "배터리 (최근 3일)", value: `${fmt(data.battery_3d.last_mv)} mV`,
      warn: (data.battery_3d.zero_n || 0) > 0 });
  }
  if (data.temp_max_7d) {
    items.push({ label: "최고 온도 (7일)",
      value: `${data.temp_max_7d.c}℃ · ${data.temp_max_7d.channel}`,
      warn: data.temp_max_7d.c >= 100 });
  }
  const name = data.name || entry.name;

  return (
    <div className="dr">
      <div className="dr-head">
        <b>{name}</b>
        <code>{data.device}</code>
      </div>
      <p className="dr-where">
        {data.factory_label}
        {data.coverage && ` · 마지막 수신 ${data.coverage.last_rx.slice(0, 16)}`}
      </p>
      <StatList items={items} selected={selectedStat}
        onSelect={(label) => onSelectStat(label, name)} />
      {data.temp_hourly_today && data.temp_hourly_today.length > 0 && (
        <Sparkline unit="℃" title="마지막 데이터 날의 시간대별 온도"
          points={data.temp_hourly_today.map((p) => ({ avg: p.avg, max: p.max }))} />
      )}
      {data.group !== "EF" && (
        <p className="dr-note">이 장비는 화재·통신 신호 중심 장비라 온도 그래프는 제공되지 않습니다.</p>
      )}
      <div className="dr-asks">
        {[`${name} 지난주 수신 현황`, `${name} 최근 7일 이상 신호 요약`].map((q) => (
          <button key={q} type="button" onClick={() => onAsk(q)}>
            질문하기: {q}
          </button>
        ))}
      </div>
    </div>
  );
}
