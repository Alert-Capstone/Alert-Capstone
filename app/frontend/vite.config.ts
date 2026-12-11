// Vite 빌드 설정 — React 플러그인, 개발 시 /api는 백엔드(8000)로 프록시
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": "http://localhost:8000" },
  },
});
