# CodeDNA Deployment & Operations Guide

> **Note:** For cloud deployment on Render, use the unified single-container setup in [DEPLOYMENT_GUIDE.md](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/docs/DEPLOYMENT_GUIDE.md) and root [Dockerfile](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/Dockerfile) / [render.yaml](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/render.yaml).

## 1. Local Development (Windows PowerShell)

### Backend Setup & Launch
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn api.app:app --host 127.0.0.1 --port 8000 --reload
```
API docs will be available at `http://127.0.0.1:8000/docs`.

### Frontend Setup & Launch
```powershell
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```
Open `http://127.0.0.1:5173`. Vite proxies `/api/*` requests directly to `http://127.0.0.1:8000`.

### Production Frontend Build
```powershell
cd frontend
npm run test
npm run build
```

---

## 2. Docker & Docker Compose Deployment

Copy `.env.example` to `.env` at the repository root and customize values if needed (never commit `.env`):

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

- **Frontend UI + Nginx Reverse Proxy**: `http://localhost:8080`
- **Backend FastAPI Docs**: `http://localhost:8000/docs`
- **Persistent Volumes**:
  - `codedna_data` -> `/app/data` (analyzed repository snapshots, AST/graph/quality reports, vector indexes)
  - `codedna_hf_cache` -> `/app/hf_cache` (cached SentenceTransformer weights so container restarts stay fast/offline)

Stop services cleanly:
```powershell
docker compose down
```

---

## 3. Local Ollama & Optional Remote Providers

### Local Ollama
1. Install Ollama (`https://ollama.com`) on the host machine and pull a coding model:
   ```powershell
   ollama pull qwen2.5-coder:7b
   ```
2. In `.env`, configure:
   ```env
   CODEDNA_DEFAULT_LLM_PROVIDER=ollama
   CODEDNA_LLM_MODEL=qwen2.5-coder:7b
   CODEDNA_OLLAMA_BASE_URL=http://localhost:11434
   ```
   *(When running backend inside Docker Desktop against host Ollama, `docker-compose.yml` defaults `CODEDNA_OLLAMA_BASE_URL` to `http://host.docker.internal:11434`.)*

### Optional Remote OpenAI-Compatible Endpoint
```env
CODEDNA_ALLOW_REMOTE=true
CODEDNA_OPENAI_BASE_URL=https://api.openai.com/v1
CODEDNA_LLM_API_KEY=sk-your-key-here
```
API keys remain strictly server-side and are never returned to the browser.

---

## 4. Cloud Hosting & Hardware Limitations

- **Embedding Model Footprint**: PyTorch (`torch`) + `sentence-transformers/all-MiniLM-L6-v2` + FAISS CPU require roughly ~1.5–2.5 GiB RAM during indexing bursts. Small free-tier containers (512 MiB RAM) may OOM during initial indexing unless swap or a >= 2 GiB instance is provisioned.
- **Local LLM Resource Requirements**: Running quantized 7B models via Ollama typically requires 6–8+ GiB RAM/VRAM and is best kept on local workstations or GPU instances. On small CPU-only cloud hosts, use `retrieval_only`, `mock` demo mode, or an explicitly opted-in remote OpenAI-compatible API.
- **Multi-Tenant / Public Deployments**: Enable `CODEDNA_API_TOKEN`, enforce HTTPS via an external reverse proxy/ingress, lower `CODEDNA_RATE_LIMIT_EXPENSIVE_PER_MIN`, and restrict `CODEDNA_CORS_ORIGINS` to your production domain.
