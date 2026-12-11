# 프론트엔드 2단계 빌드 — node로 Vite 빌드 후 nginx로 정적 서빙
FROM node:20-alpine AS build
WORKDIR /fe
COPY app/frontend/package.json app/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY app/frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY app/frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /fe/dist /usr/share/nginx/html
