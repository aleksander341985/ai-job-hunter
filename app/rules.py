"""Motor de reglas (sin IA).

Se usa para:
  * clasificar el tipo de correo (alerta de ofertas, proceso de selección, publicidad),
  * extraer las ofertas de un correo cuando no hay IA disponible,
  * puntuar la relevancia de un título frente al perfil del candidato,
  * detectar nivel jerárquico, sueldo, modalidad y ubicación.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from bs4 import BeautifulSoup

from .text_utils import normalize

# ───────────────────────── Tipos de correo ─────────────────────────

PROCESS_PATTERNS = (
    "gracias por postular", "gracias por aplicar", "gracias por tu postulacion", "thank you for applying",
    "thank you for your application", "we received your application", "your application",
    "recibimos tu postulacion", "hemos recibido tu postulacion", "tu solicitud para el puesto",
    "ha visto tu solicitud", "postulacion en indeed", "seguimiento de tu postulacion", "tu candidatura",
    "avanzaste a la siguiente etapa", "siguiente etapa", "completa las pruebas", "completar todas tus pruebas",
    "completa tu postulacion", "continua tu postulacion", "preguntas sobre la vacante", "entrevista",
    "gracias por participar", "proceso de seleccion en", "evaluacion psicometrica", "prueba tecnica",
    "lo tenemos: gracias por", "candidatura sigue avanzando", "te invitamos a una entrevista",
    "agenda tu entrevista", "oferta de empleo para ti de", "carta oferta",
)
REJECTION_PATTERNS = (
    "gracias por participar", "no continuaras", "no has sido seleccionad", "no fuiste seleccionad",
    "no ha sido seleccionad", "otro candidato", "otros candidatos", "otro postulante", "otros postulantes",
    "continuar con otros", "continuar el proceso con otros", "optado por otro", "lamentamos informar",
    "lamentamos comunicar", "en esta oportunidad no", "perfil no se ajusta", "fue cerrada", "ha sido cerrada",
    "proceso ha concluido", "proceso ha finalizado", "sigamos en contacto para futuras oportunidades",
    "not moving forward", "unfortunately", "other candidates", "position has been filled",
)
REJECTED_STAGE = "Finalizado / no seleccionado"


def is_rejection(subject: str, text: str) -> bool:
    blob = normalize(f"{subject} {text[:2000]}")
    return any(p in blob for p in REJECTION_PATTERNS)
STAGE_PATTERNS = (
    ("entrevista", "Entrevista"),
    ("prueba", "Pruebas / evaluaciones"),
    ("preguntas sobre la vacante", "Cuestionario"),
    ("siguiente etapa", "Avanzaste de etapa"),
    ("sigue avanzando", "Avanzaste de etapa"),
    ("ha visto tu solicitud", "CV visto por la empresa"),
    ("seguimiento", "Seguimiento"),
)


def classify_email_type(subject: str, text: str) -> str:
    """'proceso_seleccion' | 'alerta_ofertas'."""
    blob = normalize(f"{subject} {text[:1500]}")
    subj = normalize(subject)
    # Las sugerencias del tipo "solicita ya el empleo de…" son ofertas, no procesos.
    if "solicita ya" in subj or "busca personal" in subj:
        return "alerta_ofertas"
    if any(p in subj for p in PROCESS_PATTERNS) or any(p in blob[:600] for p in PROCESS_PATTERNS):
        return "proceso_seleccion"
    if is_rejection(subject, text):
        return "proceso_seleccion"
    return "alerta_ofertas"


def process_stage(subject: str, text: str) -> str:
    blob = normalize(f"{subject} {text[:1500]}")
    if any(p in blob for p in REJECTION_PATTERNS):
        return REJECTED_STAGE
    for pat, stage in STAGE_PATTERNS:
        if pat in blob:
            return stage
    return "Postulación recibida"


_PROCESS_POSITION_RES = (
    r"(?:puesto|vacante|posici[oó]n|position|cargo)(?: de| para| of)?[:\s]+(?P<pos>[^.!\n|]{4,90}?)(?: en (?P<co>[^.!\n|]{2,60}))?(?:[.!\n|]|$)",
    r"postulaci[oó]n (?:a|al puesto) (?P<pos>[^.!\n|]{4,90}?) en (?P<co>[^.!\n|]{2,60})(?:[.!\n|]|$)",
    r"Postulaci[oó]n en Indeed: (?P<pos>.+)$",
    r"para: (?P<pos>.+)$",
)


def process_position(subject: str, text: str) -> tuple[str | None, str | None]:
    for src in (subject, text[:800]):
        for rx in _PROCESS_POSITION_RES:
            m = re.search(rx, src or "", re.IGNORECASE)
            if m:
                pos = (m.groupdict().get("pos") or "").strip(" -–:")
                co = (m.groupdict().get("co") or "").strip(" -–:") or None
                if pos:
                    return pos[:120], co
    m = re.search(r"(?:postularte|aplicar|applying) (?:a|to) (?P<co>[^!.\n]+)", subject or "", re.IGNORECASE)
    if m:
        return None, m.group("co").strip()
    return None, None


# ───────────────────────── Relevancia de títulos ─────────────────────────

LEVELS = ("director", "gerente", "jefe", "coordinador", "especialista", "analista", "asistente", "no_especificado")
LEVEL_LABELS = {
    "director": "Director / Head",
    "gerente": "Gerente / Subgerente",
    "jefe": "Jefe / Manager / Líder",
    "coordinador": "Coordinador / Supervisor",
    "especialista": "Especialista / Senior",
    "analista": "Analista / Técnico",
    "asistente": "Asistente / Practicante",
    "no_especificado": "No especificado",
}

_LEVEL_RULES: tuple[tuple[str, str], ...] = (
    (r"\b(practicante|trainee|becari[oa]|pasante|intern|auxiliar|asistente|assistant)\b", "asistente"),
    (r"\b(sub ?director|director|directora|cio|cto|cpto|ciso|head of|vp|vicepresidente|chief \w+( & \w+)? officer)\b", "director"),
    (r"\b(project manager|product manager|scrum master|program manager)\b", "jefe"),
    (r"\b(sub ?gerente|gerente|manager|managing)\b", "gerente"),
    (r"\b(jefe|jefa|jefatura|lider|leader|lead|head|business partner)\b", "jefe"),
    (r"\b(coordinador|coordinadora|coordinador\(a\)|supervisor|supervisora|responsable|encargad[oa])\b", "coordinador"),
    (r"\b(especialista|specialist|consultor|consultant|ingeniero|engineer|administrador|arquitecto|architect|senior|sr)\b", "especialista"),
    (r"\b(analista|analyst|tecnico|technician|desarrollador|developer|programador|operador)\b", "analista"),
)

STRONG_TECH = (
    r"\bti\b", r"\btic\b", r"\btics\b", r"\bit\b", r"\bsistemas?\b", r"\binformatica\b", r"\binfraestructura\b",
    r"tecnologias? de (la )?informacion", r"information technology", r"\bsoporte tecnico\b", r"\bsoporte (de )?ti\b",
    r"\bmesa de (ayuda|servicio)\b", r"\bservice desk\b", r"\bhelp ?desk\b", r"\bciberseguridad\b", r"\bcybersecurity\b",
    r"seguridad (de la )?informa", r"\bredes\b", r"\bnetworking?\b", r"\btelecomunicaciones\b", r"\btelecom\b",
    r"transformacion digital", r"digital transformation", r"\bcloud\b", r"\bdata ?center\b", r"\bitsm\b",
    r"business technology", r"\btecnologia\b", r"\btecnologias\b", r"\btechnology\b", r"\bit operations\b",
    r"\bservicios ti\b", r"\bproyectos ti\b", r"\bpmo\b",
)
WEAK_TECH = (
    r"\bdigital\b", r"\bdatos\b", r"\bdata\b", r"\bsoftware\b", r"\bdevops\b", r"\berp\b", r"\bsap\b", r"\baplicaciones\b",
    r"\binnovacion\b", r"\bautomatizacion\b", r"\binteligencia artificial\b", r"\bia\b", r"\bai\b", r"\bit\b",
    r"\bsoporte\b", r"\bproyectos?\b", r"\bplataformas?\b",
)
DEV_ONLY = (
    r"\breact\b", r"\bjava\b", r"\bfront ?end\b", r"\bback ?end\b", r"\bfull ?stack\b", r"\bdesarrollador\b",
    r"\bdeveloper\b", r"\bprogramador\b", r"\bqa\b", r"\btester\b", r"\.net\b", r"\bpython\b", r"\bangular\b",
    r"\bandroid\b", r"\bios\b", r"\bmobile\b", r"\bsalesforce\b", r"\babap\b",
)
# Contextos que delatan un puesto ajeno a TI aunque aparezca "tecnología" (p. ej. "Jefe de tienda tecnología").
NON_IT_CONTEXT = (
    r"\balmacen\b", r"\bwarehouse\b", r"\btienda\b", r"\bventas\b", r"\bcomercial\b", r"\bcontab", r"\bsoldadura\b",
    r"\beventos\b", r"\brestaurante\b", r"\bestacion de servicio\b", r"\blimpieza\b", r"\bmantenimiento\b",
    r"\bobra\b", r"\bconstruccion\b", r"\bmarketing\b", r"\brecursos humanos\b", r"\brrhh\b", r"\bfood\b",
    r"\bcocina\b", r"\bmaitre\b", r"\bcommunity manager\b", r"\bconmiunity\b", r"\bplaneamiento\b",
    r"\bfinanzas\b", r"\blogistica\b", r"\bcompras\b", r"\bcobranza", r"\bseguros\b", r"\bmedic", r"\benfermer",
    r"\bcalidad\b", r"\bproduccion\b", r"\bplanta\b", r"\bmovistar\b", r"\bcampana\b", r"\bmodulo\b",
)
# Términos de TI inequívocos: si aparecen, el contexto "no TI" no anula la relevancia.
UNAMBIGUOUS_IT = (
    r"\bti\b", r"\btic\b", r"\bit\b", r"\bsistemas\b", r"\binformatica\b", r"\binfraestructura\b", r"\bsoporte tecnico\b",
    r"\bmesa de ayuda\b", r"\bservice desk\b", r"tecnologias? de (la )?informacion", r"information technology",
    r"\bciberseguridad\b", r"\bredes\b", r"\btelecomunicaciones\b", r"transformacion digital",
)

# Equivalencias para comparar con los títulos objetivo.
_SYNONYMS = (
    (r"\btecnologias? de (la )?informacion\b", "ti"),
    (r"\bit\b", "ti"),
    (r"\btic\b", "ti"),
    (r"\btecnologia\b", "ti"),
    (r"\bjefa\b", "jefe"),
    (r"\bcoordinadora\b|\bcoordinador\(a\)", "coordinador"),
    (r"\bmanager\b", "gerente"),
    (r"\bhead of\b", "jefe de"),
)


def _any(patterns: Iterable[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def _canon(title: str) -> str:
    t = normalize(title)
    t = re.sub(r"[()/\-–|,:]", " ", t)
    for rx, rep in _SYNONYMS:
        t = re.sub(rx, rep, t)
    t = re.sub(r"\b(de|del|la|el|en|y|e|the|of)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def detect_level(title: str) -> str:
    t = normalize(title)
    for rx, level in _LEVEL_RULES:
        if re.search(rx, t):
            return level
    return "no_especificado"


@dataclass
class TitleVerdict:
    score: int
    level: str
    is_technology: bool
    reasons: list[str] = field(default_factory=list)
    target_match: str | None = None


def title_relevance(title: str, target_titles: Iterable[str] = ()) -> TitleVerdict:
    """Puntúa de 0 a 100 qué tan alineado está un título con el perfil del candidato."""
    t = normalize(title)
    level = detect_level(title)
    canon = _canon(title)
    non_it_ctx = _any(NON_IT_CONTEXT, t) and not _any(UNAMBIGUOUS_IT, t)
    for target in target_titles:
        # «Jefe de tienda tecnología» no debe coincidir con «Jefe de TI»; pero si TÚ agregaste un puesto fuera
        # de TI (p. ej. «Jefe de Logística»), ese contexto es justamente el que buscas.
        if non_it_ctx and not _any(NON_IT_CONTEXT, normalize(target)):
            continue
        ct = _canon(target)
        if ct and all(w in canon.split() for w in ct.split()):
            return TitleVerdict(95, level if level != "no_especificado" else "jefe", True,
                                [f"Coincide con tu puesto objetivo «{target}»"], target)

    strong = _any(STRONG_TECH, t)
    weak = _any(WEAK_TECH, t)
    dev_only = _any(DEV_ONLY, t)
    non_it = _any(NON_IT_CONTEXT, t)
    unambiguous = _any(UNAMBIGUOUS_IT, t)
    if non_it and not unambiguous:
        strong = False
        weak = False
    reasons: list[str] = []
    mgmt = level in ("director", "gerente", "jefe")

    if strong:
        base = {"director": 88, "gerente": 92, "jefe": 92, "coordinador": 80,
                "especialista": 55, "analista": 42, "asistente": 12, "no_especificado": 60}[level]
        reasons.append("Puesto del área de Tecnología / TI")
    elif weak and mgmt:
        base = 68
        reasons.append("Puesto de gestión con componente digital/proyectos (validar si es de TI)")
    elif weak and level == "coordinador":
        base = 55
        reasons.append("Coordinación con componente digital/proyectos")
    elif mgmt:
        base = 25
        reasons.append("Puesto de jefatura pero fuera de Tecnología")
    else:
        base = 10
        reasons.append("Puesto no relacionado con Tecnología")

    if dev_only:
        base = min(base, 45)
        reasons.append("Rol de desarrollo/programación (no de gestión TI)")
    if mgmt and strong:
        reasons.append(f"Nivel jerárquico compatible ({LEVEL_LABELS[level]})")
    return TitleVerdict(base, level, bool(strong or (weak and mgmt)), reasons)


def mentions_target(text: str, target_titles: Iterable[str]) -> bool:
    """¿El correo menciona literalmente alguno de tus puestos objetivo?"""
    t = normalize(text)
    return any(len(n) >= 4 and n in t for n in (normalize(x) for x in target_titles))


def has_tech_signal(text: str) -> bool:
    """Prefiltro barato: ¿el correo menciona algo de tecnología?"""
    t = normalize(text)
    return _any(UNAMBIGUOUS_IT, t) or _any((r"\btecnologia", r"\btechnology\b", r"\bdigital\b", r"\bsoftware\b"), t)


# ───────────────────────── Sueldo, modalidad, ubicación ─────────────────────────

def _parse_number(raw: str) -> float | None:
    s = raw.strip().replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        s = s.replace(",", "") if len(parts[-1]) == 3 else s.replace(",", ".")
    elif "." in s:
        parts = s.split(".")
        if len(parts[-1]) == 3 and len(parts) > 1:
            s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


_SAL_RE = re.compile(
    r"(?P<cur>S/\.?|PEN|USD|US\$|\$)\s?(?P<a>\d[\d.,]*)\s?(?P<k>[kK])?"
    r"(?:\s?(?:a|-|–|to|hasta)\s?(?:S/\.?|PEN|USD|US\$|\$)?\s?(?P<b>\d[\d.,]*)\s?(?P<k2>[kK])?)?"
    r"(?P<tail>[^\n|]{0,25})",
)


@dataclass
class Salary:
    min: float | None
    max: float | None
    currency: str
    period: str  # mensual | anual | hora

    def monthly_pen(self, usd_to_pen: float = 3.75) -> float | None:
        val = self.max or self.min
        if self.min and self.max:
            val = (self.min + self.max) / 2
        if val is None:
            return None
        if self.currency == "USD":
            val *= usd_to_pen
        if self.period == "anual":
            val /= 12
        elif self.period == "hora":
            val *= 160
        return round(val, 2)


def parse_salary(text: str) -> Salary | None:
    for m in _SAL_RE.finditer(text or ""):
        a = _parse_number(m.group("a"))
        b = _parse_number(m.group("b")) if m.group("b") else None
        if a is None:
            continue
        if m.group("k"):
            a *= 1000
        if b and (m.group("k2") or m.group("k")):
            b *= 1000
        cur = "PEN" if m.group("cur").upper().startswith(("S", "PEN")) else "USD"
        tail = normalize(m.group("tail") or "")
        period = "mensual"
        if any(w in tail for w in ("ano", "anual", "year", "yr")):
            period = "anual"
        elif any(w in tail for w in ("hora", "hour", "/h")):
            period = "hora"
        if a < 100 and period == "mensual":  # probablemente no es un sueldo
            continue
        return Salary(a, b, cur, period)
    return None


def detect_modality(text: str) -> str:
    t = normalize(text)
    if re.search(r"\bh[iy]brid", t):
        return "hibrido"
    if re.search(r"\b(remoto|remote|teletrabajo|home office|100% remoto|trabajo remoto)\b", t):
        return "remoto"
    if re.search(r"\b(presencial|on-?site|en sitio)\b", t):
        return "presencial"
    return "no_especificada"


# ───────────────────────── Extracción de ofertas (sin IA) ─────────────────────────

@dataclass
class RawOffer:
    title: str
    company: str | None = None
    location: str | None = None
    salary_text: str | None = None
    link: str | None = None
    snippet: str | None = None


JOB_LINK_PATTERNS = {
    "indeed": (r"/rc/clk", r"/pagead/clk", r"viewjob", r"[?&]jk="),
    "linkedin": (r"/jobs/view/", r"/comm/jobs/view/"),
    "computrabajo": (r"o_detail", r"oferta-de-trabajo"),
    "glassdoor": (r"joblisting", r"jobListingId", r"/job-listing/", r"/partner/"),
    "trabajosdiarios": (r"/oferta", r"/empleo", r"/trabajo"),
    "bumeran": (r"/empleos/", r"/aviso", r"avisoId", r"/postulacion"),
    "ey": (r"/job/",),
    "jobs2web": (r"/job/",),
    "laborum": (r"/empleos/", r"/aviso"),
    "_generic": (r"job", r"empleo", r"oferta", r"vacante", r"position", r"career"),
}
_NOISE_PARTS = re.compile(
    r"^(hoy|ayer|hace .+|recien publicado|nuevo|new|urgente|postulacion via indeed|postulacion sencilla|"
    r"postulacion rapida|easy apply|solicitar.*|apply.*|ver (empleo|oferta|anuncio).*|contrata varios candidatos|"
    r"vacante con alta revision de cvs|esta empresa busca personal activamente|\d+(\.\d)? ?★?|\d+ ?d|"
    r"empleo destacado|promocionado|promoted|actively recruiting|be an early applicant|\d+ postulantes?.*|"
    r"tu perfil encaja.*|top applicant.*|\(actualizada\))$",
    re.IGNORECASE,
)
_AGE_RE = re.compile(r"^(hoy|ayer|hace\b.*|\d+\s?(d|h|dias?|horas?)\b.*|recien publicado|just posted|\d+d\+?)$", re.I)
_LOCATION_HINT = re.compile(
    r"(lima|callao|arequipa|trujillo|cusco|piura|chiclayo|peru|per[uú]|remote|remoto|h[ií]brido|"
    r"san isidro|miraflores|surco|surquillo|ate|la molina|san borja|chorrillos|barranco|lurigancho|carabayllo|"
    r"ancon|jes[uú]s mar[ií]a|magdalena|lince|santa anita|iquitos|,\s?[A-Z]{2}\b)",
    re.IGNORECASE,
)


def _clean_parts(parts: list[str]) -> tuple[list[str], str | None]:
    out, salary = [], None
    for p in parts:
        p = p.strip(" |·•-–\t")
        if not p or len(p) < 2:
            continue
        np_ = normalize(p)
        if _AGE_RE.match(np_) or _NOISE_PARTS.match(np_):
            continue
        if parse_salary(p) and len(p) < 60:
            salary = salary or p
            continue
        out.append(p)
    return out, salary


# Formato SuccessFactors/jobs2web: "Título del puesto - Lima, PE, 15073"
_J2W_RE = re.compile(
    r"^(?P<t>.+?) - (?P<l>[^-]+?,\s?(?:PE|US|CL|CO|MX|AR|ES|EC|BO|BR|UY|PY|VE|CR|PA|GT|DO|CA|GB|DE))(?:,\s?[\w-]{3,10})?$")


def parse_card_parts(parts: list[str], link: str | None) -> RawOffer | None:
    parts, salary = _clean_parts(parts)
    if not parts:
        return None
    if len(parts) == 1:
        m = _J2W_RE.match(parts[0].strip())
        if m:
            return RawOffer(title=m.group("t").strip(), location=m.group("l").strip(), salary_text=salary, link=link)
    # Formatos "Empresa · Ubicación" o "Empresa - Ubicación" en una sola línea.
    expanded: list[str] = []
    for p in parts:
        if len(expanded) >= 1 and re.search(r" [·•] | - ", p) and _LOCATION_HINT.search(p):
            expanded.extend(x.strip() for x in re.split(r" [·•] | - ", p, maxsplit=1))
        else:
            expanded.append(p)
    title = expanded[0]
    company = expanded[1] if len(expanded) > 1 else None
    location = None
    for p in expanded[2:4]:
        if _LOCATION_HINT.search(p):
            location = p
            break
    if company and _LOCATION_HINT.search(company) and len(expanded) == 2 and not location:
        location, company = company, None
    if len(title) > 140:
        return None
    return RawOffer(title=title, company=company, location=location, salary_text=salary, link=link)


def _portal_link_patterns(portal_key: str | None) -> tuple[str, ...]:
    return JOB_LINK_PATTERNS.get(portal_key or "", ()) or JOB_LINK_PATTERNS["_generic"]


def extract_from_html(html: str, portal_key: str | None) -> list[RawOffer]:
    offers = _extract_from_html(html, _portal_link_patterns(portal_key))
    if not offers and portal_key in JOB_LINK_PATTERNS:  # el portal cambió su formato: probar genérico
        offers = _extract_from_html(html, JOB_LINK_PATTERNS["_generic"])
    return offers


def _extract_from_html(html: str, pats: tuple[str, ...]) -> list[RawOffer]:
    soup = BeautifulSoup(html or "", "html.parser")
    cards: dict[str, list[str]] = {}
    order: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not any(re.search(p, href, re.IGNORECASE) for p in pats):
            continue
        parts = [s for s in a.stripped_strings]
        if not parts:
            continue
        key = _job_key(href)
        if key not in cards:
            cards[key] = []
            order.append(key)
        cards[key].append(f"__href__{href}")
        cards[key].extend(parts)
    offers: list[RawOffer] = []
    for key in order:
        items = cards[key]
        href = next(x[8:] for x in items if x.startswith("__href__"))
        parts = [x for x in items if not x.startswith("__href__")]
        # Elimina duplicados conservando el orden (el título suele repetirse en el botón).
        seen, uniq = set(), []
        for p in parts:
            if p not in seen:
                uniq.append(p)
                seen.add(p)
        o = parse_card_parts(uniq, href)
        if o:
            offers.append(o)
    return offers


def _job_key(href: str) -> str:
    for rx in (r"[?&]jk=([\w-]+)", r"/jobs/view/(\d+)", r"oi%3D([0-9A-F]{16,})", r"oi=([0-9A-F]{16,})",
               r"jobListingId=(\d+)", r"-([0-9A-F]{32})"):
        m = re.search(rx, href)
        if m:
            return m.group(1)
    return href.split("?")[0]


def extract_dash_list(text: str) -> list[RawOffer]:
    """Formato «- Título — Empresa» con el enlace en la línea siguiente (p. ej. Get on Board)."""
    return [RawOffer(m.group(1).strip(), m.group(2).strip(), link=m.group(3)) for m in re.finditer(
        r"^\s*[-•*]\s+(.+?)\s+[—–]\s+(.+?)\s*\n\s*(https?://\S+)", text or "", re.MULTILINE)]


def extract_from_text(text: str, portal_key: str | None) -> list[RawOffer]:
    lines = [l.strip() for l in (text or "").splitlines()]
    offers: list[RawOffer] = []
    # Computrabajo en markdown: [| || título || empresa || ubicación || … |](url)
    for m in re.finditer(r"\[\|(.+?)\|\]\((https?://[^)\s]+)\)", text or ""):
        o = parse_card_parts(m.group(1).split("||"), m.group(2))
        if o:
            offers.append(o)
    if offers:
        return offers
    offers = extract_dash_list(text)
    if offers:
        return offers
    pats = _portal_link_patterns(portal_key)
    block: list[str] = []
    for line in lines:
        urlm = re.search(r"https?://\S+", line)
        if urlm and any(re.search(p, urlm.group(0), re.IGNORECASE) for p in pats):
            o = _offer_from_block(block, urlm.group(0), portal_key)
            if o:
                offers.append(o)
            block = []
        elif line and not set(line) <= set("-=_ "):
            block.append(line)
        elif set(line or "x") <= set("-=_ "):
            block = []
    return offers


def _offer_from_block(block: list[str], link: str, portal_key: str | None) -> RawOffer | None:
    lines = [re.sub(r"https?://\S+", "", l).strip(" :") for l in block]
    lines = [l for l in lines if l]
    lines = [l for l in lines if not re.match(
        r"^(tu alerta de empleo|your job alert|alerta de empleo|empleo \d|ve los resultados|ver anuncio|\d+ puestos)", normalize(l))]
    if not lines:
        return None
    # Indeed: "Título\nEmpresa - Ubicación\n…"
    for i, l in enumerate(lines[1:], start=1):
        m = re.match(r"^(.+?) - (.+)$", l)
        if m and _LOCATION_HINT.search(m.group(2)) and i <= 3:
            salary = next((x for x in lines[i + 1:i + 3] if parse_salary(x)), None)
            snippet = " ".join(lines[i + 1:i + 4])[:300]
            return RawOffer(lines[i - 1], m.group(1), m.group(2), salary, link, snippet)
    # LinkedIn: "Título\nEmpresa\nUbicación"
    parts, salary = _clean_parts(lines)
    if not parts:
        return None
    o = parse_card_parts(parts[:4], link)
    if o:
        o.salary_text = o.salary_text or salary
    return o


_SUBJECT_RES = (
    r"^[¡!]?\s*Post[uú]late a (?P<t>.+?) y otros \d+ avisos",       # Bumeran / Laborum
    r"^(?P<t>.+) en (?P<c>.+?)\. \d+ empleos?",                     # Indeed
    r"^(?P<t>.+?) at (?P<c>.+?) and \d+ more jobs in (?P<l>.+?) for you",  # Glassdoor
    r"^(?P<t>.+?) at (?P<c>.+?) and \d+ more jobs",                   # Glassdoor
    r"^(?P<c>.+?) is hiring for (?P<t>.+?)\. Apply",                  # Glassdoor
    r"^(?P<t>.+?) role at (?P<c>[^:]+):",                             # Glassdoor
    r"^(?P<c>.+?) busca personal para un puesto de (?P<t>.+)$",       # LinkedIn
    r"^Empleo de (?P<t>.+?) en (?P<c>.+)$",                           # LinkedIn
    r"solicita ya el empleo de (?P<t>.+?) en (?P<c>.+)$",            # LinkedIn
    r"^(?P<t>.+?) en (?P<c>[^.]+)$",                                  # LinkedIn "X en Empresa"
)


_ROLE_START = re.compile(
    r"\b(Jefe|Jefa|Gerente|Subgerente|Analista|Coordinador|Coordinadora|Director|Directora|Especialista|L[ií]der|"
    r"Project|Product|IT|Head|Supervisor|Consultor|Ingeniero|Desarrollador|Administrador|Business|Digital|Technical)\b")


def offer_from_subject(subject: str) -> RawOffer | None:
    s = (subject or "").strip()
    # LinkedIn: "Experis Perú Gerente de Operaciones y Transformación Digital y 5 empleos más que te podrían interesar"
    m = re.match(r"^(?P<body>.+?)(?: y \d+ empleos? más.*| empleos que te podrían interesar.*)$", s, re.IGNORECASE)
    if m and not re.search(r" en [^.]+\. \d+ empleos?", s):
        body = m.group("body")
        r = _ROLE_START.search(body)
        if r and r.start() > 0:
            return RawOffer(title=body[r.start():].strip(" ."), company=body[:r.start()].strip())
    for rx in _SUBJECT_RES:
        m = re.search(rx, s, re.IGNORECASE)
        if m:
            t = m.group("t").strip(" .")
            c = (m.groupdict().get("c") or "").strip(" .") or None
            if rx == _SUBJECT_RES[-1] and re.search(r"\d+ empleos?", s):
                continue  # asunto de Indeed truncado: no adivinar
            if c and _LOCATION_HINT.fullmatch(c.split(",")[0].strip()):
                return RawOffer(title=t, company=None, location=c)
            loc = (m.groupdict().get("l") or "").replace(" Region", "").strip() or None
            if 3 < len(t) < 120:
                return RawOffer(title=t, company=c, location=loc)
    return None


def extract_offers(portal_key: str | None, subject: str, text: str, html: str | None) -> list[RawOffer]:
    offers: list[RawOffer] = extract_dash_list(text)  # la lista en texto es más fiable que el HTML
    if html and not offers:
        offers = extract_from_html(html, portal_key)
    if not offers:
        offers = extract_from_text(text, portal_key)
    subj_offer = offer_from_subject(subject)
    if subj_offer and not any(normalize(o.title) == normalize(subj_offer.title) for o in offers):
        offers.insert(0, subj_offer)
    # Deduplicar dentro del mismo correo.
    seen, uniq = set(), []
    for o in offers:
        k = (normalize(o.title), normalize(o.company or ""))
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    return uniq[:40]
