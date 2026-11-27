"""Autoriza AI Job Hunter a leer y etiquetar tu Gmail (se ejecuta UNA vez en tu PC).

Requisitos: secrets/client_secret.json (OAuth "App de escritorio" creado en Google Cloud Console).
Resultado: secrets/token.json (contiene el refresh token; ¡no lo compartas ni lo subas a git!).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.gmail_client import SCOPES  # noqa: E402


def main() -> None:
    s = get_settings()
    if not Path(s.google_client_secrets).exists():
        sys.exit(f"No encuentro {s.google_client_secrets}. Descárgalo de Google Cloud Console → Credenciales.")
    flow = InstalledAppFlow.from_client_secrets_file(s.google_client_secrets, SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    Path(s.gmail_token_file).parent.mkdir(parents=True, exist_ok=True)
    Path(s.gmail_token_file).write_text(creds.to_json())
    print(f"✓ Token guardado en {s.gmail_token_file}")
    print("  Para la nube: guarda su contenido en Secret Manager como GMAIL_TOKEN_JSON.")


if __name__ == "__main__":
    main()
