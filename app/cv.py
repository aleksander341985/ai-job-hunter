"""CV adaptado a cada oferta: la IA elige, ordena y reescribe; la app verifica y genera el PDF.

Principio: NUNCA inventar. Empresas, cargos, fechas y estudios se copian del CV base
(config/cv_base.yaml). La IA solo puede reescribir viñetas citando de qué viñeta(s) originales
salen; cualquier cifra o sigla que no exista en el CV base (o en el banco de logros) se rechaza
y se usa el texto original.
"""
from __future__ import annotations

import io
import json
import logging
import re
import unicodedata
from functools import lru_cache
from typing import Literal

import anthropic
import yaml
from pydantic import BaseModel, Field

from .config import config_file, fallback_kwargs, get_settings

log = logging.getLogger(__name__)
CV_BASE_PATH = config_file("cv_base", "CV_BASE_PATH")

# Máximo de viñetas por experiencia (de la más reciente a la más antigua) para no pasar de 2 páginas.
BULLET_LIMITS = {"E1": 7, "E2": 3, "E3": 2, "E4": 1}
MAX_PAGES = 2


# ───────────────────────── CV base ─────────────────────────

@lru_cache
def _file_base() -> dict:
    with open(CV_BASE_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_cv_base(overrides: dict | None = None) -> dict:
    """CV base + datos editables desde Configuración (teléfono y banco de logros)."""
    base = json.loads(json.dumps(_file_base()))  # copia profunda
    ov = overrides or {}
    if ov.get("phone"):
        base["contact"]["phone"] = ov["phone"].strip()
    lines = [l.strip(" -•\t") for l in str(ov.get("bank") or "").splitlines()]
    base["bank"] = [{"id": f"B{i}", "text": l} for i, l in enumerate([l for l in lines if l], start=1)]
    return base


def _corpus(base: dict) -> str:
    parts = [base["headline"]["es"], base["headline"]["en"], base["summary"]["es"], base["summary"]["en"]]
    for e in base["experience"]:
        parts += [e["title"]["es"], e["title"]["en"], e["company"]]
        parts += [b["es"] for b in e["bullets"]] + [b["en"] for b in e["bullets"]]
    parts += [s["es"] for s in base["skills"]] + [s["en"] for s in base["skills"]]
    for ed in base["education"]:
        parts += [ed["title"]["es"], ed["title"]["en"], ed["school"]]
    parts += [c["es"] for c in base["courses"]] + [b["text"] for b in base.get("bank", [])]
    return "\n".join(parts)


_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_ACR_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,}(?=s?\b)")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUM_RE.findall(text or "")}


def _acronyms(text: str) -> set[str]:
    return set(_ACR_RE.findall(text or ""))


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


# ───────────────────────── Esquema de la respuesta de la IA ─────────────────────────
# Simple a propósito (todos obligatorios, sin opcionales): evita "Grammar compilation timed out".

class CVBullet(BaseModel):
    text: str = Field(description="Viñeta reescrita, en el idioma del CV")
    source_ids: list[str] = Field(description="Ids de las viñetas originales en que se basa, p. ej. ['E1.7']")


class CVExperience(BaseModel):
    exp_id: str = Field(description="Id de la experiencia: E1, E2, E3 o E4")
    bullets: list[CVBullet]


class TailoredCV(BaseModel):
    language: Literal["es", "en"] = Field(description="Idioma del aviso: es o en")
    headline: str = Field(description="Titular profesional (máx. 120 caracteres) basado en el CV base")
    summary: str = Field(description="Perfil profesional adaptado (máx. 80 palabras)")
    skill_ids: list[str] = Field(description="Ids de habilidades (S1..S23) de más a menos relevante")
    experiences: list[CVExperience]
    additional: list[CVBullet] = Field(description="Datos del banco de logros (B#) que no encajan en una experiencia")


