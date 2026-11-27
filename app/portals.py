"""Detección de portales de empleo (lista conocida + autodescubrimiento)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .text_utils import normalize


@dataclass(frozen=True)
class Portal:
    key: str
    name: str
    domains: tuple[str, ...]


KNOWN_PORTALS: tuple[Portal, ...] = (
    Portal("indeed", "Indeed", ("indeed.com", "indeedemail.com")),
    Portal("computrabajo", "Computrabajo", ("computrabajo.com",)),
    Portal("linkedin", "LinkedIn", ("linkedin.com",)),
    Portal("glassdoor", "Glassdoor", ("glassdoor.com",)),
    Portal("aira", "AIRA", ("airavirtual.com", "aira.pe", "aira.la")),
    Portal("hiringroom", "HiringRoom", ("hiringroom.com",)),
    Portal("michaelpage", "Michael Page", ("michaelpage.com", "michaelpage.com.pe", "pagegroup.com", "page.com")),
    Portal("deloitte", "Deloitte", ("deloitte.com", "successfactors.eu", "successfactors.com")),
    Portal("trabajosdiarios", "Trabajos Diarios", ("trabajosdiarios.com",)),
    Portal("smartrecruiters", "SmartRecruiters", ("smartrecruiters.com",)),
    Portal("joinus", "JoinUs", ("joinus.gilat.com", "joinus.com")),
    Portal("bumeran", "Bumeran", ("bumeran.com.pe", "bumeran.com")),
    Portal("laborum", "Laborum", ("laborum.pe",)),
    Portal("workday", "Workday", ("myworkday.com", "workday.com")),
    Portal("greenhouse", "Greenhouse", ("greenhouse.io",)),
    Portal("lever", "Lever", ("lever.co",)),
    Portal("talana", "Talana", ("talana.com",)),
    Portal("buk", "Buk", ("buk.pe", "buk.cl")),
    Portal("jobsite", "Hays", ("hays.com.pe", "hays.com")),
    Portal("hirehive", "HireHive", ("hirehive.io",)),
    Portal("teamtailor", "Teamtailor", ("teamtailor-mail.com", "teamtailor.com")),
    Portal("adecco", "Adecco", ("adecco.com", "adecco.com.pe")),
    # SAP SuccessFactors Recruiting (jobs2web): lo usan EY y otras empresas para sus alertas.
    Portal("jobs2web", "SuccessFactors (jobs2web)", ("jobs2web.com",)),
)

# Remitentes concretos dentro de plataformas compartidas (se reconocen por la parte antes de la @).
SENDER_ALIASES: dict[str, Portal] = {
    "eyjobalerts": Portal("ey", "EY Job Alerts", ("jobs2web.com",)),
}
# Empresa que publica las ofertas de cada alerta propia de una compañía.
PORTAL_COMPANY = {"ey": "EY", "deloitte": "Deloitte", "michaelpage": None}

# Palabras que suelen aparecer en correos de alertas de empleo (para autodescubrir portales nuevos).
_JOB_SIGNALS = (
    "empleo", "empleos", "vacante", "vacantes", "postula", "postulacion", "postulaste", "oferta laboral",
    "ofertas de trabajo", "job alert", "jobs for you", "apply now", "is hiring", "busca personal",
    "proceso de seleccion", "candidatura", "reclutamiento", "talento", "trabaja con nosotros",
)


def sender_domain(sender: str) -> str:
    m = re.search(r"@([\w.-]+)", sender or "")
    return (m.group(1) if m else "").lower().strip(".>")


def detect_known_portal(sender: str) -> Portal | None:
    local = (sender or "").split("@")[0].strip("<> ").lower()
    if local in SENDER_ALIASES:
        return SENDER_ALIASES[local]
    dom = sender_domain(sender)
    for p in KNOWN_PORTALS:
        for d in p.domains:
            if dom == d or dom.endswith("." + d):
                return p
    return None


def looks_like_job_email(sender: str, subject: str, text: str) -> bool:
    """Heurística para autodescubrir portales que no están en la lista."""
    blob = normalize(f"{subject} {text[:3000]}")
    hits = sum(1 for s in _JOB_SIGNALS if s in blob)
    dom = sender_domain(sender)
    domain_hint = any(w in dom for w in ("job", "empleo", "trabajo", "career", "talent", "recruit", "hiring", "rrhh"))
    return hits >= 3 or (hits >= 1 and domain_hint)


def gmail_query_for_portals(extra_domains: list[str] | None = None, days: int | None = None) -> str:
    domains = sorted({d for p in KNOWN_PORTALS for d in p.domains} | set(extra_domains or []))
    senders = " OR ".join(f"from:{d}" for d in domains)
    discovery = 'subject:(empleo OR empleos OR vacante OR postulación OR "job alert" OR hiring OR "oferta laboral")'
    q = f"({senders} OR {discovery})"
    if days:
        q = f"newer_than:{days}d {q}"
    return q
