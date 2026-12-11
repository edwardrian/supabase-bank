from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import asyncio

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
from app.services.scraper_service import BankScraperService, _is_scrapable_url


def _make_mocks(eval_results: list[EvaluationResult]):
    supabase_repo = MagicMock()
    supabase_repo.get_conversation.return_value = {"id": "conv-1", "summary": "Busca auto en Perú"}
    supabase_repo.get_recent_messages.return_value = []
    supabase_repo.find_bank_tariffs.return_value = []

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
    domains = {
        "banco-ejemplo.pe": "Banco Ejemplo",
        "otro-banco.pe": "Otro Banco",
    }

    async def search_sources(*, refined_query, country, extraction_instructions, pdf_only=False, bank_domain=None):
        if pdf_only:
            return {
                "web_search_queries": [f"{refined_query} filetype:pdf site:{bank_domain}"],
                "grounding_chunks": [
                    {"uri": f"https://{bank_domain}/tarifario.pdf", "title": domains[bank_domain]},
                ],
            }
        return {
            "grounding_summary": "",
            "web_search_queries": [refined_query],
            "grounding_chunks": [
                {"uri": f"https://{domain}/vehicular", "title": name}
                for domain, name in domains.items()
            ],
        }

    async def extract_option(*, scraped_pages, **kwargs):
        (page,) = scraped_pages
        return BankComparisonData(
            summary_answer="Tasa publicada en el tarifario.",
            options=[BankOption(
                bank_name=page["bank_name"],
                product_name="Crédito Vehicular",
                interest_rate="10.5%",
                term="60 meses",
                amount="S/ 40,000",
                key_requirements="Ingresos mínimos S/ 2,500",
                source_url=page["url"],
            )],
        )

    gemini_service.search_with_grounding = AsyncMock(side_effect=search_sources)
    gemini_service.synthesize_answer = AsyncMock(side_effect=extract_option)
    gemini_service.evaluate_response = AsyncMock(side_effect=eval_results)
    gemini_service.update_summary = AsyncMock(
        return_value="Usuario busca crédito vehicular en Perú. Ya comparó Banco Ejemplo (TEA 10.5%)."
    )

    scraper_service = MagicMock()
    async def resolve_sources(chunks, max_urls=None, *, pdf_only=False, bank_domain=None):
        return [{"url": chunk["uri"], "bank_name": chunk["title"]} for chunk in chunks]

    async def read_sources(*, targets, **kwargs):
        return [
            {
                **target,
                "raw_markdown": "Crédito Vehicular, TEA 10.5%, 60 meses, S/ 40,000",
                "scrape_status": "success",
            }
            for target in targets
        ]

    scraper_service.resolve_grounding_urls = AsyncMock(side_effect=resolve_sources)
    scraper_service.scrape_urls = AsyncMock(side_effect=read_sources)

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

    assert "2 bancos" in result["final_answer"]
    assert len(result["messages"]) == 2
    assert result["messages"][0]["role"] == "user"
    assert result["messages"][1]["role"] == "assistant"
    assert gemini_service.refine_query.await_count == 1
    assert scraper_service.resolve_grounding_urls.await_args_list[0].kwargs["max_urls"] == 6
    assert {call.kwargs["bank_domain"] for call in gemini_service.search_with_grounding.await_args_list[1:]} == {
        "banco-ejemplo.pe", "otro-banco.pe",
    }
    options = result["extracted_data"]["options"]
    assert [option["source_url"] for option in options] == [
        "https://banco-ejemplo.pe/tarifario.pdf",
        "https://otro-banco.pe/tarifario.pdf",
    ]
    assert all(option["term"] == "60 meses" and option["amount"] == "S/ 40,000" for option in options)
    assert scraper_service.scrape_urls.await_count == 2
    assert redis_memory.save_turn.await_count == 1
    assert supabase_repo.update_conversation_memory.called
    assert langsmith_service.record_feedback.called


