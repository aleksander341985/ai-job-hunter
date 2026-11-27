"""Carga datos de DEMOSTRACIÓN (empresas y ofertas ficticias) para probar el dashboard sin conectar Gmail.

  DATABASE_URL=sqlite:///data/demo.db ANTHROPIC_API_KEY=demo python scripts/seed_demo.py
  DATABASE_URL=sqlite:///data/demo.db ANTHROPIC_API_KEY=demo DISABLE_AUTO_RESUME=true uvicorn app.main:app --port 8080

Usa la candidata ficticia de config/*.example.yaml. No llama a la IA ni a Gmail.
"""
import datetime as dt
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PROFILE_PATH", str(ROOT / "config" / "profile.example.yaml"))
os.environ.setdefault("CV_BASE_PATH", str(ROOT / "config" / "cv_base.example.yaml"))

from app.config import load_profile  # noqa: E402
from app.cv import CVBullet, CVExperience, TailoredCV, build_cv_content, load_cv_base  # noqa: E402
from app.db import (Application, Base, CVDocument, Email, Offer, PortalRow, init_db, kv_set,  # noqa: E402
                    session_scope, utcnow)
from app.pipeline import Pipeline  # noqa: E402

NOW = utcnow()
D = lambda days, hours=0: NOW - dt.timedelta(days=days, hours=hours)  # noqa: E731

# (título, empresa, ubicación, modalidad, sueldo (min, max, moneda), nivel, es TI, experiencia, técnica,
#  crecimiento, portal, días atrás, estado, evaluación)
OFFERS = [
    ("Gerente de TI", "Banco Horizonte", "San Isidro, Lima", "hibrido", (15000, 18000, "PEN"), "gerente", True,
     92, 88, 85, "linkedin", 0, "guardada",
     ["Paso a gerencia alineado con su experiencia en roadmap, presupuesto y proveedores.",
      "Experiencia en ITSM e infraestructura crítica muy relevante para banca.",
      "Validar experiencia previa en entidades reguladas."]),
    ("Jefe de Infraestructura TI", "Clínica San Gabriel", "Miraflores, Lima", "presencial", None, "jefe", True,
     95, 92, 70, "indeed", 0, "nueva",
     ["Coincidencia alta en infraestructura, virtualización y continuidad operativa.",
      "Su plan de Disaster Recovery y la consolidación de servidores en Hyper-V son diferenciales.",
      "El aviso no publica sueldo: confirmar banda salarial en la entrevista."]),
    ("IT Operations Manager", "TechNova Perú", "Lima (remoto)", "remoto", (4000, 5000, "USD"), "gerente", True,
     88, 85, 80, "linkedin", 1, "postulada",
     ["Rol de operaciones TI con foco en SLAs y mejora continua (ITIL).",
      "Entorno 100% remoto: destacar liderazgo de equipos distribuidos."]),
    ("Jefe de Soporte Técnico", "Universidad del Valle", "Surco, Lima", "hibrido", (9000, 10000, "PEN"), "jefe", True,
     90, 88, 45, "computrabajo", 1, "nueva",
     ["Encaje directo con su experiencia en mesa de ayuda e ITSM (-30% en tiempo medio de atención).",
      "Es un rol lateral: menor oportunidad de crecimiento."]),
    ("Jefe de Proyectos TI", "Seguros Altamar", "San Isidro, Lima", "hibrido", None, "jefe", True,
     84, 78, 65, "bumeran", 2, "nueva",
     ["Experiencia en roadmap y gobernanza de proyectos alineada al puesto.",
      "El aviso pide PMP: no figura en su CV (brecha a considerar)."]),
    ("Coordinador de TI", "Logística Andina", "Callao", "presencial", (7000, 8000, "PEN"), "coordinador", True,
     80, 80, 35, "indeed", 3, "nueva",
     ["Buen encaje técnico; nivel jerárquico por debajo de su puesto actual."]),
    ("Head of IT", "NovaPay", "Remote, US", "remoto", None, "director", True,
     78, 80, 90, "glassdoor", 4, "descartada",
     ["Oportunidad de crecimiento alta; requiere inglés avanzado y experiencia en fintech."]),
    ("Analista de Sistemas Senior", "Minera Cordillera", "Arequipa", "presencial", (5500, 6000, "PEN"), "especialista",
     True, 50, 62, 20, "computrabajo", 5, "nueva", ["Rol operativo por debajo de su experiencia."]),
    ("Desarrollador Full Stack", "Retail Plus", "Lima", "remoto", None, "analista", True,
     30, 35, 15, "linkedin", 2, "nueva", ["Rol de desarrollo, no de gestión de TI."]),
    ("Jefe de Tienda", "Retail Plus", "Jesús María, Lima", "presencial", (2500, 2800, "PEN"), "jefe", False,
     10, 10, 20, "indeed", 1, "nueva", ["Puesto fuera del área de Tecnología."]),
    ("Supervisor de Almacén", "Logística Andina", "Callao", "presencial", (3000, 3500, "PEN"), "coordinador", False,
     8, 10, 15, "computrabajo", 3, "nueva", ["Puesto fuera del área de Tecnología."]),
    ("Ejecutivo Comercial", "Banco Horizonte", "Lima", "presencial", None, "analista", False,
     5, 5, 10, "bumeran", 6, "nueva", ["Puesto fuera del área de Tecnología."]),
]

