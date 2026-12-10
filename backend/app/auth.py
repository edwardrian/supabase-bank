from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.models import AuthenticatedUser
from app.services.supabase_client import SupabaseRepository

bearer_scheme = HTTPBearer(auto_error=False)


def get_supabase_repo(request: Request) -> SupabaseRepository:
    return request.app.state.supabase_repo


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    supabase_repo: SupabaseRepository = Depends(get_supabase_repo),
) -> AuthenticatedUser:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Falta el token de sesión de Supabase (Magic Link).",
        )
    user = supabase_repo.verify_jwt(credentials.credentials)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesión inválida o expirada. Vuelve a iniciar sesión con tu correo.",
        )
    return user
