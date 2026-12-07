import logging
from typing import Optional

from app.deps.deps import SupabaseCreds, get_supabase_creds
from fastapi import Depends, Header, HTTPException, Request, status
from reelix_user_context.user_context_repo import SupabaseUserContextRepo
from reelix_user_context.user_context_service import UserContextService

log = logging.getLogger(__name__)

# Single generic message for every auth failure: callers learn nothing about
# *why* a token was rejected (missing vs malformed vs expired vs unknown user).
UNAUTHORIZED_DETAIL = "Not authenticated"


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=UNAUTHORIZED_DETAIL,
        headers={"WWW-Authenticate": "Bearer"},
    )


def parse_bearer(authorization: Optional[str]) -> Optional[str]:
    """Return the bearer token from an Authorization header value, or None."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def require_bearer_token(authorization: Optional[str] = Header(None)) -> str:
    token = parse_bearer(authorization)
    if token is None:
        raise unauthorized()
    return token


def _create_client(creds: SupabaseCreds):
    from supabase import Client, create_client  # type: ignore

    client: Client = create_client(creds.url, creds.api_key)
    return client


def resolve_user_id(client, user_token: str) -> Optional[str]:
    """Resolve the user id (UUID) for a token via GoTrue. None if the token is not valid."""
    try:
        resp = client.auth.get_user(user_token)
    except Exception:
        log.info("Token rejected by Supabase auth", exc_info=False)
        return None
    user = getattr(resp, "user", None) or getattr(resp, "data", None)
    if not user:
        return None
    user_id = getattr(user, "id", None)
    if user_id is None and isinstance(user, dict):
        user_id = user.get("id")
    return str(user_id) if user_id else None


def resolve_user_id_from_creds(creds: SupabaseCreds, user_token: str) -> Optional[str]:
    """Same as resolve_user_id, building a throwaway client (used outside the DI graph)."""
    try:
        client = _create_client(creds)
    except Exception:
        log.exception("Supabase client init failed")
        return None
    return resolve_user_id(client, user_token)


def get_supabase_client(
    user_token: str = Depends(require_bearer_token),
    creds: SupabaseCreds = Depends(get_supabase_creds),
):
    """Return a Supabase client authorized as the end user (DB calls go through PostgREST with user JWT)."""
    try:
        client = _create_client(creds)
        # Critical: attach the user's JWT for DB calls so RLS (auth.uid()) is enforced.
        client.postgrest.auth(user_token)
        return client
    except Exception:
        log.exception("Supabase client init failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service unavailable",
        )


def get_current_user_id(
    request: Request,
    client=Depends(get_supabase_client),
    user_token: str = Depends(require_bearer_token),
) -> str:
    """Fetch the current user id (UUID) from GoTrue using the user's token."""
    user_id = resolve_user_id(client, user_token)
    if not user_id:
        raise unauthorized()
    # Lets the 422 handler know auth already succeeded for this request.
    request.state.user_id = user_id
    return user_id


def get_user_context_repo(
    sb=Depends(get_supabase_client),
) -> SupabaseUserContextRepo:
    return SupabaseUserContextRepo(client=sb)


def get_user_context_service(
    repo: SupabaseUserContextRepo = Depends(get_user_context_repo),
) -> UserContextService:
    return UserContextService(repo=repo)
