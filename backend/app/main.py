from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from hmac import compare_digest
import logging
from time import perf_counter
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials
from langsmith import uuid7
from pydantic import HttpUrl
from starlette.concurrency import run_in_threadpool

from app.auth import bearer_scheme, get_current_user, get_supabase_repo
from app.config import get_settings
from app.graph.workflow import run_bank_research_graph
from app.models import (
    AuthenticatedUser,
    ChatAcceptedResponse,
    ChatRequest,
    CreateConversationRequest,
    FeedbackRequest,
    FeedbackResponse,
    InstantAuthRequest,
    InstantAuthResponse,
)
from app.services.langsmith_service import LangSmithFeedbackService
from app.services.llamaparse import (
    LlamaParseError, LlamaParseResult, LlamaParseTimeout, TIER, parse_with_llamaparse,
)
from app.services.pdf_markdown import PdfConversionError, convert_pdf_to_markdown, count_pdf_pages
from app.services.redis_memory import RedisConversationMemory
from app.services.supabase_client import SupabaseRepository
from app.services.tariff_catalog import parse_tariff_month, tariff_key

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
MAX_PDF_BYTES = 10 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.supabase_repo = SupabaseRepository(settings)
    app.state.redis_memory = RedisConversationMemory(settings)
    app.state.langsmith_service = LangSmithFeedbackService(settings)
    app.state.background_tasks = set()

    redis_ok = await app.state.redis_memory.ping()
    if settings.llm_provider.strip().lower() == "cerebras" and not settings.cerebras_api_key.strip():
        logger.warning(
            "LLM_PROVIDER=cerebras pero falta CEREBRAS_API_KEY; usando fallback Gemini (%s)",
            settings.gemini_model,
        )
    logger.info(
        "Backend iniciado | provider=%s | llm_model=%s | search_model=%s | redis=%s | langsmith=%s",
        settings.active_llm_provider,
        settings.active_llm_model,
        settings.gemini_model,
        "conectado" if redis_ok else "fallback_supabase",
        "activo" if app.state.langsmith_service.enabled else "inactivo",
    )
    yield
    # Cancelar tareas pendientes al apagar limpiamente
    for task in list(app.state.background_tasks):
        task.cancel()
    await app.state.redis_memory.close()


settings = get_settings()
app = FastAPI(
    title="Asistente Bancario AI (Crawl4AI + Gemini 3.1 Flash-Lite + LangGraph)",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health(request: Request):
    redis_ok = await request.app.state.redis_memory.ping()
    cfg = request.app.state.settings
    return {
        "status": "ok",
        "llm_provider": cfg.active_llm_provider,
        "llm_model": cfg.active_llm_model,
        "cerebras_configured": bool(cfg.cerebras_api_key.strip()),
        "cerebras_model": cfg.cerebras_model,
        "gemini_model": cfg.gemini_model,
        "redis_connected": redis_ok,
        "langsmith_enabled": request.app.state.langsmith_service.enabled,
        "langsmith_agent_id": cfg.langsmith_agent_id,
        "langsmith_environment": cfg.langsmith_agent_environment,
    }


PdfProvider = Literal["local", "llamaparse"]
PDF_REQUEST_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
    }
}


def _require_pdf_content_type(request: Request) -> None:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/pdf":
        raise HTTPException(status_code=415, detail="Envía el PDF con Content-Type: application/pdf.")


async def _read_pdf(request: Request) -> bytearray:
    document = bytearray()
    async for chunk in request.stream():
        if len(document) + len(chunk) > MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="El PDF supera el límite de 10 MiB.")
        document.extend(chunk)
    return document


def _llamaparse_key() -> str:
    api_key = get_settings().llama_cloud_api_key.get_secret_value().strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="Configura LLAMA_CLOUD_API_KEY en el servidor.")
    return api_key


