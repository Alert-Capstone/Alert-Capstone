// ReportPage 페이지 — 보고서 탭. 검색바(자동완성)+시설 도면에서 현장을 고르고
// '보고서 생성'을 누르면 지난 7일 주간 보고서(LLM 서술 포함)를 생성해 미리보기·
// 다운로드한다. 예시 보고서는 정적 샘플을 모달로 즉시 보여준다(실제 생성 전 확인용).
import { useEffect, useRef, useState } from "react";
import "./ReportPage.css";
import { generateReport } from "../../api";
import FacilityMap, { type FacilityMapHandle } from "../../components/FacilityMap/FacilityMap";
import Progress from "../../components/Progress/Progress";
import SiteSearch from "../../components/SiteSearch/SiteSearch";
import type { DeviceInfo, Meta, ReportResult } from "../../types";

interface Props {
  meta: Meta | null;
  devices: DeviceInfo[];
  active: boolean;
  presetFactory?: string | null;
  onConsumePreset?: () => void;
}

export default function ReportPage({ meta, devices, active,
  presetFactory, onConsumePreset }: Props) {
  const [shouldMount, setShouldMount] = useState(false);
  const [factory, setFactory] = useState<string | null>(null);
  const [label, setLabel] = useState("");
  const [device, setDevice] = useState<string | null>(null);
  const [deviceLabel, setDeviceLabel] = useState("");
  const [loading, setLoading] = useState(false);
  const [report, setReport] = useState<ReportResult | null>(null);
  const [err, setErr] = useState("");
  const [pdfLoading, setPdfLoading] = useState(false);
  const [isMobile, setIsMobile] = useState(() => window.innerWidth <= 600);
  const [previewHeight, setPreviewHeight] = useState<number | null>(null);
  const mapRef = useRef<FacilityMapHandle>(null);
  const previewFrameRef = useRef<HTMLIFrameElement>(null);
  const loadedRef = useRef(false);

  useEffect(() => {
    if (active && !loadedRef.current && devices.length) {
      loadedRef.current = true;
      setShouldMount(true);
    }
  }, [active, devices]);

  // 모바일 기기에서는 3D 도면을 아예 띄우지 않는다 — 좁은 화면에서 조작하기
  // 어렵고 자원도 아까워, 검색만으로 현장을 고르게 한다
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 600px)");
    const apply = (e: MediaQueryList | MediaQueryListEvent) => setIsMobile(e.matches);
    apply(mq);
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  // 생성된 보고서 iframe을 고정 높이 + 내부 스크롤 대신 내용 높이에 맞춰
  // 늘린다 — 모바일에서 '페이지 스크롤 안에 또 iframe 스크롤'이 겹쳐
  // 보고서가 깨진 것처럼 보이는 문제를 없앤다 (same-origin srcDoc이라
  // contentWindow 접근 가능)
  const measurePreview = () => {
    try {
      const h = previewFrameRef.current?.contentWindow?.document.documentElement.scrollHeight;
      if (h) setPreviewHeight(h + 24);
    } catch { /* 접근 실패 시 CSS 기본 높이로 폴백 */ }
  };

  useEffect(() => {
    if (!report?.html) return;
    window.addEventListener("resize", measurePreview);
    return () => window.removeEventListener("resize", measurePreview);
  }, [report]);

  const labelByFactory = new Map((meta?.sites || []).map((s) => [s.factory, s.label]));
  const factoryByDevice = new Map(devices.map((d) => [d.device, d.factory]));
  const nameByDevice = new Map(devices.map((d) => [d.device, d.name]));
  const siteItems = (meta?.sites || []).map((s) =>
    ({ id: s.factory, label: s.label, meta: `${s.device_n}대` }));
  // 선택한 현장 안의 매장 목록만 — 도면에서 클릭 가능한 지점과 맞춰 EF(자동
  // 소화장치, 매장 단위로 설치됨)만 추린다. RS(화재감지센서)·CS(CO2 센서)
  // 등은 매장 단위가 아니라 건물 공용 설비라 제외. 도면 없이도(모바일 포함)
  // 검색으로 매장 단위 보고서 범위를 고를 수 있게 한다
  const storeItems = factory
    ? devices.filter((d) => d.factory === factory && d.group === "EF")
        .map((d) => ({ id: d.device, label: d.name || d.device, meta: d.device }))
    : [];

  // 현장(건물) 단위 선택 — 대형 시설처럼 매장이 여러 개인 시설은 이것만으로
  // 보고서를 만들면 건물 전체가 통으로 묶인다. 매장별 보고서는 chooseDevice로
  // 별도 선택한다 (도면에서 매장을 클릭하거나, 사이트 전환 시 도면 위젯이
  // 자동으로 첫 매장을 선택해 주는 기존 동작에 얹혀 간다)
  const choose = (f: string, fromMap: boolean) => {
    setFactory(f);
    setLabel(labelByFactory.get(f) || f);
    setDevice(null);
    setDeviceLabel("");
    setReport(null);
    setErr("");
    if (!fromMap) mapRef.current?.selectSite(f);
  };

  // 도면 안의 센서 지점(매장) 클릭 — 그 매장이 속한 현장까지 함께 맞춰주고,
  // 보고서 범위를 건물 전체가 아니라 그 매장 하나로 좁힌다
  const chooseDevice = (code: string) => {
    const f = factoryByDevice.get(code);
    if (!f) return;
    setFactory(f);
    setLabel(labelByFactory.get(f) || f);
    setDevice(code);
    setDeviceLabel(nameByDevice.get(code) || code);
    setReport(null);
    setErr("");
  };

  // 매장이 하나뿐인 현장(학교·어린이집 등)은 검색만으로도(모바일 포함)
  // 도면의 '단일 장비 자동 선택'과 같은 효과를 내도록 자동으로 그 매장을
  // 선택해 둔다 — 매장이 여럿이면 사용자가 직접 검색/클릭해 고른다
  useEffect(() => {
    if (storeItems.length === 1 && device !== storeItems[0].id) {
      chooseDevice(storeItems[0].id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [factory, storeItems.length]);

  // 질문 탭의 "보고서 탭으로 이동" 버튼으로 들어온 경우 — 그 질문에서 특정된
  // 현장을 자동 선택한다 (도면이 마운트된 뒤에 선택해야 selectSite가 먹힌다)
  useEffect(() => {
    if (active && presetFactory && shouldMount) {
      choose(presetFactory, false);
      onConsumePreset?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, presetFactory, shouldMount]);

  const makeReport = async () => {
    if (!factory) return;
    setLoading(true);
    setErr("");
    setPreviewHeight(null);
    try {
      const r = await generateReport(factory, true, device);
      if (r.status === "ok") setReport(r);
      else setErr(r.error?.message || "보고서를 생성하지 못했습니다.");
    } catch {
      setErr("서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    } finally {
      setLoading(false);
    }
  };

  const download = () => {
    if (!report?.html) return;
    const blob = new Blob([report.html], { type: "text/html" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${deviceLabel || label || factory}_주간보고서_${report.report_id || "report"}.html`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const downloadPdf = async () => {
    if (!report?.report_id) return;
    setPdfLoading(true);
    try {
      const res = await fetch(`/api/report/${report.report_id}/pdf`);
      if (!res.ok) throw new Error("PDF 변환 실패");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${deviceLabel || label || factory}_주간보고서_${report.report_id}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setErr("PDF 생성에 실패했습니다 — 잠시 후 다시 시도해 주세요.");
    } finally {
      setPdfLoading(false);
    }
  };

  return (
    <div className="report-page">
      <div className="rp-inner">
      <section className="rp-card">
        <div className="rp-head-row">
          <h2>현장·매장 선택
            <span className="mp-hint">
              {isMobile ? "현장을 검색해 고른 뒤, 그 안의 매장도 검색해서 선택하세요"
                : "현장을 검색하거나 도면에서 고른 뒤, 매장도 검색하거나 도면에서 클릭해 선택하세요"}
            </span>
          </h2>
        </div>
        <p className={deviceLabel || label ? "rp-selected-top" : "rp-selected-top rp-selected-top-empty"}>
          {deviceLabel ? `${label} · ${deviceLabel}` : (label || "현장을 선택해 주세요")}
        </p>
        <SiteSearch items={siteItems} onPick={(f) => choose(f, false)}
          placeholder="현장명으로 검색" />
        {factory && (
          <SiteSearch items={storeItems} onPick={(code) => chooseDevice(code)}
            resetKey={factory}
            placeholder={`${label} 안의 매장(장비)명으로 검색`} />
        )}
        {!isMobile && (
          <div className="rp-map-wrap">
            {shouldMount && (
              <FacilityMap ref={mapRef} devices={devices}
                // 도면 안의 매장(센서 지점)을 클릭하면 그 매장 하나로 보고서
                // 범위를 좁힌다 — 대형 시설처럼 매장이 여러 개인 시설을
                // 통으로 묶어 보고서를 만들지 않기 위함. 사이트를 바꾸면
                // 위젯이 자동으로 첫 매장을 선택해 주는 기존 동작(onSelect)
                // 에도 그대로 얹혀, 전환 즉시 기본 매장이 잡힌다
                onSelect={(entry) => chooseDevice(entry.id)}
                onSiteChange={(f) => choose(f, true)} />
            )}
          </div>
        )}
      </section>

      <section className="rp-card rp-action">
        <div className="rp-action-row">
          <div>
            <p className="rp-selected-k">{deviceLabel ? "선택한 매장" : "선택한 현장"}</p>
            <p className="rp-selected-v">
              {deviceLabel || label || "검색이나 도면에서 현장·매장을 선택해 주세요"}
            </p>
          </div>
          <button type="button" className="rp-generate-btn" disabled={!factory || loading}
            onClick={makeReport}>
            {loading ? "생성 중…" : "지난 7일 보고서 생성"}
          </button>
        </div>
        {loading && <Progress label="실데이터를 집계하고 보고서를 작성하는 중 (최대 1분)" />}
        {err && <p className="rp-error" role="alert">{err}</p>}
      </section>

      {report?.html && (
        <section className="rp-card rp-preview">
          <div className="rp-preview-head">
            <h2>{deviceLabel ? `${label} · ${deviceLabel}` : label} 주간 보고서</h2>
            <div className="rp-download-group">
              <button type="button" className="rp-download-btn" onClick={download}>
                HTML 다운로드
              </button>
              <button type="button" className="rp-download-btn rp-download-btn-pdf"
                onClick={downloadPdf} disabled={pdfLoading}>
                {pdfLoading ? "PDF 변환 중…" : "PDF 다운로드"}
              </button>
            </div>
          </div>
          <iframe ref={previewFrameRef} className="rp-iframe" srcDoc={report.html}
            title={`${deviceLabel || label} 주간 보고서`} onLoad={measurePreview}
            style={previewHeight ? { height: `${previewHeight}px` } : undefined} />
        </section>
      )}
      </div>

    </div>
  );
}
