from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import math
import re

import httpx

BASE_URL = "https://api.cloud.llamaindex.ai/api/v2/parse"
TIER = "agentic"
TIMEOUT_SECONDS = 180
POLL_INTERVAL_SECONDS = 2


class LlamaParseError(RuntimeError):
    pass


class LlamaParseTimeout(LlamaParseError):
    pass


@dataclass(frozen=True)
class LlamaParseResult:
    markdown: str
    job_id: str
    credits: float | None


async def parse_with_llamaparse(
    document: bytearray, page_count: int, api_key: str,
) -> LlamaParseResult:
    configuration = {
        "tier": TIER,
        "version": "latest",
        "processing_options": {"ocr_parameters": {"languages": ["es", "en"]}},
        "output_options": {"markdown": {"tables": {"output_tables_as_markdown": False}}},
    }
    try:
        async with (
            asyncio.timeout(TIMEOUT_SECONDS),
            httpx.AsyncClient(headers={"Authorization": f"Bearer {api_key}"}, timeout=30) as client,
        ):
            upload = await client.post(
                f"{BASE_URL}/upload",
                files={"file": ("documento.pdf", bytes(document), "application/pdf")},
                data={"configuration": json.dumps(configuration)},
            )
            upload.raise_for_status()
            job_id = upload.json()["id"]
            if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
                raise LlamaParseError("LlamaParse devolvió un identificador inválido.")

            while True:
                response = await client.get(f"{BASE_URL}/{job_id}", params={"expand": "markdown,usage"})
                response.raise_for_status()
                payload = response.json()
                job = payload["job"]
                status = job["status"]
                if status == "COMPLETED":
                    pages = payload["markdown"]["pages"]
                    usage = job.get("usage") or {}
                    credits = usage.get("credits")
                    if type(credits) not in (int, float) or not math.isfinite(credits) or credits < 0:
                        credits = None
                    return LlamaParseResult(_render_pages(pages, page_count), job_id, credits)
                if status not in ("PENDING", "RUNNING"):
                    raise LlamaParseError("LlamaParse no completó la conversión.")
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise LlamaParseTimeout("Se agotó el tiempo de espera de LlamaParse.") from exc
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise LlamaParseError("LlamaParse rechazó la solicitud o devolvió una respuesta inválida.") from exc


def _render_pages(pages: list[dict], page_count: int) -> str:
    by_number = {}
    for page in pages:
        number = page["page_number"]
        if type(number) is not int or not 1 <= number <= page_count or number in by_number:
            raise LlamaParseError("LlamaParse devolvió una numeración de páginas inválida.")
        by_number[number] = page

    sections = []
    pages_with_content = 0
    for number in range(1, page_count + 1):
        page = by_number.get(number)
        if not page or page.get("success") is not True:
            content = "> LlamaParse no pudo extraer el contenido de esta página."
        else:
            parts = [page.get(key) for key in ("header", "markdown", "footer")]
            content = "\n\n".join(part.strip() for part in parts if part and part.strip())
            if content:
                pages_with_content += 1
            else:
                content = "> LlamaParse devolvió esta página sin texto extraíble."
        sections.append(f"## Página {number}\n\n{content}")

    if not pages_with_content:
        raise LlamaParseError("LlamaParse no devolvió páginas con texto extraíble.")
    return "\n\n".join(sections) + "\n"