async def _convert_pdf(
    document: bytearray, provider: PdfProvider, api_key: str = "",
) -> tuple[str, LlamaParseResult | None]:
    try:
        if provider == "local":
            return await run_in_threadpool(convert_pdf_to_markdown, document), None
        page_count = await run_in_threadpool(count_pdf_pages, document)
        parsed = await parse_with_llamaparse(document, page_count, api_key)
        return parsed.markdown, parsed
    except PdfConversionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LlamaParseTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except LlamaParseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def require_tariff_publisher(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    token = get_settings().tariff_publish_token.get_secret_value()
    if not token:
        raise HTTPException(status_code=503, detail="La publicación de tarifarios está deshabilitada.")
    if credentials is None or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(
            status_code=401, detail="Se requiere el token de publicación de tarifarios.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.post(
    "/api/documents/pdf-to-markdown",
    response_class=Response,
    openapi_extra=PDF_REQUEST_BODY,
    responses={
        200: {"description": "Descarga Markdown", "content": {"text/markdown": {}}},
        413: {"description": "PDF demasiado grande"},
        415: {"description": "Se requiere application/pdf"},
        422: {"description": "PDF inválido, protegido o sin texto extraíble"},
        502: {"description": "La conversión con LlamaParse falló"},
        503: {"description": "LlamaParse no está configurado"},
        504: {"description": "LlamaParse superó el tiempo de espera"},
    },
)
async def download_pdf_markdown(
    request: Request,
    provider: PdfProvider = "local",
) -> Response:
    """Convierte el cuerpo binario de un PDF en una descarga Markdown."""
    _require_pdf_content_type(request)
    api_key = _llamaparse_key() if provider == "llamaparse" else ""
    document = await _read_pdf(request)

    started = perf_counter()
    headers = {"Cache-Control": "no-store", "X-PDF-Provider": provider}
    markdown, parsed = await _convert_pdf(document, provider, api_key)
    if parsed is None:
        headers["Content-Disposition"] = 'attachment; filename="documento.md"'
    else:
        headers.update({
            "Content-Disposition": 'attachment; filename="documento-llamaparse.md"',
            "X-LlamaParse-Job-Id": parsed.job_id,
            "X-LlamaParse-Tier": TIER,
        })
        if parsed.credits is not None:
            headers["X-LlamaParse-Credits"] = str(parsed.credits)

    headers["Server-Timing"] = f"pdf;dur={(perf_counter() - started) * 1000:.1f}"
    return Response(content=markdown, media_type="text/markdown", headers=headers)


@app.post(
    "/api/documents/bank-tariffs",
    openapi_extra=PDF_REQUEST_BODY,
    dependencies=[Depends(require_tariff_publisher)],
)
async def publish_bank_tariff(
    request: Request,
    bank: Annotated[str, Query(min_length=1, max_length=150)],
    country: Annotated[str, Query(min_length=1, max_length=100)],
    effective_month: Annotated[str, Query(min_length=7, max_length=7)],
    provenance: Annotated[str, Query(min_length=1, max_length=500)],
    source_url: Annotated[HttpUrl | None, Query()] = None,
    provider: PdfProvider = "local",
    repo: SupabaseRepository = Depends(get_supabase_repo),
):
    """Publica una referencia mensual a un tarifario verificado por el operador."""
    _require_pdf_content_type(request)
    try:
        month = parse_tariff_month(effective_month)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="La vigencia debe tener el formato AAAA-MM.") from exc

    bank_key, country_key = tariff_key(bank), tariff_key(country)
    if not bank_key or not country_key or not provenance.strip():
        raise HTTPException(status_code=422, detail="Indica banco, país y procedencia del documento.")
    if source_url and (source_url.username or source_url.password):
        raise HTTPException(status_code=422, detail="Usa una URL de origen sin credenciales.")

    document = await _read_pdf(request)
    digest = sha256(document).hexdigest()
    reference = {
        "bank_name": bank.strip(),
        "bank_key": bank_key,
        "country": country.strip(),
        "country_key": country_key,
        "effective_month": month.isoformat(),
        "provenance": provenance.strip(),
        "source_url": str(source_url) if source_url else None,
        "sha256": digest,
        "provider": provider,
    }
    try:
        if not await run_in_threadpool(repo.has_tariff_document, digest, provider):
            api_key = _llamaparse_key() if provider == "llamaparse" else ""
            markdown, parsed = await _convert_pdf(document, provider, api_key)
            await run_in_threadpool(
                repo.save_tariff_document, digest, provider, bytes(document), markdown,
                parsed.job_id if parsed else None,
            )
        return await run_in_threadpool(repo.publish_tariff_reference, reference)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("No se pudo publicar el tarifario %s", digest)
        raise HTTPException(
            status_code=502, detail="No se pudo guardar el tarifario. Puedes reintentar el mismo envío.",
        ) from exc


