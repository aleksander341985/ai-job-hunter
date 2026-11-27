"""Modelos y sesión de base de datos (SQLite en local, PostgreSQL en la nube)."""
from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import get_settings


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Email(Base):
    __tablename__ = "emails"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # id de mensaje de Gmail
    thread_id: Mapped[str | None] = mapped_column(String(64))
    portal_key: Mapped[str | None] = mapped_column(String(40), index=True)
    portal_name: Mapped[str | None] = mapped_column(String(80))
    sender: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[dt.datetime | None] = mapped_column(DateTime, index=True)
    email_type: Mapped[str | None] = mapped_column(String(40))  # alerta_ofertas | proceso_seleccion | publicidad | otro
    label_applied: Mapped[str | None] = mapped_column(String(80), index=True)
    offers_count: Mapped[int] = mapped_column(Integer, default=0)
    best_score: Mapped[int | None] = mapped_column(Integer)
    analyzed_with: Mapped[str | None] = mapped_column(String(20))  # ia | reglas
    gmail_url: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    company: Mapped[str | None] = mapped_column(String(255), index=True)
    location: Mapped[str | None] = mapped_column(String(255))
    modality: Mapped[str | None] = mapped_column(String(30))
    salary_text: Mapped[str | None] = mapped_column(String(120))
    salary_min: Mapped[float | None] = mapped_column(Float)
    salary_max: Mapped[float | None] = mapped_column(Float)
    salary_currency: Mapped[str | None] = mapped_column(String(5))
    salary_period: Mapped[str | None] = mapped_column(String(10))
    salary_monthly_pen: Mapped[float | None] = mapped_column(Float)
    level: Mapped[str | None] = mapped_column(String(30), index=True)
    experience_years: Mapped[float | None] = mapped_column(Float)
    knowledge: Mapped[list | None] = mapped_column(JSON)
    management: Mapped[list | None] = mapped_column(JSON)
    responsibilities: Mapped[list | None] = mapped_column(JSON)
    evaluation: Mapped[list | None] = mapped_column(JSON)
    summary: Mapped[str | None] = mapped_column(Text)
    sector: Mapped[str | None] = mapped_column(String(120))
    is_technology: Mapped[bool] = mapped_column(Boolean, default=False)
    title_score: Mapped[int | None] = mapped_column(Integer)
    target_match: Mapped[str | None] = mapped_column(String(120))
    sub_scores: Mapped[dict | None] = mapped_column(JSON)       # insumos del puntaje (para recalcular)
    breakdown: Mapped[dict | None] = mapped_column(JSON)
    effective_weights: Mapped[dict | None] = mapped_column(JSON)
    score_notes: Mapped[list | None] = mapped_column(JSON)
    score: Mapped[int] = mapped_column(Integer, default=0, index=True)
    category: Mapped[str] = mapped_column(String(20), default="descartar", index=True)
    recommendation: Mapped[str] = mapped_column(String(20), default="EVALUAR")
    apply_link: Mapped[str | None] = mapped_column(Text)
    portal_key: Mapped[str | None] = mapped_column(String(40), index=True)
    email_ids: Mapped[list | None] = mapped_column(JSON)
    analyzed_with: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="nueva", index=True)  # nueva | guardada | postulada | descartada
    status_changed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    alert_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_count: Mapped[int] = mapped_column(Integer, default=1)
    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Application(Base):
    """Procesos de selección en curso (correos de confirmación, pruebas, entrevistas)."""
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email_id: Mapped[str] = mapped_column(String(64), index=True)
    company: Mapped[str | None] = mapped_column(String(255))
    position: Mapped[str | None] = mapped_column(String(255))
    stage: Mapped[str | None] = mapped_column(String(80))
    portal_key: Mapped[str | None] = mapped_column(String(40))
    received_at: Mapped[dt.datetime | None] = mapped_column(DateTime, index=True)
    gmail_url: Mapped[str | None] = mapped_column(Text)


