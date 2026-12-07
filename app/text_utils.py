"""Utilidades de texto: normalización, HTML→texto y compactación de enlaces."""
from __future__ import annotations

import hashlib
import re
import unicodedata

from bs4 import BeautifulSoup

_URL_RE = re.compile(r"https?://[^\s<>\"')\]|]+")
_INVISIBLE_RE = re.compile(r"[​-‏⁠﻿͏­ ]+")
_SKIP_LINK_WORDS = (
    "unsubscribe", "cancel", "darse-de-baja", "/legal", "privacy", "privacidad", "avisolegal",
    "/help", "support", "subscriptions.", "/alerts", "play.google.com", "itunes.apple.com",
    "premium/products", "/u?", "settings", "preferences", "facebook.com", "twitter.com", "instagram.com",
)


def normalize(text: str) -> str:
    """Minúsculas, sin tildes, espacios simples."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.lower()).strip()


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "head", "title", "meta"]):
        tag.decompose()
    # Mantener los enlaces como "texto (url)" para poder identificar enlaces de postulación.
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        label = a.get_text(" ", strip=True)
        if href.startswith("http"):
            a.replace_with(f" {label} {href} " if label else f" {href} ")
    for br in soup.find_all(["br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "td"]):
        br.insert_after("\n")
    text = soup.get_text(" ")
    return clean_text(text)


def email_text(plain: str, html: str) -> str:
    """Texto del correo para analizar. Se prefiere el texto plano, salvo que venga vacío/corto o sin
    enlaces mientras el HTML sí los tiene (p. ej. Bumeran: el texto plano no trae ningún enlace)."""
    if not html:
        return clean_text(plain)
    if len(plain or "") > 200 and _URL_RE.search(plain):
        return clean_text(plain)
    return html_to_text(html)


def link_for_title(text: str, title: str, company: str | None = None) -> str | None:
    """Primer enlace útil que aparece después del título del aviso. Si el título se repite en el
    correo (p. ej. dos «Jefe de Sistemas»), se prefiere la aparición seguida de la empresa."""
    want = normalize(title)
    if not want or not text:
        return None
    norm = normalize(text)
    starts = [m.start() for m in re.finditer(re.escape(want), norm)]
    if not starts:
        return None
    co = normalize(company or "")
    if co and len(starts) > 1:
        def block(p: int) -> str:  # del título hasta el siguiente enlace (el aviso completo)
            nxt = _URL_RE.search(norm, p)
            return norm[p:nxt.start() if nxt else len(norm)]
        starts.sort(key=lambda p: co not in block(p))
    by_norm = {normalize(u): u for u in (m.group(0).rstrip(".,;") for m in _URL_RE.finditer(text))}
    for m in _URL_RE.finditer(norm[starts[0] + len(want):]):
        url = m.group(0).rstrip(".,;")
        if any(w in url for w in _SKIP_LINK_WORDS):
            continue
        return by_norm.get(url)
    return None


def clean_text(text: str) -> str:
    text = _INVISIBLE_RE.sub("", text or "")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\|\s*\|+", "|", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def compact_links(text: str) -> tuple[str, dict[str, str]]:
    """Reemplaza URLs por marcadores [L1], [L2]… para ahorrar tokens.

    Devuelve el texto compactado y el mapa marcador→URL. Los enlaces de baja,
    privacidad, ayuda, etc. se eliminan.
    """
    mapping: dict[str, str] = {}
    reverse: dict[str, str] = {}

    def repl(m: re.Match) -> str:
        url = m.group(0).rstrip(".,;")
        low = url.lower()
        if any(w in low for w in _SKIP_LINK_WORDS):
            return ""
        if url in reverse:
            return f"[{reverse[url]}]"
        key = f"L{len(mapping) + 1}"
        mapping[key] = url
        reverse[url] = key
        return f"[{key}]"

    out = _URL_RE.sub(repl, text or "")
    out = re.sub(r"\[\]\(\s*\)", "", out)
    out = re.sub(r"[ \t]+", " ", out)
    return out, mapping


def fingerprint(*parts: str) -> str:
    """Huella estable para deduplicar ofertas (título + empresa)."""
    base = "|".join(re.sub(r"[^a-z0-9 ]", "", normalize(p or "")) for p in parts)
    base = re.sub(r"\s+", " ", base).strip()
    return hashlib.sha1(base.encode()).hexdigest()[:20]


def truncate(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[:max_chars] + "\n…[texto recortado]"
