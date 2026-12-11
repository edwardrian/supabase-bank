from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from storage3.exceptions import StorageApiError
from supabase import Client, create_client

from app.config import Settings, get_settings
from app.models import AuthenticatedUser
from app.services.tariff_catalog import TARIFF_BUCKET

logger = logging.getLogger(__name__)


class SupabaseRepository:
    """Acceso de backend a Supabase utilizando exclusivamente la Secret Key (service_role).

    El frontend solo usa la Publishable Key para recibir datos y eventos Realtime (con RLS).
    Todas las escrituras y mutaciones pasan por este repositorio tras validar el JWT del usuario.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: Client | None = None

    @property
    def client(self) -> Client:
        if self._client is None:
            if not self.settings.supabase_url or not self.settings.supabase_secret_key:
                raise RuntimeError(
                    "Faltan SUPABASE_URL o SUPABASE_SECRET_KEY en backend/.env"
                )
            self._client = create_client(
                self.settings.supabase_url,
                self.settings.supabase_secret_key,
            )
        return self._client

    def verify_jwt(self, access_token: str) -> AuthenticatedUser | None:
        """Valida el JWT emitido por Supabase Auth."""
        try:
            response = self.client.auth.get_user(access_token)
            user = getattr(response, "user", None)
            if not user:
                return None
            return AuthenticatedUser(id=str(user.id), email=user.email or "")
        except Exception as exc:
            logger.warning("Fallo verificando JWT de Supabase: %s", exc)
            return None

    def create_instant_login_token(self, email: str) -> dict[str, str]:
        """Crea o recupera un usuario por correo y genera un token_hash de acceso inmediato sin enviar correo."""
        normalized = email.strip().lower()
        response = self.client.auth.admin.generate_link(
            {
                "type": "magiclink",
                "email": normalized,
            }
        )
        props = response.properties
        hashed_token = getattr(props, "hashed_token", None)
        verification_type = getattr(props, "verification_type", None) or "magiclink"
        if not hashed_token:
            raise RuntimeError(
                "Supabase no devolvió token de acceso inmediato."
            )
        return {
            "email": normalized,
            "token_hash": str(hashed_token),
            "verification_type": str(verification_type),
        }

    # --- Conversations ---

    def create_conversation(
        self, user_id: str, title: str = "Nueva consulta bancaria"
    ) -> dict[str, Any]:
        res = (
            self.client.table("conversations")
            .insert({"user_id": user_id, "title": title, "summary": ""})
            .execute()
        )
        return res.data[0]

    def get_conversation(
        self, conversation_id: str, user_id: str
    ) -> dict[str, Any] | None:
        res = (
            self.client.table("conversations")
            .select("*")
            .eq("id", conversation_id)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        return res.data[0] if res.data else None

    def list_conversations(self, user_id: str) -> list[dict[str, Any]]:
        res = (
            self.client.table("conversations")
            .select("*")
            .eq("user_id", user_id)
            .order("updated_at", desc=True)
            .limit(50)
            .execute()
        )
        return res.data or []

    def delete_conversation(self, conversation_id: str, user_id: str) -> bool:
        res = (
            self.client.table("conversations")
            .delete()
            .eq("id", conversation_id)
            .eq("user_id", user_id)
            .execute()
        )
        return bool(res.data)

    def update_conversation_memory(
        self,
        conversation_id: str,
        user_id: str,
        summary: str,
        title: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {"summary": summary}
        if title:
            payload["title"] = title
        (
            self.client.table("conversations")
            .update(payload)
            .eq("id", conversation_id)
            .eq("user_id", user_id)
            .execute()
        )

    # --- Messages (disparan Supabase Realtime hacia el frontend) ---

    def create_user_message(
        self, conversation_id: str, user_id: str, content: str
    ) -> dict[str, Any]:
        res = (
            self.client.table("messages")
            .insert(
                {
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "role": "user",
                    "content": content,
                    "status": "completed",
                }
            )
            .execute()
        )
        return res.data[0]

    def create_assistant_placeholder(
        self,
        conversation_id: str,
        user_id: str,
        langsmith_run_id: str,
    ) -> dict[str, Any]:
        res = (
            self.client.table("messages")
            .insert(
                {
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "role": "assistant",
                    "content": "",
                    "status": "pending",
                    "status_detail": "Iniciando flujo de investigación bancaria...",
                    "langsmith_run_id": langsmith_run_id,
                }
            )
            .execute()
        )
        return res.data[0]

    def update_assistant_message(
        self,
        message_id: str,
        *,
        status: str | None = None,
        status_detail: str | None = None,
        content: str | None = None,
        refined_query: dict[str, Any] | None = None,
        extracted_data: dict[str, Any] | None = None,
        evaluation_feedback: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {}
        if status is not None:
            payload["status"] = status
        if status_detail is not None:
            payload["status_detail"] = status_detail
        if content is not None:
            payload["content"] = content
        if refined_query is not None:
            payload["refined_query"] = refined_query
        if extracted_data is not None:
            payload["extracted_data"] = extracted_data
        if evaluation_feedback is not None:
            payload["evaluation_feedback"] = evaluation_feedback
        if error_message is not None:
            payload["error_message"] = error_message

        if payload:
            self.client.table("messages").update(payload).eq("id", message_id).execute()

    def get_recent_messages(
        self, conversation_id: str, user_id: str, limit: int = 8
    ) -> list[dict[str, Any]]:
        res = (
            self.client.table("messages")
            .select("role, content, created_at")
            .eq("conversation_id", conversation_id)
            .eq("user_id", user_id)
            .eq("status", "completed")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        rows = res.data or []
        rows.reverse()
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    def get_message(self, message_id: str, user_id: str) -> dict[str, Any] | None:
        res = (
            self.client.table("messages")
            .select("*")
            .eq("id", message_id)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        return res.data[0] if res.data else None

    def has_tariff_document(self, sha256: str, provider: str) -> bool:
        result = (
            self.client.table("bank_tariff_documents").select("sha256")
            .eq("sha256", sha256).eq("provider", provider).limit(1).execute()
        )
        return bool(result.data)

    def save_tariff_document(
        self, sha256: str, provider: str, pdf: bytes, markdown: str, parser_job_id: str | None,
    ) -> None:
        bucket = self.client.storage.from_(TARIFF_BUCKET)
        try:
            bucket.upload(f"{sha256}.pdf", pdf, {"content-type": "application/pdf", "upsert": "false"})
        except StorageApiError as exc:
            if exc.code not in {"Duplicate", "ResourceAlreadyExists", "KeyAlreadyExists"} and str(exc.status) != "409":
                raise
        self.client.table("bank_tariff_documents").upsert(
            {"sha256": sha256, "provider": provider, "markdown": markdown, "parser_job_id": parser_job_id},
            on_conflict="sha256,provider",
            ignore_duplicates=True,
        ).execute()

    def publish_tariff_reference(self, reference: dict[str, Any]) -> dict[str, Any]:
        identity = ("country_key", "bank_key", "effective_month", "sha256", "provider")
        table = "bank_tariff_references"
        result = self.client.table(table).upsert(
            reference, on_conflict=",".join(identity), ignore_duplicates=True,
        ).execute()
        if result.data:
            return result.data[0]
        existing = self.client.table(table).select("*")
        for field in identity:
            existing = existing.eq(field, reference[field])
        return existing.single().execute().data

    def find_bank_tariffs(
        self, country_key: str | None, bank_key: str | None, month: str | None, limit: int,
    ) -> list[dict[str, Any]]:
        return self.client.rpc("find_bank_tariffs", {
            "requested_country": country_key,
            "requested_bank": bank_key,
            "requested_month": month,
            "max_results": limit,
        }).execute().data or []

    # --- Scraped Pages (trazabilidad + caché temporal) ---

    def find_recent_scraped_page(
        self, url: str, max_age_hours: int
    ) -> dict[str, Any] | None:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
        ).isoformat()
        res = (
            self.client.table("scraped_pages")
            .select("url, bank_name, raw_markdown, scraped_at")
            .eq("url", url)
            .eq("scrape_status", "success")
            .gte("scraped_at", cutoff)
            .order("scraped_at", desc=True)
            .limit(1)
            .execute()
        )
        return res.data[0] if res.data else None

    def save_scraped_page(
        self,
        *,
        message_id: str,
        user_id: str,
        url: str,
        bank_name: str | None,
        raw_markdown: str | None,
        scrape_status: str,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        res = (
            self.client.table("scraped_pages")
            .insert(
                {
                    "message_id": message_id,
                    "user_id": user_id,
                    "url": url,
                    "bank_name": bank_name,
                    "raw_markdown": raw_markdown,
                    "scrape_status": scrape_status,
                    "error_message": error_message,
                }
            )
            .execute()
        )
        return res.data[0]

    # --- Feedback ---

    def upsert_feedback(
        self,
        *,
        message_id: str,
        user_id: str,
        score: int,
        comment: str | None = None,
    ) -> dict[str, Any]:
        res = (
            self.client.table("message_feedback")
            .upsert(
                {
                    "message_id": message_id,
                    "user_id": user_id,
                    "score": score,
                    "comment": comment,
                },
                on_conflict="message_id,user_id",
            )
            .execute()
        )
        return res.data[0]
