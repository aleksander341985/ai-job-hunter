"""Consultas agregadas para el dashboard y el resumen diario."""
from __future__ import annotations

import datetime as dt
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import Application, Email, Offer, PortalRow
from .rules import LEVEL_LABELS

SALARY_BUCKETS = (
    ("No publicado", None, None),
    ("< S/ 5k", 0, 5000),
    ("S/ 5k – 8k", 5000, 8000),
    ("S/ 8k – 12k", 8000, 12000),
    ("S/ 12k – 18k", 12000, 18000),
    ("> S/ 18k", 18000, 10**9),
)


def dashboard_stats(s: Session, since: dt.datetime, threshold: int) -> dict:
    emails_total = s.scalar(select(func.count()).select_from(Email).where(Email.email_type != "no_empleo")) or 0
    offers_total = s.scalar(select(func.count()).select_from(Offer)) or 0
    new_today = s.scalar(select(func.count()).select_from(Offer).where(Offer.first_seen_at >= since)) or 0
    emails_today = s.scalar(select(func.count()).select_from(Email).where(
        Email.processed_at >= since, Email.email_type != "no_empleo")) or 0
    pending = s.scalar(select(func.count()).select_from(Offer).where(
        Offer.score >= threshold, Offer.status.in_(["nueva", "guardada"]))) or 0
    labels = dict(s.execute(select(Email.label_applied, func.count()).where(Email.label_applied.is_not(None))
                            .group_by(Email.label_applied)).all())
    by_category = dict(s.execute(select(Offer.category, func.count()).group_by(Offer.category)).all())

    tech_offers = s.scalars(select(Offer).where(Offer.is_technology)).all()
    by_company = Counter((o.company or "Confidencial / no indicada") for o in tech_offers).most_common(10)
    by_level = Counter(LEVEL_LABELS.get(o.level or "no_especificado", "No especificado") for o in tech_offers)
    sal = Counter()
    for o in tech_offers:
        m = o.salary_monthly_pen
        for name, lo, hi in SALARY_BUCKETS:
            if (m is None and lo is None) or (m is not None and lo is not None and lo <= m < hi):
                sal[name] += 1
                break
    by_portal = s.execute(select(PortalRow.name, PortalRow.emails_count, PortalRow.offers_count, PortalRow.auto_discovered)
                          .order_by(PortalRow.emails_count.desc())).all()
    return {
        "emails_total": emails_total,
        "emails_today": emails_today,
        "offers_total": offers_total,
        "tech_offers": len(tech_offers),
        "new_today": new_today,
        "pending": pending,
        "labels": labels,
        "by_category": by_category,
        "by_company": by_company,
        "by_level": [(LEVEL_LABELS[k], by_level.get(LEVEL_LABELS[k], 0)) for k in LEVEL_LABELS if by_level.get(LEVEL_LABELS[k])],
        "by_salary": [(name, sal.get(name, 0)) for name, _, _ in SALARY_BUCKETS],
        "by_portal": by_portal,
        "applications": s.scalar(select(func.count()).select_from(Application)) or 0,
    }


def top_offers(s: Session, n: int = 10, since: dt.datetime | None = None, only_open: bool = True) -> list[Offer]:
    q = select(Offer).where(Offer.is_technology)
    if only_open:
        q = q.where(Offer.status.in_(["nueva", "guardada"]))
    if since is not None:
        q = q.where(Offer.first_seen_at >= since)
    return s.scalars(q.order_by(Offer.score.desc(), Offer.first_seen_at.desc()).limit(n)).all()
