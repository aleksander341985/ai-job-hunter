"""Configuración: variables de entorno + perfil YAML (+ ajustes guardados desde el dashboard)."""
from __future__ import annotations

import copy
import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Carga variables de un archivo .env sin sobrescribir las ya definidas."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")
def config_file(name: str, env: str) -> Path:
    """Tu archivo personal (config/<name>.yaml, fuera del repositorio) o, si no existe, el de ejemplo."""
    if os.getenv(env):
        return Path(os.environ[env])
    personal = ROOT / "config" / f"{name}.yaml"
    return personal if personal.exists() else ROOT / "config" / f"{name}.example.yaml"


PROFILE_PATH = config_file("profile", "PROFILE_PATH")


class Settings:
    """Variables de entorno (ver .env.example)."""

    def __init__(self) -> None:
        self.database_url = normalize_db_url(os.getenv("DATABASE_URL", f"sqlite:///{ROOT / 'data' / 'jobhunter.db'}"))
        self.user_email = os.getenv("GMAIL_USER", "me")
        self.digest_to = os.getenv("DIGEST_TO", "")  # vacío = tu propia cuenta de Gmail
        # Gmail OAuth
        self.google_client_secrets = os.getenv("GOOGLE_CLIENT_SECRETS", str(ROOT / "secrets" / "client_secret.json"))
        self.gmail_token_file = os.getenv("GMAIL_TOKEN_FILE", str(ROOT / "secrets" / "token.json"))
        self.gmail_token_json = os.getenv("GMAIL_TOKEN_JSON", "")  # alternativa en Cloud Run (Secret Manager)
        # Cliente OAuth tipo "Aplicación web" para conectar Gmail desde el dashboard (botón "Conectar Gmail").
        self.google_oauth_client_json = os.getenv("GOOGLE_OAUTH_CLIENT_JSON", "")
        # Pub/Sub
        self.pubsub_topic = os.getenv("PUBSUB_TOPIC", "")  # projects/<id>/topics/gmail-job-hunter
        self.pubsub_subscription = os.getenv("PUBSUB_SUBSCRIPTION", "")  # para modo "pull" (PC local)
        self.pubsub_audience = os.getenv("PUBSUB_AUDIENCE", "")  # URL de /pubsub/push (verificación OIDC)
        self.pubsub_service_account = os.getenv("PUBSUB_SERVICE_ACCOUNT", "")
        # IA
        self.ai_enabled = os.getenv("AI_ENABLED", "true").lower() == "true" and bool(
            os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))
        # Modo mixto: Haiku (barato) analiza los correos; Sonnet (mejor redacción) adapta el CV.
        self.ai_model = os.getenv("AI_MODEL", "claude-haiku-5-5")
        self.ai_cv_model = os.getenv("AI_CV_MODEL", "claude-sonnet-5-5")
        self.ai_effort = os.getenv("AI_EFFORT", "low")
        self.ai_max_chars = int(os.getenv("AI_MAX_CHARS", "30000"))
        # Seguridad del dashboard y de las tareas programadas
        self.dashboard_password = os.getenv("DASHBOARD_PASSWORD", "")
        self.session_secret = os.getenv("SESSION_SECRET", "cambia-esto-en-produccion")
        self.task_token = os.getenv("TASK_TOKEN", "")
        self.public_url = os.getenv("PUBLIC_URL", "http://localhost:8080")
        # Etiquetado
        self.dry_run = os.getenv("DRY_RUN", "false").lower() == "true"  # true = no toca Gmail
        self.backfill_days = int(os.getenv("BACKFILL_DAYS", "60"))


def fallback_kwargs(model: str) -> dict:
    """Respaldo automático del servidor ante rechazos de seguridad. Haiku 5.5 no lo admite
    (enviarlo produce un error 400), así que solo se usa con Sonnet, Opus y Fable."""
    if model.startswith("claude-haiku"):
        return {}
    return {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def normalize_db_url(url: str) -> str:
    """Acepta la cadena tal como la copia Neon (postgresql://… o postgres://…) y usa el driver psycopg 3."""
    url = url.strip().strip('"').strip("'")
    if url.startswith("psql "):  # Neon a veces muestra el comando completo: psql 'postgresql://…'
        url = url[5:].strip().strip("'").strip('"')
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def _file_profile() -> dict:
    with open(PROFILE_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_profile(overrides: dict | None = None) -> dict:
    """Perfil efectivo = YAML + cambios guardados desde el dashboard."""
    return deep_merge(_file_profile(), overrides or {})
