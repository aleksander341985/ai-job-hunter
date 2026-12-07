from sqlalchemy import select

from app.ai_analyzer import AIEmailAnalysis, AIOffer
from app.pipeline import Pipeline
from tests.conftest import COMPUTRABAJO_HTML, INDEED_JUNK_TEXT, INDEED_TEXT, LINKEDIN_TEXT, FakeGmail, make_msg

REVIEW, DELETE, PROCESS = "Pendiente revisión", "Para eliminar", "En proceso"


def _run(db, msgs, analyzer=None, alerts=False):
    gm = FakeGmail(msgs)
    pipe = Pipeline(gm, analyzer, dry_run=False)
    res = pipe.process_ids([m.id for m in msgs], alerts=alerts)
    return gm, res


def test_labels_rules_mode(db):
    msgs = [
        make_msg("m1", "donotreply@jobalert.indeed.com", "Jefe de Infraestructura TI en Financiera Andina. 2 empleos más", INDEED_TEXT),
        make_msg("m2", "donotreply@jobalert.indeed.com", "INSPECTOR DE SOLDADURA en Zgroup. 1 empleo más", INDEED_JUNK_TEXT),
        make_msg("m3", "jobalerts-noreply@linkedin.com", "Banco del Sur busca personal para un puesto de IT Operations Manager", LINKEDIN_TEXT),
        make_msg("m4", "trabajos_pe@computrabajo.com", "Tu próximo empleo te espera", "", COMPUTRABAJO_HTML),
        make_msg("m5", "noreply@airavirtual.com", "¡Recibimos tu postulación a Jefe de Infraestructura IT en Falabella Perú!", "Hola, gracias"),
        make_msg("m6", "amigo@gmail.com", "Almuerzo el viernes", "¿Vamos?"),
    ]
    gm, res = _run(db, msgs)
    assert gm.labels["m1"] == [REVIEW]
    assert gm.labels["m2"] == [DELETE]
    assert gm.labels["m3"] == [REVIEW]
    assert gm.labels["m4"] == [REVIEW]
    assert gm.labels["m5"] == [PROCESS]
    assert "m6" not in gm.labels  # correos personales no se tocan
    with db.session_scope() as s:
        app_ = s.scalar(select(db.Application))
        assert app_.position == "Jefe de Infraestructura IT" and app_.company == "Falabella Perú"
        best = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Infraestructura TI"))
        assert best.score >= 85 and best.category in ("excelente", "muy_buena")
        assert best.apply_link.startswith("https://pe.indeed.com/rc/clk")
        soldadura = s.scalar(select(db.Offer).where(db.Offer.title == "INSPECTOR DE SOLDADURA"))
        assert soldadura.score <= 45 and soldadura.category == "descartar"


