from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlparse

from app.graph.state import BankAgentState
from app.models import BankComparisonData, BankOption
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

        return {
            "grounding_summary": search_res.get("grounding_summary", ""),
            "web_search_queries": search_res.get("web_search_queries", []),
            "grounding_chunks": search_res.get("grounding_chunks", []),
            "candidate_urls": candidate_urls,
        }

    async def scrape_banks(self, state: BankAgentState) -> dict[str, Any]:
        by_domain: dict[str, list[dict[str, str]]] = {}
        for source in state.get("candidate_urls", []):
            domain = (urlparse(source["url"]).hostname or "").removeprefix("www.")
            if domain:
                by_domain.setdefault(domain, []).append(source)

        self.supabase.update_assistant_message(
            state["message_id"],
            status="scraping",
            status_detail=f"Buscando y leyendo PDFs en paralelo para {len(by_domain)} dominios candidatos...",
        )

        semaphore = asyncio.Semaphore(4)

        async def research(domain: str, sources: list[dict[str, str]]):
            async with semaphore:
                return await self._research_bank(state, domain, sources)

        results = await asyncio.gather(*(
            research(domain, sources) for domain, sources in by_domain.items()
        ), return_exceptions=True)
        pages = []
        options: list[dict[str, Any]] = []
        search_queries = list(state.get("web_search_queries", []))
        for domain, result in zip(by_domain, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BaseException):
                logger.warning("Falló la investigación de %s: %s", domain, result)
                continue
            bank_pages, option, queries = result
            pages.extend(bank_pages)
            search_queries.extend(queries)
            if option:
                options.append(option.model_dump())

        return {"scraped_pages": pages, "bank_options": options, "web_search_queries": search_queries}

    async def _research_bank(
        self, state: BankAgentState, domain: str, sources: list[dict[str, str]],
    ) -> tuple[list[dict[str, Any]], BankOption | None, list[str]]:
        queries = []
        pdf_sources = [source for source in sources if is_pdf_url(source["url"])]
        try:
            search = await self.gemini.search_with_grounding(
                refined_query=state["refined_query"],
                country=state.get("country", "Latinoamérica"),
                extraction_instructions=state["extraction_instructions"],
                pdf_only=True,
                bank_domain=domain,
            )
            queries = search["web_search_queries"]
            found = await self.scraper.resolve_grounding_urls(
                search["grounding_chunks"], max_urls=2, pdf_only=True, bank_domain=domain,
            )
            pdf_sources = list({
                source["url"]: source for source in [*found, *pdf_sources]
            }.values())
        except Exception:
            logger.warning("Falló la búsqueda PDF para %s", domain, exc_info=True)

        if not pdf_sources:
            return [], None, queries

        pages = await self.scraper.scrape_urls(
            targets=pdf_sources[:2],
            message_id=state["message_id"],
            user_id=state["user_id"],
        )
        readable = [
            page for page in pages if page.get("scrape_status") in ("success", "cached")
            and page.get("raw_markdown")
        ]
        if not readable:
            return pages, None, queries

        try:
            comparison = await self.gemini.synthesize_answer(
                question=state["user_question"],
                summary=state.get("summary", ""),
                recent_messages=state.get("recent_messages", []),
                extraction_instructions=(
                    f"{state['extraction_instructions']}\n"
                    f"Evalúa solo el banco que opera oficialmente el dominio {domain}. "
                    "Devuelve como máximo una opción para el producto solicitado. "
                    "Si el dominio no pertenece al banco, o el PDF no respalda el producto, devuelve cero opciones."
                ),
                scraped_pages=readable,
                grounding_summary="",
            )
        except Exception:
            logger.warning("Falló la extracción para %s", domain, exc_info=True)
            return pages, None, queries

        readable_urls = {page["url"] for page in readable}
        option = next((row for row in comparison.options if row.source_url in readable_urls), None)
        return pages, option, queries

    async def synthesize_answer(self, state: BankAgentState) -> dict[str, Any]:
        self.supabase.update_assistant_message(
            state["message_id"],
            status="analyzing",
            status_detail="Reuniendo las filas respaldadas por PDFs oficiales...",
        )

        by_bank: dict[str, BankOption] = {}
        for data in state.get("bank_options", []):
            option = BankOption.model_validate(data)
            by_bank.setdefault(" ".join(option.bank_name.casefold().split()), option)
        options = list(by_bank.values())
        if len(options) > 1:
            summary = f"Encontré {len(options)} bancos con información del producto respaldada por PDFs oficiales."
        elif options:
            summary = f"Solo encontré un PDF aplicable, de {options[0].bank_name}. La evidencia disponible no permite comparar bancos."
        else:
            summary = "No encontré PDFs oficiales legibles que respaldaran una opción para esta consulta."

        comparison = BankComparisonData(summary_answer=summary, options=options)
        return {"final_answer": summary, "extracted_data": comparison.model_dump()}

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
