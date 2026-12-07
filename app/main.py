"""AI Job Hunter · aplicación web (dashboard + endpoints de Pub/Sub y tareas programadas)."""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import secrets
import threading
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from starlette.middleware.sessions import SessionMiddleware

from .config import get_settings, load_profile
from .db import Application, Email, Offer, init_db, kv_get, kv_set, profile_overrides, session_scope, utcnow
from .rules import LEVEL_LABELS
from .scoring import CRITERIA, CRITERIA_LABELS
from .stats import dashboard_stats, top_offers
from .text_utils import normalize

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("jobhunter")

BASE = Path(__file__).resolve().parent
settings = get_settings()
app = FastAPI(title="AI Job Hunter", docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, max_age=60 * 60 * 24 * 30, https_only=False)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.globals.update(LEVEL_LABELS=LEVEL_LABELS, CRITERIA_LABELS=CRITERIA_LABELS)

# Un solo procesamiento a la vez (evita duplicados por notificaciones simultáneas). Reentrante: una
# notificación que ya lo tiene puede avanzar el trabajo pendiente sin bloquearse a sí misma.
_process_lock = threading.RLock()

CATEGORY_LABELS = {
    "excelente": "Excelente", "muy_buena": "Muy buena", "interesante": "Interesante",
    "revisar": "Revisar", "descartar": "Descartar",
}
STATUS_LABELS = {"nueva": "Nueva", "guardada": "Guardada", "postulada": "Postulada", "descartada": "Descartada"}
templates.env.globals.update(CATEGORY_LABELS=CATEGORY_LABELS, STATUS_LABELS=STATUS_LABELS)


def _asset_version() -> str:
    """Huella del CSS: cambia con cada versión y obliga al navegador a descargar el estilo nuevo."""
    import hashlib
    return hashlib.md5((BASE / "static" / "app.css").read_bytes()).hexdigest()[:10]


templates.env.globals.update(ASSET_V=_asset_version())


def search_url(o) -> str:
    """Búsqueda web del aviso, para ofertas cuyo correo no traía enlace (o ya no existe)."""
    from urllib.parse import quote_plus
    from .portals import all_portals
    site = next((p.domains[0] for p in all_portals() if p.key == o.portal_key and p.domains), None)
    parts = [f'"{o.title}"', o.company if o.company and "confidencial" not in o.company.lower() else "",
             f"site:{site}" if site else ""]
    return "https://www.google.com/search?q=" + quote_plus(" ".join(p for p in parts if p))


templates.env.globals.update(search_url=search_url)


@app.on_event("startup")
def _startup() -> None:
    # Si la base de datos no responde, la app arranca igual y muestra el error (en vez de apagarse).
    try:
        init_db()
        log.info("Base de datos conectada")
    except Exception as e:  # noqa: BLE001
        log.error("No se pudo conectar a la base de datos. Revisa DATABASE_URL. Detalle: %s", e)
        return
    import os
    if os.getenv("DISABLE_AUTO_RESUME", "").lower() != "true":
        threading.Thread(target=_auto_resume, daemon=True, name="auto-resume").start()


import uuid  # noqa: E402

from .db import release_lease, try_lease  # noqa: E402

INSTANCE_ID = uuid.uuid4().hex[:12]
AI_REANALYSIS_KEY = "reanalisis_ia_v3"


def _auto_resume() -> None:
    """Al arrancar: reactiva el tiempo real si venció y retoma el análisis histórico si quedó a medias
    (Cloud Run puede reiniciar la app en cualquier momento; los correos ya procesados se saltan)."""
    import time
    time.sleep(3)
    try:
        from .gmail_client import has_credentials
        if not has_credentials():
            return
        with session_scope() as s:
            exp = kv_get(s, "watch_expiration")
            done = kv_get(s, "backfill_done")
        if settings.pubsub_topic:
            exp_dt = dt.datetime.fromisoformat(exp) if exp else None
            if exp_dt is not None and exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=dt.timezone.utc)
            expired = exp_dt is None or exp_dt < dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
            if expired:
                _activate_watch()
        _pending_work(budget_s=240)
    except Exception:  # noqa: BLE001
        log.exception("Error en la reanudación automática")


def _check_portal_changes() -> bool:
    """Si cambió la lista de bolsas de trabajo (una nueva incluida en la app o agregada por ti en Configuración),
    se vuelve a buscar en el histórico: así entran los correos de esa bolsa que nunca se descargaron."""
    from .pipeline import load_custom_portals
    from .portals import portal_domains_signature
    with session_scope() as s:
        load_custom_portals(s)
        sig = portal_domains_signature()
        if kv_get(s, "portal_domains_sig") == sig:
            return False
        kv_set(s, "portal_domains_sig", sig)
        kv_set(s, "backfill_done", None)
    log.info("Lista de bolsas de trabajo actualizada: se buscarán sus correos de los últimos %d días",
             settings.backfill_days)
    return True


