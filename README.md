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

## Comparar la conversión PDF a Markdown

`POST /api/documents/pdf-to-markdown` acepta el PDF como cuerpo binario, con
`Content-Type: application/pdf`. Admite solicitudes sin sesión y archivos de
hasta 10 MiB y 100 páginas. `provider=local` es el valor predeterminado.
Para `provider=llamaparse`, configura `LLAMA_CLOUD_API_KEY` con una clave de
tu cuenta en el entorno del backend o en su archivo ignorado `backend/.env`.
La clave de LlamaCloud se usa exclusivamente en el backend. Este proveedor
envía el PDF a LlamaCloud con el nivel Agentic, OCR en español e inglés y
tablas HTML dentro del Markdown para conservar celdas combinadas. LlamaCloud
aplica su propia [retención de archivos y resultados][llamaparse-retention].

Con el backend local en el puerto 8000, ejecuta desde un directorio para los resultados:

```sh
curl -fSL -o pichincha-diciembre-2026.pdf \
  'https://www.pichincha.com/sites/default/files/documents/2026-12/tarifario-web-diciembre-2026-3.pdf'

curl -fsS -D local.headers -o local.md -w 'Local: %{time_total} s\n' \
  -H 'Content-Type: application/pdf' \
  --data-binary @pichincha-diciembre-2026.pdf \
  'http://localhost:8000/api/documents/pdf-to-markdown?provider=local'

curl -fsS -D llamaparse.headers -o llamaparse.md -w 'LlamaParse: %{time_total} s\n' \
  -H 'Content-Type: application/pdf' \
  --data-binary @pichincha-diciembre-2026.pdf \
  'http://localhost:8000/api/documents/pdf-to-markdown?provider=llamaparse'
```

- **Fidelidad.** En la página 8 revisa que, para Consumo vehículos, el plazo
  de 48 meses y USD 11.490 queden en la misma fila que el 15,60 % nominal
  de la entidad y el 16,77 % efectivo anual máximo del BCE, bajo sus
  encabezados respectivos. Busca la nota «Valores referenciales». En la
  página 10, compara «Aclaraciones cargos asociados a crédito» y «Notas
  aclaratorias» contra la imagen del original, incluyendo la nota sobre
  impuestos y gastos notariales.
- **Tiempo.** `curl` mide el tiempo HTTP total en segundos. `Server-Timing`
  mide desde la validación del PDF hasta el resultado, en milisegundos.
  Guarda ambos valores e indica si LlamaCloud pudo reutilizar su caché.
- **Costo.** No hay cargo externo de conversión local. Agentic cuesta
  10 créditos por página según la [tarifa publicada][llamaparse-pricing].
  Para 25 páginas, la estimación de una conversión nueva es de 250 créditos.
  Consulta `X-LlamaParse-Credits` si la facturación ya se registró. Si el
  encabezado falta, busca el trabajo en tu cuenta con `X-LlamaParse-Job-Id`.

Para comparar el tamaño del contexto sin llamar a un LLM, usa el mismo
tokenizador, la misma pregunta y la misma respuesta de referencia. Instala
`tiktoken` en el entorno de medición y ejecuta en el directorio de resultados:

```sh
python - <<'PY'
from pathlib import Path
import tiktoken

encoding = tiktoken.get_encoding("o200k_base")
question = "Para Consumo vehículos a 48 meses por USD 11.490, indica la tasa nominal de la entidad y la tasa efectiva anual máxima del BCE. Cita la página."
answer = "Página 8. La tasa nominal de la entidad es 15,60 % y la tasa efectiva anual máxima del BCE es 16,77 %."
for name in ("local", "llamaparse"):
    path = Path(f"{name}.md")
    if not path.exists():
        continue
    markdown = path.read_text(encoding="utf-8")
    prompt = f"Responde usando este documento.\n\n{markdown}\n\nPregunta: {question}"
    print(name, "tokens de entrada:", len(encoding.encode_ordinary(prompt)))
    print(name, "tokens de respuesta fija:", len(encoding.encode_ordinary(answer)))
PY
```

Estos conteos excluyen el formato interno de mensajes del proveedor y el
razonamiento del modelo. Para medir uso real de un LLM, envía cada prompt por
separado al mismo modelo con la misma configuración, registra los tokens de
entrada y salida reportados por su API y comprueba la respuesta contra la
referencia antes de comparar el costo.

[llamaparse-retention]: https://developers.llamaindex.ai/llamaparse/general/data_retention/
[llamaparse-pricing]: https://developers.llamaindex.ai/llamaparse/general/pricing/

## Catálogo mensual de tarifarios de BankRadar

1. Ejecuta [`002_tariff_catalog.sql`](supabase/migrations/002_tariff_catalog.sql) en el SQL Editor del mismo proyecto de Supabase usado por el backend, después de `001_initial_schema.sql`. La migración crea el bucket privado `bank-tariffs` y las tablas del catálogo.
2. Genera un token con `openssl rand -hex 32`, guárdalo como `TARIFF_PUBLISH_TOKEN` en `backend/.env` y reinicia FastAPI. Comparte el token solo con los operadores que verifican la procedencia de los tarifarios. Para el comando de carga, define la variable del mismo nombre en tu terminal.
3. Envía los bytes del PDF a FastAPI. Este ejemplo usa el documento de Banco Internacional de diciembre de 2026.

```bash
curl --fail-with-body --silent --show-error \
  --request POST \
  --url 'http://localhost:8000/api/documents/bank-tariffs' \
  --url-query 'bank=Banco Internacional' \
  --url-query 'country=Ecuador' \
  --url-query 'effective_month=2026-12' \
  --url-query 'provenance=Copia aportada para el catálogo de BankRadar' \
  --url-query 'provider=local' \
  --header "Authorization: Bearer ${TARIFF_PUBLISH_TOKEN}" \
  --header 'Content-Type: application/pdf' \
  --data-binary "@$HOME/Downloads/TarifarioNuevoFormatoPizarraMarcadeAguaDic26.pdf"
```

Si dispones de una URL de origen verificada, añádela con `--url-query 'source_url=…'`. Puedes elegir `provider=llamaparse` con `LLAMA_CLOUD_API_KEY` configurada. El backend conserva el PDF original por SHA-256 y el Markdown por huella y proveedor. Reenviar los mismos bytes, banco, país, mes y proveedor devuelve la misma referencia. Cargar otros bytes para ese mes conserva ambas versiones. Publicar el mismo archivo para otro mes reutiliza el PDF y su conversión.

LangGraph busca primero la referencia del mes pedido o la última disponible al mes actual. Para comparaciones, puede completar la cobertura con búsquedas web. La respuesta muestra el mes y la página del tarifario, con enlace al origen cuando se registró.
