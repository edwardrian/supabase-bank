from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from app.graph.state import BankAgentState
from app.services.gemini_service import GeminiBankService
from app.services.langsmith_service import LangSmithFeedbackService
from app.services.redis_memory import RedisConversationMemory
from app.services.scraper_service import BankScraperService, is_pdf_url
from app.services.supabase_client import SupabaseRepository

logger = logging.getLogger(__name__)


class BankGraphNodes:
    """Nodos del grafo simple de LangGraph con actualizaciones en vivo vía Supabase Realtime."""

    def __init__(
        self,
        *,
        supabase_repo: SupabaseRepository,
        redis_memory: RedisConversationMemory,
        gemini_service: GeminiBankService,
        scraper_service: BankScraperService,
        langsmith_service: LangSmithFeedbackService,
    ) -> None:
        self.supabase = supabase_repo
        self.memory = redis_memory
        self.gemini = gemini_service
        self.scraper = scraper_service
        self.langsmith = langsmith_service

    async def load_memory(self, state: BankAgentState) -> dict[str, Any]:
        conversation = self.supabase.get_conversation(
            state["conversation_id"], state["user_id"]
        )
        fallback_summary = (conversation or {}).get("summary", "") or ""
        fallback_messages = self.supabase.get_recent_messages(
            state["conversation_id"], state["user_id"], limit=8
        )
        mem = await self.memory.load(
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            fallback_summary=fallback_summary,
            fallback_messages=fallback_messages,
        )
        return {
            "summary": mem["summary"],
            "recent_messages": mem["recent_messages"],
            "is_first_turn": len(mem["recent_messages"]) == 0 and not mem["summary"],
            "retries": state.get("retries", 0),
        }

    def _model_label(self) -> str:
        label = getattr(self.gemini, "active_model_label", None)
        return label if isinstance(label, str) and label else "Gemini 3.1 Flash-Lite"

    async def refine_query(self, state: BankAgentState) -> dict[str, Any]:
        attempt = state.get("retries", 0) + 1
        model_label = self._model_label()
        detail = (
            f"Afinando tu consulta e instrucciones de extracción con {model_label}..."
            if attempt == 1
            else f"Re-afinando la búsqueda con {model_label} tras la evaluación de calidad del grafo..."
        )
        self.supabase.update_assistant_message(
            state["message_id"],
            status="refining",
            status_detail=detail,
        )

        refined = await self.gemini.refine_query(
            question=state["user_question"],
            summary=state.get("summary", ""),
            recent_messages=state.get("recent_messages", []),
            evaluator_feedback=state.get("evaluator_feedback"),
        )

        refined_dict = refined.model_dump()
        self.supabase.update_assistant_message(
            state["message_id"],
            refined_query=refined_dict,
        )
        return {
            "refined_query": refined.refined_query,
            "extraction_instructions": refined.extraction_instructions,
            "country": refined.country,
            "product_type": refined.product_type,
            "conversation_title": refined.conversation_title,
        }

    async def search_google(self, state: BankAgentState) -> dict[str, Any]:
        self.supabase.update_assistant_message(
            state["message_id"],
            status="searching",
            status_detail=f"Buscando en Google con Grounding: «{state['refined_query'][:90]}»",
        )

        search_res = await self.gemini.search_with_grounding(
            refined_query=state["refined_query"],
            country=state.get("country", "Latinoamérica"),
            extraction_instructions=state["extraction_instructions"],
        )

        candidate_urls = await self.scraper.resolve_grounding_urls(
            search_res.get("grounding_chunks", []),
            max_urls=state.get("max_urls"),
        )

        limit = state.get("max_urls")
        pdf_hosts = {
            urlparse(source["url"]).hostname for source in candidate_urls if is_pdf_url(source["url"])
        }
        web_hosts = {
            urlparse(source["url"]).hostname for source in candidate_urls if not is_pdf_url(source["url"])
        }
        if not pdf_hosts or web_hosts - pdf_hosts:
            self.supabase.update_assistant_message(
                state["message_id"],
                status="searching",
                status_detail="Buscando documentos bancarios oficiales en PDF...",
            )
            try:
                pdf_search = await self.gemini.search_with_grounding(
                    refined_query=state["refined_query"],
                    country=state.get("country", "Latinoamérica"),
                    extraction_instructions=state["extraction_instructions"],
                    pdf_only=True,
                )
                pdf_sources = await self.scraper.resolve_grounding_urls(
                    pdf_search["grounding_chunks"], max_urls=limit, pdf_only=True,
                )
                search_res = {
                    **search_res,
                    "web_search_queries": search_res.get("web_search_queries", []) + pdf_search["web_search_queries"],
                    "grounding_chunks": search_res.get("grounding_chunks", []) + pdf_search["grounding_chunks"],
                }
                if pdf_sources:
                    unique_sources = {
                        source["url"]: source for source in [*pdf_sources, *candidate_urls]
                    }
                    pdf_by_host = {}
                    for source in unique_sources.values():
                        if is_pdf_url(source["url"]):
                            host = urlparse(source["url"]).hostname
                            pdf_by_host.setdefault(host, source)
                    preferred_pdfs = list(pdf_by_host.values())
                    preferred_urls = {source["url"] for source in preferred_pdfs}
                    remaining_sources = [
                        source for source in unique_sources.values()
                        if source["url"] not in preferred_urls
                    ]
                    candidate_urls = (preferred_pdfs + remaining_sources)[:limit]
            except Exception:
                logger.warning("Falló la búsqueda de documentos bancarios en PDF", exc_info=True)

        return {
            "grounding_summary": search_res.get("grounding_summary", ""),
            "web_search_queries": search_res.get("web_search_queries", []),
            "grounding_chunks": search_res.get("grounding_chunks", []),
            "candidate_urls": candidate_urls,
        }

    async def scrape_banks(self, state: BankAgentState) -> dict[str, Any]:
        targets = state.get("candidate_urls", [])
        count = len(targets)
        pdf_count = sum(is_pdf_url(target["url"]) for target in targets)
        detail = (
            f"Consultando {count} fuentes bancarias ({pdf_count} PDF)..."
            if count > 0
            else "No se resolvieron URLs directas; usando datos verificados de Google Search Grounding..."
        )
        self.supabase.update_assistant_message(
            state["message_id"],
            status="scraping",
            status_detail=detail,
        )

        scraped = await self.scraper.scrape_urls(
            targets=targets,
            message_id=state["message_id"],
            user_id=state["user_id"],
        )
        return {"scraped_pages": scraped}

    async def synthesize_answer(self, state: BankAgentState) -> dict[str, Any]:
        model_label = self._model_label()
        self.supabase.update_assistant_message(
            state["message_id"],
            status="analyzing",
            status_detail=f"Extrayendo tasas, requisitos y comparando bancos con {model_label}...",
        )

        scraped_pages = state.get("scraped_pages", [])
        read_pdf_urls = {
            page["url"] for page in scraped_pages
            if is_pdf_url(page["url"])
            and page.get("scrape_status") in ("success", "cached")
            and page.get("raw_markdown")
        }

        comparison = await self.gemini.synthesize_answer(
            question=state["user_question"],
            summary=state.get("summary", ""),
            recent_messages=state.get("recent_messages", []),
            extraction_instructions=state["extraction_instructions"],
            scraped_pages=scraped_pages,
            grounding_summary=state.get("grounding_summary", ""),
        )

        verified_options = [
            option for option in comparison.options if option.source_url in read_pdf_urls
        ]
        if len(verified_options) != len(comparison.options):
            summary = (
                "La tabla incluye los bancos con información extraída de un PDF oficial."
                if verified_options
                else "No encontré un PDF oficial legible que respaldara las opciones para esta consulta."
            )
            comparison = comparison.model_copy(update={
                "options": verified_options,
                "summary_answer": summary,
                "recommendations": [],
            })

        return {
            "final_answer": comparison.summary_answer,
            "extracted_data": comparison.model_dump(),
        }

    async def evaluate_response(self, state: BankAgentState) -> dict[str, Any]:
        self.supabase.update_assistant_message(
            state["message_id"],
            status="evaluating",
            status_detail="Evaluando calidad y cobertura de la respuesta (LangGraph + LangSmith)...",
        )

        scraped_ok = sum(
            1
            for p in state.get("scraped_pages", [])
            if p.get("scrape_status") in ("success", "cached")
        )
        eval_res = await self.gemini.evaluate_response(
            question=state["user_question"],
            refined_query=state.get("refined_query", ""),
            final_answer=state.get("final_answer", ""),
            extracted_data=state.get("extracted_data", {}),
            scraped_success_count=scraped_ok,
        )
        eval_dict = eval_res.model_dump()

        # Registrar evaluación automática en LangSmith asociada al mismo run_id
        self.langsmith.record_feedback(
            run_id=state.get("langsmith_run_id", ""),
            key="auto_quality_check",
            score=float(eval_res.score),
            comment=eval_res.feedback,
        )

        current_retries = state.get("retries", 0)
        next_retries = current_retries if eval_res.passed else current_retries + 1

        return {
            "evaluation": eval_dict,
            "evaluator_feedback": None if eval_res.passed else eval_res.feedback,
            "retries": next_retries,
        }

    async def update_memory(self, state: BankAgentState) -> dict[str, Any]:
        new_summary = await self.gemini.update_summary(
            previous_summary=state.get("summary", ""),
            user_question=state["user_question"],
            assistant_answer=state.get("final_answer", ""),
        )

        # 1. Guardar memoria persistente larga en Redis (summary + ventana reciente)
        await self.memory.save_turn(
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            user_message=state["user_question"],
            assistant_message=state.get("final_answer", ""),
            new_summary=new_summary,
            existing_recent=state.get("recent_messages", []),
        )

        # 2. Respaldar summary (y título en el primer turno) en Supabase
        title = state.get("conversation_title") if state.get("is_first_turn") else None
        self.supabase.update_conversation_memory(
            conversation_id=state["conversation_id"],
            user_id=state["user_id"],
            summary=new_summary,
            title=title,
        )

        # 3. Publicar respuesta final -> dispara Supabase Realtime al frontend
        self.supabase.update_assistant_message(
            state["message_id"],
            status="completed",
            status_detail="Consulta completada",
            content=state.get("final_answer", ""),
            extracted_data=state.get("extracted_data", {}),
            evaluation_feedback=state.get("evaluation", {}),
        )
        return {
            "summary": new_summary,
            "messages": [
                {"role": "user", "content": state["user_question"]},
                {"role": "assistant", "content": state.get("final_answer", "")},
            ],
        }
