from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.config import Settings
from app.graph.nodes import BankGraphNodes
from app.graph.workflow import build_bank_graph
from app.models import (
    BankComparisonData,
    BankOption,
    EvaluationResult,
    RefinedQueryResult,
)
from app.services.gemini_service import (
    GeminiBankService,
    _prepare_strict_json_schema,
    _strip_think_tags,
)
from app.services.langsmith_service import LangSmithFeedbackService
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
    async def search_sources(*, refined_query, country, extraction_instructions, pdf_only=False):
        if pdf_only:
            return {
                "grounding_summary": "",
                "web_search_queries": [f"{refined_query} filetype:pdf"],
                "grounding_chunks": [
                    {"uri": "https://banco-ejemplo.pe/tarifario.pdf", "title": "Tarifario"},
                    {"uri": "https://otro-banco.pe/tarifario.pdf", "title": "Otro banco"},
                ],
            }
        return {
            "grounding_summary": "BCP y BBVA ofrecen créditos vehiculares.",
            "web_search_queries": ["credito vehicular tasas Peru"],
            "grounding_chunks": [{"uri": "https://banco-ejemplo.pe/vehicular", "title": "Banco Ejemplo"}],
        }

    gemini_service.search_with_grounding = AsyncMock(side_effect=search_sources)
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
                    source_url="https://banco-ejemplo.pe/tarifario.pdf",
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
    async def resolve_sources(chunks, max_urls=None, *, pdf_only=False):
        return [{"url": chunk["uri"], "bank_name": chunk["title"]} for chunk in chunks]

    scraper_service.resolve_grounding_urls = AsyncMock(side_effect=resolve_sources)
    scraper_service.scrape_urls = AsyncMock(
        return_value=[
            {
                "url": "https://banco-ejemplo.pe/tarifario.pdf",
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
@pytest.mark.parametrize("refined_query, product_type", [
    ("credito vehicular tasas TEA bancos Peru 2026", "crédito vehicular"),
    ("requisitos abrir cuenta de ahorros Perú", "cuenta de ahorros"),
])
async def test_graph_happy_path_updates_memory_and_supabase(refined_query, product_type):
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

    refined = gemini_service.refine_query.return_value
    gemini_service.refine_query.return_value = refined.model_copy(
        update={"refined_query": refined_query, "product_type": product_type}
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
            "max_urls": 6,
            "retries": 0,
            "max_retries": 1,
        }
    )

    assert "10.5%" in result["final_answer"]
    assert len(result["messages"]) == 2
    assert result["messages"][0]["role"] == "user"
    assert result["messages"][1]["role"] == "assistant"
    assert gemini_service.refine_query.await_count == 1
    assert scraper_service.resolve_grounding_urls.await_args_list[0].kwargs["max_urls"] == 6
    assert gemini_service.search_with_grounding.await_args.kwargs["pdf_only"] is True
    targets = scraper_service.scrape_urls.await_args.kwargs["targets"]
    assert [target["url"] for target in targets[:2]] == [
        "https://banco-ejemplo.pe/tarifario.pdf",
        "https://otro-banco.pe/tarifario.pdf",
    ]
    assert scraper_service.scrape_urls.await_count == 1
    assert redis_memory.save_turn.await_count == 1
    assert supabase_repo.update_conversation_memory.called
    assert langsmith_service.record_feedback.called


@pytest.mark.asyncio
async def test_comparison_omits_banks_without_a_read_pdf():
    supabase, memory, gemini, scraper, langsmith = _make_mocks([])
    comparison = gemini.synthesize_answer.return_value
    verified = comparison.options[0]
    comparison.options.extend([
        verified.model_copy(update={"source_url": "https://otro-banco.pe/prestamo"}),
        verified.model_copy(update={"source_url": "https://otro-banco.pe/tarifario.pdf"}),
    ])
    nodes = BankGraphNodes(
        supabase_repo=supabase,
        redis_memory=memory,
        gemini_service=gemini,
        scraper_service=scraper,
        langsmith_service=langsmith,
    )

    result = await nodes.synthesize_answer({
        "message_id": "msg-1",
        "user_question": "Compara créditos",
        "extraction_instructions": "Extraer la tasa",
        "scraped_pages": [
            *scraper.scrape_urls.return_value,
            {"url": "https://otro-banco.pe/tarifario.pdf", "scrape_status": "failed"},
        ],
    })

    assert result["extracted_data"]["options"] == [verified.model_dump()]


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


def test_is_scrapable_url_accepts_web_and_pdf_sources():
    assert _is_scrapable_url("https://www.viabcp.com/creditos/credito-vehicular") is True
    assert _is_scrapable_url("https://www.banco.com/tarifario.PDF?version=2") is True
    assert _is_scrapable_url("https://www.banco.com/archivo.zip") is False
    assert _is_scrapable_url("mailto:info@banco.com") is False


def test_prepare_strict_json_schema_sets_additional_properties_recursively():
    schema = _prepare_strict_json_schema(BankComparisonData)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"summary_answer", "options", "recommendations"}
    bank_option_def = schema["$defs"]["BankOption"]
    assert bank_option_def["additionalProperties"] is False
    assert "source_url" in bank_option_def["required"]


def test_strip_think_tags_cleans_reasoning_and_fences():
    raw = "<think>razonamiento interno</think>\n```json\n{\"ok\": true}\n```"
    assert _strip_think_tags(raw) == '{"ok": true}'


@pytest.mark.asyncio
async def test_cerebras_routing_and_fallback_behavior():
    cfg_cerebras = Settings(
        llm_provider="cerebras",
        cerebras_api_key="csk-test-key",
        cerebras_model="qwen-3.8-27b",
        gemini_api_key="gm-test-key",
    )
    svc = GeminiBankService(cfg_cerebras)
    assert svc.use_cerebras is True
    assert svc.active_model_label == "qwen-3.8-27b (Cerebras)"

    mock_cerebras = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = (
        '{"refined_query":"credito hipotecario Peru TEA 2026",'
        '"extraction_instructions":"Extraer TEA y TCEA",'
        '"country":"Perú",'
        '"product_type":"crédito hipotecario",'
        '"conversation_title":"Crédito hipotecario Perú"}'
    )
    mock_completion = MagicMock(choices=[mock_choice], usage=MagicMock(prompt_tokens=50, completion_tokens=30))
    mock_cerebras.chat.completions.create.return_value = mock_completion
    svc._cerebras_client = mock_cerebras

    refined = await svc.refine_query(
        question="Quiero un crédito hipotecario en Perú",
        summary="",
        recent_messages=[],
    )
    assert refined.country == "Perú"
    assert mock_cerebras.chat.completions.create.called
    call_kwargs = mock_cerebras.chat.completions.create.call_args.kwargs
    assert call_kwargs["model"] == "qwen-3.8-27b"
    assert call_kwargs["response_format"]["type"] == "json_schema"
    assert call_kwargs["response_format"]["json_schema"]["strict"] is True

    # Sin CEREBRAS_API_KEY hace fallback automático a Gemini
    cfg_fallback = Settings(
        llm_provider="cerebras",
        cerebras_api_key="",
        gemini_api_key="gm-test-key",
    )
    svc_fallback = GeminiBankService(cfg_fallback)
    assert svc_fallback.use_cerebras is False
    assert svc_fallback.active_model_label == "gemini-3.1-flash-lite (Gemini)"


def test_langsmith_feedback_uses_agent_address():
    cfg = Settings(
        langsmith_tracing=True,
        langsmith_api_key="lsv2_test",
        langsmith_project="",
        langsmith_agent_id="supabase-banks",
        langsmith_agent_environment="production",
    )
    ls = LangSmithFeedbackService(cfg)
    mock_client = MagicMock()
    ls._client = mock_client

    ok = ls.record_feedback(run_id="01a261f9-095d-7577-8e92-0f8a1a245a3d", key="user_feedback", score=1.0)
    assert ok is True
    call_kwargs = mock_client.create_feedback.call_args.kwargs
    assert call_kwargs["address"] == {
        "kind": "AGENT",
        "id": "supabase-banks",
        "environment": "PRODUCTION",
    }