PORTALS = [("indeed", "Indeed", "indeed.com", 46, 210), ("linkedin", "LinkedIn", "linkedin.com", 31, 64),
           ("computrabajo", "Computrabajo", "computrabajo.com", 24, 96), ("glassdoor", "Glassdoor", "glassdoor.com", 15, 40),
           ("bumeran", "Bumeran", "bumeran.com.pe", 8, 30), ("aira", "AIRA", "airavirtual.com", 6, 0),
           ("hiringroom", "HiringRoom", "hiringroom.com", 4, 0), ("ey", "EY Job Alerts", "jobs2web.com", 2, 12)]

APPS = [("Jefe de Infraestructura IT", "Clínica San Gabriel", "Pruebas / evaluaciones", "aira", 2),
        ("Coordinador de Proyectos TI", "Seguros Altamar", "Entrevista", "hiringroom", 4),
        ("IT Operations Manager", "TechNova Perú", "Postulación recibida", "linkedin", 1),
        ("Subgerente de TI", "Financiera Ejemplo", "Finalizado / no seleccionado", "indeed", 9)]


def main() -> None:
    init_db()
    from app import db as dbmod
    Base.metadata.drop_all(dbmod._engine)
    Base.metadata.create_all(dbmod._engine)
    profile = load_profile()
    pipe = Pipeline(None, None, dry_run=True)
    with session_scope() as s:
        for key, name, dom, ec, oc in PORTALS:
            s.add(PortalRow(key=key, name=name, domain=dom, auto_discovered=(key == "ey"), emails_count=ec,
                            offers_count=oc, last_seen=D(0)))
        labels = profile["labels"]
        dist = [(labels["review"], 38), (labels["process"], 22), (labels["history"], 3), (labels["delete"], 73)]
        n = 0
        for label, count in dist:
            for i in range(count):
                n += 1
                s.add(Email(id=f"demo{n}", portal_key="indeed", portal_name="Indeed", sender="alertas@example.com",
                            subject=f"Alerta de empleo de ejemplo #{n}", received_at=D(i % 14, i % 7),
                            email_type="proceso_seleccion" if label in (labels["process"], labels["history"]) else "alerta_ofertas",
                            label_applied=label, offers_count=3, best_score=70, analyzed_with="ia",
                            processed_at=D(0, i % 20)))
        for i, (title, company, loc, mod, sal, level, tech, exp, tec, growth, portal, days, status, ev) in enumerate(OFFERS):
            o = {"title": title, "company": company, "location": loc, "modality": mod, "level": level,
                 "is_technology": tech, "experience_fit": exp, "technical_fit": tec, "growth": growth, "ai": True,
                 "evaluation": ev, "knowledge": ["ITIL", "Infraestructura", "Gestión de proveedores"] if tech else [],
                 "management": ["Presupuesto TI", "Liderazgo de equipos"] if tech and exp > 70 else [],
                 "summary": f"{title} en {company}.", "apply_link": "https://example.com/empleo",
                 "salary_min": sal[0] if sal else None, "salary_max": sal[1] if sal else None,
                 "salary_currency": sal[2] if sal else None, "salary_period": "mensual" if sal else None}
            row = Offer(fingerprint=f"demo-{i}", email_ids=[f"demo{i + 1}"], portal_key=portal,
                        first_seen_at=D(days, 1), last_seen_at=D(days), seen_count=1 + i % 3)
            pipe._fill_offer(row, o, profile)
            row.status = status
            s.add(row)
        for pos, co, stage, portal, days in APPS:
            s.add(Application(email_id=f"app-{pos}", company=co, position=pos, stage=stage, portal_key=portal,
                              received_at=D(days)))
        kv_set(s, "gmail_token", {"demo": True})
        kv_set(s, "gmail_account", "maria.rios@example.com")
        kv_set(s, "watch_expiration", (NOW + dt.timedelta(days=6)).isoformat())
        kv_set(s, "backfill_done", NOW.isoformat())
        kv_set(s, "reanalisis_ia_v3", NOW.isoformat())
        s.flush()
        target = s.query(Offer).filter(Offer.title == "Jefe de Infraestructura TI").one()
        base = load_cv_base({})
        ai = TailoredCV(
            language="es",
            headline="Gerente de Sistemas | Infraestructura y Continuidad Operativa | Gestión de Servicios TI (ITIL)",
            summary="Gerente de Sistemas con 16 años de experiencia en retail y servicios. Consolidé 40 servidores "
                    "físicos en un clúster Hyper-V de 3 nodos y diseñé el plan de Disaster Recovery del ERP en SQL Server "
                    "con un RTO de 4 horas. Experiencia en redes, seguridad, ITSM (ITIL) y gestión de proveedores y "
                    "presupuesto (Capex y Opex).",
            skill_ids=["S15", "S17", "S18", "S19", "S16", "S20", "S21", "S22", "S13", "S14", "S11", "S9", "S10", "S8"],
            experiences=[
                CVExperience(exp_id="E1", bullets=[
                    CVBullet(text="Consolidé 40 servidores físicos en un clúster Hyper-V de 3 nodos con monitoreo en Zabbix, reduciendo espacio y consumo eléctrico del centro de datos.", source_ids=["E1.8"]),
                    CVBullet(text="Diseñé el plan de Disaster Recovery del ERP en SQL Server con backups diarios en la nube, simulacros semestrales y un RTO de 4 horas.", source_ids=["E1.10"]),
                    CVBullet(text="Lideré el despliegue de Wi-Fi corporativo y SD-WAN en 20 locales comerciales.", source_ids=["E1.11"]),
                    CVBullet(text="Implanté Jira Service Management con catálogo de servicios y SLAs por prioridad: -30% en tiempo medio de atención y 92% de cumplimiento de SLA.", source_ids=["E1.7"]),
                    CVBullet(text="Administré un presupuesto de TI de S/ 3,2 millones (Capex y Opex) y renegocié contratos de enlaces y licencias con 18% de ahorro anual.", source_ids=["E1.6"]),
                    CVBullet(text="Dirigí un equipo de 9 personas (infraestructura, soporte y aplicaciones).", source_ids=["E1.1"]),
                ]),
                CVExperience(exp_id="E2", bullets=[
                    CVBullet(text="Administré servidores Windows Server y Active Directory en dos centros de datos.", source_ids=["E2.2"]),
                    CVBullet(text="Configuré VPN, VLAN y reglas de firewall para la red corporativa y las sedes remotas.", source_ids=["E2.3"]),
                ]),
            ],
            additional=[])
        content = build_cv_content(base, ai, offer=target, description="")
        s.add(CVDocument(offer_id=target.id, language="es", content=content, ai_used=True, created_at=D(0)))
    print("✓ Datos de demostración cargados")


if __name__ == "__main__":
    main()
