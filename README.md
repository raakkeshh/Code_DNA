# CodeDNA

Which parts of a Python repository deserve another look after a function changes? CodeDNA maps dependencies, traces possible effects and lets you search the source using ordinary language.

## Try a small change

Imagine that `checkout()` calls `total()`, which calls `apply_discount()`. Select `apply_discount` for impact analysis. The direct caller to review is `total`. Follow the graph one step further to find `checkout`. This example illustrates a review path. Only running tests can establish how the behavior changed.

## How it works

```mermaid
flowchart TD
 A[Python repository] --> B[Parse source with Python AST]
 B --> C[Build NetworkX dependency graph]
 B --> D[Index code with Sentence Transformers]
 C --> E[Trace callers and inspect dependencies]
 D --> F[Search code and retrieve source passages]
 E --> G[FastAPI]
 F --> G
 G --> H[React and Vite interface]
```

The graph answers structural questions about callers. Embeddings help find relevant code when a query uses different words from the implementation. For a generated answer, check the cited files before acting on it. Dynamic imports and runtime dispatch can hide relationships from static analysis.

## Local development

Start MongoDB locally on port 27017 or set `MONGODB_URI` in your shell. Review [configuration](backend/api/config.py) for storage and provider options. Use Python 3.11 and Node.js with npm. From the repository root in PowerShell, start the API in one terminal.

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn api.app:app --reload
```

In another terminal, start the interface.

```powershell
cd frontend
npm install
npm run dev
```

Open the URL printed by Vite. Check [API health](http://127.0.0.1:8000/api/health), [readiness](http://127.0.0.1:8000/api/ready) and [interactive API docs](http://127.0.0.1:8000/docs). If the frontend uses a different origin, check the API’s allowed origins. Model downloads and provider configuration may be needed for search and generated answers.

## API guide

Use a repository ID from an analysis that has finished. The interactive docs describe request bodies and authentication.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/repositories/{repo_id}/graph` | Inspect dependency nodes and links |
| POST | `/api/repositories/{repo_id}/impact` | Trace possible effects of a change |
| GET | `/api/repositories/{repo_id}/quality` | Review quality findings |
| POST | `/api/repositories/{repo_id}/search` | Find related code |
| POST | `/api/repositories/{repo_id}/ask` | Ask a question about the repository |
| POST | `/api/repositories/{repo_id}/ask/stream` | Receive an answer incrementally |

## Development checks

From `backend`, run `.\.venv\Scripts\python.exe -m pytest`. From `frontend`, run `npm test` and `npm run build`.

When serving a built interface from FastAPI, refreshing a client route should load the app. An unknown API route should still return a 404. [The application entry point](backend/api/app.py) handles this distinction.

[Analysis routes](backend/api/routers/analysis.py) · [Search and Q&A routes](backend/api/routers/intelligence.py) · [Frontend scripts](frontend/package.json) · [Rakesh](https://github.com/raakkeshh)
