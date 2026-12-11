// Progress 컴포넌트 — 로딩 상태용 인디터미닛 프로그레스바.
// 라벨(선택) 아래 가는 트랙 위를 그라데이션 바가 좌우로 흐른다.
import "./Progress.css";

export default function Progress({ label }: { label?: string }) {
  return (
    <div className="prog" role="status" aria-label={label || "불러오는 중"}>
      {label && <span className="prog-label">{label}</span>}
      <div className="prog-track">
        <div className="prog-bar" />
      </div>
    </div>
  );
}
