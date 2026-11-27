"""Acceso a Gmail API: lectura, etiquetas, envío, watch (Pub/Sub) e historial."""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr
from pathlib import Path
from typing import Iterator

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .config import get_settings

log = logging.getLogger(__name__)

# gmail.modify permite leer, etiquetar y enviar (no permite borrar definitivamente: más seguro).
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


@dataclass
class GmailMessage:
    id: str
    thread_id: str
    sender: str
    sender_name: str
    subject: str
    date: dt.datetime | None
    label_ids: list[str]
    text: str = ""
    html: str = ""
    snippet: str = ""
    list_unsubscribe: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def gmail_url(self) -> str:
        return f"https://mail.google.com/mail/u/0/#all/{self.thread_id}"


class GmailNotConnected(RuntimeError):
    pass


def _token_from_db() -> dict | None:
    from .db import kv_get, session_scope
    with session_scope() as s:
        return kv_get(s, "gmail_token")


def save_token_to_db(creds: Credentials) -> None:
    from .db import kv_set, session_scope
    with session_scope() as s:
        kv_set(s, "gmail_token", json.loads(creds.to_json()))


def has_credentials() -> bool:
    s = get_settings()
    return bool(s.gmail_token_json or _token_from_db() or Path(s.gmail_token_file).exists())


def load_credentials() -> Credentials:
    """Orden: GMAIL_TOKEN_JSON → token guardado al conectar desde el dashboard → secrets/token.json."""
    s = get_settings()
    source = "env"
    info = json.loads(s.gmail_token_json) if s.gmail_token_json else None
    if info is None:
        info, source = _token_from_db(), "db"
    if info is None and Path(s.gmail_token_file).exists():
        info, source = json.loads(Path(s.gmail_token_file).read_text()), "file"
    if info is None:
        raise GmailNotConnected("Gmail no está conectado: abre el dashboard y pulsa «Conectar Gmail».")
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if not creds.valid and creds.refresh_token:
        from google.auth.exceptions import RefreshError
        try:
            creds.refresh(Request())
        except RefreshError as e:
            # Permiso revocado o vencido (p. ej. app en modo "Prueba": vence a los 7 días).
            if source == "db":
                from .db import kv_set, session_scope
                with session_scope() as s_:
                    kv_set(s_, "gmail_token", None)
            raise GmailNotConnected("El permiso de Gmail venció o fue revocado: pulsa «Conectar Gmail».") from e
        if source == "db":
            save_token_to_db(creds)
        elif source == "file":
            Path(s.gmail_token_file).write_text(creds.to_json())
    return creds


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _walk_parts(payload: dict) -> Iterator[dict]:
    yield payload
    for p in payload.get("parts", []) or []:
        yield from _walk_parts(p)


class GmailClient:
    def __init__(self, creds: Credentials | None = None, service=None):
        self.svc = service or build("gmail", "v1", credentials=creds or load_credentials(), cache_discovery=False)
        self._label_cache: dict[str, str] = {}

    # ─────────── Lectura ───────────
    def profile(self) -> dict:
        return self.svc.users().getProfile(userId="me").execute()

    def list_message_ids(self, query: str, max_results: int = 5000) -> list[str]:
        ids, token = [], None
        while True:
            resp = self.svc.users().messages().list(
                userId="me", q=query, pageToken=token, maxResults=min(500, max_results)
            ).execute()
            ids += [m["id"] for m in resp.get("messages", [])]
            token = resp.get("nextPageToken")
            if not token or len(ids) >= max_results:
                return ids[:max_results]

    def get_message(self, msg_id: str) -> GmailMessage:
        raw = self.svc.users().messages().get(userId="me", id=msg_id, format="full").execute()
        return self.parse_message(raw)

    @staticmethod
    def parse_message(raw: dict) -> GmailMessage:
        payload = raw.get("payload", {})
        headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
        name, addr = parseaddr(headers.get("from", ""))
        text, html = "", ""
        for part in _walk_parts(payload):
            mime = part.get("mimeType", "")
            data = (part.get("body") or {}).get("data")
            if not data:
                continue
            if mime == "text/plain" and not text:
                text = _decode(data)
            elif mime == "text/html" and not html:
                html = _decode(data)
        date = None
        if raw.get("internalDate"):
            date = dt.datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=dt.timezone.utc).replace(tzinfo=None)
        return GmailMessage(
            id=raw["id"], thread_id=raw.get("threadId", raw["id"]), sender=addr.lower(), sender_name=name,
            subject=headers.get("subject", ""), date=date, label_ids=raw.get("labelIds", []), text=text, html=html,
            snippet=raw.get("snippet", ""), list_unsubscribe=headers.get("list-unsubscribe", ""), headers=headers,
        )

    # ─────────── Etiquetas ───────────
    def ensure_label(self, name: str) -> str:
        if name in self._label_cache:
            return self._label_cache[name]
        labels = self.svc.users().labels().list(userId="me").execute().get("labels", [])
        for lb in labels:
            self._label_cache[lb["name"]] = lb["id"]
        if name not in self._label_cache:
            created = self.svc.users().labels().create(
                userId="me",
                body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
            ).execute()
            self._label_cache[name] = created["id"]
            log.info("Etiqueta creada en Gmail: %s", name)
        return self._label_cache[name]

    def modify_labels(self, msg_id: str, add: list[str] = (), remove: list[str] = ()) -> None:
        body = {
            "addLabelIds": [self.ensure_label(n) if not n.isupper() else n for n in add],
            "removeLabelIds": [self.ensure_label(n) if not n.isupper() else n for n in remove],
        }
        self.svc.users().messages().modify(userId="me", id=msg_id, body=body).execute()

    # ─────────── Envío ───────────
    def send_html(self, to: str, subject: str, html: str, text: str = "") -> None:
        msg = MIMEMultipart("alternative")
        msg["To"] = to
        msg["From"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(text or "Abre este correo en un cliente compatible con HTML.", "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        self.svc.users().messages().send(userId="me", body={"raw": raw}).execute()

    # ─────────── Tiempo real: watch + historial ───────────
    def watch(self, topic: str, label_ids: list[str] | None = None) -> dict:
        body = {"topicName": topic, "labelIds": label_ids or ["INBOX"], "labelFilterBehavior": "INCLUDE"}
        return self.svc.users().watch(userId="me", body=body).execute()

    def stop_watch(self) -> None:
        self.svc.users().stop(userId="me").execute()

    def history_message_ids(self, start_history_id: str) -> tuple[list[str], str | None]:
        """IDs de mensajes nuevos desde start_history_id. Devuelve (ids, nuevo_history_id)."""
        ids: list[str] = []
        token, latest = None, None
        try:
            while True:
                resp = self.svc.users().history().list(
                    userId="me", startHistoryId=start_history_id, historyTypes=["messageAdded"],
                    labelId="INBOX", pageToken=token,
                ).execute()
                latest = resp.get("historyId", latest)
                for h in resp.get("history", []):
                    for m in h.get("messagesAdded", []):
                        mid = m["message"]["id"]
                        if mid not in ids:
                            ids.append(mid)
                token = resp.get("nextPageToken")
                if not token:
                    return ids, latest
        except HttpError as e:
            if e.resp.status == 404:  # historyId demasiado antiguo → resincronizar por búsqueda
                log.warning("historyId expirado; se hará una sincronización completa de los últimos 2 días")
                return self.list_message_ids("newer_than:2d", 500), None
            raise