SYSTEM = """Eres un experto en reclutamiento de TI y redacción de CVs compatibles con ATS (Perú y Latinoamérica).
Adaptas el CV de un candidato a una oferta concreta SIN INVENTAR NADA.

REGLAS OBLIGATORIAS
1. Solo puedes usar hechos del CV base y del banco de logros (B#). Nunca agregues herramientas, certificaciones,
   cifras, empresas, responsabilidades o logros que no estén ahí, aunque la oferta los pida.
2. Cada viñeta debe indicar en source_ids las viñetas originales (E1.7, E2.3, B2…) de las que sale.
   Puedes reformular, resumir o combinar 2 viñetas de la MISMA experiencia, y usar las palabras clave del aviso
   SOLO cuando describan algo que el candidato realmente hizo.
3. Conserva las cifras exactamente como están en el CV base (porcentajes, montos, plazos, tamaño de equipos…).
4. Idioma: el del aviso (es o en). Si es inglés, usa las versiones "en" del CV base como punto de partida.
5. Máximo de viñetas: E1 hasta 7, E2 hasta 3, E3 hasta 2, E4 hasta 1. Ordena cada experiencia poniendo primero
   lo más relevante para el puesto. Incluye las 4 experiencias.
6. Viñetas de 1 a 2 líneas, empezando con verbo de acción en pasado (Lideré, Implementé… / Led, Implemented…).
7. headline: reordena o ajusta los roles del titular base para el puesto (no inventes cargos ni certificaciones).
8. summary: 3–4 frases (máx. 80 palabras), en primera persona implícita, destacando lo que el puesto pide y el
   candidato sí tiene.
9. skill_ids: elige 10 a 16 habilidades del CV base, de más a menos relevante para el puesto.
10. additional: solo datos del banco de logros que no correspondan a una experiencia (idiomas, certificaciones en
    curso…). Si no hay banco de logros, devuelve una lista vacía.
"""


def _offer_block(offer, description: str) -> str:
    parts = [f"Puesto: {offer.title}", f"Empresa: {offer.company or 'no indicada'}",
             f"Ubicación: {offer.location or 'no indicada'}"]
    for label, val in (("Conocimientos pedidos", offer.knowledge), ("Gestión pedida", offer.management),
                       ("Responsabilidades", offer.responsibilities)):
        if val:
            parts.append(f"{label}: {', '.join(val)}")
    if offer.summary:
        parts.append(f"Resumen: {offer.summary}")
    if description.strip():
        parts.append(f"Descripción completa del aviso (pegada por el candidato):\n{description.strip()[:15000]}")
    else:
        parts.append("(No hay descripción completa: adapta según el título y los datos anteriores.)")
    return "\n".join(parts)


def _base_for_prompt(base: dict) -> str:
    slim = {
        "headline": base["headline"], "summary": base["summary"],
        "experience": [{"id": e["id"], "title": e["title"], "company": e["company"],
                        "bullets": [{"id": b["id"], "es": b["es"], "en": b["en"]} for b in e["bullets"]]}
                       for e in base["experience"]],
        "skills": base["skills"],
        "education": [{"title": ed["title"], "school": ed["school"]} for ed in base["education"]],
        "courses": base["courses"],
        "bank": base.get("bank", []),
    }
    return json.dumps(slim, ensure_ascii=False, indent=1)


class CVTailor:
    def __init__(self, client: anthropic.Anthropic | None = None):
        self.settings = get_settings()
        self.client = client or anthropic.Anthropic(max_retries=3)
        self.use_structured = True

    def tailor(self, base: dict, offer, description: str) -> TailoredCV | None:
        system = SYSTEM + "\n\nCV BASE (fuente única de la verdad):\n" + _base_for_prompt(base)
        user = "OFERTA A LA QUE POSTULA:\n" + _offer_block(offer, description)
        common = dict(
            model=self.settings.ai_cv_model, max_tokens=16000,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            **fallback_kwargs(self.settings.ai_cv_model),
            output_config={"effort": "medium"},
        )
        if self.use_structured:
            try:
                resp = self.client.beta.messages.parse(messages=[{"role": "user", "content": user}],
                                                       output_format=TailoredCV, **common)
                if resp.stop_reason == "refusal":
                    return None
                if resp.parsed_output is not None:
                    return resp.parsed_output
                return _parse(_text(resp))
            except anthropic.BadRequestError as e:
                if "grammar" in str(e).lower() or "schema" in str(e).lower():
                    log.warning("CV: salida estructurada no disponible; usando modo JSON")
                    self.use_structured = False
                else:
                    raise
        schema = json.dumps(TailoredCV.model_json_schema(), ensure_ascii=False)
        resp = self.client.beta.messages.create(
            messages=[{"role": "user", "content": user + "\n\nResponde ÚNICAMENTE con un objeto JSON válido que "
                                                         "cumpla este JSON Schema:\n" + schema}], **common)
        if resp.stop_reason == "refusal":
            return None
        return _parse(_text(resp))


