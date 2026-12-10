from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from app.config import Settings, get_settings
from app.graph.nodes import BankGraphNodes
from app.graph.state import BankAgentState
from app.services.gemini_service import GeminiBankService
from app.services.langsmith_service import LangSmithFeedbackService
from app.services.redis_memory import RedisConversationMemory
from app.services.scraper_service import BankScraperService
from app.services.supabase_client import SupabaseRepository

logger = logging.getLogger(__name__)


def _should_retry_or_finish(
    state: BankAgentState,
) -> Literal["refine_query", "update_memory"]:
    evaluation = state.get("evaluation") or {}
    passed = bool(evaluation.get("passed", True))
    retries = int(state.get("retries", 0))
    max_retries = int(state.get("max_retries", 1))

    if not passed and retries <= max_retries:
        logger.info(
            "Evaluador solicitó reintento (%s/%s): %s",
            retries,
            max_retries,
            evaluation.get("feedback"),
        )
        return "refine_query"
    return "update_memory"


def build_bank_graph(nodes: BankGraphNodes):
    """Construye el grafo simple de investigación bancaria con ciclo de feedback acotado."""
    workflow = StateGraph(BankAgentState)

    workflow.add_node("load_memory", nodes.load_memory)
    workflow.add_node("refine_query", nodes.refine_query)
    workflow.add_node("search_google", nodes.search_google)
    workflow.add_node("scrape_banks", nodes.scrape_banks)
    workflow.add_node("synthesize_answer", nodes.synthesize_answer)
    workflow.add_node("evaluate_response", nodes.evaluate_response)
    workflow.add_node("update_memory", nodes.update_memory)

    workflow.add_edge(START, "load_memory")
    workflow.add_edge("load_memory", "refine_query")
    workflow.add_edge("refine_query", "search_google")
    workflow.add_edge("search_google", "scrape_banks")
    workflow.add_edge("scrape_banks", "synthesize_answer")
    workflow.add_edge("synthesize_answer", "evaluate_response")
    workflow.add_conditional_edges(
        "evaluate_response",
        _should_retry_or_finish,
        {
            "refine_query": "refine_query",
            "update_memory": "update_memory",
        },
    )
    workflow.add_edge("update_memory", END)

    return workflow.compile()


async def run_bank_research_graph(
    *,
    user_id: str,
    conversation_id: str,
    message_id: str,
    user_question: str,
    langsmith_run_id: str,
    supabase_repo: SupabaseRepository,
    redis_memory: RedisConversationMemory,
    settings: Settings | None = None,
    max_urls: int | None = None,
) -> dict[str, Any] | None:
    """Ejecuta el grafo con `run_id` determinista para tracing y feedback en LangSmith."""
    cfg = settings or get_settings()
    effective_max_urls = max(1, min(15, max_urls or cfg.max_urls_to_scrape))
    gemini_service = GeminiBankService(cfg)
    scraper_service = BankScraperService(cfg, supabase_repo=supabase_repo)
    langsmith_service = LangSmithFeedbackService(cfg)

    nodes = BankGraphNodes(
        supabase_repo=supabase_repo,
        redis_memory=redis_memory,
        gemini_service=gemini_service,
        scraper_service=scraper_service,
        langsmith_service=langsmith_service,
    )
    compiled_graph = build_bank_graph(nodes)

    initial_state: BankAgentState = {
        "user_id": user_id,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "langsmith_run_id": langsmith_run_id,
        "max_urls": effective_max_urls,
        "messages": [{"role": "user", "content": user_question}],
        "user_question": user_question,
        "retries": 0,
        "max_retries": cfg.max_graph_retries,
    }

    run_config = {
        "run_id": langsmith_run_id,
        "run_name": "bank_research_workflow",
        "configurable": {
            "thread_id": conversation_id,
        },
        "tags": [
            "bank-scraper",
            "crawl4ai",
            cfg.active_llm_provider,
            cfg.active_llm_model,
            cfg.gemini_model,
            cfg.langsmith_agent_id,
            cfg.langsmith_agent_environment,
        ],
        "metadata": {
            "thread_id": conversation_id,
            "session_id": conversation_id,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "llm_provider": cfg.active_llm_provider,
            "llm_model": cfg.active_llm_model,
            "search_model": cfg.gemini_model,
            "max_urls": effective_max_urls,
            "agent_id": cfg.langsmith_agent_id,
            "environment": cfg.langsmith_agent_environment,
        },
    }

    try:
        return await compiled_graph.ainvoke(initial_state, config=run_config)
    except Exception as exc:
        logger.exception("Error en ejecución del grafo LangGraph (message_id=%s)", message_id)
        try:
            supabase_repo.update_assistant_message(
                message_id,
                status="failed",
                status_detail="Ocurrió un error al procesar la consulta",
                error_message=str(exc)[:600],
            )
        except Exception as db_exc:
            logger.error("No se pudo marcar el mensaje como failed en Supabase: %s", db_exc)
        return None
