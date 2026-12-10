from __future__ import annotations

import logging
from typing import Any

from langsmith import Client as LangSmithClient
from langsmith.address import agent_address

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class LangSmithFeedbackService:
    """Envía feedback automático (evaluador del grafo) y feedback del usuario a LangSmith."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: LangSmithClient | None = None
        self._project_id_cache: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.langsmith_tracing and self.settings.langsmith_api_key)

    @property
    def client(self) -> LangSmithClient | None:
        if not self.enabled:
            return None
        if self._client is None:
            self._client = LangSmithClient(
                api_key=self.settings.langsmith_api_key,
                api_url=self.settings.langsmith_endpoint,
            )
        return self._client

    def _feedback_destination_kwargs(self) -> dict[str, Any]:
        """Devuelve `address` o `session_id` requerido por LangSmith SmithDB para evitar warnings/fallos."""
        if self.settings.langsmith_project.strip():
            if not self._project_id_cache and self.client is not None:
                try:
                    project = self.client.read_project(
                        project_name=self.settings.langsmith_project.strip()
                    )
                    self._project_id_cache = str(project.id)
                except Exception:
                    self._project_id_cache = None
            if self._project_id_cache:
                return {"session_id": self._project_id_cache}
            return {}

        if self.settings.langsmith_agent_id and self.settings.langsmith_agent_environment:
            try:
                return {
                    "address": agent_address(
                        self.settings.langsmith_agent_id,
                        self.settings.langsmith_agent_environment,
                    )
                }
            except Exception as exc:
                logger.warning("Dirección de agente LangSmith inválida: %s", exc)
        return {}

    def record_feedback(
        self,
        *,
        run_id: str,
        key: str,
        score: float,
        comment: str | None = None,
    ) -> bool:
        """Adjunta una puntuación y comentario al trace específico en LangSmith."""
        if not self.enabled or not run_id:
            return False
        try:
            client = self.client
            assert client is not None
            dest_kwargs = self._feedback_destination_kwargs()
            client.create_feedback(
                run_id=run_id,
                key=key,
                score=score,
                comment=comment or None,
                **dest_kwargs,
            )
            return True
        except Exception as exc:
            logger.warning("No se pudo enviar feedback a LangSmith (run_id=%s): %s", run_id, exc)
            return False