def _requeue_newly_known_portals() -> int:
    """Correos que antes se ignoraron (remitente desconocido) y que ahora pertenecen a un portal
    reconocido (p. ej. EY Job Alerts): se vuelven a procesar."""
    from sqlalchemy import delete
    from .db import Email
    from .portals import detect_known_portal
    with session_scope() as s:
        rows = s.execute(select(Email.id, Email.sender).where(Email.email_type == "no_empleo")).all()
        ids = [i for i, snd in rows if snd and detect_known_portal(snd)]
        if ids:
            s.execute(delete(Email).where(Email.id.in_(ids)))
            kv_set(s, "backfill_done", None)
    return len(ids)


def _pending_work(budget_s: float) -> int:
    """Avanza el trabajo pendiente (portales nuevos, re-análisis, histórico) durante como máximo
    `budget_s` segundos. Con el cobro por uso de Cloud Run la CPU solo está disponible mientras se
    atiende una solicitud, así que esto se llama dentro de las notificaciones de Gmail y de la
    sincronización programada; lo que no alcance, continúa en la siguiente."""
    _check_portal_changes()
    _repair_links(min(budget_s, 20))
    n_new = _requeue_newly_known_portals()
    if n_new:
        log.info("Portales nuevos reconocidos: %d correos ignorados antes se analizarán ahora", n_new)
    with session_scope() as s:
        done = kv_get(s, "backfill_done")
        migrated = kv_get(s, AI_REANALYSIS_KEY)
    if done and (migrated or not settings.ai_enabled):
        return 0
    if not try_lease("backfill_lease", INSTANCE_ID):
        return 0  # otra copia de la app ya lo está haciendo
    try:
        return _run_pending_backfill(budget_s)
    finally:
        release_lease("backfill_lease", INSTANCE_ID)


_links_repaired = False


def _repair_links(budget_s: float) -> None:
    """Una vez: recupera el enlace «Postular» de ofertas guardadas sin él (relee el correo original).
    Se llama también al abrir el dashboard o las ofertas: con el cobro por uso, Cloud Run no da CPU
    a los trabajos en segundo plano, así que no basta con hacerlo al arrancar."""
    global _links_repaired
    if _links_repaired:
        return
    from .gmail_client import has_credentials
    from .pipeline import LINKS_REPAIR_KEY
    if not has_credentials():
        return
    with session_scope() as s:
        if kv_get(s, LINKS_REPAIR_KEY):
            _links_repaired = True
            return
    if not try_lease("links_repair_lease", INSTANCE_ID):
        return
    try:
        import time as _time
        pipe = _pipeline()
        pipe.deadline = _time.monotonic() + budget_s
        _links_repaired = pipe.repair_missing_links()
    except Exception:  # noqa: BLE001  (sin Gmail conectado, etc.: se reintenta en la próxima)
        log.exception("No se pudieron recuperar los enlaces de postulación")
    finally:
        release_lease("links_repair_lease", INSTANCE_ID)


def _run_pending_backfill(budget_s: float | None = None) -> int:
    """Se ejecuta con el candado tomado: re-análisis con IA (una vez) + análisis histórico pendiente."""
    with session_scope() as s:
        done = kv_get(s, "backfill_done")
        migrated = kv_get(s, AI_REANALYSIS_KEY)
    if settings.ai_enabled and not migrated:
        n = _prepare_ai_reanalysis()
        log.info("Re-análisis con IA preparado: %d correos se volverán a analizar", n)
        done = None
    if done:
        return 0
    log.info("Retomando el análisis histórico pendiente…")
    import time as _time
    pipe = _pipeline()
    pipe.lease = ("backfill_lease", INSTANCE_ID)
    if budget_s:
        pipe.deadline = _time.monotonic() + budget_s
    with _process_lock:
        res = pipe.backfill(settings.backfill_days)
    if pipe.lease_lost or pipe.time_exhausted:
        log.info("Análisis pendiente: avance parcial (%d correos); continúa en la próxima notificación", len(res))
        return sum(1 for r in res if r.status == "procesado")
    with session_scope() as s:
        kv_set(s, "backfill_done", utcnow().isoformat())
        _recount_portals(s)
    log.info("Análisis histórico terminado: %d correos", len(res))
    return sum(1 for r in res if r.status == "procesado")


def _prepare_ai_reanalysis() -> int:
    """Una sola vez: vuelve a analizar con IA los correos de ofertas que se procesaron solo con reglas
    (p. ej. mientras Claude fallaba). Los procesos de selección y las decisiones del usuario se conservan."""
    from sqlalchemy import delete, or_
    from .db import Email, Offer
    with session_scope() as s:
        q = select(Email.id).where(Email.email_type.in_(["alerta_ofertas", "publicidad", "otro", "error"]),
                                   or_(Email.analyzed_with == "reglas", Email.error.is_not(None),
                                       Email.analyzed_with.is_(None)))
        ids = list(s.scalars(q).all())
        if ids:
            s.execute(delete(Email).where(Email.id.in_(ids)))
        # Ofertas creadas por reglas y que no tocaste: se recrean con el análisis de IA (evita duplicados).
        s.execute(delete(Offer).where(Offer.analyzed_with == "reglas", Offer.status == "nueva"))
        kv_set(s, AI_REANALYSIS_KEY, utcnow().isoformat())
        kv_set(s, "backfill_done", None)
    return len(ids)