def test_no_double_processing_and_offer_dedup(db):
    m1 = make_msg("a1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)
    m2 = make_msg("a2", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)  # misma oferta otro día
    gm = FakeGmail([m1, m2])
    pipe = Pipeline(gm, None, dry_run=False)
    pipe.process_ids(["a1", "a2"], alerts=False)
    again = pipe.process_ids(["a1"], alerts=False)
    assert again[0].status == "duplicado"
    with db.session_scope() as s:
        o = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Infraestructura TI"))
        assert o.seen_count == 2 and set(o.email_ids) == {"a1", "a2"}


def test_dry_run_does_not_touch_gmail(db):
    gm = FakeGmail([make_msg("d1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    Pipeline(gm, None, dry_run=True).process_ids(["d1"], alerts=False)
    assert gm.labels == {}


def _offer(**kw):
    base = dict(title="", company="", sector="", location="", modality="no_especificada", salary_min=0,
                salary_max=0, salary_currency="NINGUNA", salary_period="NINGUNO", experience_years=0,
                knowledge=[], management=[], responsibilities=[], level="no_especificado", is_technology=False,
                link_ref="", experience_fit=0, technical_fit=0, growth=0, evaluation=[], summary="")
    base.update(kw)
    return AIOffer(**base)


class FakeAnalyzer:
    def analyze(self, sender, subject, text):
        assert "[L" in text and "https://" not in text  # enlaces compactados para ahorrar tokens
        return AIEmailAnalysis(email_type="alerta_ofertas", process_company="", process_position="",
                               process_stage="", offers=[_offer(
            title="Jefe de Infraestructura TI", company="Financiera Andina", sector="Financiero",
            location="San Isidro, Lima", modality="hibrido", experience_years=5,
            knowledge=["Windows Server", "VMware", "redes"], management=["ITIL", "proveedores", "presupuestos"],
            level="jefe", is_technology=True, link_ref="L2", experience_fit=95, technical_fit=90, growth=65,
            evaluation=["Coincidencia alta en infraestructura y operaciones."],
        )])


def test_ai_mode_and_realtime_alert(db):
    gm = FakeGmail([make_msg("x1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    res = Pipeline(gm, FakeAnalyzer(), dry_run=False).process_ids(["x1"], alerts=True)
    assert res[0].label == REVIEW and res[0].best_score >= 90
    assert res[0].new_alert_offers and gm.sent and "🔥" in gm.sent[0][1]
    with db.session_scope() as s:
        o = s.scalar(select(db.Offer))
        assert o.analyzed_with == "ia" and o.apply_link.startswith("https://pe.indeed.com/rc/clk")
        assert o.breakdown["remuneracion"] is None  # no publicó sueldo → peso redistribuido


def test_history_flow_and_digest(db):
    gm = FakeGmail([make_msg("h1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    pipe = Pipeline(gm, None, dry_run=False)
    pipe.handle_history("150")          # primera vez: guarda historyId y sincroniza
    with db.session_scope() as s:
        assert db.kv_get(s, "history_id") == "150"
    from app.digest import daily_digest
    out = daily_digest(gm, send=True)
    assert out["stats"]["offers"] >= 1 and gm.sent
    assert "debes revisar" in out["html"] and "Jefe de Infraestructura TI" in out["html"]


def test_rejections_go_to_historico(db):
    msgs = [
        make_msg("j1", "info@hiringroom.com", "Gracias por participar del proceso de selección en INVERSIONES FAVEA",
                 "El cliente ha optado por otro postulante."),
        make_msg("j2", "noreply@indeed.com", "Una actualización sobre tu postulación de Bcapital",
                 "en esta oportunidad hemos decidido continuar con otros/as candidatos"),
        make_msg("j3", "mail+credicorp@hirehive.io", "Agradecimiento - Credicorp Capital",
                 "hemos decidido continuar el proceso con otros candidatos"),
        make_msg("j4", "noreply@airavirtual.com", "AUNA - Gracias por completar todas tus pruebas!", "Seguimos evaluando"),
    ]
    gm, _ = _run(db, msgs)
    assert gm.labels["j1"] == ["Histórico"] and gm.labels["j2"] == ["Histórico"] and gm.labels["j3"] == ["Histórico"]
    assert gm.labels["j4"] == [PROCESS]
    with db.session_scope() as s:
        stages = {a.email_id: a.stage for a in s.scalars(select(db.Application))}
        assert stages["j1"] == "Finalizado / no seleccionado" and stages["j4"] != "Finalizado / no seleccionado"


def test_bumeran_subject_never_marked_for_deletion(db):
    msg = make_msg("bu1", "no_reply@bumeran.com", "¡Postúlate a Jefe de Proyectos TI y otros 10 avisos...!",
                   "", "<html><body><p>Hola</p></body></html>")
    gm, res = _run(db, [msg])
    assert gm.labels["bu1"] == [REVIEW]


def test_long_values_are_trimmed_and_errors_retried(db):
    long_name = "Reclutamiento y Selección de Personal – Área de Talento Humano de una Empresa Muy Importante S.A.C."
    msg = make_msg("ln1", "jobs@talentohumano-empleos.pe", "Vacante: Jefe de TI (postula ya) empleo oferta laboral",
                   "Nueva vacante de empleo. Postula a la oferta laboral de Jefe de TI. Proceso de selección. " * 3,
                   name=long_name * 2)
    gm, res = _run(db, [msg])
    assert res[0].status == "procesado" and gm.labels["ln1"] == [REVIEW]
    with db.session_scope() as s:
        e = s.get(db.Email, "ln1")
        assert len(e.portal_name) <= 80 and len(e.portal_key) <= 40
        s.add(db.Email(id="err1", email_type="error", error="x"))
    gm2 = FakeGmail([make_msg("err1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    Pipeline(gm2, None, dry_run=False).sync_recent(1)       # el correo con error se reintenta
    assert gm2.labels["err1"] == [REVIEW]


def test_shared_lease_only_one_runner(db, monkeypatch):
    import datetime as _dt
    assert db.try_lease("bl", "copia-A", 10) is True
    assert db.try_lease("bl", "copia-B", 10) is False      # la otra revisión espera
    assert db.try_lease("bl", "copia-A", 10) is True       # la dueña renueva
    db.release_lease("bl", "copia-A")
    assert db.try_lease("bl", "copia-B", 10) is True       # liberado → la otra lo toma
    with db.session_scope() as s:                          # candado vencido (la copia murió)
        db.kv_set(s, "bl", {"owner": "copia-B", "until": (_dt.datetime(2000, 1, 1)).isoformat()})
    assert db.try_lease("bl", "copia-C", 10) is True


def test_pipeline_stops_when_lease_taken(db):
    msgs = [make_msg(f"q{i}", "donotreply@jobalert.indeed.com", f"Alerta {i}", INDEED_JUNK_TEXT) for i in range(12)]
    gm = FakeGmail(msgs)
    pipe = Pipeline(gm, None, dry_run=False)
    db.try_lease("bl2", "otra-copia", 10)
    pipe.lease = ("bl2", "yo")
    res = pipe.process_ids([m.id for m in msgs], alerts=False)
    assert pipe.lease_lost and len(res) == 4                # se detiene al intentar renovar


def test_ey_job_alerts(db):
    from tests.conftest import ey_html
    from app.rules import parse_card_parts
    assert parse_card_parts(["Analista - Sistemas, TI"], None).location is None   # sin falso positivo
    junk = make_msg("ey1", "EYJobAlerts@noreply12.jobs2web.com", "New jobs posted from careers.ey.com", "",
                    ey_html(["Senior en Riesgos de Crédito - Auditoría Financiera", "Abogado Senior Tributario",
                             "Asistente contable-financiero", "Fullstack Developer (Forensics)"]))
    good = make_msg("ey2", "EYJobAlerts@noreply12.jobs2web.com", "New jobs posted from careers.ey.com", "",
                    ey_html(["Senior de Auditoría Interna", "Gerente de Tecnología de la Información"]))
    gm, res = _run(db, [junk, good])
    assert gm.labels["ey1"] == [DELETE] and gm.labels["ey2"] == [REVIEW]
    with db.session_scope() as s:
        o = s.scalar(select(db.Offer).where(db.Offer.title == "Gerente de Tecnología de la Información"))
        assert o.company == "EY" and o.location == "Lima, PE" and o.portal_key == "ey"
        assert o.apply_link.startswith("https://careers.ey.com/ey/job/") and o.score >= 85
        assert s.get(db.PortalRow, "ey").name == "EY Job Alerts"


# Bumeran: el texto plano no trae ningún enlace; solo el HTML los tiene.
BUMERAN_PLAIN = ("Hola, te acercamos estos empleos que encontramos para ti\n" + " \n" * 60 +
                 "Publicado hace 9 días\nJefe de Sistemas\nConsultora Andina SAC\nLima, Lima\nFull-time\nPresencial\n"
                 "Postulación rápida\nPublicado hace 3 días\nCoordinador de Soporte TI\nRetail Norte\nLima\nPostularme\n")
BUMERAN_HTML = """<html><body><p>Hola, te acercamos estos empleos</p>
<table><tr><td>Publicado hace 9 días</td></tr><tr><td>Jefe de Sistemas</td></tr><tr><td>Consultora Andina SAC</td></tr>
<tr><td>Lima, Lima</td></tr><tr><td><a href="https://delivery.bumeran.com/NOF?id=AAA111">Postulación rápida</a></td></tr></table>
<table><tr><td>Publicado hace 3 días</td></tr><tr><td>Coordinador de Soporte TI</td></tr><tr><td>Retail Norte</td></tr>
<tr><td>Lima</td></tr><tr><td><a href="https://delivery.bumeran.com/NOF?id=BBB222">Postularme</a></td></tr></table>
<a href="https://delivery.bumeran.com/NOF?id=ZZZ&fl=preferencias">Preferencias</a></body></html>"""


class BumeranAnalyzer:
    """La IA no devuelve link_ref (no había enlaces): el enlace se recupera por el título."""
    def analyze(self, sender, subject, text):
        assert "[L" in text  # ahora el texto analizado sí trae enlaces (desde el HTML)
        return AIEmailAnalysis(email_type="alerta_ofertas", process_company="", process_position="",
                               process_stage="", offers=[_offer(
            title="Jefe de Sistemas", company="Consultora Andina SAC", sector="Servicios",
            location="Lima, Lima", modality="presencial", experience_years=5, knowledge=["redes"],
            management=["proveedores"], level="jefe", is_technology=True, link_ref="",
            experience_fit=90, technical_fit=85, growth=60, evaluation=["Buena coincidencia."])])


def test_bumeran_links_come_from_html(db):
    msg = make_msg("b1", "no_reply@bumeran.com", "Empleos para ti", BUMERAN_PLAIN, BUMERAN_HTML)
    Pipeline(FakeGmail([msg]), BumeranAnalyzer(), dry_run=False).process_ids(["b1"], alerts=False)
    with db.session_scope() as s:
        o = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Sistemas"))
        assert o.apply_link == "https://delivery.bumeran.com/NOF?id=AAA111"


def test_repair_missing_links_for_saved_offers(db):
    msg = make_msg("b2", "no_reply@bumeran.com", "Empleos para ti", BUMERAN_PLAIN, BUMERAN_HTML)
    with db.session_scope() as s:
        for t in ("Jefe de Sistemas", "Coordinador de Soporte TI", "Puesto que no está en el correo"):
            s.add(db.Offer(fingerprint=t, title=t, email_ids=["b2"], portal_key="bumeran", score=80))
    pipe = Pipeline(FakeGmail([msg]), None, dry_run=False)
    assert pipe.repair_missing_links() is True
    with db.session_scope() as s:
        links = {o.title: o.apply_link for o in s.scalars(select(db.Offer)).all()}
        assert db.kv_get(s, "links_repair_v1")
    assert links["Jefe de Sistemas"].endswith("AAA111")
    assert links["Coordinador de Soporte TI"].endswith("BBB222")
    assert links["Puesto que no está en el correo"] is None
    assert pipe.repair_missing_links() is True  # ya hecho: no vuelve a leer correos


def test_link_for_repeated_title_uses_company():
    from app.text_utils import link_for_title
    text = ("Jefe de Sistemas Consultora Andina SAC Lima Postular https://x.example/a1\n"
            "Jefe de Sistemas Retail Norte Lima Postular https://x.example/b2\n")
    assert link_for_title(text, "Jefe de Sistemas", "Retail Norte") == "https://x.example/b2"
    assert link_for_title(text, "Jefe de Sistemas", "Consultora Andina SAC") == "https://x.example/a1"
    assert link_for_title(text, "Jefe de Sistemas") == "https://x.example/a1"
