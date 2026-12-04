"""Authentication and Drive service-factory construction.

Google imports are done lazily inside the functions so that importing the
package (e.g. for unit tests) never requires ``google.colab`` or network access.

No secrets are stored in code: authentication relies on Colab's user auth,
Application Default Credentials, or a service-account file path supplied at
runtime via an environment variable.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
# Socket timeout (seconds) on every Drive API HTTP connection so a stalled TCP
# socket never freezes a long-running Colab Pro+ background job indefinitely.
DEFAULT_HTTP_TIMEOUT = 120


def _wrap_thread_safe_refresh(credentials):
    """Serialize concurrent OAuth2 token refreshes across worker threads.

    ``google-auth`` Credentials objects mutate ``token``/``expiry`` without a
    lock; at the 60-minute mark on a multi-worker Colab Pro+ run, all workers
    can hit expiry simultaneously. Double-checked locking ensures only one
    refresh RPC fires per hour while siblings reuse the freshly minted token.
    """
    refresh = getattr(credentials, "refresh", None)
    if not callable(refresh) or getattr(credentials, "_gdrive_turbo_refresh_locked", False):
        return credentials
    lock = threading.Lock()

    def _locked_refresh(request):
        with lock:
            if getattr(credentials, "valid", False) and not getattr(credentials, "expired", True):
                return
            refresh(request)

    try:
        credentials.refresh = _locked_refresh
        credentials._gdrive_turbo_refresh_locked = True
    except (AttributeError, TypeError):
        pass
    return credentials


def _build(credentials=None, *, timeout: int = DEFAULT_HTTP_TIMEOUT):
    from googleapiclient.discovery import build

    if credentials is not None:
        credentials = _wrap_thread_safe_refresh(credentials)
        try:
            import google_auth_httplib2  # type: ignore
            import httplib2  # type: ignore

            authed_http = google_auth_httplib2.AuthorizedHttp(
                credentials, http=httplib2.Http(timeout=timeout)
            )
            return build("drive", "v3", http=authed_http, cache_discovery=False)
        except Exception:
            return build("drive", "v3", credentials=credentials, cache_discovery=False)
    return build("drive", "v3", cache_discovery=False)


def make_service_factory(
    *,
    prefer_colab: bool = True,
    scopes: list[str] | None = None,
    service_account_file: str | None = None,
    client_secrets_file: str | None = None,
    token_file: str | None = None,
) -> Callable[[], object]:
    """Return a thread-safe factory that builds a fresh Drive ``service``.

    Resolution order:

    1. Colab user auth (when ``prefer_colab`` and running in Colab).
    2. A service-account file (arg or ``GDRIVE_SERVICE_ACCOUNT_FILE`` /
       ``GOOGLE_APPLICATION_CREDENTIALS``).
    3. Desktop OAuth2 browser flow / saved user token (``token_file`` or
       ``client_secrets_file`` / ``GDRIVE_OAUTH_CLIENT_SECRETS`` /
       ``GDRIVE_TOKEN_FILE``).
    4. Application Default Credentials.
    """
    scopes = scopes or DRIVE_SCOPES

    if prefer_colab:
        try:
            from google.colab import auth as colab_auth  # type: ignore

            colab_auth.authenticate_user()
            colab_creds = None
            try:
                import google.auth  # type: ignore

                colab_creds, _ = google.auth.default(scopes=scopes)
            except Exception:
                colab_creds = None

            def colab_factory() -> object:
                return _build(colab_creds)

            return colab_factory
        except Exception:
            pass

    sa_file = (
        service_account_file
        or os.environ.get("GDRIVE_SERVICE_ACCOUNT_FILE")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    )
    if sa_file:
        from google.oauth2 import service_account  # type: ignore

        creds = service_account.Credentials.from_service_account_file(sa_file, scopes=scopes)

        def sa_factory() -> object:
            return _build(creds)

        return sa_factory

    secrets_path = client_secrets_file or os.environ.get("GDRIVE_OAUTH_CLIENT_SECRETS")
    tok_path = token_file or os.environ.get("GDRIVE_TOKEN_FILE")
    if not tok_path and secrets_path:
        tok_path = os.path.join(os.path.expanduser("~"), ".gdrive_turbo_copy", "token.json")
    if tok_path and os.path.exists(tok_path):
        creds = _load_or_refresh_user_token(tok_path, scopes, secrets_path)
        if creds is not None:
            def token_factory() -> object:
                return _build(creds)

            return token_factory
    if secrets_path:
        creds = _run_desktop_oauth_flow(secrets_path, scopes, tok_path)

        def oauth_factory() -> object:
            return _build(creds)

        return oauth_factory

    import google.auth  # type: ignore

    creds, _ = google.auth.default(scopes=scopes)

    def adc_factory() -> object:
        return _build(creds)

    return adc_factory


def _save_user_token(creds: object, token_path: str | None) -> None:
    if not token_path:
        return
    to_json = getattr(creds, "to_json", None)
    if not callable(to_json):
        return
    parent = os.path.dirname(os.path.abspath(token_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(token_path, "w", encoding="utf-8") as fh:
        fh.write(to_json())
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass


def _load_or_refresh_user_token(
    token_path: str, scopes: list[str], client_secrets_path: str | None
) -> object | None:
    from google.auth.transport.requests import Request  # type: ignore
    from google.oauth2.credentials import Credentials  # type: ignore

    creds = Credentials.from_authorized_user_file(token_path, scopes=scopes)
    if getattr(creds, "valid", False):
        return creds
    if getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
        try:
            creds.refresh(Request())
            _save_user_token(creds, token_path)
            return creds
        except Exception:
            if not client_secrets_path:
                raise
            return None
    return creds if not client_secrets_path else None


def _run_desktop_oauth_flow(
    client_secrets_path: str, scopes: list[str], token_path: str | None
) -> object:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Desktop OAuth browser login requires 'google-auth-oauthlib'. "
            "Install it with: pip install 'gdrive-turbo-copy[desktop]'"
        ) from exc

    flow = InstalledAppFlow.from_client_secrets_file(client_secrets_path, scopes=scopes)
    creds = flow.run_local_server(port=0)
    _save_user_token(creds, token_path)
    return creds


def describe_auth_environment(
    *,
    service_account_file: str | None = None,
    client_secrets_file: str | None = None,
    token_file: str | None = None,
) -> dict[str, str | bool]:
    """Return a non-secret summary of which auth source will be used."""
    sa_file = (
        service_account_file
        or os.environ.get("GDRIVE_SERVICE_ACCOUNT_FILE")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    )
    if sa_file:
        return {"method": "service_account", "configured": os.path.exists(sa_file), "detail": os.path.basename(sa_file)}
    tok_path = token_file or os.environ.get("GDRIVE_TOKEN_FILE")
    secrets_path = client_secrets_file or os.environ.get("GDRIVE_OAUTH_CLIENT_SECRETS")
    default_tok = os.path.join(os.path.expanduser("~"), ".gdrive_turbo_copy", "token.json")
    if tok_path and os.path.exists(tok_path):
        return {"method": "oauth_token", "configured": True, "detail": os.path.basename(tok_path)}
    if secrets_path:
        has_tok = os.path.exists(default_tok)
        return {
            "method": "desktop_oauth",
            "configured": os.path.exists(secrets_path) or has_tok,
            "detail": os.path.basename(secrets_path),
        }
    if os.path.exists(default_tok):
        return {"method": "oauth_token", "configured": True, "detail": "token.json"}
    return {"method": "adc", "configured": True, "detail": "Application Default Credentials (gcloud)"}


def fetch_account_identifier(client) -> str | None:
    """Best-effort account identifier (email, else ``root-<id>``)."""
    try:
        about = client.about_user()
        email = (about.get("user") or {}).get("emailAddress")
        if email:
            return email
    except Exception:
        pass
    try:
        root = client.get_metadata("root", fields="id")
        root_id = root.get("id")
        if root_id:
            return f"root-{root_id}"
        return None
    except Exception:
        return None
