from __future__ import annotations

from datetime import date
import re
import unicodedata

TARIFF_BUCKET = "bank-tariffs"


def tariff_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(char for char in folded if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", plain))


def parse_tariff_month(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        raise ValueError("La vigencia debe tener el formato AAAA-MM.")
    return date.fromisoformat(f"{value}-01")


def tariff_excerpt(markdown: str, query: str) -> tuple[str, set[int]]:
    terms = {word for word in tariff_key(query).split() if len(word) >= 4}
    parts = re.split(r"(?m)^## Página ([0-9]+)[ \t]*\n", markdown)
    pages = [(int(number), content) for number, content in zip(parts[1::2], parts[2::2])]
    budget = 80_000
    if len(markdown) <= budget:
        return markdown, {number for number, _ in pages}

    # For larger documents, rank by terms that distinguish the pages from each other.
    matches = {
        number: terms.intersection(tariff_key(re.sub(r"<[^>]+>", " ", content)).split())
        for number, content in pages
    }
    weights = {term: 1 / (1 + sum(term in words for words in matches.values())) for term in terms}
    pages.sort(key=lambda page: -sum(weights[word] for word in sorted(matches[page[0]])))
    selected: dict[int, str] = {}
    remaining = budget
    for number, content in pages:
        block = f"## Página {number}\n{content.strip()}"[:min(remaining, 24_000)]
        selected[number] = block
        remaining -= len(block)
        if remaining < 4_000:
            break
    return "\n\n".join(selected[number] for number in sorted(selected)), set(selected)