@pytest.mark.asyncio
async def test_parallel_bank_research_keeps_other_bank_when_pdf_fails():
    supabase, memory, gemini, scraper, langsmith = _make_mocks([])
    started = set()
    both_started = asyncio.Event()
    original_search = gemini.search_with_grounding.side_effect
    original_read = scraper.scrape_urls.side_effect

    async def coordinated_search(**kwargs):
        domain = kwargs["bank_domain"]
        started.add(domain)
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1)
        return await original_search(**kwargs)

    async def read_with_failure(**kwargs):
        pages = await original_read(**kwargs)
        if pages[0]["url"].startswith("https://otro-banco.pe/"):
            pages[0].update(scrape_status="failed", raw_markdown=None)
        return pages

    gemini.search_with_grounding.side_effect = coordinated_search
    scraper.scrape_urls.side_effect = read_with_failure
    nodes = BankGraphNodes(
        supabase_repo=supabase,
        redis_memory=memory,
        gemini_service=gemini,
        scraper_service=scraper,
        langsmith_service=langsmith,
    )
    state = {
        "message_id": "msg-1",
        "user_id": "user-1",
        "user_question": "Compara créditos",
        "refined_query": "crédito vehicular Perú",
        "extraction_instructions": "Extraer la tasa",
        "candidate_urls": [
            {"url": "https://banco-ejemplo.pe/vehicular", "bank_name": "Banco Ejemplo"},
            {"url": "https://otro-banco.pe/vehicular", "bank_name": "Otro Banco"},
        ],
    }

    scraped = await nodes.scrape_banks(state)
    result = await nodes.synthesize_answer({**state, **scraped})

    assert started == {"banco-ejemplo.pe", "otro-banco.pe"}
    assert [row["bank_name"] for row in result["extracted_data"]["options"]] == ["Banco Ejemplo"]
    assert gemini.synthesize_answer.await_count == 1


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


@pytest.mark.asyncio
async def test_bank_pdf_resolution_is_scoped_to_the_bank_domain():
    scraper = BankScraperService()
    urls = [
        "https://banco.pe/creditos",
        "https://otro-banco.pe/tarifario.pdf",
        "https://documentos.banco.pe/Tarifario.PDF?version=2",
    ]
    resolved = await scraper.resolve_grounding_urls(
        [{"uri": url} for url in urls],
        max_urls=2,
        pdf_only=True,
        bank_domain="banco.pe",
    )
    assert [source["url"] for source in resolved] == [urls[2]]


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


@pytest.mark.parametrize("cited_page", [5, 99])
async def test_targeted_catalog_lookup_prefers_cited_pdf_or_falls_back(cited_page):
    repo, memory, gemini, scraper, langsmith = _make_mocks([
        EvaluationResult(passed=True, score=1.0, feedback="Fuente suficiente"),
    ])
    gemini.refine_query.return_value = RefinedQueryResult(
        refined_query="crédito hipotecario Banco Ejemplo Perú diciembre 2026",
        extraction_instructions="Extraer la tasa inmobiliaria.",
        country="Perú", target_bank="Banco Ejemplo", effective_month="2026-12",
    )
    source_url = "https://banco-ejemplo.pe/diciembre.pdf"
    repo.find_bank_tariffs.return_value = [{
        "id": "catalog-reference", "bank_name": "Banco Ejemplo",
        "effective_month": "2026-12-01", "source_url": source_url,
        "markdown": "## Página 4\n\nAvalúos\n\n## Página 5\n\nInmobiliario 8.80%",
    }]
    extract_web = gemini.synthesize_answer.side_effect

    async def extract(*, scraped_pages, **kwargs):
        if scraped_pages[0]["url"] != source_url:
            return await extract_web(scraped_pages=scraped_pages, **kwargs)
        return BankComparisonData(summary_answer="Tasa del tarifario", options=[
            BankOption(
                bank_name="Nombre de prueba del modelo", product_name="Crédito inmobiliario",
                interest_rate="8.80%", key_requirements="", source_url="", source_page=cited_page,
            )
        ])

    gemini.synthesize_answer.side_effect = extract
    graph = build_bank_graph(BankGraphNodes(
        supabase_repo=repo, redis_memory=memory, gemini_service=gemini,
        scraper_service=scraper, langsmith_service=langsmith,
    ))
    result = await graph.ainvoke({
        "user_id": "user-1", "conversation_id": "conv-1", "message_id": "msg-1",
        "user_question": "¿Qué tasa hipotecaria ofreció Banco Ejemplo en diciembre de 2026?",
        "max_urls": 6, "max_retries": 0,
    })

    repo.find_bank_tariffs.assert_called_once_with("peru", "banco ejemplo", "2026-12-01", 6)
    options = result["extracted_data"]["options"]
    if cited_page == 5:
        gemini.search_with_grounding.assert_not_awaited()
        (option,) = options
        assert option["bank_name"] == "Banco Ejemplo"
        assert option["source_url"] == source_url
        assert option["source_page"] == 5
        assert option["tariff_month"] == "2026-12"
        assert option["tariff_reference_id"] == "catalog-reference"
    else:
        gemini.search_with_grounding.assert_awaited()
        assert options and not any(option["tariff_reference_id"] for option in options)