class CVDocument(Base):
    """CV adaptado generado para una oferta (se guarda el contenido; el PDF se arma al descargar)."""
    __tablename__ = "cv_documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    offer_id: Mapped[int] = mapped_column(Integer, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    language: Mapped[str] = mapped_column(String(5), default="es")
    job_description: Mapped[str | None] = mapped_column(Text)
    content: Mapped[dict] = mapped_column(JSON)
    ai_used: Mapped[bool] = mapped_column(Boolean, default=True)


class PortalRow(Base):
    __tablename__ = "portals"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    domain: Mapped[str | None] = mapped_column(String(120))
    auto_discovered: Mapped[bool] = mapped_column(Boolean, default=False)
    emails_count: Mapped[int] = mapped_column(Integer, default=0)
    offers_count: Mapped[int] = mapped_column(Integer, default=0)
    last_seen: Mapped[dt.datetime | None] = mapped_column(DateTime)


class KV(Base):
    __tablename__ = "kv"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


from sqlalchemy import event  # noqa: E402


@event.listens_for(Session, "before_flush")
def _fit_string_lengths(session, flush_context, instances) -> None:
    """Recorta cualquier texto que exceda el largo de su columna (PostgreSQL lo rechaza; SQLite no).
    Los nombres de remitentes, etapas o sectores que devuelve la IA pueden ser muy largos."""
    for obj in list(session.new) + list(session.dirty):
        table = getattr(obj, "__table__", None)
        if table is None:
            continue
        for col in table.columns:
            length = getattr(col.type, "length", None)
            if not length:
                continue
            val = getattr(obj, col.key, None)
            if isinstance(val, str) and len(val) > length:
                setattr(obj, col.key, val[: length - 1] + "…")


_engine = None
_SessionLocal: sessionmaker | None = None


def init_db(url: str | None = None) -> None:
    global _engine, _SessionLocal
    url = url or get_settings().database_url
    if url.startswith("sqlite:///"):
        Path(url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)
    # Neon suspende la base cuando no se usa: pool_pre_ping + pool_recycle evitan conexiones muertas.
    kwargs = ({"connect_args": {"check_same_thread": False}} if url.startswith("sqlite")
              else {"pool_pre_ping": True, "pool_recycle": 240, "pool_size": 3, "max_overflow": 2})
    _engine = create_engine(url, **kwargs)
    Base.metadata.create_all(_engine)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    if _SessionLocal is None:
        init_db()
    s = _SessionLocal()  # type: ignore[misc]
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def kv_get(s: Session, key: str, default: Any = None) -> Any:
    row = s.get(KV, key)
    return default if row is None else row.value


def kv_set(s: Session, key: str, value: Any) -> None:
    row = s.get(KV, key)
    if row is None:
        s.add(KV(key=key, value=value))
    else:
        row.value = value


def try_lease(name: str, owner: str, minutes: int = 10) -> bool:
    """Candado compartido en la base de datos: solo una copia de la app (aunque haya varias
    revisiones vivas durante un redespliegue) ejecuta el análisis histórico a la vez."""
    from sqlalchemy.exc import IntegrityError
    now = utcnow()
    try:
        with session_scope() as s:
            row = s.get(KV, name, with_for_update=True)
            val = row.value if row is not None else None
            if val and val.get("owner") != owner and dt.datetime.fromisoformat(val["until"]) > now:
                return False
            new = {"owner": owner, "until": (now + dt.timedelta(minutes=minutes)).isoformat()}
            if row is None:
                s.add(KV(key=name, value=new))
            else:
                row.value = new
        return True
    except IntegrityError:
        return False


def release_lease(name: str, owner: str) -> None:
    with session_scope() as s:
        row = s.get(KV, name, with_for_update=True)
        if row is not None and row.value and row.value.get("owner") == owner:
            row.value = None


def profile_overrides(s: Session) -> dict:
    return kv_get(s, "profile_overrides", {}) or {}


def all_offers(s: Session):
    return s.scalars(select(Offer)).all()
