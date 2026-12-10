from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.graph.nodes import BankGraphNodes
from app.graph.workflow import build_bank_graph
from app.models import (
    BankComparisonData,
    BankOption,
    EvaluationResult,
    RefinedQueryResult,
)
from app.services.redis_memory import RedisConversationMemory
from app.services.scraper_service import _is_scrapable_url


def _make_mocks(eval_results: list[EvaluationResult]):
    supabase_repo = MagicMock()
    supabase_repo.get_conversation.return_value = {"id": "conv-1", "summary": "Busca auto en Perú"}
    supabase_repo.get_recent_messages.return_value = []

    redis_memory = MagicMock()
    redis_memory.load = AsyncMock(
        return_value={
            "summary": "Busca auto en Perú",
            "recent_messages": [],
            "source": "redis",
        }
    )
    redis_memory.save_turn = AsyncMock(return_value={"summary": "Resumen actualizado"})

    gemini_service = MagicMock()
    gemini_service.refine_query = AsyncMock(
        return_value=RefinedQueryResult(
            refined_query="credito vehicular tasas TEA bancos Peru 2026",
            extraction_instructions="Extraer TEA, TCEA, cuota inicial y plazo",
            country="Perú",
            product_type="crédito vehicular",
            conversation_title="Crédito vehicular más barato",
        )
    )
    gemini_service.search_with_grounding = AsyncMock(
        return_value={
            "grounding_summary": "BCP y BBVA ofrecen créditos vehiculares.",
            "web_search_queries": ["credito vehicular tasas Peru"],
            "grounding_chunks": [{"uri": "https://banco-ejemplo.pe/vehicular", "title": "Banco Ejemplo"}],
        }
    )
    gemini_service.synthesize_answer = AsyncMock(
        return_value=BankComparisonData(
            summary_answer="Banco Ejemplo ofrece una TEA desde 10.5% hasta 60 meses.",
            options=[
                BankOption(
                    bank_name="Banco Ejemplo",
                    product_name="Crédito Vehicular",
                    interest_rate="TEA desde 10.5%",
                    term_and_amount="Hasta 60 meses, 20% inicial",
                    key_requirements="Ingresos mínimos S/ 2,500",
                    source_url="https://banco-ejemplo.pe/vehicular",
                )
            ],
            recommendations=["Comparar TCEA incluyendo seguro vehicular"],
        )
    )
    gemini_service.evaluate_response = AsyncMock(side_effect=eval_results)
    gemini_service.update_summary = AsyncMock(
        return_value="Usuario busca crédito vehicular en Perú. Ya comparó Banco Ejemplo (TEA 10.5%)."
    )

    scraper_service = MagicMock()
    scraper_service.resolve_grounding_urls = AsyncMock(
        return_value=[{"url": "https://banco-ejemplo.pe/vehicular", "bank_name": "Banco Ejemplo"}]
    )
    scraper_service.scrape_urls = AsyncMock(
        return_value=[
            {
                "url": "https://banco-ejemplo.pe/vehicular",
                "bank_name": "Banco Ejemplo",
                "raw_markdown": "# Crédito Vehicular\nTEA desde 10.5%, plazo hasta 60 meses.",
                "scrape_status": "success",
                "error_message": None,
            }
        ]
    )

    langsmith_service = MagicMock()
    langsmith_service.record_feedback.return_value = True

    return supabase_repo, redis_memory, gemini_service, scraper_service, langsmith_service


@pytest.mark.asyncio
async def test_graph_happy_path_updates_memory_and_supabase():
    supabase_repo, redis_memory, gemini_service, scraper_service, langsmith_service = _make_mocks(
        [
            EvaluationResult(
                passed=True,
                score=0.95,
                feedback="Respuesta clara con tasas y fuente verificada.",
                missing_aspects=[],
            )
        ]
    )

    nodes = BankGraphNodes(
        supabase_repo=supabase_repo,
        redis_memory=redis_memory,
        gemini_service=gemini_service,
        scraper_service=scraper_service,
        langsmith_service=langsmith_service,
    )
    graph = build_bank_graph(nodes)

    result = await graph.ainvoke(
        {
            "user_id": "user-1",
            "conversation_id": "conv-1",
            "message_id": "msg-1",
            "langsmith_run_id": "00000000-0000-0000-0000-000000000001",
            "user_question": "¿Dónde puedo sacar el crédito más barato para un carro?",
            "retries": 0,
            "max_retries": 1,
        }
    )

    assert "10.5%" in result["final_answer"]
    assert gemini_service.refine_query.await_count == 1
    assert scraper_service.scrape_urls.await_count == 1
    assert redis_memory.save_turn.await_count == 1
    assert supabase_repo.update_conversation_memory.called
    assert langsmith_service.record_feedback.called


@pytest.mark.asyncio
async def test_graph_retries_once_when_evaluator_rejects_first_answer():
    supabase_repo, redis_memory, gemini_service, scraper_service, langsmith_service = _make_mocks(
        [
            EvaluationResult(
                passed=False,
                score=0.35,
                feedback="Faltó incluir la TCEA y requisitos de cuota inicial.",
                missing_aspects=["TCEA", "cuota inicial"],
            ),
            EvaluationResult(
                passed=True,
                score=0.9,
                feedback="Ahora incluye TCEA y requisitos completos.",
                missing_aspects=[],
            ),
        ]
    )

    nodes = BankGraphNodes(
        supabase_repo=supabase_repo,
        redis_memory=redis_memory,
        gemini_service=gemini_service,
        scraper_service=scraper_service,
        langsmith_service=langsmith_service,
    )
    graph = build_bank_graph(nodes)

    result = await graph.ainvoke(
        {
            "user_id": "user-1",
            "conversation_id": "conv-1",
            "message_id": "msg-2",
            "langsmith_run_id": "00000000-0000-0000-0000-000000000002",
            "user_question": "Quiero el crédito automotriz más económico",
            "retries": 0,
            "max_retries": 1,
        }
    )

    assert gemini_service.refine_query.await_count == 2
    second_call_kwargs = gemini_service.refine_query.await_args_list[1].kwargs
    assert "TCEA" in (second_call_kwargs["evaluator_feedback"] or "")
    assert result["evaluation"]["passed"] is True


@pytest.mark.asyncio
async def test_redis_memory_falls_back_gracefully_when_offline():
    memory = RedisConversationMemory()
    # Apuntar a un puerto cerrado para probar el fallback silencioso a Postgres
    memory.settings = memory.settings.model_copy(update={"redis_url": "redis://127.0.0.1:6399/0"})

    loaded = await memory.load(
        user_id="u1",
        conversation_id="c1",
        fallback_summary="Resumen persistido en Postgres",
        fallback_messages=[{"role": "user", "content": "Hola"}],
    )
    assert loaded["source"] == "supabase_fallback"
    assert loaded["summary"] == "Resumen persistido en Postgres"
    assert len(loaded["recent_messages"]) == 1
    await memory.close()


def test_is_scrapable_url_filters_binaries():
    assert _is_scrapable_url("https://www.viabcp.com/creditos/credito-vehicular") is True
    assert _is_scrapable_url("https://www.banco.com/tarifario.pdf") is False
    assert _is_scrapable_url("mailto:info@banco.com") is False
