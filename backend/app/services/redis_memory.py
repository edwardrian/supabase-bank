from __future__ import annotations

import json
import logging
from typing import Any

from langsmith import traceable
from redis.asyncio import Redis

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class RedisConversationMemory:
    """Memoria persistente larga en Redis con campo `summary` + ventana reciente.

    Estructura almacenada en `conv:{user_id}:{conversation_id}`:
    {
        "summary": "Resumen acumulativo del usuario y contexto financiero...",
        "recent_messages": [{"role": "user"|"assistant", "content": "..."}]
    }
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._redis: Redis | None = None

    async def connect(self) -> None:
        if self._redis is None:
            self._redis = Redis.from_url(
                self.settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    @staticmethod
    def _key(user_id: str, conversation_id: str) -> str:
        return f"conv:{user_id}:{conversation_id}"

    async def ping(self) -> bool:
        try:
            await self.connect()
            assert self._redis is not None
            return bool(await self._redis.ping())
        except Exception:
            return False

    @traceable(run_type="retriever", name="RedisLoadMemory")
    async def load(
        self,
        *,
        user_id: str,
        conversation_id: str,
        fallback_summary: str = "",
        fallback_messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Carga `summary` y mensajes recientes desde Redis, con fallback a Supabase."""
        key = self._key(user_id, conversation_id)
        try:
            await self.connect()
            assert self._redis is not None
            raw = await self._redis.get(key)
            if raw:
                data = json.loads(raw)
                return {
                    "summary": data.get("summary", fallback_summary) or "",
                    "recent_messages": data.get("recent_messages", [])[
                        -self.settings.redis_recent_window :
                    ],
                    "source": "redis",
                }
        except Exception as exc:
            logger.warning("Redis no disponible al leer memoria (%s). Usando fallback Postgres.", exc)

        # Fallback a Supabase y warm-up silencioso en Redis
        state = {
            "summary": fallback_summary or "",
            "recent_messages": (fallback_messages or [])[
                -self.settings.redis_recent_window :
            ],
            "source": "supabase_fallback",
        }
        await self._safe_set(key, state)
        return state

    @traceable(run_type="tool", name="RedisSaveMemory")
    async def save_turn(
        self,
        *,
        user_id: str,
        conversation_id: str,
        user_message: str,
        assistant_message: str,
        new_summary: str,
        existing_recent: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Guarda el último turno y el nuevo `summary` en Redis con TTL."""
        recent = list(existing_recent or [])
        recent.append({"role": "user", "content": user_message})
        recent.append({"role": "assistant", "content": assistant_message})
        recent = recent[-self.settings.redis_recent_window :]

        payload = {
            "summary": new_summary.strip(),
            "recent_messages": recent,
        }
        await self._safe_set(self._key(user_id, conversation_id), payload)
        return payload

    async def delete_conversation(self, user_id: str, conversation_id: str) -> None:
        try:
            await self.connect()
            assert self._redis is not None
            await self._redis.delete(self._key(user_id, conversation_id))
        except Exception as exc:
            logger.warning("No se pudo limpiar la clave Redis: %s", exc)

    async def _safe_set(self, key: str, data: dict[str, Any]) -> None:
        try:
            await self.connect()
            assert self._redis is not None
            await self._redis.set(
                key,
                json.dumps(
                    {
                        "summary": data.get("summary", ""),
                        "recent_messages": data.get("recent_messages", []),
                    },
                    ensure_ascii=False,
                ),
                ex=self.settings.redis_ttl_seconds,
            )
        except Exception as exc:
            logger.warning("No se pudo escribir memoria en Redis: %s", exc)
