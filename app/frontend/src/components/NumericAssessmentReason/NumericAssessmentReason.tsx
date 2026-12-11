// NumericAssessmentReason: 실제 예측값과 허용 경계를 비교해 판정 이유를 설명.
import './NumericAssessmentReason.css';

type Assessment = { acceptable_lower: number; acceptable_upper: number; direction: string;
  lower?: number; upper?: number; tolerance?: number };

export function assessmentLabel(assessment?: Assessment | null, current?: number | null) {
  if (!assessment) return '예측 보류';
  if (assessment.direction === 'low') return current != null && current < assessment.acceptable_lower ? '하한 미달 유지 예상' : '하한 미달 예상';
  if (assessment.direction === 'high') return current != null && current > assessment.acceptable_upper ? '상한 초과 유지 예상' : '상한 초과 예상';
  return '허용 범위 내';
}

export default function NumericAssessmentReason({ assessment, current, predicted, minutes, unit = '℃', detailed = false, persistence = false }: {
  assessment?: Assessment | null; current: number | null; predicted: number | null; minutes: number;
  unit?: string; detailed?: boolean; persistence?: boolean;
}) {
  if (!assessment || predicted == null) return null;
  const digits = unit === 'V' ? 3 : 2;
  const value = (n: number) => `${n.toFixed(digits)}${unit}`;
  const low = assessment.direction === 'low', high = assessment.direction === 'high';
  const outside = low || high;
  const boundary = low ? assessment.acceptable_lower : assessment.acceptable_upper;
  const distance = Math.abs(predicted - boundary);
  const distanceText = distance > 0 && distance < 10 ** -digits ? `${value(10 ** -digits)} 미만` : value(distance);
  const already = current != null && (low ? current < boundary : high && current > boundary);
  return <div className={`nar${outside ? ' nar-outside' : ''}`}>
    <p><strong>{outside ? '이탈 이유' : '판정 이유'}</strong> · {minutes}분 뒤 {value(predicted)}{outside
      ? `가 허용 ${low ? '하한' : '상한'} ${value(boundary)}보다 ${distanceText} ${low ? '낮습니다' : '높습니다'}.`
      : `가 허용 범위 ${value(assessment.acceptable_lower)}~${value(assessment.acceptable_upper)} 안에 있습니다.`}</p>
    {outside && already && <p>현재 {value(current!)}도 이 범위를 벗어나 있어, 이탈 상태가 이어질 것으로 예상합니다.</p>}
    {detailed && <>
      {assessment.lower != null && assessment.upper != null && assessment.tolerance != null && <p>센서의 해당 시간대 학습 범위 {value(assessment.lower)}~{value(assessment.upper)}에 허용 여유 ±{value(assessment.tolerance)}를 더해 판단합니다.</p>}
      {persistence && <p>이 센서는 검증 오차가 더 작았던 ‘현재값 유지’ 방식으로 예측하므로 현재값과 예측값이 같습니다.</p>}
      {outside && <p>이탈은 현재보다 얼마나 오르내리는지가 아니라, 센서별 허용 범위를 벗어나는지로 판단합니다.</p>}
    </>}
  </div>;
}
