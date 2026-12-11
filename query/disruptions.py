"""장애 목록: 추정 통신 공백과 장비 오류 보고를 구분. 화재 토글 제외."""
from .templates import Template, TEMPLATES, _scope_filter, _scope_binds


def build(p):
    # error_code=7은 fact_connectivity에 이미 존재하므로 obs에서 중복 추가하지 않는다.
    sql = f'''WITH entries AS (
      SELECT factory_cd, device_cd, kind,
        CASE kind WHEN 'gap_inferred' THEN '통신 공백 (추정)'
          WHEN 'trailing_open_candidate' THEN '마지막 수신 이후 공백 (종료 미확인)'
          ELSE '통신장애 보고 (error_code=7)' END AS kind_label,
        last_seen_ts AS start_ts, next_seen_ts AS end_ts,
        CASE WHEN kind='gap_inferred' THEN date_diff('second',
          greatest(last_seen_ts, CAST(? AS TIMESTAMP)),
          least(next_seen_ts, CAST(? AS TIMESTAMP))) END AS duration_seconds,
        is_estimated, is_open, CAST(NULL AS DOUBLE) AS value_num
      FROM fact_connectivity WHERE {_scope_filter()} AND (
        (kind='error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?) OR
        (kind IN ('gap_inferred','trailing_open_candidate') AND last_seen_ts < ?
          AND (next_seen_ts IS NULL OR next_seen_ts > ?)))
      UNION ALL
      SELECT factory_cd, device_cd, item_cd_norm AS kind,
        '장비 오류·경고 보고' AS kind_label, reg_dt AS start_ts, NULL AS end_ts,
        NULL AS duration_seconds, false AS is_estimated, false AS is_open, value_num
      FROM fact_event_obs WHERE {_scope_filter()} AND reg_dt >= ? AND reg_dt < ?
        AND ((item_cd_norm='error_code' AND value_num NOT IN (0,7))
          OR (item_cd_norm LIKE 'e%' AND item_cd_norm NOT IN
            ('error_code','eSystemManualA','eSystemManualB','eSystemFire','ESystemFire','fire') AND value_num=1))
    ) SELECT * FROM entries ORDER BY start_ts, factory_cd, device_cd, kind'''
    binds = [p['start'], p['end']] + _scope_binds(p)
    binds += [p['start'], p['end'], p['end'], p['start']] + _scope_binds(p)
    binds += [p['start'], p['end']]
    return [('main', sql, binds)]


TEMPLATES['disruption_list'] = Template(
    id='disruption_list', title='전체 장애 목록 (추정 통신 공백·장비 오류 보고)',
    metric={'name': '장애 관련 기록', 'unit': '행',
            'definition': '통신 공백 추정 구간과 명시적인 오류 보고. 실제 고장·화재 사건 수 아님'},
    marts=['fact_connectivity', 'fact_event_obs'], example='10월 전 매장 장애 목록',
    fixed_caveats=['추정 통신 공백과 장비 오류 보고는 유형별로 구분합니다. 화재 ON/OFF·테스트는 제외합니다.',
                   '종료 미확인 구간은 끊김 후보이며, 실제 장애 시작·종료 확정이 아닙니다.'], build=build)
