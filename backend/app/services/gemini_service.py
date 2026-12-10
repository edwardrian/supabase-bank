from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from typing import Any, TypeVar

from google import genai
from google.genai import types
from langsmith import traceable
from pydantic import BaseModel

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

TModel = TypeVar("TModel", bound=BaseModel)

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE)
_SITE_OP_RE = re.compile(r"\bsite:\S+", flags=re.IGNORECASE)
_BOOL_OP_RE = re.compile(r"\b(?:OR|AND)\b")


def _sanitize_search_query(query: str) -> str:
    """Elimina operadores `site:` / `OR` y recorta queries demasiado largas que rompen Google Search Grounding."""
    cleaned = _SITE_OP_RE.sub("", query or "")
    cleaned = _BOOL_OP_RE.sub(" ", cleaned)
    words = cleaned.split()
    return " ".join(words[:14]).strip()


def _strip_think_tags(text: str) -> str:
    """Elimina bloques <think>...</think> o fences Markdown si el modelo los emite."""
    cleaned = _THINK_TAG_RE.sub("", text or "").strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _prepare_strict_json_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Prepara un JSON Schema compatible con strict=True en Cerebras (additionalProperties=False en todos los niveles)."""
    schema = copy.deepcopy(model_cls.model_json_schema())

    def _normalize(node: Any) -> Any:
        if isinstance(node, dict):
            node.pop("default", None)
            node.pop("minimum", None)
            node.pop("maximum", None)
            node.pop("title", None)

            if node.get("type") == "object" or "properties" in node:
                props = node.get("properties")
                if isinstance(props, dict):
                    node["additionalProperties"] = False
                    node["required"] = list(props.keys())
                    for key, value in props.items():
                        props[key] = _normalize(value)

            if "$defs" in node and isinstance(node["$defs"], dict):
                for key, value in node["$defs"].items():
                    node["$defs"][key] = _normalize(value)

            if "items" in node:
                node["items"] = _normalize(node["items"])

            if "anyOf" in node and isinstance(node["anyOf"], list):
                node["anyOf"] = [_normalize(item) for item in node["anyOf"]]

        elif isinstance(node, list):
            return [_normalize(item) for item in node]

        return node

    return _normalize(schema)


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
    """Servicio híbrido de IA: Cerebras (`qwen-3.8-27b`) o Gemini para razonamiento + Gemini para Google Search Grounding."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: genai.Client | None = None
        self._cerebras_client: Any = None

    @property
    def use_cerebras(self) -> bool:
        return self.settings.active_llm_provider == "cerebras"

    @property
    def active_model_label(self) -> str:
        if self.use_cerebras:
            return f"{self.settings.cerebras_model} (Cerebras)"
        return f"{self.settings.gemini_model} (Gemini)"

    @property
    def client(self) -> genai.Client:
        if self._client is None:
            if not self.settings.gemini_api_key:
                raise RuntimeError("Falta GEMINI_API_KEY en backend/.env")
            self._client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._client

    @property
    def cerebras_client(self) -> Any:
        if self._cerebras_client is None:
            if not self.settings.cerebras_api_key:
                raise RuntimeError("Falta CEREBRAS_API_KEY en backend/.env")
            from cerebras.cloud.sdk import Cerebras

            self._cerebras_client = Cerebras(
                api_key=self.settings.cerebras_api_key,
            )
        return self._cerebras_client

    def _call_cerebras_structured(
        self,
        *,
        step_name: str,
        schema_cls: type[TModel],
        system_instruction: str,
        user_prompt: str,
        temperature: float,
    ) -> TModel:
        strict_schema = _prepare_strict_json_schema(schema_cls)
        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_prompt},
        ]
        started = time.perf_counter()
        try:
            completion = self.cerebras_client.chat.completions.create(
                model=self.settings.cerebras_model,
                messages=messages,
                temperature=temperature,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_cls.__name__,
                        "strict": True,
                        "schema": strict_schema,
                    },
                },
            )
        except Exception as strict_exc:
            logger.warning(
                "Cerebras strict json_schema falló en %s (%s); reintentando con json_object",
                step_name,
                strict_exc,
            )
            fallback_system = (
                f"{system_instruction}\n\n"
                "Responde EXCLUSIVAMENTE con un objeto JSON válido que cumpla este esquema:\n"
                f"{json.dumps(strict_schema, ensure_ascii=False)}"
            )
            completion = self.cerebras_client.chat.completions.create(
                model=self.settings.cerebras_model,
                messages=[
                    {"role": "system", "content": fallback_system},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temperature,
                response_format={"type": "json_object"},
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        usage = getattr(completion, "usage", None)
        logger.info(
            "LLM[%s] provider=cerebras model=%s latency_ms=%.1f prompt_tokens=%s completion_tokens=%s",
            step_name,
            self.settings.cerebras_model,
            elapsed_ms,
            getattr(usage, "prompt_tokens", None),
            getattr(usage, "completion_tokens", None),
        )
        raw_content = _strip_think_tags(completion.choices[0].message.content or "{}")
        return schema_cls.model_validate_json(raw_content)

    def _call_cerebras_text(
        self,
        *,
        step_name: str,
        system_instruction: str,
        user_prompt: str,
        temperature: float,
    ) -> str:
        started = time.perf_counter()
        completion = self.cerebras_client.chat.completions.create(
            model=self.settings.cerebras_model,
            messages=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        usage = getattr(completion, "usage", None)
        logger.info(
            "LLM[%s] provider=cerebras model=%s latency_ms=%.1f prompt_tokens=%s completion_tokens=%s",
            step_name,
            self.settings.cerebras_model,
            elapsed_ms,
            getattr(usage, "prompt_tokens", None),
            getattr(usage, "completion_tokens", None),
        )
        return _strip_think_tags(completion.choices[0].message.content or "")

    @traceable(run_type="llm", name="RefineQuery")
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
        user_prompt = "\n".join(prompt_parts)

        if self.use_cerebras:
            return await asyncio.to_thread(
                self._call_cerebras_structured,
                step_name="refine_query",
                schema_cls=RefinedQueryResult,
                system_instruction=REFINE_QUERY_SYSTEM,
                user_prompt=user_prompt,
                temperature=0.2,
            )

        def _call() -> RefinedQueryResult:
            started = time.perf_counter()
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=REFINE_QUERY_SYSTEM,
                    response_mime_type="application/json",
                    response_schema=RefinedQueryResult,
                    temperature=0.2,
                ),
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info(
                "LLM[refine_query] provider=gemini model=%s latency_ms=%.1f",
                self.settings.gemini_model,
                elapsed_ms,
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
        pdf_only: bool = False,
        bank_domain: str | None = None,
    ) -> dict[str, Any]:
        """Usa Gemini con Google Search Grounding para descubrir URLs bancarias reales."""
        clean_query = _sanitize_search_query(refined_query) or refined_query

        def _run_grounding(query_text: str) -> dict[str, Any]:
            prompt = GROUNDED_SEARCH_PROMPT.format(
                refined_query=query_text,
                country=country,
                extraction_instructions=extraction_instructions,
            )
            if pdf_only:
                site_filter = f" site:{bank_domain}" if bank_domain else ""
                prompt += (
                    "\nEjecuta en Google esta búsqueda de documentos: "
                    f"`{query_text} filetype:pdf{site_filter}`. "
                    "Añade términos del documento pertinente, como tarifario o ficha de producto."
                )
                if bank_domain:
                    prompt += (
                        f" Cita exclusivamente PDFs publicados en {bank_domain} para el producto indicado. "
                        "El dominio debe pertenecer a la entidad financiera que ofrece el producto."
                    )
            started = time.perf_counter()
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

            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info(
                "LLM[search_with_grounding] provider=gemini model=%s latency_ms=%.1f chunks=%d query=%r",
                self.settings.gemini_model,
                elapsed_ms,
                len(chunks),
                query_text,
            )
            return {
                "grounding_summary": (response.text or "").strip(),
                "web_search_queries": web_queries,
                "grounding_chunks": chunks,
            }

        def _call() -> dict[str, Any]:
            result = _run_grounding(clean_query)
            if not result["grounding_chunks"] and not pdf_only:
                # Fallback con consulta más simple para forzar resultados web reales
                simple_words = [w for w in clean_query.split() if len(w) > 2][:6]
                fallback_query = " ".join(simple_words)
                if country and country.lower() not in fallback_query.lower():
                    fallback_query = f"{fallback_query} {country}"
                fallback_query = f"{fallback_query} bancos tasas requisitos".strip()
                if fallback_query != clean_query:
                    logger.info("Grounding devolvió 0 chunks; reintentando con query simplificada: %r", fallback_query)
                    retry_res = _run_grounding(fallback_query)
                    if retry_res["grounding_chunks"]:
                        return retry_res
            return result

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="SynthesizeBankAnswer")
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
            f"Texto extraído de páginas y documentos:\n{pages_block}"
        )

        if self.use_cerebras:
            return await asyncio.to_thread(
                self._call_cerebras_structured,
                step_name="synthesize_answer",
                schema_cls=BankComparisonData,
                system_instruction=SYNTHESIZE_SYSTEM,
                user_prompt=prompt,
                temperature=0.2,
            )

        def _call() -> BankComparisonData:
            started = time.perf_counter()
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
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info(
                "LLM[synthesize_answer] provider=gemini model=%s latency_ms=%.1f",
                self.settings.gemini_model,
                elapsed_ms,
            )
            if response.parsed is not None:
                return response.parsed
            return BankComparisonData.model_validate_json(response.text or "{}")

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="EvaluateResponse")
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

        if self.use_cerebras:
            return await asyncio.to_thread(
                self._call_cerebras_structured,
                step_name="evaluate_response",
                schema_cls=EvaluationResult,
                system_instruction=EVALUATE_RESPONSE_SYSTEM,
                user_prompt=prompt,
                temperature=0.1,
            )

        def _call() -> EvaluationResult:
            started = time.perf_counter()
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
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info(
                "LLM[evaluate_response] provider=gemini model=%s latency_ms=%.1f",
                self.settings.gemini_model,
                elapsed_ms,
            )
            if response.parsed is not None:
                return response.parsed
            return EvaluationResult.model_validate_json(response.text or "{}")

        return await asyncio.to_thread(_call)

    @traceable(run_type="llm", name="UpdateSummary")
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

        if self.use_cerebras:
            result = await asyncio.to_thread(
                self._call_cerebras_text,
                step_name="update_summary",
                system_instruction=SUMMARY_UPDATE_SYSTEM,
                user_prompt=prompt,
                temperature=0.2,
            )
            return result or previous_summary or ""

        def _call() -> str:
            started = time.perf_counter()
            response = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SUMMARY_UPDATE_SYSTEM,
                    temperature=0.2,
                ),
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info(
                "LLM[update_summary] provider=gemini model=%s latency_ms=%.1f",
                self.settings.gemini_model,
                elapsed_ms,
            )
            return (response.text or previous_summary or "").strip()

        return await asyncio.to_thread(_call)
