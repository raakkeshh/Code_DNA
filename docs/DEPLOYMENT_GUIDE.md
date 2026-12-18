# CodeDNA Deployment Guide (Local & Split Cloud Production)

CodeDNA supports three clean deployment topologies with zero hardcoded secrets and environment-driven API URLs:
1. **Local Development** (Vite + Uvicorn + optional local Ollama).
2. **Unified Container Stack** (`docker compose` with Nginx proxy -> FastAPI backend).
3. **Split Cloud Deployment** (Frontend on **Vercel**, Backend Docker container on **Render** or **AWS EC2**).

---

## 1. Environment Variables Summary

### Backend (`CODEDNA_*`)

| Variable | Default | Purpose |
|---|---|---|
| `CODEDNA_STORAGE_DIR` | `./backend/data` | Persistent storage for snapshots, `graph.json`, `quality.json`, `index/` |
| `CODEDNA_CORS_ORIGINS` | `http://localhost:5173,...` | Comma-separated allowed frontend origins (set exact Vercel URL in production) |
| `CODEDNA_API_TOKEN` | *(empty)* | Optional Bearer/`X-API-Key` token protecting all non-health endpoints |
| `CODEDNA_DEFAULT_LLM_PROVIDER` | `mock` | `mock`, `retrieval_only`, `ollama`, or `openai_compatible` |
| `CODEDNA_LLM_MODEL` | `mock-codedna-v1` | Default model identifier for selected provider |
| `CODEDNA_OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama endpoint |
| `CODEDNA_ALLOW_REMOTE` | `false` | Must be `true` for opt-in remote OpenAI-compatible generation |
| `CODEDNA_OPENAI_BASE_URL` | `https://api.openai.com/v1` | Any HTTPS OpenAI-compatible base URL (OpenAI, Groq, OpenRouter, Gemini) |
| `CODEDNA_LLM_API_KEY` | *(unset)* | Backend-only secret API key (never prefixed with `VITE_`, never sent to browser) |

### Frontend (`VITE_*`)

| Variable | Default | Purpose |
|---|---|---|
| `VITE_API_BASE_URL` | *(empty -> uses `/api`)* | Backend API base URL for split deployments (e.g., `https://codedna-api.onrender.com/api`) |

---

## 2. Option A — Local Development (Windows PowerShell)

```powershell
# Terminal 1: Backend API
cd backend
.\.venv\Scripts\python.exe -m uvicorn api.app:app --host 127.0.0.1 --port 8000 --reload --reload-dir core --reload-dir api

# Terminal 2: Frontend Dev Server (proxies /api -> 127.0.0.1:8000)
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

---

## 3. Option B — Docker Compose (Single Host / AWS EC2)

1. Copy `.env.example` to `.env` at the repository root and configure provider/CORS/token values.
2. Start both services with persistent volumes (`codedna_data`, `codedna_hf_cache`):
   ```bash
   docker compose up --build -d
   ```
3. Access the UI via Nginx on port `8080` (`http://<EC2_HOST>:8080` or place TLS termination / Caddy / Nginx in front). Nginx already configures `proxy_buffering off;` so `/api/repositories/{id}/ask/stream` NDJSON chunks stream immediately.

---

## 4. Option C — Split Deployment (Vercel Frontend + Render Backend)

### Step 1: Deploy Backend on Render
Use the root [render.yaml](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/render.yaml) blueprint (`runtime: docker`, `rootDir: backend`, `healthCheckPath: /api/health`, mounted persistent disk at `/app/data`):
1. Set `CODEDNA_STORAGE_DIR=/app/data` and `HF_HOME=/app/data/hf_cache`.
2. Set `CODEDNA_DEFAULT_LLM_PROVIDER=openai_compatible` (or `retrieval_only` if no LLM key is provided).
3. If using a hosted LLM (for example Groq `https://api.groq.com/openai/v1` + `llama-3.3-70b-versatile`, OpenRouter `https://openrouter.ai/api/v1`, or OpenAI), set:
   - `CODEDNA_ALLOW_REMOTE=true`
   - `CODEDNA_OPENAI_BASE_URL=<provider_v1_url>`
   - `CODEDNA_LLM_MODEL=<model_id>`
   - `CODEDNA_LLM_API_KEY=<secret_key>` (Render Secret Env Var)
4. Set `CODEDNA_CORS_ORIGINS=https://<your-vercel-app>.vercel.app`.
5. Optionally set `CODEDNA_API_TOKEN` for private deployments (users then enter it on the Settings page in the browser).

### Step 2: Deploy Frontend on Vercel
1. Connect the repository in Vercel with **Root Directory** set to `frontend`.
2. [frontend/vercel.json](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/vercel.json) rewrites all client routes (`/impact`, `/explorer`, `/assistant`, etc.) cleanly to `/index.html`.
3. Add Vercel Environment Variable:
   - `VITE_API_BASE_URL=https://<your-render-service>.onrender.com/api`
4. Build command: `npm run build`, Output directory: `dist`.

---

## 5. Production Security Checklist

- `.gitignore` excludes `.env`, `.env.local`, `backend/data/`, `backend/indexes/`, `.venv/`, `node_modules/`, and `dist/`.
- Never enable `CODEDNA_ALLOW_REMOTE=true` without confirming users consent to sending indexed code excerpts to that HTTPS endpoint.
- Never place `CODEDNA_LLM_API_KEY` or `CODEDNA_API_TOKEN` in `frontend/` or any `VITE_*` variable.
- Keep `CODEDNA_API_TOKEN` enabled on any public internet deployment so write/analysis/delete routes require Bearer authentication.
