from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


# --- Schemas estructurados para respuestas de Gemini 3.1 Flash-Lite ---


class RefinedQueryResult(BaseModel):
    refined_query: str = Field(
        description="Consulta optimizada para buscar en Google páginas oficiales de bancos."
    )
    extraction_instructions: str = Field(
        description="Instrucciones exactas de qué datos financieros extraer de cada página bancaria."
    )
    country: str = Field(
        default="Latinoamérica",
        description="País o región detectado del contexto o la consulta del usuario.",
    )
    product_type: str = Field(
        default="crédito bancario",
        description="Tipo de producto financiero (ej. crédito vehicular, hipotecario, tarjeta, préstamo personal).",
    )
    target_bank: str = Field(
        default="", description="Nombre del único banco solicitado explícitamente, o cadena vacía.",
    )
    effective_month: str = Field(
        default="", description="Mes y año explícitos en formato AAAA-MM, o cadena vacía.",
    )
    conversation_title: str = Field(
        default="Consulta bancaria",
        description="Título corto (máx. 6 palabras) para mostrar en la barra lateral.",
    )


class BankOption(BaseModel):
    bank_name: str = Field(description="Nombre del banco o entidad financiera.")
    product_name: str = Field(description="Nombre comercial del producto.")
    interest_rate: str = Field(
        description="Valor porcentual publicado, con rango o límite si corresponde, o 'No especificada'."
    )
    term: str = Field(default="", description="Plazo o rango de plazos del producto.")
    amount: str = Field(default="", description="Monto o rango de montos del producto, con moneda.")
    term_and_amount: str = Field(default="", description="Campo histórico. Déjalo vacío si completas plazo y monto.")
    key_requirements: str = Field(
        description="Requisitos, comisiones o condiciones destacadas."
    )
    source_url: str = Field(
        default="",
        description="URL exacta de la fuente de la fila. Si la tasa se extrajo de un PDF oficial, URL de ese PDF.",
    )

    source_page: int = Field(default=0, description="Página del tarifario que respalda la fila, o 0.")
    tariff_month: str = Field(default="", description="Vigencia del catálogo, asignada por el backend.")
    tariff_reference_id: str = Field(default="", description="Referencia del catálogo, asignada por el backend.")


class BankComparisonData(BaseModel):
    summary_answer: str = Field(
        description="Conclusión en español de una o dos frases. Las fuentes de la comparación van en cada fila."
    )
    options: list[BankOption] = Field(
        default_factory=list,
        description="Lista comparativa estructurada de bancos encontrados.",
    )
    recommendations: list[str] = Field(
        default_factory=list,
        description="Recomendaciones prácticas y próximos pasos para el cliente.",
    )


class EvaluationResult(BaseModel):
    passed: bool = Field(
        description="True si la respuesta responde con datos útiles y sin inventar información."
    )
    score: float = Field(
        ge=0.0,
        le=1.0,
        description="Puntaje de calidad de 0.0 a 1.0.",
    )
    feedback: str = Field(
        description="Retroalimentación concreta sobre qué mejorar si no pasó, o por qué está bien."
    )
    missing_aspects: list[str] = Field(
        default_factory=list,
        description="Datos clave que faltaron responder, si existen.",
    )


# --- Schemas de API HTTP (FastAPI) ---


class AuthenticatedUser(BaseModel):
    id: str
    email: str


class InstantAuthRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)


class InstantAuthResponse(BaseModel):
    email: str
    token_hash: str
    verification_type: str = "magiclink"


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    question: str = Field(min_length=2, max_length=4000)
    max_urls: int | None = Field(default=None, ge=1, le=15)


class ChatAcceptedResponse(BaseModel):
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    langsmith_run_id: str
    status: str = "pending"


class FeedbackRequest(BaseModel):
    message_id: str
    score: Literal[-1, 1]
    comment: str | None = Field(default=None, max_length=1000)


class FeedbackResponse(BaseModel):
    ok: bool
    message_id: str
    langsmith_synced: bool