def _recount_portals(s) -> None:
    from sqlalchemy import func
    from .db import Email, PortalRow
    for row in s.scalars(select(PortalRow)).all():
        row.emails_count = s.scalar(select(func.count()).select_from(Email).where(Email.portal_key == row.key)) or 0
        row.offers_count = s.scalar(select(func.coalesce(func.sum(Email.offers_count), 0))
                                    .where(Email.portal_key == row.key)) or 0


@app.middleware("http")
async def _canonical_host(request: Request, call_next):
    """Una sola dirección: si entras por otra URL del mismo servicio, te redirige a PUBLIC_URL
    (evita sesiones separadas y errores al volver de «Conectar Gmail»)."""
    from urllib.parse import urlparse
    pub = urlparse(settings.public_url)
    host = request.url.hostname or ""
    if (pub.hostname and host != pub.hostname and host not in ("localhost", "127.0.0.1", "testserver")
            and request.method == "GET" and not request.url.path.startswith(("/pubsub", "/tasks", "/healthz"))):
        target = settings.public_url.rstrip("/") + request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(target, status_code=307)
    return await call_next(request)


from sqlalchemy.exc import OperationalError  # noqa: E402


@app.exception_handler(OperationalError)
def _db_unavailable(request: Request, exc: OperationalError):
    detail = str(exc.orig if getattr(exc, "orig", None) else exc).splitlines()[0][:300]
    log.error("Base de datos no disponible: %s", detail)
    if request.url.path.startswith(("/tasks", "/pubsub", "/api")):
        return JSONResponse({"error": "base de datos no disponible", "detalle": detail}, status_code=503)
    import html as _html
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><link rel='stylesheet' href='/static/app.css'>"
        "<div class='login card' style='max-width:640px'><h1>No se pudo conectar a la base de datos</h1>"
        "<p class='sub'>Revisa que la dirección de Neon (DATABASE_URL) sea la correcta y que la contraseña "
        "sea la vigente.</p><pre style='white-space:pre-wrap;color:var(--warn)'>"
        f"{_html.escape(detail)}</pre></div>", status_code=503)


from .gmail_client import GmailNotConnected  # noqa: E402


@app.exception_handler(GmailNotConnected)
def _gmail_not_connected(request: Request, exc: GmailNotConnected):
    if request.url.path.startswith(("/tasks", "/pubsub", "/api")):
        return JSONResponse({"error": str(exc)}, status_code=409)
    return RedirectResponse("/?gmail=desconectado", status_code=303)


# ───────────────────────── Autenticación ─────────────────────────

def require_login(request: Request) -> None:
    if not settings.dashboard_password:
        return
    if not request.session.get("ok"):
        raise HTTPException(status_code=303, headers={"Location": "/login"})


