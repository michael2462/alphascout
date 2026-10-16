# AlphaScout dashboard

React + TypeScript + Vite + Tailwind + shadcn/ui. Every screen shows the PAPER TRADING banner,
and data surfaces carry a data-source badge (live / delayed / historical / mock / unavailable).

```powershell
npm run dev          # http://127.0.0.1:5173, proxies /api and /health to 127.0.0.1:8000
npm run build        # typecheck + production build
npx playwright test  # e2e against the docker compose stack on :8080
```

Screens other than Overview show "Not implemented yet" until their backend milestone exists.