def _text(resp) -> str:
    return "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")


def _parse(text: str) -> TailoredCV | None:
    t = (text or "").strip()
    if "{" in t:
        t = t[t.index("{"): t.rindex("}") + 1]
    try:
        return TailoredCV.model_validate(json.loads(t))
    except Exception:  # noqa: BLE001
        log.error("CV: no se pudo interpretar la respuesta de la IA")
        return None


# ───────────────────────── Validación anti-invención ─────────────────────────

def build_cv_content(base: dict, ai: TailoredCV | None, offer=None, description: str = "",
                     language: str | None = None) -> dict:
    """Combina la propuesta de la IA con el CV base, descartando todo lo que no se pueda verificar."""
    lang = (ai.language if ai else None) or language or "es"
    corpus = _corpus(base)
    corpus_nums, corpus_acr, corpus_norm = _numbers(corpus), _acronyms(corpus), _norm(corpus)
    # Requisitos del aviso que el candidato NO tiene: no pueden aparecer en el CV.
    risky = set()
    if offer is not None:
        for k in (offer.knowledge or []) + (offer.management or []):
            if k and _norm(k) not in corpus_norm:
                risky.add(_norm(k))
    risky |= {a for a in _acronyms(description) if a not in corpus_acr}
    warnings: list[str] = []

    def safe(text: str) -> bool:
        if not text or not text.strip():
            return False
        if not _numbers(text) <= corpus_nums:
            return False
        if not _acronyms(text) <= corpus_acr:
            return False
        nt = _norm(text)
        for r in risky:
            if r and (r.isupper() and re.search(rf"\b{re.escape(r)}\b", text)
                      or not r.isupper() and re.search(rf"\b{re.escape(r)}\b", nt)):
                return False
        return True

    bullet_map = {b["id"]: (e["id"], b) for e in base["experience"] for b in e["bullets"]}
    bank_ids = {b["id"] for b in base.get("bank", [])}

    headline = base["headline"][lang]
    summary = base["summary"][lang]
    if ai:
        if safe(ai.headline) and len(ai.headline) <= 160:
            headline = ai.headline.strip()
        else:
            warnings.append("Titular: se usó el original")
        if safe(ai.summary):
            summary = ai.summary.strip()
        else:
            warnings.append("Perfil: se usó el original (la propuesta tenía datos no verificables)")

    ai_exps = {x.exp_id: x for x in (ai.experiences if ai else [])}
    experiences = []
    for e in base["experience"]:
        limit = BULLET_LIMITS.get(e["id"], 2)
        bullets: list[str] = []
        proposal = ai_exps.get(e["id"])
        for b in (proposal.bullets if proposal else []):
            srcs = [s for s in b.source_ids if (s in bullet_map and bullet_map[s][0] == e["id"]) or s in bank_ids]
            if not srcs:
                warnings.append(f"{e['id']}: viñeta sin fuente válida descartada")
                continue
            if safe(b.text):
                bullets.append(b.text.strip())
            else:
                orig = next((bullet_map[s][1][lang] for s in srcs if s in bullet_map), None)
                warnings.append(f"{e['id']}: viñeta con datos no verificables → se usó el texto original")
                if orig and orig not in bullets:
                    bullets.append(orig)
            if len(bullets) >= limit:
                break
        if not bullets:  # la IA no propuso nada válido: viñetas originales
            bullets = [b[lang] for b in e["bullets"][:limit]]
        experiences.append({
            "id": e["id"], "title": e["title"][lang], "company": e["company"], "location": e["location"][lang],
            "dates": e["dates"][lang], "duration": e["duration"][lang], "bullets": bullets,
        })

    skills_by_id = {s["id"]: s[lang] for s in base["skills"]}
    skill_ids = [s for s in (ai.skill_ids if ai else []) if s in skills_by_id]
    skill_ids = list(dict.fromkeys(skill_ids))[:16]
    if len(skill_ids) < 8:
        skill_ids += [s["id"] for s in base["skills"] if s["id"] not in skill_ids][: 12 - len(skill_ids)]

    additional = []
    for b in (ai.additional if ai else []):
        if any(s in bank_ids for s in b.source_ids) and safe(b.text):
            additional.append(b.text.strip())

    return {
        "language": lang,
        "name": base["name"],
        "contact": {
            "location": base["contact"]["location"][lang],
            "phone": f'{base["contact"]["phone"]} {base["contact"]["phone_note"][lang]}'.strip(),
            "email": base["contact"]["email"], "linkedin": base["contact"]["linkedin"],
        },
        "headline": headline, "summary": summary, "experiences": experiences,
        "skills": [skills_by_id[s] for s in skill_ids],
        "education": [{"title": ed["title"][lang], "school": ed["school"], "dates": ed["dates"][lang]}
                      for ed in base["education"]],
        "courses": [c[lang] for c in base["courses"]],
        "additional": additional,
        "warnings": warnings,
    }


