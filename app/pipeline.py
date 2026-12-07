"""Flujo completo: Gmail → filtrado → IA → motor de compatibilidad → etiquetas + base de datos."""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import rules
from .db import Application, Email, Offer, PortalRow, kv_get, kv_set, profile_overrides, session_scope, utcnow
from .config import get_settings, load_profile
from .gmail_client import GmailClient, GmailMessage
from .portals import (PORTAL_COMPANY, detect_known_portal, gmail_query_for_portals, looks_like_job_email,
                      sender_domain, set_custom_portals)
from .scoring import LEVEL_FIT, LEVEL_GROWTH, compute_score, location_score, salary_score, skills_overlap
from .text_utils import compact_links, email_text, fingerprint, link_for_title, normalize, truncate

log = logging.getLogger(__name__)
NON_TECH_CAP = 45
TARGET_EXPERIENCE_FLOOR = 85  # un puesto que agregaste tú cuenta como alineado a tu búsqueda


LINKS_REPAIR_KEY = "links_repair_v1"
LINKS_REPAIR_SEEN = "links_repair_v1_seen"


def load_custom_portals(s: Session) -> None:
    """Bolsas de trabajo agregadas desde Configuración (cada instancia las relee de la base de datos)."""
    set_custom_portals(kv_get(s, "custom_portals", []) or [])


@dataclass
class ProcessResult:
    message_id: str
    status: str  # procesado | duplicado | ignorado | error
    label: str | None = None
    email_type: str | None = None
    offers: int = 0
    best_score: int | None = None
    new_alert_offers: list[int] = field(default_factory=list)


# ───────────────────────── Puntuación de una oferta ─────────────────────────

def build_sub_scores(o: dict, profile: dict) -> dict:
    """Calcula los insumos del puntaje (se guardan para recalcular si cambias los pesos)."""
    verdict = rules.title_relevance(o["title"], profile.get("target_titles", []))
    level = o.get("level") or verdict.level
    if level == "no_especificado":
        level = verdict.level
    prefs = profile.get("preferences", {})
    salary = None
    if o.get("salary_min") or o.get("salary_max"):
        salary = rules.Salary(o.get("salary_min"), o.get("salary_max"), o.get("salary_currency") or "PEN",
                              o.get("salary_period") or "mensual")
    is_tech = bool(o.get("is_technology")) if o.get("ai") else verdict.is_technology
    if o.get("ai"):
        exp, tec, growth = o["experience_fit"], o["technical_fit"], o["growth"]
    else:
        desc = " ".join(filter(None, [o.get("snippet"), " ".join(o.get("knowledge") or [])]))
        exp = verdict.score
        tec = (skills_overlap(desc, profile["candidate"]["skills"]) if is_tech and desc else None) or round(verdict.score * 0.9)
        growth = LEVEL_GROWTH.get(level)
    return {
        "experiencia": exp,
        "tecnica": tec,
        "nivel": LEVEL_FIT.get(level),
        "remuneracion": salary_score(salary, prefs),
        "modalidad_ubicacion": location_score(o.get("location"), o.get("modality"), prefs),
        "crecimiento": growth,
        "_is_technology": is_tech,
        "_level": level,
        "_title_score": verdict.score,
        "_target_match": verdict.target_match,
        "_monthly_pen": salary.monthly_pen(prefs.get("usd_to_pen", 3.75)) if salary else None,
    }


def score_offer_row(offer: Offer, profile: dict) -> None:
    sub = offer.sub_scores or {}
    inputs = {k: v for k, v in sub.items() if not k.startswith("_")}
    target = sub.get("_target_match")
    if target and inputs.get("experiencia") is not None:
        inputs["experiencia"] = max(inputs["experiencia"], TARGET_EXPERIENCE_FLOOR)
    res = compute_score(inputs, profile)
    total, notes = res.total, list(res.notes)
    if target:
        notes.insert(0, f"Coincide con tu puesto objetivo «{target}»")
    elif not sub.get("_is_technology") and total > NON_TECH_CAP:
        total = NON_TECH_CAP
        notes.insert(0, "Puesto fuera del área de Tecnología: puntaje limitado")
    from .scoring import categorize, recommendation_for
    th = profile.get("thresholds", {})
    offer.score = total
    offer.category, _ = categorize(total, th)
    offer.recommendation = recommendation_for(total, th)
    offer.breakdown = res.breakdown
    offer.effective_weights = res.effective_weights
    offer.score_notes = notes


