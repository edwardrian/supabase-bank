from __future__ import annotations

import asyncio
import logging
import os
from io import BytesIO
from textwrap import indent
from typing import Any
from urllib.parse import urlparse

import httpx
from langsmith import traceable
from pypdf import PdfReader

from app.config import Settings, get_settings
from app.services.supabase_client import SupabaseRepository

logger = logging.getLogger(__name__)

SKIP_EXTENSIONS = (".zip", ".exe", ".png", ".jpg", ".jpeg", ".mp4", ".docx", ".xlsx")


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


def is_pdf_url(url: str) -> bool:
    return urlparse(url).path.lower().endswith(".pdf")


async def _extract_pdf(url: str, timeout: int) -> str:
    max_bytes = 10 * 1024 * 1024
    async with asyncio.timeout(timeout):
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                document = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(document) + len(chunk) > max_bytes:
                        raise ValueError("El PDF supera el límite de 10 MiB")
                    document.extend(chunk)
        if not document.startswith(b"%PDF-"):
            raise ValueError("La fuente no devolvió un PDF")

    return await asyncio.to_thread(_pdf_as_markdown, document)


def _pdf_as_markdown(document: bytearray) -> str:
    reader = PdfReader(BytesIO(document))
    sections = []
    for number, page in enumerate(reader.pages[:30], start=1):
        text = page.extract_text(extraction_mode="layout").strip("\n")
        if text.strip():
            sections.append(f"### Página {number}\n\n{indent(text, '    ')}")
    return "\n\n".join(sections)


class BankScraperService:
    """Resuelve fuentes de Google Search Grounding y extrae contenido web y PDF."""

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
        *,
        pdf_only: bool = False,
        bank_domain: str | None = None,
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

            if not _is_scrapable_url(final_url) or (pdf_only and not is_pdf_url(final_url)):
                return None

            host = (urlparse(final_url).hostname or "").removeprefix("www.")
            if bank_domain and host != bank_domain and not host.endswith(f".{bank_domain}"):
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
                *(_resolve_one(client, ch) for ch in grounding_chunks[: max(limit * 3, 15 if pdf_only else 0)])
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
        """Extrae texto de fuentes bancarias y reutiliza la caché de Supabase."""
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

        async def _crawl_one(crawler: AsyncWebCrawler | None, target: dict[str, str]) -> dict[str, Any]:
            url = target["url"]
            bank_name = target["bank_name"]
            try:
                error = "El PDF no contiene texto extraíble"
                if crawler is None:
                    markdown_text = await _extract_pdf(url, self.settings.scrape_timeout_seconds)
                else:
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

                    error = (
                        getattr(crawl_result, "error_message", None)
                        or "Página sin contenido extraíble o bloqueada por protección anti-bot"
                    )

                if markdown_text:
                    trimmed = markdown_text[: self.settings.max_markdown_chars_per_page]
                    status = "success"
                    err = None
                else:
                    trimmed = None
                    status = "failed"
                    err = error
            except Exception as exc:
                logger.warning("Falló la extracción de %s: %s", url, exc)
                trimmed = None
                status = "failed"
                err = (str(exc) or type(exc).__name__)[:400]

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

        async def _crawl_bounded(crawler: AsyncWebCrawler | None, target: dict[str, str]) -> dict[str, Any]:
            async with semaphore:
                return await _crawl_one(crawler, target)

        pdf_targets = [target for target in to_crawl if is_pdf_url(target["url"])]
        to_crawl = [target for target in to_crawl if not is_pdf_url(target["url"])]
        results.extend(await asyncio.gather(*(_crawl_bounded(None, target) for target in pdf_targets)))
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