# ───────────────────────── PDF (ReportLab, una columna, apto ATS) ─────────────────────────

LABELS = {
    "es": {"summary": "Perfil profesional", "experience": "Experiencia profesional", "education": "Educación",
           "courses": "Estudios complementarios", "skills": "Habilidades", "additional": "Información adicional"},
    "en": {"summary": "Professional summary", "experience": "Professional experience", "education": "Education",
           "courses": "Additional training", "skills": "Skills", "additional": "Additional information"},
}


def _pdf_text(s: str) -> str:
    """Escapa para ReportLab y reemplaza caracteres fuera de la fuente estándar (cp1252)."""
    s = (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = []
    for ch in s:
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append({"→": "->", "≥": ">=", "≤": "<=", "✓": "-"}.get(ch, "-"))
    return "".join(out)


def _trimmed(experiences: list[dict], trim: int) -> list[list[str]]:
    """Quita `trim` viñetas: primero de las experiencias más antiguas (dejando al menos 1 en cada una)."""
    lists = [list(e["bullets"]) for e in experiences]
    for _ in range(trim):
        for lst in reversed(lists):
            if len(lst) > 1:
                lst.pop()
                break
    return lists


def render_pdf(content: dict, bullet_trim: int = 0) -> tuple[bytes, int]:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

    class SectionHeading(Flowable):
        """Título de sección en mayúsculas con una línea debajo (texto real, legible por ATS)."""
        def __init__(self, text, color, size=10.5):
            super().__init__()
            self.text, self.color, self.size = text, color, size
            self.spaceBefore, self.spaceAfter = 9, 4

        def wrap(self, availWidth, availHeight):
            self.width = availWidth
            return availWidth, self.size + 5

        def draw(self):
            c = self.canv
            c.setFillColor(self.color)
            c.setFont("Helvetica-Bold", self.size)
            c.drawString(0, 5, self.text)
            c.setStrokeColor(self.color)
            c.setLineWidth(0.7)
            c.line(0, 0, self.width, 0)

    ink, accent, muted = colors.HexColor("#1b1f24"), colors.HexColor("#1f3a5f"), colors.HexColor("#555b66")
    st = {
        "name": ParagraphStyle("name", fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=ink),
        "headline": ParagraphStyle("hl", fontName="Helvetica", fontSize=10, leading=13, textColor=accent),
        "contact": ParagraphStyle("ct", fontName="Helvetica", fontSize=8.8, leading=12, textColor=muted),
        "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=accent,
                            spaceBefore=9, spaceAfter=2),
        "body": ParagraphStyle("b", fontName="Helvetica", fontSize=9.3, leading=12.4, textColor=ink),
        "role": ParagraphStyle("r", fontName="Helvetica-Bold", fontSize=9.8, leading=12.6, textColor=ink,
                               spaceBefore=5),
        "meta": ParagraphStyle("m", fontName="Helvetica", fontSize=8.8, leading=11.5, textColor=muted, spaceAfter=1),
        "bullet": ParagraphStyle("bl", fontName="Helvetica", fontSize=9.3, leading=12.2, textColor=ink,
                                 leftIndent=11, bulletIndent=2, spaceAfter=1.2),
    }
    L = LABELS[content["language"]]
    c = content["contact"]
    story = [
        Paragraph(_pdf_text(content["name"]), st["name"]),
        Paragraph(_pdf_text(content["headline"]), st["headline"]),
        Spacer(1, 2),
        Paragraph(_pdf_text(f'{c["location"]}  |  {c["phone"]}  |  {c["email"]}  |  {c["linkedin"]}'), st["contact"]),
    ]

    pending: list = []  # título de sección que debe quedar pegado a su primer contenido

    def section(title):
        pending[:] = [SectionHeading(_pdf_text(title.upper()).replace("&amp;", "&"), accent)]

    def add(*flowables, together: bool = False):
        """Agrega contenido; si hay un título pendiente, lo mantiene en la misma página que el contenido.
        Nunca anida bloques KeepTogether (ReportLab calcula mal su altura y salta de página)."""
        items = list(pending) + list(flowables)
        pending.clear()
        if len(items) > 1 and (together or len(items) > len(flowables)):
            story.append(KeepTogether(items))
        else:
            story.extend(items)

    section(L["summary"])
    add(Paragraph(_pdf_text(content["summary"]), st["body"]))

    section(L["experience"])
    for e, bullets in zip(content["experiences"], _trimmed(content["experiences"], bullet_trim)):
        head = [Paragraph(_pdf_text(e["title"]), st["role"]),
                Paragraph(_pdf_text(f'{e["company"]}  ·  {e["location"]}  ·  {e["dates"]} ({e["duration"]})'),
                          st["meta"])]
        items = [Paragraph(_pdf_text(b), st["bullet"], bulletText="•") for b in bullets]
        add(*head, *items[:1], together=True)
        story.extend(items[1:])

    section(L["education"])
    for ed in content["education"]:
        add(Paragraph(f'<b>{_pdf_text(ed["title"])}</b>', st["body"]),
            Paragraph(_pdf_text(f'{ed["school"]}  ·  {ed["dates"]}'), st["meta"]), together=True)

    section(L["courses"])
    for cr in content["courses"]:
        add(Paragraph(_pdf_text(cr), st["bullet"], bulletText="•"))

    section(L["skills"])
    add(Paragraph(_pdf_text("  |  ".join(content["skills"])), st["body"]))

    if content.get("additional"):
        section(L["additional"])
        for a in content["additional"]:
            add(Paragraph(_pdf_text(a), st["bullet"], bulletText="•"))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm, topMargin=1.5 * cm,
                            bottomMargin=1.4 * cm, title=f'CV – {content["name"].title()}',
                            author=content["name"].title(), subject=content["headline"])
    doc.build(story)
    return buf.getvalue(), doc.page


def make_pdf(content: dict) -> bytes:
    """Genera el PDF asegurando un máximo de 2 páginas (recorta viñetas de las experiencias más antiguas)."""
    pdf, pages = render_pdf(content)
    trim = 0
    while pages > MAX_PAGES and trim < 12:
        trim += 1
        pdf, pages = render_pdf(content, bullet_trim=trim)
    return pdf


def pdf_filename(offer, prefix: str | None = None) -> str:
    def slug(s: str) -> str:
        s = _norm(s or "")
        return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:40]
    parts = [prefix or _file_base().get("file_prefix", "CV"), slug(offer.title)]
    if offer.company:
        parts.append(slug(offer.company))
    return "_".join(p for p in parts if p) + ".pdf"
