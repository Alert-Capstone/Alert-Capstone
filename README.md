
# 미리알림 · Alert Capstone

IoT 센서 기록을 정제해 장비 상태를 조회하고, 온도·배터리 및 열화상 특징의 변화를 전망하는 캡스톤 프로젝트입니다. React 화면에서 대시보드, 자연어 질의, 기록 재생, 자동 보고서를 제공합니다.

## 무엇을 할 수 있나요?

- **데이터 처리** · CSV를 검증·정제하고 DuckDB로 조회할 수 있는 Parquet 스냅샷을 생성합니다.
- **온도·배터리 예측** · 최근 6개의 5분 구간을 사용해 5~30분 뒤 값을 계산합니다. 채널별로 Ridge 회귀와 현재값 유지 방식을 비교해 고르고, 센서별 허용 범위 이탈과 이미 관측된 변화 신호를 보여줍니다.
- **열화상 특징 예측** · 5초 구간의 RGB 격자 특징으로 최대 30초 뒤 특징을 전망합니다. 예측과 실제 관측의 차이가 지속되는지도 표시합니다.
- **조회·보고** · FastAPI가 등록된 조회 경로를 실행합니다. React에서 결과를 탐색하고 보고서를 생성할 수 있습니다. LLM 질의 보완은 별도 설정이 필요한 선택 기능입니다.

## 로컬 데모

Python 3.12와 Docker Compose가 필요합니다. 저장소 루트에서 실행합니다.

~~~sh
python -m pip install -r requirements.txt
python scripts/generate_demo.py
docker compose -f app/docker-compose.yml up --build -d
~~~

브라우저에서 [http://localhost:8080](http://localhost:8080)을 엽니다. [온도 예측](http://localhost:8080/#numeric-dashboard)과 [열화상 예측](http://localhost:8080/#prediction)에서 생성한 가상 기록을 확인할 수 있습니다. 데모 스크립트는 실제 입력 없이 가상 센서와 영상 기록을 만들고 두 예측 모델을 학습합니다. 종료할 때는 `docker compose -f app/docker-compose.yml down`을 실행합니다.

## 코드 구성

| 경로 | 역할 |
| --- | --- |
| `pipeline/` | 센서 ETL과 마트 품질 검사 |
| `query/` | 조회, 상태 집계와 보고서 생성 |
| `prediction/` | 수치·영상 모델과 예측 API |
| `app/` | FastAPI, React, Docker Compose |
| `scripts/` | 로컬 합성 입력 생성과 오프라인 모델 학습 |

실제 현장 도면과 장비 매핑은 설치별 자료입니다. 공개 데모에서는 장비 목록과 예측 그래프로 동작을 확인할 수 있습니다. 예측과 변화 표시는 점검 대상 선별을 돕는 기록 기반 결과입니다.

## 저장소에 넣을 수 있는 자료

소스 코드와 이 README만 공유합니다. 실제 센서 및 영상 원본, 마트·DB, 모델 파일, 집계 결과·보고서, 현장명·장비 식별자·도면, 키와 로컬 설정은 올리지 않습니다. 합성 데모 출력도 로컬 `data_in/`과 `data_out/`에 생성됩니다.

커밋 전에는 `git diff --cached --name-only`로 파일 목록을 확인하고, `git diff --cached`에서 소스에 붙여 넣은 데이터·식별자·비밀값을 점검합니다. `.gitignore`는 보조 수단이며, 이미 추적되거나 커밋된 파일에는 소급 적용되지 않습니다.
