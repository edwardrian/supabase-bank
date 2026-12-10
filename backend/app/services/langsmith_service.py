from __future__ import annotations

import logging
from langsmith import Client as LangSmithClient

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class LangSmithFeedbackService:
    """Envía feedback automático (evaluador del grafo) y feedback del usuario a LangSmith."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: LangSmithClient | None = None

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
            client.create_feedback(
                run_id=run_id,
                key=key,
                score=score,
                comment=comment or None,
            )
            return True
        except Exception as exc:
            logger.warning("No se pudo enviar feedback a LangSmith (run_id=%s): %s", run_id, exc)
            return False
