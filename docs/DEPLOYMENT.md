# DICE Deployment Guide (Render Free + Supabase Free + Tauri Sidecar)

This guide covers deploying DICE in a split cloud/desktop topology:

- **Cloud Backend (Render Free Web Service, Docker):** Runs FastAPI (`backend/Dockerfile` + `backend/requirements-server.txt`) with `DICE_STORAGE_BACKEND=supabase`, `DICE_BROWSER_MODE=remote`, `DICE_AUTH_REQUIRED=true`, and Gemini + Tavily + ElevenLabs APIs. Playwright is excluded from the server image to keep the container small and within Render's 512 MB RAM limit.
- **Database & Auth (Supabase Free):** Hosts PostgreSQL (`research_sessions`, `research_events`, `processed_commands`) with Row Level Security (RLS) and Supabase Auth JWT issuance.
- **Desktop Client (Tauri + Local Playwright Sidecar):** Runs the Vite/React UI and a local headed-Chromium sidecar (`sidecar/`) on the user's machine. When `DICE_BROWSER_MODE=remote`, the cloud backend delegates browser open/capture/close commands to the desktop app over WebSocket, and the desktop app executes them in the local sidecar.

---

## 1. Supabase Free Setup

### 1.1 Create a Project
1. Sign in to [Supabase](https://supabase.com/) and create a new project on the **Free** plan.
2. Save the database password you choose during project creation.

### 1.2 Apply the Database Schema & RLS Policies
Run the migration in `supabase/migrations/0001_initial_schema.sql`:

- **Via Supabase Dashboard (recommended):**
  1. Open **SQL Editor** in your Supabase project.
  2. Paste the full contents of `supabase/migrations/0001_initial_schema.sql`.
  3. Click **Run** and confirm it completes with no errors.
- **Via `psql`:**
  ```bash
  psql "<DIRECT_OR_POOLER_CONNECTION_STRING>" -f supabase/migrations/0001_initial_schema.sql
  ```

### 1.3 Get the Transaction Pooler `DATABASE_URL`
Render Free services connect best through Supabase's **Transaction Pooler** (PgBouncer, port `6543`):
1. In Supabase, go to **Project Settings -> Database -> Connection string**.
2. Select **Transaction pooler** (port `6543`).
3. Copy the URI and ensure `?sslmode=require` is appended:
   ```text
   postgresql://postgres.<project-ref>:<db-password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require
   ```
   > **Note:** `PostgresSessionStore` configures `psycopg_pool.ConnectionPool` with `prepare_threshold=None`, which is required for PgBouncer transaction pooling.

### 1.4 Get Auth URL, JWT Secret, and JWKS URL
1. In Supabase, go to **Project Settings -> API**:
   - **Project URL** -> `SUPABASE_URL` and `VITE_SUPABASE_URL` (e.g. `https://<project-ref>.supabase.co`)
   - **anon / public key** -> `VITE_SUPABASE_ANON_KEY` (safe for client apps)
   - **Legacy JWT Secret** (under **JWT Settings**, if using HS256) -> `SUPABASE_JWT_SECRET`
   - **JWKS URL** (for RS256/ES256 verification) -> `SUPABASE_JWKS_URL`:
     ```text
     https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
     ```
2. **Never** use or commit the `service_role` key in the backend, frontend, or repository.

### 1.5 Verify Row Level Security (RLS)
In Supabase **SQL Editor**, verify that RLS is enabled and policies exist on all three tables:
```sql
SELECT tablename, rowsecurity
FROM pg_tables
WHERE schemaname = 'public'
  AND tablename IN ('research_sessions', 'research_events', 'processed_commands');
```
All three rows must return `rowsecurity = true`. Check policies:
```sql
SELECT tablename, policyname, cmd
FROM pg_policies
WHERE schemaname = 'public'
  AND tablename IN ('research_sessions', 'research_events', 'processed_commands')
ORDER BY tablename, policyname;
```
Each table should have `SELECT`, `INSERT`, `UPDATE`, and `DELETE` policies enforcing `auth.uid() = user_id`.

---

## 2. Render Free Deployment (Blueprint)

### 2.1 Deploy via `render.yaml`
1. Push this repository to GitHub.
2. In the [Render Dashboard](https://dashboard.render.com/), click **New -> Blueprint** and select your repository.
3. Render reads `render.yaml` at the repo root and creates the `dice-backend` Docker web service (`plan: free`, `dockerfilePath: ./backend/Dockerfile`, `dockerContext: ./backend`, `healthCheckPath: /health`).

### 2.2 Configure Secret Environment Variables (`sync: false`)
`render.yaml` sets non-secret production defaults (`DICE_ENV=production`, `DICE_STORAGE_BACKEND=supabase`, `DICE_BROWSER_MODE=remote`, `DICE_AUTH_REQUIRED=true`, `DICE_LLM_PROVIDER=gemini`, `DICE_RESEARCH_ENGINE_MODE=real`).

In the Render service **Environment** tab, fill in all `sync: false` variables:

| Variable | Value / Notes |
| --- | --- |
| `DATABASE_URL` | Supabase Transaction Pooler URI (port `6543`, `?sslmode=require`) |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_JWT_SECRET` | Supabase JWT secret (if HS256 tokens are issued) |
| `SUPABASE_JWKS_URL` | `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` |
| `DICE_ALLOWED_ORIGINS` | Comma-separated frontend origins, e.g. `https://tauri.localhost,http://localhost:1420` |
| `GEMINI_API_KEY` | Google AI Studio API key |
| `TAVILY_API_KEY` | Tavily Search API key |
| `ELEVENLABS_API_KEY` | ElevenLabs API key (for STT/TTS) |
| `ELEVENLABS_VOICE_ID` | ElevenLabs voice ID |

### 2.3 Health Checks & Free-Tier Behavior
- **Liveness:** `GET /health/live` returns `200` as soon as uvicorn is serving (used by Docker `HEALTHCHECK`).
- **Overall Health:** `GET /health` returns `200` when healthy and `503` if PostgreSQL is unreachable (used by Render `healthCheckPath`).
- **Readiness:** `GET /health/ready` checks both database and LLM readiness.
- **15-Minute Spin-Down:** Render Free web services spin down after 15 minutes of no inbound HTTP/WS traffic. The first request after spin-down triggers a cold start (~30–60 seconds). The desktop `ResearchClient` uses exponential backoff reconnection and `request_state` (`lastSeq`) catch-up to recover cleanly.

---

## 3. Desktop Tauri + Local Playwright Sidecar Setup

### 3.1 Install Sidecar Dependencies & Chromium
From the repository root:
```bash
python -m pip install -r backend/requirements.txt
# If sidecar/requirements.txt exists:
python -m pip install -r sidecar/requirements.txt
python -m playwright install chromium
```

### 3.2 Configure Frontend & Tauri for Remote Cloud Backend
1. Copy `.env.example` to `.env` at the repository root and set:
   ```dotenv
   VITE_BACKEND_URL=https://<your-render-service>.onrender.com
   VITE_SUPABASE_URL=https://<project-ref>.supabase.co
   VITE_SUPABASE_ANON_KEY=<your-supabase-anon-key>
   VITE_SIDECAR_URL=http://127.0.0.1:8765
   ```
2. When launching the Tauri desktop app against the remote Render backend, set `DICE_BACKEND_URL` in your environment so `src-tauri/src/backend.rs` skips spawning a local FastAPI process and only manages the local Playwright sidecar:
   ```powershell
   $env:DICE_BACKEND_URL = "https://<your-render-service>.onrender.com"
   npm run tauri dev
   ```
3. For **local-only development** (no Supabase/Render):
   - Copy `backend/.env.example` to `backend/.env` (keeps `DICE_STORAGE_BACKEND=file`, `DICE_BROWSER_MODE=local`, `DICE_AUTH_REQUIRED=false`).
   - Leave `VITE_BACKEND_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY` empty in root `.env`.

---

## 4. GitHub Actions CI/CD Secrets

### 4.1 Deterministic CI (`.github/workflows/ci.yml`)
`ci.yml` runs on every push to `main` and every pull request with **no secrets required** (provider keys and `DATABASE_URL` are explicitly blanked in top-level `env`). Jobs:
- `frontend`: `npx tsc --noEmit` and `npm test`
- `backend`: `pytest app/tests -q` on Python 3.11 & 3.12
- `sidecar`: `PYTHONPATH=backend pytest sidecar/tests -q`
- `docker-build`: builds `backend/Dockerfile` and verifies `GET /health/live` inside a running container
- `research`: `pytest research/tests -q` with cached Playwright Chromium
- `rust`: `cargo check --locked` and `cargo test --locked`

### 4.2 Render Auto-Deploy (`.github/workflows/deploy-render.yml`)
`deploy-render.yml` runs on `push` to `main` or manual `workflow_dispatch`. Configure in **GitHub Repository Settings -> Secrets and variables -> Actions**:
- **Secret `RENDER_DEPLOY_HOOK_URL`**: Copy from Render Service **Settings -> Deploy Hook**. If unset, the workflow safely skips triggering a deploy.
- **Variable (or Secret) `RENDER_SERVICE_URL`**: Your live Render URL (e.g. `https://dice-backend.onrender.com`). When set, the workflow polls `<RENDER_SERVICE_URL>/health` until it returns HTTP `200`.

---

## 5. Verification Checklist

1. **Local Docker image & health check:**
   ```bash
   docker build -f backend/Dockerfile -t dice-backend:local backend
   docker run -d --name dice-verify -p 18000:8000 \
     -e DICE_STORAGE_BACKEND=file \
     -e DICE_BROWSER_MODE=remote \
     -e DICE_AUTH_REQUIRED=false \
     dice-backend:local
   curl -fsS http://127.0.0.1:18000/health/live
   curl -fsS http://127.0.0.1:18000/health
   docker rm -f dice-verify
   ```
2. **Live Render health & DB connectivity:**
   ```bash
   curl -fsS https://<your-render-service>.onrender.com/health
   curl -fsS https://<your-render-service>.onrender.com/health/ready
   ```
   Confirm `"status": "healthy"` and database status is healthy.
3. **Auth enforcement:**
   ```bash
   # Expect 401 when DICE_AUTH_REQUIRED=true and no Bearer token is sent:
   curl -i https://<your-render-service>.onrender.com/api/sessions
   ```
4. **Desktop + Sidecar end-to-end:**
   - Sign in with a Supabase Auth user in the Tauri app.
   - Start a research query; confirm `browser.open_source` opens headed Chromium via the local sidecar, highlighting captures the selection via `browser.capture_selection`, and `browser.close` closes the browser cleanly.
   - Reload or reconnect and confirm sessions/events persist in Supabase PostgreSQL.
