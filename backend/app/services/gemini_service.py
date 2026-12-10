from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from google import genai
from google.genai import types
from langsmith import traceable

from app.config import Settings, get_settings
from app.models import BankComparisonData, EvaluationResult, RefinedQueryResult
from app.prompts.templates import (
    EVALUATE_RESPONSE_SYSTEM,
    GROUNDED_SEARCH_PROMPT,
    REFINE_QUERY_SYSTEM,
    SUMMARY_UPDATE_SYSTEM,
    SYNTHESIZE_SYSTEM,
)

logger = logging.getLogger(__name__)


def _format_recent_messages(recent_messages: list[dict[str, Any]]) -> str:
    if not recent_messages:
        return "(Sin mensajes previos)"
    lines = []
    for msg in recent_messages[-8:]:
        role = "Usuario" if msg.get("role") == "user" else "Asistente"
        text = (msg.get("content") or "").strip()
        if len(text) > 500:
            text = text[:500] + "..."
        lines.append(f"- {role}: {text}")
    return "\n".join(lines)


class GeminiBankService:
    """Servicio de IA sobre `gemini-3.1-flash-lite` + Google Search Grounding."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: genai.Client | None = None

    @property
    def client(self) -> genai.Client:
        if self._client is None:
            if not self.settings.gemini_api_key:
                raise RuntimeError("Falta GEMINI_API_KEY en backend/.env")
            self._client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._client

    @traceable(run_type="llm", name="GeminiRefineQuery")
    async def refine_query(
        self,
        *,
        question: str,
        summary: str,
        recent_messages: list[dict[str, Any]],
        evaluator_feedback: str | None = None,
    ) -> RefinedQueryResult:
        prompt_parts = [
            f"Memoria acumulada (summary):\n{summary or '(Sin historial previo)'}",
            f"\nÚltimos mensajes:\n{_format_recent_messages(recent_messages)}",
            f"\nPregunta actual del cliente:\n{question}",
        ]
        if evaluator_feedback:
            prompt_parts.append(
                f"\nRetroalimentación de intento previo (corrige esto en la nueva búsqueda):\n{evaluator_feedback}"
            )

        def _call() -> RefinedQueryResult:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents="\n".join(prompt_parts),
                config=types.GenerateContentConfig(
                    system_instruction=REFINE_QUERY_SYSTEM,
                    response_mime_type="application/json",
                    response_schema=RefinedQueryResult,
                    temperature=0.2,
                ),
            )
            if response.parsed is not None:
                return response.parsed
            return RefinedQueryResult.model_validate_json(response.text or "{}")

        return await asyncio.to_thread(_call)

    @traceable(run_type="tool", name="GeminiGoogleSearchGrounding")
    async def search_with_grounding(
        self,
        *,
        refined_query: str,
        country: str,
        extraction_instructions: str,
    ) -> dict[str, Any]:
        """Usa Gemini 3.1 Flash-Lite con Google Search Grounding para descubrir URLs bancarias."""
        prompt = GROUNDED_SEARCH_PROMPT.format(
            refined_query=refined_query,
            country=country,
            extraction_instructions=extraction_instructions,
        )

        def _call() -> dict[str, Any]:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.2,
                ),
            )
            chunks: list[dict[str, str]] = []
            web_queries: list[str] = []

            candidates = getattr(response, "candidates", None) or []
            if candidates:
                grounding_meta = getattr(candidates[0], "grounding_metadata", None)
                if grounding_meta:
                    raw_queries = getattr(grounding_meta, "web_search_queries", None) or []
                    web_queries = [str(q) for q in raw_queries]
                    raw_chunks = getattr(grounding_meta, "grounding_chunks", None) or []
                    for chunk in raw_chunks:
                        web = getattr(chunk, "web", None)
                        if web and getattr(web, "uri", None):
                            chunks.append(
                                {
                                    "uri": str(web.uri),
                                    "title": str(getattr(web, "title", "") or ""),
                                }
                            )

            return {
                "grounding_summary": (response.text or "").strip(),
                "web_search_queries": web_queries,
                "grounding_chunks": chunks,
            }

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="GeminiSynthesizeBankAnswer")
    async def synthesize_answer(
        self,
        *,
        question: str,
        summary: str,
        recent_messages: list[dict[str, Any]],
        extraction_instructions: str,
        scraped_pages: list[dict[str, Any]],
        grounding_summary: str,
    ) -> BankComparisonData:
        pages_context_blocks = []
        for idx, page in enumerate(scraped_pages, start=1):
            if page.get("scrape_status") in ("success", "cached") and page.get("raw_markdown"):
                pages_context_blocks.append(
                    f"### Fuente {idx}: {page.get('bank_name') or 'Sitio web'}\n"
                    f"URL: {page['url']}\n"
                    f"Estado scraping: {page['scrape_status']}\n"
                    f"Contenido extraído (Markdown):\n{page['raw_markdown']}\n"
                )
            else:
                pages_context_blocks.append(
                    f"### Fuente {idx}: {page.get('bank_name') or page.get('url')}\n"
                    f"URL: {page.get('url')}\n"
                    f"Estado scraping: falló ({page.get('error_message') or 'sin detalle'})\n"
                )

        pages_block = "\n---\n".join(pages_context_blocks) or "(Ninguna página pudo scrapearse directamente)"

        prompt = (
            f"Memoria acumulada (summary):\n{summary or '(Sin historial previo)'}\n\n"
            f"Historial reciente:\n{_format_recent_messages(recent_messages)}\n\n"
            f"Pregunta del cliente:\n{question}\n\n"
            f"Instrucciones de extracción:\n{extraction_instructions}\n\n"
            f"Resumen inicial obtenido vía Google Search Grounding (respaldo):\n{grounding_summary or '(Vacío)'}\n\n"
            f"Páginas scrapeadas con Crawl4AI:\n{pages_block}"
        )

        def _call() -> BankComparisonData:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYNTHESIZE_SYSTEM,
                    response_mime_type="application/json",
                    response_schema=BankComparisonData,
                    temperature=0.2,
                ),
            )
            if response.parsed is not None:
                return response.parsed
            return BankComparisonData.model_validate_json(response.text or "{}")

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="GeminiEvaluateResponse")
    async def evaluate_response(
        self,
        *,
        question: str,
        refined_query: str,
        final_answer: str,
        extracted_data: dict[str, Any],
        scraped_success_count: int,
    ) -> EvaluationResult:
        prompt = (
            f"Pregunta original: {question}\n"
            f"Consulta afinada usada: {refined_query}\n"
            f"Páginas scrapeadas con éxito: {scraped_success_count}\n"
            f"Opciones estructuradas extraídas: {json.dumps(extracted_data.get('options', []), ensure_ascii=False)}\n\n"
            f"Respuesta generada:\n{final_answer}"
        )

        def _call() -> EvaluationResult:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=EVALUATE_RESPONSE_SYSTEM,
                    response_mime_type="application/json",
                    response_schema=EvaluationResult,
                    temperature=0.1,
                ),
            )
            if response.parsed is not None:
                return response.parsed
            return EvaluationResult.model_validate_json(response.text or "{}")

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="GeminiUpdateSummary")
    async def update_summary(
        self,
        *,
        previous_summary: str,
        user_question: str,
        assistant_answer: str,
    ) -> str:
        prompt = (
            f"Summary anterior:\n{previous_summary or '(Vacío — primera interacción)'}\n\n"
            f"Nueva pregunta del usuario:\n{user_question}\n\n"
            f"Respuesta entregada:\n{assistant_answer[:2500]}"
        )

        def _call() -> str:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SUMMARY_UPDATE_SYSTEM,
                    temperature=0.2,
                ),
            )
            return (response.text or previous_summary or "").strip()

        return await asyncio.to_thread(_call)
