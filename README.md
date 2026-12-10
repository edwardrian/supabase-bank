# BankRadar AI — Scraping Bancario en Tiempo Real

Aplicativo full-stack para investigar y comparar productos bancarios (créditos vehiculares, hipotecarios, préstamos, tasas TEA/TCEA) usando:

- **Crawl4AI (`AsyncWebCrawler`)**: scraping concurrente de páginas oficiales de bancos con limpieza Markdown.
- **Gemini `gemini-3.1-flash-lite` + Google Search Grounding**: refinamiento de consultas, búsqueda en Google, extracción comparativa, evaluación y resumen de memoria.
- **LangGraph + LangSmith**: grafo simple con nodo de evaluación/reintento acotado, trazabilidad completa y feedback de usuario vinculado por `run_id`.
- **Redis**: memoria persistente larga (`summary` acumulativo + últimos mensajes) con respaldo duradero en PostgreSQL.
- **Supabase (Auth Magic Link + Postgres RLS + Realtime)**:
  - **Publishable Key (Frontend)**: login por correo (Magic Link), lectura propia con RLS y recepción en tiempo real (`postgres_changes`).
  - **Secret Key (Backend FastAPI)**: validación de JWT, registro de consultas, escritura de estados intermedios, páginas scrapeadas y memoria.

---

## 1. Configurar Supabase

1. Abre el **SQL Editor** de tu proyecto en Supabase y ejecuta [supabase/migrations/001_initial_schema.sql](supabase/migrations/001_initial_schema.sql).
2. En **Authentication → URL Configuration**, añade `http://localhost:3000/auth/callback` en **Redirect URLs** y habilita **Email / Magic Link**.
3. Copia tus llaves desde **Project Settings → API**:
   - **Publishable / anon key** → `frontend/.env.local`
   - **Secret / service_role key** → `backend/.env`

---

## 2. Levantar Redis local

```bash
docker compose up -d
```

---

## 3. Ejecutar Backend (Python / FastAPI + Crawl4AI + LangGraph)

```bash
cd backend
cp .env.example .env
# Edita .env con GEMINI_API_KEY, SUPABASE_URL, SUPABASE_SECRET_KEY y variables LANGSMITH_* (LANGSMITH_AGENT_ID=supabase-banks, LANGSMITH_AGENT_ENVIRONMENT=local)

uv venv --python 3.13
uv pip install -e ".[dev]"
.venv/bin/crawl4ai-setup

.venv/bin/uvicorn app.main:app --reload --port 8000
```

Pruebas del grafo y memoria:

```bash
cd backend
.venv/bin/pytest
```

---

## 4. Ejecutar Frontend (Next.js + Magic Link + Realtime)

```bash
cd frontend
cp .env.local.example .env.local
# Edita .env.local con NEXT_PUBLIC_SUPABASE_URL y NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY

npm install
npm run dev
```

Abre [http://localhost:3000](http://localhost:3000), ingresa tu correo para recibir el **Magic Link** y realiza tu consulta bancaria en tiempo real.
