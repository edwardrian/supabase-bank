from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from io import BytesIO
from statistics import median

import pdfplumber
from pdfminer.pdfexceptions import PDFException
from pdfplumber.page import Page
from pdfplumber.table import Table
from pdfplumber.utils.exceptions import PdfminerException

MAX_PDF_PAGES = 100
TABLE_SETTINGS = {"snap_tolerance": 2, "join_tolerance": 2, "intersection_tolerance": 2}


class PdfConversionError(ValueError):
    pass


@contextmanager
def open_pdf(document: bytearray) -> Iterator[pdfplumber.PDF]:
    if not document.startswith(b"%PDF-"):
        raise PdfConversionError("El contenido no tiene una cabecera PDF válida.")

    try:
        with pdfplumber.open(BytesIO(document)) as pdf:
            if pdf.doc.encryption:
                raise PdfConversionError("El PDF está protegido. Sube una copia sin cifrar.")
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise PdfConversionError(f"El PDF supera el límite de {MAX_PDF_PAGES} páginas.")
            if not pdf.pages:
                raise PdfConversionError("El PDF no contiene páginas.")
            yield pdf
    except (PDFException, PdfminerException, OverflowError, RecursionError) as exc:
        raise PdfConversionError("No se pudo abrir el PDF. Puede estar dañado o protegido.") from exc


def count_pdf_pages(document: bytearray) -> int:
    with open_pdf(document) as pdf:
        return len(pdf.pages)


def convert_pdf_to_markdown(document: bytearray) -> str:
    sections = []
    pages_with_text = 0
    with open_pdf(document) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            try:
                content = _page_markdown(page.dedupe_chars())
            except (PDFException, PdfminerException, ValueError, OverflowError, RecursionError):
                content = "> No se pudo extraer el contenido de esta página."
            else:
                if content:
                    pages_with_text += 1
                else:
                    content = "> Página sin texto extraíble. Si es escaneada, requiere OCR."
            finally:
                page.close()
            sections.append(f"## Página {number}\n\n{content}")

    if not pages_with_text:
        raise PdfConversionError("El PDF no contiene páginas con texto extraíble. Si es escaneado, requiere OCR.")
    return "\n\n".join(sections) + "\n"


def _page_markdown(page: Page) -> str:
    if not any(char["text"].strip() for char in page.chars):
        return ""

    blocks = []
    # Background rectangles behind individual words can look like table cells.
    # Retain thin filled rules and stroked outlines for the first pass.
    ruled_page = page.filter(
        lambda obj: obj["object_type"] != "rect"
        or obj["stroke"]
        or min(obj["width"], obj["height"]) <= 2
    )
    tables = ruled_page.find_tables(TABLE_SETTINGS)
    if not tables:
        tables = page.find_tables(TABLE_SETTINGS)
    tables = [
        table
        for table in tables
        if not any(
            other is not table
            and other.bbox != table.bbox
            and other.bbox[0] <= table.bbox[0]
            and other.bbox[1] <= table.bbox[1]
            and other.bbox[2] >= table.bbox[2]
            and other.bbox[3] >= table.bbox[3]
            for other in tables
        )
    ]
    table_boxes = [table.bbox for table in tables]
    for table in tables:
        blocks.append((table.bbox[1], table.bbox[0], _render_table(table)))

    def outside_tables(char: dict) -> bool:
        x = (char["x0"] + char["x1"]) / 2
        y = (char["top"] + char["bottom"]) / 2
        return not any(left <= x < right and top <= y < bottom for left, top, right, bottom in table_boxes)

    lines = page.filter(lambda obj: obj["object_type"] == "char" and outside_tables(obj)).extract_text_lines()
    body_size = median(char["size"] for char in page.chars)
    for line in lines:
        value = " ".join(line["text"].split())
        if not value or (value.isdecimal() and line["top"] > page.height * 0.92):
            continue
        chars = [char for char in line["chars"] if char["text"].strip()]
        is_bold = all("bold" in char["fontname"].lower() for char in chars)
        is_heading = not value.startswith(("*", "(")) and (
            median(char["size"] for char in chars) > body_size * 1.2 or (is_bold and len(value) <= 100)
        )
        if is_heading:
            value = "### " + escape(value, quote=False)
        else:
            value = escape(value, quote=False)
            if value.startswith("* "):
                value = "\\" + value
        blocks.append((line["top"], line["x0"], value))

    content = "\n\n".join(value for _, _, value in sorted(blocks))
    # A searchable header or footer can coexist with rasterized body content.
    for image in page.images:
        if image["width"] * image["height"] < page.width * page.height * 0.2:
            continue
        if not any(
            char["text"].strip()
            and image["x0"] <= (char["x0"] + char["x1"]) / 2 <= image["x1"]
            and image["top"] <= (char["top"] + char["bottom"]) / 2 <= image["bottom"]
            for char in page.chars
        ):
            notice = "> Esta página contiene una imagen grande sin texto extraíble. Su contenido puede requerir OCR."
            return f"{notice}\n\n{content}".rstrip() if content else ""
    return content


def _render_table(table: Table) -> str:
    values = table.extract()
    rows = table.rows
    x_positions = sorted({x for left, _, right, _ in table.cells for x in (left, right)})
    header_bottom = max(cell[3] for cell in rows[0].cells if cell is not None)

    # HTML tables inside Markdown preserve row and column spans, including grouped headers.
    output = ["<table>"]
    for row, row_values in zip(rows, values, strict=True):
        cells = []
        for cell, value in zip(row.cells, row_values, strict=True):
            if cell is None:
                continue
            left, top, right, bottom = cell
            columns = x_positions.index(right) - x_positions.index(left)
            rowspan = sum(top <= other.bbox[1] < bottom for other in rows)
            attributes = ""
            if columns > 1:
                attributes += f' colspan="{columns}"'
            if rowspan > 1:
                attributes += f' rowspan="{rowspan}"'
            tag = "th" if top < header_bottom else "td"
            content = escape(" ".join((value or "").split()))
            cells.append(f"<{tag}{attributes}>{content}</{tag}>")
        output.append("<tr>" + "".join(cells) + "</tr>")
    output.append("</table>")
    return "\n".join(output)