@app.post("/api/auth/instant", response_model=InstantAuthResponse)
async def instant_email_login(
    body: InstantAuthRequest,
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    """Acceso inmediato solo con correo (sin esperar Magic Link por email)."""
    email = body.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ingresa un correo electrónico válido.",
        )
    try:
        token_data = supabase_repo.create_instant_login_token(email)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Error generando acceso inmediato para %s", email)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"No se pudo iniciar sesión inmediata: {exc}",
        ) from exc
    return InstantAuthResponse(**token_data)


@app.get("/api/conversations")
async def list_conversations(
    user: AuthenticatedUser = Depends(get_current_user),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    return {"conversations": supabase_repo.list_conversations(user.id)}


@app.post("/api/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: CreateConversationRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    title = (body.title or "").strip() or "Nueva consulta bancaria"
    conv = supabase_repo.create_conversation(user.id, title=title)
    return {"conversation": conv}


@app.delete("/api/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    deleted = supabase_repo.delete_conversation(conversation_id, user.id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversación no encontrada")
    await request.app.state.redis_memory.delete_conversation(user.id, conversation_id)
    return {"ok": True, "conversation_id": conversation_id}


@app.post(
    "/api/chat",
    response_model=ChatAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_chat_query(
    body: ChatRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    """Recibe una consulta, la registra en Supabase (Secret Key) y lanza el grafo LangGraph.

    El cliente recibe los estados paso a paso y la respuesta final mediante Supabase Realtime.
    """
    question = body.question.strip()
    conversation_id = body.conversation_id

    if conversation_id:
        existing = supabase_repo.get_conversation(conversation_id, user.id)
        if not existing:
            raise HTTPException(status_code=404, detail="Conversación no encontrada")
    else:
        conv = supabase_repo.create_conversation(user.id, title=question[:60])
        conversation_id = conv["id"]

    langsmith_run_id = str(uuid7())
    user_msg = supabase_repo.create_user_message(conversation_id, user.id, question)
    assistant_msg = supabase_repo.create_assistant_placeholder(
        conversation_id=conversation_id,
        user_id=user.id,
        langsmith_run_id=langsmith_run_id,
    )

    task = asyncio.create_task(
        run_bank_research_graph(
            user_id=user.id,
            conversation_id=conversation_id,
            message_id=assistant_msg["id"],
            user_question=question,
            langsmith_run_id=langsmith_run_id,
            supabase_repo=supabase_repo,
            redis_memory=request.app.state.redis_memory,
            settings=request.app.state.settings,
            max_urls=body.max_urls,
        )
    )
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)

    return ChatAcceptedResponse(
        conversation_id=conversation_id,
        user_message_id=user_msg["id"],
        assistant_message_id=assistant_msg["id"],
        langsmith_run_id=langsmith_run_id,
        status="pending",
    )


@app.post("/api/feedback", response_model=FeedbackResponse)
async def submit_feedback(
    body: FeedbackRequest,
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
):
    """Guarda el feedback (👍/👎 + comentario) en Supabase y lo envía a LangSmith por run_id."""
    msg = supabase_repo.get_message(body.message_id, user.id)
    if not msg:
        raise HTTPException(status_code=404, detail="Mensaje no encontrado")

    supabase_repo.upsert_feedback(
        message_id=body.message_id,
        user_id=user.id,
        score=body.score,
        comment=(body.comment or "").strip() or None,
    )

    langsmith_synced = False
    run_id = msg.get("langsmith_run_id")
    if run_id:
        normalized_score = 1.0 if body.score == 1 else 0.0
        langsmith_synced = request.app.state.langsmith_service.record_feedback(
            run_id=str(run_id),
            key="user_feedback",
            score=normalized_score,
            comment=(body.comment or "").strip() or None,
        )

    return FeedbackResponse(
        ok=True,
        message_id=body.message_id,
        langsmith_synced=langsmith_synced,
    )
