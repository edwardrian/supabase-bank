from __future__ import annotations

from typing import Any, TypedDict


class BankAgentState(TypedDict, total=False):
    # Identificadores de ejecución
    user_id: str
    conversation_id: str
    message_id: str
    langsmith_run_id: str
    is_first_turn: bool
    max_urls: int

    # Entrada y memoria larga (Redis + Postgres)
    messages: list[dict[str, str]]
    user_question: str
    summary: str
    recent_messages: list[dict[str, Any]]

    # Paso 1: Refinamiento de consulta
    refined_query: str
    extraction_instructions: str
    country: str
    target_bank: str
    effective_month: str
    product_type: str
    conversation_title: str

    # Paso 2: Búsqueda en Google (Gemini Search Grounding)
    grounding_summary: str
    web_search_queries: list[str]
    grounding_chunks: list[dict[str, str]]
    candidate_urls: list[dict[str, str]]
    catalog_pages: list[dict[str, Any]]
    catalog_options: list[dict[str, Any]]

    # Paso 3: Scraping con Crawl4AI
    scraped_pages: list[dict[str, Any]]
    bank_options: list[dict[str, Any]]

    # Paso 4: Síntesis comparativa
    final_answer: str
    extracted_data: dict[str, Any]

    # Paso 5: Feedback / evaluación interna del grafo
    evaluation: dict[str, Any]
    evaluator_feedback: str | None
    retries: int
    max_retries: int