def rescore_all(s: Session, profile: dict) -> int:
    """Recalcula todo tras cambiar pesos o preferencias (sueldo, modalidad, puestos objetivo)."""
    prefs = profile.get("preferences", {})
    n = 0
    for offer in s.scalars(select(Offer)).all():
        sub = dict(offer.sub_scores or {})
        salary = None
        if offer.salary_min or offer.salary_max:
            salary = rules.Salary(offer.salary_min, offer.salary_max, offer.salary_currency or "PEN",
                                  offer.salary_period or "mensual")
        sub["remuneracion"] = salary_score(salary, prefs)
        sub["modalidad_ubicacion"] = location_score(offer.location, offer.modality, prefs)
        verdict = rules.title_relevance(offer.title, profile.get("target_titles", []))
        sub["_target_match"] = verdict.target_match
        offer.target_match = verdict.target_match
        offer.sub_scores = sub
        score_offer_row(offer, profile)
        n += 1
    return n


# ───────────────────────── Pipeline ─────────────────────────

class Pipeline:
    def __init__(self, gmail: GmailClient | None, analyzer=None, dry_run: bool | None = None):
        self.gmail = gmail
        self.settings = get_settings()
        self.dry_run = self.settings.dry_run if dry_run is None else dry_run
        self.analyzer = analyzer
        self._own_email: str | None = None
        self.lease: tuple[str, str] | None = None   # (nombre, dueño) del candado compartido, si aplica
        self.lease_lost = False
        self.deadline: float | None = None           # time.monotonic() límite para lotes largos
        self.time_exhausted = False

    def _profile(self, s: Session) -> dict:
        load_custom_portals(s)
        return load_profile(profile_overrides(s))

    def own_email(self) -> str:
        if self._own_email is None:
            try:
                self._own_email = self.gmail.profile()["emailAddress"].lower() if self.gmail else ""
            except Exception:  # noqa: BLE001
                self._own_email = ""
        return self._own_email

    # ── Entradas ──
    def process_ids(self, ids: list[str], alerts: bool) -> list[ProcessResult]:
        out = []
        total = len(ids)
        for i, mid in enumerate(ids, start=1):
            if total > 5 and (i == 1 or i % 10 == 0 or i == total):
                log.info("Progreso: %d/%d correos", i, total)
            if self.deadline is not None and i > 1:
                import time as _time
                if _time.monotonic() > self.deadline:
                    self.time_exhausted = True
                    break
            if self.lease and i % 5 == 0:
                from .db import try_lease
                if not try_lease(*self.lease):
                    log.warning("Otra copia de la app tomó el análisis; me detengo para no duplicar trabajo")
                    self.lease_lost = True
                    break
            try:
                out.append(self.process_message_id(mid, alerts=alerts))
            except Exception as e:  # noqa: BLE001  (un correo malo no debe detener el lote)
                log.exception("Error procesando %s", mid)
                out.append(ProcessResult(mid, "error"))
                with session_scope() as s:
                    if not s.get(Email, mid):
                        s.add(Email(id=mid, error=str(e)[:500], email_type="error"))
        return out

    @staticmethod
    def _purge_errors() -> None:
        """Los correos que fallaron se reintentan en la siguiente pasada."""
        from sqlalchemy import delete
        with session_scope() as s:
            s.execute(delete(Email).where(Email.email_type == "error"))

    def backfill(self, days: int | None = None) -> list[ProcessResult]:
        days = days or self.settings.backfill_days
        self._purge_errors()
        with session_scope() as s:
            load_custom_portals(s)
            extra = [r.domain for r in s.scalars(select(PortalRow).where(PortalRow.auto_discovered)).all() if r.domain]
        ids = self.gmail.list_message_ids(gmail_query_for_portals(extra, days))
        log.info("Backfill: %d correos candidatos en los últimos %d días", len(ids), days)
        return self.process_ids(list(reversed(ids)), alerts=False)

    def repair_missing_links(self) -> bool:
        """Completa el enlace «Postular» de ofertas ya guardadas que no lo tienen (p. ej. de Bumeran,
        cuyo texto plano no trae enlaces). Relee el correo original; no usa IA. Devuelve True al terminar."""
        import time as _time
        with session_scope() as s:
            if kv_get(s, LINKS_REPAIR_KEY):
                return True
            seen = set(kv_get(s, LINKS_REPAIR_SEEN, []) or [])
            rows = s.scalars(select(Offer).where(Offer.apply_link.is_(None), Offer.email_ids.is_not(None))
                             .order_by(Offer.score.desc())).all()
            todo: dict[str, list[tuple[int, str, str | None]]] = {}
            for o in rows:
                for mid in (o.email_ids or []):
                    if mid not in seen:
                        todo.setdefault(mid, []).append((o.id, o.title, o.company))
                        break
        fixed = 0
        finished = True
        for mid, offers in todo.items():
            if self.deadline is not None and _time.monotonic() > self.deadline:
                finished = False
                break
            try:
                msg = self.gmail.get_message(mid)
            except Exception:  # noqa: BLE001  (correo borrado o inaccesible)
                msg = None
            found = {}
            if msg is not None:
                text = email_text(msg.text, msg.html)
                for oid, title, company in offers:
                    link = link_for_title(text, title, company)
                    if link:
                        found[oid] = link
            with session_scope() as s:
                for oid, link in found.items():
                    row = s.get(Offer, oid)
                    if row is not None and not row.apply_link:
                        row.apply_link = link
                        fixed += 1
                seen.add(mid)
                kv_set(s, LINKS_REPAIR_SEEN, sorted(seen))
        if finished:
            with session_scope() as s:
                kv_set(s, LINKS_REPAIR_KEY, utcnow().isoformat())
        log.info("Enlaces «Postular» recuperados: %d (%s)", fixed, "terminado" if finished else "continúa luego")
        return finished

    def sync_recent(self, days: int = 1) -> list[ProcessResult]:
        self._purge_errors()
        with session_scope() as s:
            load_custom_portals(s)
            extra = [r.domain for r in s.scalars(select(PortalRow).where(PortalRow.auto_discovered)).all() if r.domain]
        ids = self.gmail.list_message_ids(gmail_query_for_portals(extra, days), 500)
        return self.process_ids(list(reversed(ids)), alerts=True)

    def handle_history(self, notified_history_id: str | None) -> list[ProcessResult]:
        with session_scope() as s:
            start = kv_get(s, "history_id")
        if not start:
            with session_scope() as s:
                kv_set(s, "history_id", str(notified_history_id or self.gmail.profile()["historyId"]))
            return self.sync_recent(1)
        ids, latest = self.gmail.history_message_ids(str(start))
        results = self.process_ids(ids, alerts=True)
        with session_scope() as s:
            kv_set(s, "history_id", str(latest or notified_history_id or start))
        return results

    # ── Núcleo ──
    def process_message_id(self, mid: str, alerts: bool = False) -> ProcessResult:
        with session_scope() as s:
            if s.get(Email, mid):
                return ProcessResult(mid, "duplicado")
        msg = self.gmail.get_message(mid)
        return self.process_message(msg, alerts=alerts)

    def process_message(self, msg: GmailMessage, alerts: bool = False) -> ProcessResult:
        # Fase 1 (transacción corta): ¿ya procesado? + perfil vigente.
        with session_scope() as s:
            if s.get(Email, msg.id):
                return ProcessResult(msg.id, "duplicado")
            profile = self._profile(s)
        labels_cfg = profile["labels"]

        # Fase 2 (SIN conexión a la base de datos abierta): detección, IA y reglas.
        # Neon corta las transacciones inactivas, y la IA puede tardar varios segundos.
        text = email_text(msg.text, msg.html)
        own = self.own_email()
        portal = detect_known_portal(msg.sender)
        portal_key, portal_name = (portal.key, portal.name) if portal else (None, None)
        if own and msg.sender == own:
            portal, portal_key, portal_name = None, None, None
        auto_portal = None
        if not portal and not (own and msg.sender == own) and looks_like_job_email(msg.sender, msg.subject, text):
            dom = sender_domain(msg.sender)
            portal_key, portal_name = dom, (msg.sender_name or dom)
            auto_portal = dom
        if not portal_key:
            try:
                with session_scope() as s:
                    s.add(Email(id=msg.id, thread_id=msg.thread_id, sender=msg.sender, subject=msg.subject,
                                received_at=msg.date, email_type="no_empleo", gmail_url=msg.gmail_url))
            except IntegrityError:
                pass
            return ProcessResult(msg.id, "ignorado")

        email_type = rules.classify_email_type(msg.subject, text)
        offers_in: list[dict] = []
        analyzed_with = "reglas"
        process_info: dict | None = None

        use_ai = self.analyzer is not None and email_type != "proceso_seleccion" and (
            rules.has_tech_signal(f"{msg.subject}\n{text}")
            or rules.mentions_target(f"{msg.subject}\n{text}", profile.get("target_titles", [])))
        ai = None
        if use_ai:
            compact, link_map = compact_links(text)
            ai = self.analyzer.analyze(msg.sender, msg.subject, truncate(compact, self.settings.ai_max_chars))
        if ai is not None:
            from .ai_analyzer import offer_to_dict
            analyzed_with = "ia"
            log.info("IA: %d ofertas · «%s»", len(ai.offers), (msg.subject or "")[:70])
            email_type = "alerta_ofertas" if ai.email_type == "oferta_individual" else ai.email_type
            if email_type == "proceso_seleccion":
                process_info = {"company": ai.process_company or None, "position": ai.process_position or None,
                                "stage": ai.process_stage or None}
            for o in ai.offers:
                d = offer_to_dict(o)
                if not d.get("company") and PORTAL_COMPANY.get(portal_key):
                    d["company"] = PORTAL_COMPANY[portal_key]
                d["apply_link"] = link_map.get(d["link_ref"].strip("[]")) if d.get("link_ref") else None
                if not d["apply_link"]:
                    d["apply_link"] = link_for_title(text, d.get("title") or "", d.get("company"))
                offers_in.append(d)
        if ai is None and email_type != "proceso_seleccion":
            for r in rules.extract_offers(portal_key, msg.subject, text, msg.html or None):
                sal = rules.parse_salary(r.salary_text or "") if r.salary_text else None
                offers_in.append({
                    "title": r.title, "company": r.company or PORTAL_COMPANY.get(portal_key),
                    "location": r.location, "apply_link": r.link,
                    "snippet": r.snippet, "salary_min": sal.min if sal else None, "salary_max": sal.max if sal else None,
                    "salary_currency": sal.currency if sal else None, "salary_period": sal.period if sal else None,
                    "modality": rules.detect_modality(f"{r.title} {r.location or ''} {r.snippet or ''}"),
                    "ai": False,
                })

        if email_type == "proceso_seleccion" and process_info is None:
            pos, co = rules.process_position(msg.subject, text)
            process_info = {"company": co or msg.sender_name or portal_name, "position": pos,
                            "stage": rules.process_stage(msg.subject, text)}

        # Red de seguridad: si el asunto ya menciona un puesto atractivo, nunca marcar "Para eliminar".
        clean_subject = re.sub(r"\.\s*\d+\s+empleos?\b.*$", "", msg.subject or "", flags=re.IGNORECASE)
        subject_verdict = rules.title_relevance(clean_subject, profile.get("target_titles", []))
        if offers_in:  # solo cuando no se pudo extraer ninguna oferta del contenido
            subject_verdict = rules.TitleVerdict(0, "no_especificado", False)

        # Fase 3 (transacción corta): guardar, deduplicar y etiquetar.
        try:
            return self._save_and_label(msg, profile, labels_cfg, portal, portal_key, portal_name, auto_portal,
                                        email_type, offers_in, analyzed_with, process_info, text, alerts,
                                        subject_verdict)
        except IntegrityError:
            # Otro proceso guardó este correo al mismo tiempo (p. ej. durante un redespliegue).
            return ProcessResult(msg.id, "duplicado")

    def _save_and_label(self, msg, profile, labels_cfg, portal, portal_key, portal_name, auto_portal,
                        email_type, offers_in, analyzed_with, process_info, text, alerts,
                        subject_verdict) -> ProcessResult:
        with session_scope() as s:
            if s.get(Email, msg.id):
                return ProcessResult(msg.id, "duplicado")
            if auto_portal:
                self._register_portal(s, auto_portal, portal_name, auto_portal, auto=True)
            elif portal:
                self._register_portal(s, portal.key, portal.name, portal.domains[0], auto=False)

            # ── Guardar / deduplicar ofertas ──
            scores: list[int] = []
            attractive = False
            th = profile["thresholds"]
            new_alerts: list[Offer] = []
            for o in offers_in:
                if not o.get("title"):
                    continue
                fp = fingerprint(o["title"], o.get("company") or "")
                row = s.scalar(select(Offer).where(Offer.fingerprint == fp))
                if row:
                    row.seen_count += 1
                    row.last_seen_at = utcnow()
                    row.email_ids = list({*(row.email_ids or []), msg.id})
                    if not row.apply_link and o.get("apply_link"):
                        row.apply_link = o["apply_link"]
                    if o.get("ai") and row.analyzed_with != "ia":
                        self._fill_offer(row, o, profile)  # mejora un análisis previo hecho con reglas
                else:
                    row = Offer(fingerprint=fp, email_ids=[msg.id], portal_key=portal_key,
                                first_seen_at=msg.date or utcnow(), last_seen_at=msg.date or utcnow())
                    self._fill_offer(row, o, profile)
                    s.add(row)
                    s.flush()
                    if alerts and row.score >= th.get("alerta_tiempo_real", 85) and row.status == "nueva":
                        new_alerts.append(row)
                scores.append(row.score)
                if row.score >= th.get("pendiente_revision", 70) and row.status != "descartada":
                    attractive = True
                if row.target_match and row.is_technology and row.status != "descartada":
                    attractive = True

            # ── Decidir etiqueta ──
            rejected = email_type == "proceso_seleccion" and (
                rules.is_rejection(msg.subject, text)
                or any(w in normalize((process_info or {}).get("stage") or "")
                       for w in ("rechaz", "no seleccion", "finaliz", "cerrad", "descart")))
            if rejected and process_info is not None:
                process_info["stage"] = rules.REJECTED_STAGE
            if email_type == "proceso_seleccion":
                label = labels_cfg.get("history", "Histórico") if rejected else labels_cfg["process"]
                s.add(Application(email_id=msg.id, company=(process_info or {}).get("company"),
                                  position=(process_info or {}).get("position"),
                                  stage=(process_info or {}).get("stage"), portal_key=portal_key,
                                  received_at=msg.date, gmail_url=msg.gmail_url))
            elif attractive or (subject_verdict.score >= profile["thresholds"].get("pendiente_revision", 70)
                                and subject_verdict.is_technology):
                label = labels_cfg["review"]
            else:
                label = labels_cfg["delete"]

            if not self.dry_run and self.gmail is not None:
                others = [v for k, v in labels_cfg.items()
                          if k in ("review", "delete", "process", "history") and v != label]
                remove = list(others)
                if label == labels_cfg["delete"] and labels_cfg.get("archive_delete_label"):
                    remove.append("INBOX")
                self.gmail.modify_labels(msg.id, add=[label], remove=remove)

            s.add(Email(
                id=msg.id, thread_id=msg.thread_id, portal_key=portal_key, portal_name=portal_name,
                sender=msg.sender, subject=msg.subject, received_at=msg.date, email_type=email_type,
                label_applied=label, offers_count=len(offers_in), best_score=max(scores) if scores else None,
                analyzed_with=analyzed_with, gmail_url=msg.gmail_url,
            ))
            prow = s.get(PortalRow, portal_key)
            if prow:
                prow.emails_count += 1
                prow.offers_count += len(offers_in)
                prow.last_seen = msg.date or utcnow()

            for r in new_alerts:
                r.alert_sent = True
            alert_ids = [r.id for r in new_alerts]

        if alert_ids and not self.dry_run and self.gmail is not None:
            from .digest import send_realtime_alert
            try:
                send_realtime_alert(self.gmail, alert_ids)
            except Exception:  # noqa: BLE001
                log.exception("No se pudo enviar la alerta en tiempo real")
        return ProcessResult(msg.id, "procesado", label, email_type, len(offers_in),
                             max(scores) if scores else None, alert_ids)

    # ── Auxiliares ──
    def _fill_offer(self, row: Offer, o: dict, profile: dict) -> None:
        sub = build_sub_scores(o, profile)
        row.title = o["title"][:255]
        row.company = (o.get("company") or None) and o["company"][:255]
        row.location = o.get("location")
        row.modality = o.get("modality") or "no_especificada"
        row.salary_min, row.salary_max = o.get("salary_min"), o.get("salary_max")
        row.salary_currency, row.salary_period = o.get("salary_currency"), o.get("salary_period")
        row.salary_monthly_pen = sub["_monthly_pen"]
        if row.salary_min or row.salary_max:
            cur = "S/" if (row.salary_currency or "PEN") == "PEN" else "US$"
            rng = f"{cur} {row.salary_min:,.0f}" if row.salary_min else ""
            if row.salary_max:
                rng = f"{rng} – {cur} {row.salary_max:,.0f}" if rng else f"{cur} {row.salary_max:,.0f}"
            row.salary_text = f"{rng} ({row.salary_period or 'mensual'})"
        row.level = sub["_level"]
        row.experience_years = o.get("experience_years")
        row.knowledge, row.management = o.get("knowledge") or [], o.get("management") or []
        row.responsibilities = o.get("responsibilities") or []
        row.summary = o.get("summary") or o.get("snippet")
        row.sector = o.get("sector")
        row.is_technology = bool(sub["_is_technology"])
        row.title_score = sub["_title_score"]
        row.target_match = sub["_target_match"]
        row.apply_link = row.apply_link or o.get("apply_link")
        row.analyzed_with = "ia" if o.get("ai") else "reglas"
        row.sub_scores = sub
        if o.get("ai"):
            row.evaluation = o.get("evaluation") or []
        else:
            verdict = rules.title_relevance(o["title"], profile.get("target_titles", []))
            row.evaluation = verdict.reasons + ["Análisis por reglas (sin IA): revisa el detalle en el enlace."]
        score_offer_row(row, profile)

    @staticmethod
    def _register_portal(s: Session, key: str, name: str, domain: str, auto: bool) -> None:
        row = s.get(PortalRow, key)
        if not row:
            s.add(PortalRow(key=key, name=name, domain=domain, auto_discovered=auto, last_seen=utcnow()))
            s.flush()
            if auto:
                log.info("Nuevo portal autodescubierto: %s (%s)", name, domain)


def today_bounds(tz_name: str = "America/Lima") -> tuple[dt.datetime, dt.datetime]:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(tz_name)
    now = dt.datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start.astimezone(dt.timezone.utc).replace(tzinfo=None), now.astimezone(dt.timezone.utc).replace(tzinfo=None))
