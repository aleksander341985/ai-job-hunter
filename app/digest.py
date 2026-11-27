"""Resumen diario y alertas en tiempo real (correo HTML enviado a tu propia cuenta)."""
from __future__ import annotations

import datetime as dt
import html
import logging

from sqlalchemy import func, select

from .config import get_settings, load_profile
from .db import Email, Offer, kv_set, profile_overrides, session_scope, utcnow
from .gmail_client import GmailClient
from .stats import top_offers

log = logging.getLogger(__name__)

_CAT_COLORS = {"excelente": "#0f7b3f", "muy_buena": "#1a6fd1", "interesante": "#8a5a00", "revisar": "#666", "descartar": "#999"}


def _e(x) -> str:
    return html.escape(str(x or ""))


def _offer_row(o: Offer, base_url: str, i: int | None = None) -> str:
    num = f"{i}. " if i else ""
    color = _CAT_COLORS.get(o.category, "#333")
    meta = " · ".join(_e(x) for x in (o.company, o.location, o.salary_text) if x)
    link = o.apply_link or f"{base_url}/ofertas/{o.id}"
    return (
        f'<tr><td style="padding:10px 0;border-bottom:1px solid #eee">'
        f'<div style="font-size:16px;color:#111"><b>{num}{_e(o.title)}</b> – '
        f'<span style="color:{color};font-weight:700">{o.score}%</span></div>'
        f'<div style="font-size:13px;color:#666;margin-top:2px">{meta}</div>'
        f'<div style="font-size:13px;margin-top:6px"><a href="{_e(link)}" style="color:#1a6fd1">Ver / postular</a>'
        f' &nbsp;·&nbsp; <a href="{base_url}/ofertas/{o.id}" style="color:#1a6fd1">Ver análisis</a></div></td></tr>'
    )


def build_digest_html(stats: dict, offers: list[Offer], base_url: str) -> str:
    heading = ("La oportunidad que debes revisar" if len(offers) == 1
               else f"Las {len(offers)} oportunidades que debes revisar" if offers else "Oportunidades que debes revisar")
    rows = "".join(_offer_row(o, base_url, i + 1) for i, o in enumerate(offers)) or (
        '<tr><td style="color:#666;padding:10px 0">Hoy no llegaron ofertas por encima de tu umbral.</td></tr>')
    tile = ('<td style="padding:8px 12px 8px 0;vertical-align:top"><div style="font-size:26px;font-weight:700;'
            'color:{c}">{v}</div><div style="font-size:13px;color:#666">{l}</div></td>')
    return f"""<!doctype html><html><body style="margin:0;background:#f6f7f9;font-family:Segoe UI,Roboto,Arial,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#fff;border:1px solid #e6e8eb;border-radius:12px">
<tr><td style="padding:22px 24px 6px"><div style="font-size:18px;font-weight:700;color:#111">✈️ Tu resumen diario de empleo</div>
<div style="font-size:12px;color:#888;margin-top:2px">AI Job Hunter · {dt.date.today():%d/%m/%Y}</div></td></tr>
<tr><td style="padding:10px 24px 0"><div style="font-size:34px;font-weight:700;color:#0f7b3f">{stats['emails']}</div>
<div style="font-size:13px;color:#666">Correos procesados hoy</div></td></tr>
<tr><td style="padding:6px 24px 0"><table cellpadding="0" cellspacing="0"><tr>
{tile.format(c='#0f7b3f', v=stats['offers'], l='Ofertas detectadas')}
{tile.format(c='#111', v=stats['very_good'], l='Muy compatibles')}
{tile.format(c='#111', v=stats['excellent'], l='Excelentes')}
{tile.format(c='#111', v=stats['review'], l='Pendiente revisión')}
</tr></table></td></tr>
<tr><td style="padding:10px 24px 0"><hr style="border:none;border-top:1px solid #eee"></td></tr>
<tr><td style="padding:4px 24px 0"><div style="font-size:16px;font-weight:700;color:#111">{heading}</div></td></tr>
<tr><td style="padding:0 24px 8px"><table width="100%" cellpadding="0" cellspacing="0">{rows}</table></td></tr>
<tr><td style="padding:8px 24px 24px"><a href="{base_url}" style="display:inline-block;background:#111;color:#fff;
text-decoration:none;padding:10px 16px;border-radius:8px;font-size:14px">Abrir mi dashboard</a></td></tr>
</table></td></tr></table></body></html>"""


