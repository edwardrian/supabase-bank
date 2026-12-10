from __future__ import annotations

import asyncio
import logging
import os
from typing import Any
from urllib.parse import urlparse

import httpx
from langsmith import traceable

from app.config import Settings, get_settings
from app.services.supabase_client import SupabaseRepository

logger = logging.getLogger(__name__)

SKIP_EXTENSIONS = (".pdf", ".zip", ".exe", ".png", ".jpg", ".jpeg", ".mp4", ".docx", ".xlsx")


def _domain_label(url: str, fallback_title: str = "") -> str:
    if fallback_title:
        return fallback_title[:80]
    host = urlparse(url).netloc.lower()
    return host.removeprefix("www.") or url


def _is_scrapable_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    lower_path = parsed.path.lower()
    if any(lower_path.endswith(ext) for ext in SKIP_EXTENSIONS):
        return False
    return True


class BankScraperService:
    """Resuelve URLs de Google Search Grounding y las scrapea con Crawl4AI."""

    def __init__(
        self,
        settings: Settings | None = None,
        supabase_repo: SupabaseRepository | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.supabase_repo = supabase_repo

    @traceable(run_type="tool", name="ResolveGroundingUrls")
    async def resolve_grounding_urls(
        self,
        grounding_chunks: list[dict[str, str]],
        max_urls: int | None = None,
    ) -> list[dict[str, str]]:
        """Sigue redirects de vertexaisearch.cloud.google.com para obtener las URLs reales."""
        limit = max_urls or self.settings.max_urls_to_scrape
        if not grounding_chunks:
            return []

        async def _resolve_one(
            client: httpx.AsyncClient, chunk: dict[str, str]
        ) -> dict[str, str] | None:
            raw_uri = (chunk.get("uri") or "").strip()
            title = (chunk.get("title") or "").strip()
            if not raw_uri:
                return None

            final_url = raw_uri
            if "vertexaisearch.cloud.google.com" in raw_uri or "google.com/url" in raw_uri:
                try:
                    resp = await client.head(raw_uri, follow_redirects=True)
                    final_url = str(resp.url)
                except Exception:
                    try:
                        async with client.stream("GET", raw_uri, follow_redirects=True) as resp:
                            final_url = str(resp.url)
                    except Exception as exc:
                        logger.warning("No se pudo resolver redirect %s: %s", raw_uri, exc)
                        return None

            if not _is_scrapable_url(final_url):
                return None

            return {
                "url": final_url,
                "bank_name": _domain_label(final_url, title),
            }

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
        }
        async with httpx.AsyncClient(timeout=10.0, headers=headers) as client:
            resolved_raw = await asyncio.gather(
                *(_resolve_one(client, ch) for ch in grounding_chunks[: limit * 3])
            )

        deduped: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        seen_hosts: set[str] = set()
        overflow: list[dict[str, str]] = []

        # Pasada 1: priorizar diversidad de bancos (1 URL principal por dominio primero)
        for item in resolved_raw:
            if not item:
                continue
            url = item["url"].rstrip("/")
            host = urlparse(url).netloc.lower()
            if url in seen_urls:
                continue
            if host in seen_hosts:
                overflow.append(item)
                continue
            seen_urls.add(url)
            seen_hosts.add(host)
            deduped.append(item)
            if len(deduped) >= limit:
                break

        # Pasada 2: si aún faltan para llegar al límite (ej. 10), completar con URLs distintas adicionales
        if len(deduped) < limit:
            for item in overflow:
                url = item["url"].rstrip("/")
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                deduped.append(item)
                if len(deduped) >= limit:
                    break

        return deduped

    @traceable(run_type="tool", name="Crawl4AIScrapeBanks")
    async def scrape_urls(
        self,
        *,
        targets: list[dict[str, str]],
        message_id: str,
        user_id: str,
    ) -> list[dict[str, Any]]:
        """Scrapea URLs bancarias con Crawl4AI (reutilizando caché reciente en Supabase)."""
        if not targets:
            return []

        results: list[dict[str, Any]] = []
        to_crawl: list[dict[str, str]] = []

        # 1. Revisar caché reciente en Supabase para evitar re-scrapear el mismo banco
        for target in targets:
            url = target["url"]
            bank_name = target.get("bank_name") or _domain_label(url)
            cached = None
            if self.supabase_repo is not None:
                try:
                    cached = self.supabase_repo.find_recent_scraped_page(
                        url, self.settings.scrape_cache_hours
                    )
                except Exception as exc:
                    logger.warning("Error consultando caché de scraping para %s: %s", url, exc)

            if cached and cached.get("raw_markdown"):
                trimmed = cached["raw_markdown"][: self.settings.max_markdown_chars_per_page]
                record = {
                    "url": url,
                    "bank_name": cached.get("bank_name") or bank_name,
                    "raw_markdown": trimmed,
                    "scrape_status": "cached",
                    "error_message": None,
                }
                if self.supabase_repo is not None:
                    self.supabase_repo.save_scraped_page(
                        message_id=message_id,
                        user_id=user_id,
                        url=url,
                        bank_name=record["bank_name"],
                        raw_markdown=trimmed,
                        scrape_status="cached",
                    )
                results.append(record)
            else:
                to_crawl.append({"url": url, "bank_name": bank_name})

        if not to_crawl:
            return results

        # 2. Importar Crawl4AI de forma diferida (evita crear ~/.crawl4ai al importar el módulo)
        os.environ.setdefault("CRAWL4_AI_BASE_DIRECTORY", "/tmp/crawl4ai")
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
        from crawl4ai.content_filter_strategy import PruningContentFilter
        from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

        browser_cfg = BrowserConfig(
            headless=True,
            verbose=False,
        )
        md_generator = DefaultMarkdownGenerator(
            content_filter=PruningContentFilter(
                threshold=0.45,
                threshold_type="dynamic",
                min_word_threshold=15,
            )
        )
        run_cfg = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            markdown_generator=md_generator,
            page_timeout=self.settings.scrape_timeout_seconds * 1000,
            word_count_threshold=15,
            remove_overlay_elements=True,
        )

        async def _crawl_one(crawler: AsyncWebCrawler, target: dict[str, str]) -> dict[str, Any]:
            url = target["url"]
            bank_name = target["bank_name"]
            try:
                crawl_result = await asyncio.wait_for(
                    crawler.arun(url=url, config=run_cfg),
                    timeout=self.settings.scrape_timeout_seconds + 5,
                )
                markdown_text = ""
                if getattr(crawl_result, "success", False):
                    md_obj = getattr(crawl_result, "markdown", None)
                    if md_obj is not None:
                        markdown_text = (
                            getattr(md_obj, "fit_markdown", None)
                            or getattr(md_obj, "raw_markdown", None)
                            or (md_obj if isinstance(md_obj, str) else "")
                        )
                    markdown_text = (markdown_text or "").strip()

                if markdown_text:
                    trimmed = markdown_text[: self.settings.max_markdown_chars_per_page]
                    status = "success"
                    err = None
                else:
                    trimmed = None
                    status = "failed"
                    err = (
                        getattr(crawl_result, "error_message", None)
                        or "Página sin contenido extraíble o bloqueada por protección anti-bot"
                    )
            except Exception as exc:
                logger.warning("Crawl4AI falló para %s: %s", url, exc)
                trimmed = None
                status = "failed"
                err = str(exc)[:400]

            if self.supabase_repo is not None:
                try:
                    self.supabase_repo.save_scraped_page(
                        message_id=message_id,
                        user_id=user_id,
                        url=url,
                        bank_name=bank_name,
                        raw_markdown=trimmed,
                        scrape_status=status,
                        error_message=err,
                    )
                except Exception as db_exc:
                    logger.warning("No se pudo guardar scraped_page en Supabase: %s", db_exc)

            return {
                "url": url,
                "bank_name": bank_name,
                "raw_markdown": trimmed,
                "scrape_status": status,
                "error_message": err,
            }

        concurrency = max(1, int(getattr(self.settings, "scrape_concurrency", 4)))
        semaphore = asyncio.Semaphore(concurrency)

        async def _crawl_bounded(crawler: AsyncWebCrawler, target: dict[str, str]) -> dict[str, Any]:
            async with semaphore:
                return await _crawl_one(crawler, target)

        try:
            async with AsyncWebCrawler(config=browser_cfg) as crawler:
                crawled = await asyncio.gather(
                    *(_crawl_bounded(crawler, target) for target in to_crawl)
                )
                results.extend(crawled)
        except Exception as exc:
            logger.error("Error inicializando AsyncWebCrawler de Crawl4AI: %s", exc)
            for target in to_crawl:
                err_msg = f"Error inicializando Crawl4AI: {exc}"[:400]
                if self.supabase_repo is not None:
                    self.supabase_repo.save_scraped_page(
                        message_id=message_id,
                        user_id=user_id,
                        url=target["url"],
                        bank_name=target["bank_name"],
                        raw_markdown=None,
                        scrape_status="failed",
                        error_message=err_msg,
                    )
                results.append(
                    {
                        "url": target["url"],
                        "bank_name": target["bank_name"],
                        "raw_markdown": None,
                        "scrape_status": "failed",
                        "error_message": err_msg,
                    }
                )

        return results
