from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from langsmith import uuid7

from app.auth import get_current_user, get_supabase_repo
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
from app.services.redis_memory import RedisConversationMemory
from app.services.supabase_client import SupabaseRepository

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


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