def daily_digest(gmail: GmailClient | None, send: bool = True) -> dict:
    s_cfg = get_settings()
    since = utcnow() - dt.timedelta(hours=24)
    with session_scope() as s:
        profile = load_profile(profile_overrides(s))
        th = profile["thresholds"]
        cats = th.get("categorias", {})
        offers_today = s.scalars(select(Offer).where(Offer.first_seen_at >= since)).all()
        stats = {
            "emails": s.scalar(select(func.count()).select_from(Email).where(
                Email.processed_at >= since, Email.email_type != "no_empleo")) or 0,
            "offers": len(offers_today),
            "very_good": sum(1 for o in offers_today if cats.get("muy_buena", 80) <= o.score < cats.get("excelente", 90)),
            "excellent": sum(1 for o in offers_today if o.score >= cats.get("excelente", 90)),
            "review": s.scalar(select(func.count()).select_from(Email).where(
                Email.processed_at >= since, Email.label_applied == profile["labels"]["review"])) or 0,
        }
        n = profile.get("digest", {}).get("top_n", 3)
        top = [o for o in top_offers(s, n, since=since) if o.score >= th.get("pendiente_revision", 70)]
        if not top:  # si hoy no hubo nada bueno, recordar las mejores pendientes
            top = [o for o in top_offers(s, n) if o.score >= th.get("pendiente_revision", 70)]
        body = build_digest_html(stats, top, s_cfg.public_url.rstrip("/"))
        kv_set(s, "last_digest", utcnow().isoformat())
    if send and gmail is not None and not s_cfg.dry_run:
        to = s_cfg.digest_to or gmail.profile()["emailAddress"]
        subject = f"🔎 AI Job Hunter: {stats['offers']} ofertas hoy · {stats['excellent']} excelentes"
        gmail.send_html(to, subject, body)
        log.info("Resumen diario enviado a %s", to)
    return {"stats": stats, "html": body}


def send_realtime_alert(gmail: GmailClient, offer_ids: list[int]) -> None:
    s_cfg = get_settings()
    base = s_cfg.public_url.rstrip("/")
    with session_scope() as s:
        offers = [s.get(Offer, i) for i in offer_ids]
        offers = [o for o in offers if o]
        if not offers:
            return
        rows = "".join(_offer_row(o, base) for o in offers)
        evals = "".join(f"<li>{_e(x)}</li>" for x in (offers[0].evaluation or [])[:4])
        best = offers[0]
        body = f"""<!doctype html><html><body style="font-family:Segoe UI,Roboto,Arial,sans-serif;background:#f6f7f9;padding:20px">
<div style="max-width:600px;margin:auto;background:#fff;border:1px solid #e6e8eb;border-radius:12px;padding:22px">
<div style="font-size:12px;color:#0f7b3f;font-weight:700;letter-spacing:.04em">🔥 NUEVA OFERTA {best.score}% COMPATIBLE</div>
<table width="100%">{rows}</table>
<div style="font-size:14px;margin-top:10px"><b>Evaluación de IA</b><ul style="color:#333">{evals}</ul>
<b>Recomendación: {_e(best.recommendation)}</b></div></div></body></html>"""
        subject = f"🔥 {best.score}% · {best.title}" + (f" en {best.company}" if best.company else "")
    to = s_cfg.digest_to or gmail.profile()["emailAddress"]
    gmail.send_html(to, subject[:150], body)
