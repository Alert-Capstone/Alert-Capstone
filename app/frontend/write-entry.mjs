import { existsSync, writeFileSync } from 'node:fs';

const entry = new URL('./index.html', import.meta.url);
const map = new URL('./public/local-map.js', import.meta.url);

writeFileSync(entry, `<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>미리알림</title>
</head>
<body>
  <div id="root"></div>
  ${existsSync(map) ? '<script src="/local-map.js"></script>' : ''}
  <script type="module" src="/src/main.tsx"></script>
</body>
</html>
`);