def require_task_token(request: Request) -> None:
    token = request.headers.get("X-Task-Token") or request.query_params.get("token")
    if not settings.task_token or not token or not secrets.compare_digest(token, settings.task_token):
        raise HTTPException(status_code=401, detail="Token de tarea inválido")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    return templates.TemplateResponse(request, "login.html", {"error": error})


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    if settings.dashboard_password and secrets.compare_digest(password, settings.dashboard_password):
        request.session["ok"] = True
        return RedirectResponse("/", status_code=303)
    return RedirectResponse("/login?error=1", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/salud")
@app.get("/healthz")  # Cloud Run reserva /healthz en su frontal: usa /salud desde fuera
def healthz():
    return {"ok": True}


@app.get("/privacidad", response_class=HTMLResponse)
def privacy_page(request: Request):
    """Política de privacidad pública (la exige Google para publicar la app OAuth)."""
    import os
    return templates.TemplateResponse(request, "privacy.html", {
        "contact": os.getenv("PRIVACY_CONTACT", ""), "public_url": settings.public_url.rstrip("/"),
        "updated": "18/11/2026",
    })


# ───────────────────────── Dashboard ─────────────────────────

def _ctx(s) -> dict:
    from .gmail_client import has_credentials
    profile = load_profile(profile_overrides(s))
    return {
        "gmail_connected": has_credentials(),
        "gmail_account": kv_get(s, "gmail_account"),
        "oauth_ready": bool(settings.google_oauth_client_json),
        "profile": profile,
        "ai_enabled": settings.ai_enabled,
        "ai_models": f"{_model_label(settings.ai_model)} (correos) · {_model_label(settings.ai_cv_model)} (CV)",
        "dry_run": settings.dry_run,
        "watch_expiration": kv_get(s, "watch_expiration"),
        "last_sync": kv_get(s, "last_sync"),
    }


def _model_label(model: str) -> str:
    return " ".join(p.capitalize() for p in model.replace("claude-", "").split("-")[:1]) + " " + \
        ".".join(model.replace("claude-", "").split("-")[1:])


def _today_start() -> dt.datetime:
    from .pipeline import today_bounds
    return today_bounds()[0]


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def dashboard(request: Request):
    _repair_links(15)
    with session_scope() as s:
        ctx = _ctx(s)
        th = ctx["profile"]["thresholds"]["pendiente_revision"]
        stats = dashboard_stats(s, _today_start(), th)
        top = top_offers(s, 10)
        apps = s.scalars(select(Application).order_by(Application.received_at.desc()).limit(6)).all()
        return templates.TemplateResponse(request, "dashboard.html", {**ctx, "stats": stats, "top": top,
                                                                       "apps": apps, "page": "dashboard"})


def _filtered_offers(s, q: str, preset: str, min_score: int, status: str, category: str, portal: str,
                     tech_only: bool, limit: int = 300):
    stmt = select(Offer)
    if tech_only:
        stmt = stmt.where(Offer.is_technology)
    if status:
        stmt = stmt.where(Offer.status == status)
    if category:
        stmt = stmt.where(Offer.category == category)
    if portal:
        stmt = stmt.where(Offer.portal_key == portal)
    if min_score:
        stmt = stmt.where(Offer.score >= min_score)
    rows = s.scalars(stmt.order_by(Offer.score.desc(), Offer.first_seen_at.desc()).limit(2000)).all()
    terms = [normalize(t) for t in (q, preset) if t]
    if terms:
        def match(o: Offer) -> bool:
            hay = normalize(f"{o.title} {o.company or ''} {o.location or ''} {o.target_match or ''}")
            return all(all(w in hay for w in t.split()) or (o.target_match and normalize(o.target_match) == t)
                       for t in terms)
        rows = [o for o in rows if match(o)]
    return rows[:limit]


@app.get("/ofertas", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def offers_page(request: Request, q: str = "", preset: str = "", min_score: str = "", status: str = "",
                category: str = "", portal: str = "", tech: int = 1, vista: str = "todas"):
    _repair_links(15)
    with session_scope() as s:
        ctx = _ctx(s)
        th = ctx["profile"]["thresholds"]["pendiente_revision"]
        title = "Todas las ofertas"
        # Sin elección explícita, «Pendientes» parte de tu umbral de revisión; si eliges otro puntaje, se respeta.
        min_score = int(min_score) if min_score.strip().isdigit() else (th if vista == "pendientes" else 0)
        if vista == "pendientes":
            title = "Pendientes de postulación"
            wanted = (status,) if status in ("nueva", "guardada") else ("nueva", "guardada")
            rows = [o for o in _filtered_offers(s, q, preset, min_score, "", category, portal, bool(tech))
                    if o.status in wanted]
        elif vista == "descartadas":
            title = "Historial de descartadas"
            rows = [o for o in _filtered_offers(s, q, preset, 0, "", "", portal, False, 2000)
                    if o.status == "descartada" or o.category == "descartar"][:300]
        elif vista == "postuladas":
            title = "Ofertas a las que postulaste"
            rows = _filtered_offers(s, q, preset, 0, "postulada", "", portal, False)
        else:
            rows = _filtered_offers(s, q, preset, min_score, status, category, portal, bool(tech))
        portals = s.execute(select(Offer.portal_key).distinct()).scalars().all()
        return templates.TemplateResponse(request, "offers.html", {
            **ctx, "rows": rows, "title": title, "vista": vista, "page": vista,
            "score_options": sorted({0, 50, 70, 80, 90, int(th)}),
            "f": {"q": q, "preset": preset, "min_score": min_score, "status": status, "category": category,
                  "portal": portal, "tech": tech}, "portals": [p for p in portals if p],
        })


@app.get("/ofertas/{offer_id}", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def offer_detail(request: Request, offer_id: int):
    with session_scope() as s:
        o = s.get(Offer, offer_id)
        if not o:
            raise HTTPException(404)
        emails = [s.get(Email, e) for e in (o.email_ids or [])]
        return templates.TemplateResponse(request, "offer.html", {**_ctx(s), "o": o, "emails": [e for e in emails if e],
                                                                   "criteria": CRITERIA, "page": "ofertas"})


@app.post("/ofertas/{offer_id}/estado", dependencies=[Depends(require_login)])
def set_status(offer_id: int, status: str = Form(...), back: str = Form("/")):
    if status not in STATUS_LABELS:
        raise HTTPException(400)
    with session_scope() as s:
        o = s.get(Offer, offer_id)
        if not o:
            raise HTTPException(404)
        o.status = status
        o.status_changed_at = utcnow()
    return RedirectResponse(back if back.startswith("/") else "/", status_code=303)


# ───────────────────────── CV adaptado por oferta ─────────────────────────

_cv_tailor = None


def _get_tailor():
    global _cv_tailor
    if _cv_tailor is None:
        from .cv import CVTailor
        _cv_tailor = CVTailor()
    return _cv_tailor


@app.get("/ofertas/{offer_id}/cv", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def cv_page(request: Request, offer_id: int, nuevo: int = 0, error: str = ""):
    from .db import CVDocument
    with session_scope() as s:
        o = s.get(Offer, offer_id)
        if not o:
            raise HTTPException(404)
        docs = s.scalars(select(CVDocument).where(CVDocument.offer_id == offer_id)
                         .order_by(CVDocument.created_at.desc())).all()
        last_desc = docs[0].job_description if docs else ""
        new_doc = next((d for d in docs if d.id == nuevo), None)
        return templates.TemplateResponse(request, "cv.html", {
            **_ctx(s), "o": o, "docs": docs, "new_doc": new_doc, "error": error, "last_desc": last_desc or "",
            "page": "ofertas"})


@app.post("/ofertas/{offer_id}/cv", dependencies=[Depends(require_login)])
def cv_generate(offer_id: int, descripcion: str = Form("")):
    """Genera el CV adaptado (solo cuando el usuario pulsa el botón)."""
    from .cv import build_cv_content, load_cv_base
    from .db import CVDocument
    with session_scope() as s:
        o = s.get(Offer, offer_id)
        if not o:
            raise HTTPException(404)
        base = load_cv_base(kv_get(s, "cv_overrides", {}) or {})
        s.expunge(o)
    ai = None
    if settings.ai_enabled:
        try:
            ai = _get_tailor().tailor(base, o, descripcion)
        except Exception as e:  # noqa: BLE001
            log.exception("No se pudo adaptar el CV con IA")
            return RedirectResponse(f"/ofertas/{offer_id}/cv?error=" + _q(f"La IA no respondió ({type(e).__name__}). "
                                                                          "Intenta de nuevo en un minuto."), 303)
        if ai is None:
            return RedirectResponse(f"/ofertas/{offer_id}/cv?error=" + _q("La IA no pudo adaptar el CV. Intenta de nuevo."), 303)
    content = build_cv_content(base, ai, offer=o, description=descripcion)
    with session_scope() as s:
        doc = CVDocument(offer_id=offer_id, language=content["language"], job_description=descripcion or None,
                         content=content, ai_used=ai is not None)
        s.add(doc)
        s.flush()
        doc_id = doc.id
    log.info("CV adaptado generado para la oferta %s (doc %s, %s)", offer_id, doc_id, content["language"])
    return RedirectResponse(f"/ofertas/{offer_id}/cv?nuevo={doc_id}", 303)


def _q(text: str) -> str:
    from urllib.parse import quote
    return quote(text)


@app.get("/cv/{doc_id}.pdf", dependencies=[Depends(require_login)])
def cv_download(doc_id: int, descargar: int = 0):
    from fastapi.responses import Response
    from .cv import make_pdf, pdf_filename
    from .db import CVDocument
    with session_scope() as s:
        doc = s.get(CVDocument, doc_id)
        if not doc:
            raise HTTPException(404)
        o = s.get(Offer, doc.offer_id)
        content = doc.content
        fname = pdf_filename(o) if o else f"CV_{doc_id}.pdf"
    pdf = make_pdf(content)
    disp = "attachment" if descargar else "inline"
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'{disp}; filename="{fname}"'})


@app.post("/cv/{doc_id}/borrar", dependencies=[Depends(require_login)])
def cv_delete(doc_id: int):
    from .db import CVDocument
    with session_scope() as s:
        doc = s.get(CVDocument, doc_id)
        if not doc:
            raise HTTPException(404)
        offer_id = doc.offer_id
        s.delete(doc)
    return RedirectResponse(f"/ofertas/{offer_id}/cv", 303)


@app.get("/postulaciones", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def applications_page(request: Request):
    with session_scope() as s:
        apps = s.scalars(select(Application).order_by(Application.received_at.desc())).all()
        return templates.TemplateResponse(request, "applications.html", {**_ctx(s), "apps": apps, "page": "postulaciones"})


@app.get("/correos", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def emails_page(request: Request, label: str = "", q: str = ""):
    with session_scope() as s:
        stmt = select(Email).where(Email.email_type != "no_empleo")
        if label:
            stmt = stmt.where(Email.label_applied == label)
        if q:
            stmt = stmt.where(or_(Email.subject.ilike(f"%{q}%"), Email.sender.ilike(f"%{q}%")))
        rows = s.scalars(stmt.order_by(Email.received_at.desc()).limit(500)).all()
        return templates.TemplateResponse(request, "emails.html", {**_ctx(s), "rows": rows, "label": label, "q": q,
                                                                   "page": "correos"})


# ───────────────────────── Configuración ─────────────────────────

_SETTINGS_MESSAGES = {
    "puesto": "✓ Puesto agregado. Las ofertas guardadas se recalcularon y los próximos correos lo tendrán en cuenta.",
    "puesto_borrado": "✓ Puesto quitado de tu lista.",
    "puesto_vacio": "Escribe el nombre del puesto (por ejemplo: Gerente de Operaciones TI).",
    "puesto_existe": "Ese puesto ya está en tu lista.",
    "portal": "✓ Bolsa agregada. Ya se buscan sus correos de los últimos {dias} días; {n}.",
    "portal_borrado": "✓ Bolsa quitada: sus correos nuevos ya no se analizarán (lo ya analizado se conserva).",
    "portal_invalido": "No reconozco ese dominio. Escribe algo como «getonbrd.com» o el correo que envía las alertas.",
    "portal_existe": "Esa bolsa ya se analiza: {nombre}.",
}


@app.get("/configuracion", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def settings_page(request: Request, saved: int = 0, msg: str = "", n: str = "", nombre: str = ""):
    from .cv import load_cv_base
    from .pipeline import load_custom_portals
    from .portals import KNOWN_PORTALS, custom_portals
    with session_scope() as s:
        load_custom_portals(s)
        cv_ov = kv_get(s, "cv_overrides", {}) or {}
        cv_base = load_cv_base(cv_ov)
        text = _SETTINGS_MESSAGES.get(msg, "").format(dias=settings.backfill_days, n=n[:120], nombre=nombre[:80])
        return templates.TemplateResponse(request, "settings.html", {
            **_ctx(s), "criteria": CRITERIA, "saved": saved, "page": "configuracion",
            "flash": text, "flash_error": msg in ("puesto_vacio", "puesto_existe", "portal_invalido", "portal_existe"),
            "builtin_portals": sorted({p.name for p in KNOWN_PORTALS}, key=str.lower),
            "custom_portals": custom_portals(),
            "cv_phone": cv_base["contact"]["phone"], "cv_bank": cv_ov.get("bank", "")})


def _save_target_titles(titles: list[str]) -> None:
    """Guarda tu lista de puestos y recalcula todas las ofertas (corre en un hilo aparte)."""
    from .pipeline import rescore_all
    with session_scope() as s:
        ov = profile_overrides(s)
        ov["target_titles"] = titles
        kv_set(s, "profile_overrides", ov)
    with session_scope() as s:
        rescore_all(s, load_profile(ov))


@app.post("/configuracion/puestos", dependencies=[Depends(require_login)])
async def add_target_title(request: Request):
    from starlette.concurrency import run_in_threadpool
    title = " ".join(str((await request.form()).get("title", "")).split())[:120]
    if not title:
        return RedirectResponse("/configuracion?msg=puesto_vacio#puestos", status_code=303)
    with session_scope() as s:
        current = load_profile(profile_overrides(s)).get("target_titles", [])
    if title.lower() in {t.lower() for t in current}:
        return RedirectResponse("/configuracion?msg=puesto_existe#puestos", status_code=303)
    await run_in_threadpool(_save_target_titles, [*current, title])
    log.info("Puesto objetivo agregado: %s", title)
    return RedirectResponse("/configuracion?msg=puesto#puestos", status_code=303)


@app.post("/configuracion/puestos/borrar", dependencies=[Depends(require_login)])
async def remove_target_title(request: Request):
    from starlette.concurrency import run_in_threadpool
    title = str((await request.form()).get("title", "")).strip().lower()
    with session_scope() as s:
        current = load_profile(profile_overrides(s)).get("target_titles", [])
    await run_in_threadpool(_save_target_titles, [t for t in current if t.lower() != title])
    return RedirectResponse("/configuracion?msg=puesto_borrado#puestos", status_code=303)


@app.post("/configuracion/portales", dependencies=[Depends(require_login)])
async def add_portal(request: Request):
    import re as _re
    from urllib.parse import quote
    from starlette.concurrency import run_in_threadpool
    from .pipeline import load_custom_portals
    from .portals import normalize_domain, portal_for_domain
    form = await request.form()
    domain = normalize_domain(str(form.get("domain", "")))
    if not domain:
        return RedirectResponse("/configuracion?msg=portal_invalido#bolsas", status_code=303)
    name = " ".join(str(form.get("name", "")).split())[:60] or domain
    with session_scope() as s:
        load_custom_portals(s)
        existing = portal_for_domain(domain)
        if existing:
            return RedirectResponse(f"/configuracion?msg=portal_existe&nombre={quote(existing.name)}#bolsas",
                                    status_code=303)
        items = list(kv_get(s, "custom_portals", []) or [])
        items.append({"key": ("u-" + _re.sub(r"[^a-z0-9]+", "-", domain))[:40], "name": name, "domain": domain})
        kv_set(s, "custom_portals", items)
    log.info("Bolsa de trabajo agregada: %s (%s)", name, domain)

    def first_pass() -> int:
        try:
            return _pending_work(budget_s=25)   # el resto continúa con cada notificación de Gmail
        except Exception:  # noqa: BLE001 (p. ej. Gmail no conectado todavía)
            log.exception("No se pudo iniciar la búsqueda de la nueva bolsa")
            return 0
    n = await run_in_threadpool(first_pass)
    detail = f"ya se analizaron {n} correos y el resto continúa automáticamente" if n else \
        "el análisis continúa automáticamente en los próximos minutos"
    return RedirectResponse(f"/configuracion?msg=portal&n={quote(detail)}#bolsas", status_code=303)


@app.post("/configuracion/portales/borrar", dependencies=[Depends(require_login)])
async def remove_portal(request: Request):
    key = str((await request.form()).get("key", ""))
    with session_scope() as s:
        items = [i for i in (kv_get(s, "custom_portals", []) or []) if i.get("key") != key]
        kv_set(s, "custom_portals", items)
    return RedirectResponse("/configuracion?msg=portal_borrado#bolsas", status_code=303)


@app.post("/configuracion", dependencies=[Depends(require_login)])
async def save_settings(request: Request):
    form = await request.form()
    weights = {k: float(form.get(f"w_{k}", 0) or 0) for k in CRITERIA}
    overrides = {
        "weights": weights,
        "thresholds": {
            "pendiente_revision": int(form.get("th_review", 70)),
            "alerta_tiempo_real": int(form.get("th_alert", 85)),
        },
        "preferences": {
            "salary_min": float(form.get("salary_min", 8000)),
            "salary_target": float(form.get("salary_target", 13000)),
            "missing_data_policy": form.get("missing_policy", "redistribute"),
            "accepted_modalities": form.getlist("modalities"),
            "accept_remote_abroad": form.get("remote_abroad") == "on",
        },
        "digest": {"enabled": form.get("digest_enabled") == "on"},
    }
    if "targets" in form:  # compatibilidad: la lista ahora se edita con «Agregar puesto»
        overrides["target_titles"] = [t.strip() for t in str(form.get("targets", "")).splitlines() if t.strip()]
    from .pipeline import rescore_all
    if "cv_phone" in form or "cv_bank" in form:
        with session_scope() as s:
            kv_set(s, "cv_overrides", {"phone": str(form.get("cv_phone", "")).strip()[:40],
                                       "bank": str(form.get("cv_bank", ""))[:6000]})
    with session_scope() as s:
        current = profile_overrides(s)
        from .config import deep_merge
        merged = deep_merge(current, overrides)
        kv_set(s, "profile_overrides", merged)
    from starlette.concurrency import run_in_threadpool

    def rescore() -> int:
        with session_scope() as s2:
            return rescore_all(s2, load_profile(merged))
    n = await run_in_threadpool(rescore)
    log.info("Configuración guardada; %d ofertas recalculadas", n)
    return RedirectResponse("/configuracion?saved=1", status_code=303)


@app.get("/api/stats", dependencies=[Depends(require_login)])
def api_stats():
    with session_scope() as s:
        th = load_profile(profile_overrides(s))["thresholds"]["pendiente_revision"]
        return JSONResponse(json.loads(json.dumps(dashboard_stats(s, _today_start(), th), default=str)))


# ───────────────────────── Conectar Gmail (OAuth desde el navegador) ─────────────────────────

def _oauth_flow(state: str | None = None, code_verifier: str | None = None):
    import os
    from google_auth_oauthlib.flow import Flow
    from .gmail_client import SCOPES
    if not settings.google_oauth_client_json:
        raise HTTPException(400, "Falta GOOGLE_OAUTH_CLIENT_JSON (cliente OAuth tipo «Aplicación web»).")
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    if settings.public_url.startswith("http://localhost"):
        os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # solo para pruebas locales
    return Flow.from_client_config(
        json.loads(settings.google_oauth_client_json), scopes=SCOPES, state=state,
        redirect_uri=settings.public_url.rstrip("/") + "/oauth/callback",
        code_verifier=code_verifier, autogenerate_code_verifier=True,
    )


@app.get("/oauth/start", dependencies=[Depends(require_login)])
def oauth_start(request: Request):
    flow = _oauth_flow()
    url, state = flow.authorization_url(prompt="consent", include_granted_scopes="false")
    request.session["oauth_state"] = state
    request.session["oauth_cv"] = flow.code_verifier
    return RedirectResponse(url, status_code=303)


@app.get("/oauth/callback", dependencies=[Depends(require_login)])
def oauth_callback(request: Request, background: BackgroundTasks):
    if request.query_params.get("error"):
        return RedirectResponse("/?gmail=cancelado", status_code=303)
    state = request.session.pop("oauth_state", None)
    if not state or state != request.query_params.get("state"):
        raise HTTPException(400, "Estado OAuth inválido; vuelve a pulsar «Conectar Gmail».")
    flow = _oauth_flow(state=state, code_verifier=request.session.pop("oauth_cv", None))
    flow.fetch_token(authorization_response=settings.public_url.rstrip("/") + "/oauth/callback?" + request.url.query)
    creds = flow.credentials
    if not creds.refresh_token:
        raise HTTPException(400, "Google no devolvió un refresh token. Quita el acceso en "
                                 "myaccount.google.com/permissions y vuelve a conectar.")
    from .gmail_client import GmailClient, save_token_to_db
    save_token_to_db(creds)
    account = GmailClient(creds).profile()["emailAddress"]
    with session_scope() as s:
        kv_set(s, "gmail_account", account)
        first_time = not kv_get(s, "backfill_done")
    log.info("Gmail conectado: %s", account)

    def after_connect():
        if settings.pubsub_topic:
            try:
                _activate_watch()
            except Exception:  # noqa: BLE001
                log.exception("No se pudo activar el watch")
        if first_time:
            with _process_lock:
                res = _pipeline().backfill(settings.backfill_days)
            with session_scope() as s:
                kv_set(s, "backfill_done", utcnow().isoformat())
            log.info("Análisis histórico terminado: %d correos", len(res))
    background.add_task(after_connect)
    return RedirectResponse("/?gmail=conectado", status_code=303)


# ───────────────────────── Tiempo real: Pub/Sub ─────────────────────────

def _verify_pubsub(request: Request) -> None:
    """Acepta el push si trae un JWT OIDC válido de Pub/Sub, o el token de tareas en la URL."""
    if settings.pubsub_audience:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            from google.auth.transport import requests as grequests
            from google.oauth2 import id_token
            try:
                claims = id_token.verify_oauth2_token(auth[7:], grequests.Request(), audience=settings.pubsub_audience)
            except ValueError as e:
                raise HTTPException(401, f"JWT inválido: {e}") from e
            if settings.pubsub_service_account and claims.get("email") != settings.pubsub_service_account:
                raise HTTPException(403, "Cuenta de servicio no autorizada")
            return
    require_task_token(request)


def _pipeline():
    from .ai_analyzer import AIAnalyzer
    from .gmail_client import GmailClient
    from .pipeline import Pipeline
    with session_scope() as s:
        profile = load_profile(profile_overrides(s))
    analyzer = AIAnalyzer(profile) if settings.ai_enabled else None
    return Pipeline(GmailClient(), analyzer)


@app.post("/pubsub/push")
async def pubsub_push(request: Request):
    _verify_pubsub(request)
    envelope = await request.json()
    data = (envelope.get("message") or {}).get("data")
    payload = json.loads(base64.b64decode(data).decode()) if data else {}
    history_id = payload.get("historyId")
    log.info("Notificación de Gmail: historyId=%s", history_id)
    from starlette.concurrency import run_in_threadpool

    def work():
        # Nunca bloquear el hilo principal: si hay otro procesamiento en curso (p. ej. el análisis
        # histórico), respondemos 503 y Pub/Sub reintenta más tarde con espera creciente.
        if not _process_lock.acquire(timeout=15):
            return None
        try:
            res = _pipeline().handle_history(str(history_id) if history_id else None)
            with session_scope() as s:
                kv_set(s, "last_sync", utcnow().isoformat())
            try:
                _pending_work(budget_s=60)
            except Exception:  # noqa: BLE001
                log.exception("Error avanzando el trabajo pendiente")
            return res
        finally:
            _process_lock.release()

    results = await run_in_threadpool(work)
    if results is None:
        return JSONResponse({"busy": True}, status_code=503)
    # 2xx = ack. Si hubo excepción, FastAPI responde 500 y Pub/Sub reintenta.
    return {"processed": sum(1 for r in results if r.status == "procesado")}


# ───────────────────────── Tareas programadas (Cloud Scheduler) ─────────────────────────

@app.post("/tasks/renew-watch", dependencies=[Depends(require_task_token)])
def renew_watch():
    """Renueva la suscripción watch de Gmail (caduca a los 7 días; Google recomienda renovar a diario)."""
    if not settings.pubsub_topic:
        raise HTTPException(400, "Configura PUBSUB_TOPIC")
    return _activate_watch()


def _activate_watch() -> dict:
    from .gmail_client import GmailClient
    resp = GmailClient().watch(settings.pubsub_topic)
    exp = dt.datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=dt.timezone.utc).isoformat()
    with session_scope() as s:
        if not kv_get(s, "history_id"):
            kv_set(s, "history_id", str(resp["historyId"]))
        kv_set(s, "watch_expiration", exp)
    log.info("Watch renovado hasta %s", exp)
    return {"historyId": resp["historyId"], "expiration": exp}


@app.post("/tasks/sync", dependencies=[Depends(require_task_token)])
def task_sync(days: int = 1):
    """Respaldo por si se pierde alguna notificación: revisa los correos del último día."""
    if not _process_lock.acquire(timeout=30):
        return JSONResponse({"busy": True, "detalle": "hay otro análisis en curso"}, status_code=503)
    try:
        pending_done = 0
        try:
            pending_done = _pending_work(budget_s=420)
        except Exception:  # noqa: BLE001
            log.exception("Error avanzando el trabajo pendiente")
        results = _pipeline().sync_recent(days)
    finally:
        _process_lock.release()
    with session_scope() as s:
        kv_set(s, "last_sync", utcnow().isoformat())
    return {"processed": pending_done + sum(1 for r in results if r.status == "procesado"), "total": len(results)}


@app.post("/tasks/backfill", dependencies=[Depends(require_task_token)])
def task_backfill(background: BackgroundTasks, days: int = 60):
    if not try_lease("backfill_lease", INSTANCE_ID):
        return JSONResponse({"started": False, "detalle": "ya hay un análisis en curso"}, status_code=409)

    def run():
        try:
            pipe = _pipeline()
            pipe.lease = ("backfill_lease", INSTANCE_ID)
            with _process_lock:
                res = pipe.backfill(days)
            if not pipe.lease_lost:
                with session_scope() as s:
                    kv_set(s, "backfill_done", utcnow().isoformat())
                    _recount_portals(s)
            log.info("Backfill terminado: %d correos", len(res))
        finally:
            release_lease("backfill_lease", INSTANCE_ID)
    background.add_task(run)
    return {"started": True, "days": days}


@app.post("/tasks/daily-digest", dependencies=[Depends(require_task_token)])
def task_digest():
    from .digest import daily_digest
    from .gmail_client import GmailClient
    with session_scope() as s:
        enabled = load_profile(profile_overrides(s)).get("digest", {}).get("enabled", True)
    if not enabled:
        return {"sent": False, "reason": "resumen desactivado"}
    res = daily_digest(GmailClient(), send=True)
    return {"sent": True, "stats": res["stats"]}


@app.get("/resumen", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def digest_preview():
    from .digest import daily_digest
    return HTMLResponse(daily_digest(None, send=False)["html"])
