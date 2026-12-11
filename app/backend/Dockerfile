# 빌드 컨텍스트 = 저장소 루트 (query 패키지 포함을 위해)
FROM python:3.12-slim

WORKDIR /srv
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY app/backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps chromium

COPY query/ query/
COPY pipeline/ pipeline/
COPY prediction/ prediction/
COPY app/backend/main.py .

ENV MARTS_DIR=/data
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
