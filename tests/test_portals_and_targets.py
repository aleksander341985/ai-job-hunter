"""Bolsas de trabajo y puestos objetivo que el usuario agrega desde Configuración."""
from fastapi.testclient import TestClient

from app import main, rules
from app.pipeline import Pipeline
from app.portals import detect_known_portal, gmail_query_for_portals, normalize_domain
from tests.conftest import GETONBRD_HTML, GETONBRD_TEXT, FakeGmail, make_msg


def _client(monkeypatch, gm):
    monkeypatch.setattr(main.settings, "task_token", "secreto")
    monkeypatch.setattr(main.settings, "dashboard_password", "")
    monkeypatch.setattr(main, "_pipeline", lambda: Pipeline(gm, None, dry_run=False))
    return TestClient(main.app)


def test_getonbrd_is_a_known_portal():
    assert detect_known_portal("no-reply@getonbrd.com").name == "Get on Board"
    assert "from:getonbrd.com" in gmail_query_for_portals(days=60)


def test_getonbrd_alert_extracts_offers_from_text_not_html():
    offers = rules.extract_offers("getonbrd", "Un nuevo empleo te encontró", GETONBRD_TEXT, GETONBRD_HTML)
    assert [(o.title, o.company) for o in offers] == [
        ("Chief Product & Technology Officer (Cpto)", "Niuro"), ("Jefe de Infraestructura TI", "Andes Cloud")]
    assert offers[0].link.startswith("https://www.getonbrd.com/empleos/")
    assert rules.detect_level("Chief Product & Technology Officer (Cpto)") == "director"


def test_getonbrd_email_is_processed_and_labeled(monkeypatch, db):
    gm = FakeGmail([make_msg("g1", "no-reply@getonbrd.com", "Un nuevo empleo te encontró", GETONBRD_TEXT,
                             GETONBRD_HTML, name="Get on Board")])
    c = _client(monkeypatch, gm)
    assert c.post("/tasks/sync", headers={"X-Task-Token": "secreto"}).json()["processed"] == 1
    assert gm.labels["g1"] == ["Pendiente revisión"]
    with db.session_scope() as s:
        assert s.get(db.Email, "g1").portal_name == "Get on Board"


def test_normalize_domain_accepts_web_or_sender():
    assert normalize_domain("https://www.getonbrd.com/empleos?x=1") == "getonbrd.com"
    assert normalize_domain("No-Reply@GetOnBrd.com") == "getonbrd.com"
    assert normalize_domain("hola mundo") is None


def test_user_target_outside_it_counts_but_builtin_guard_stays():
    v = rules.title_relevance("Jefe de Logística y Almacén", ["Jefe de Logística"])
    assert v.target_match == "Jefe de Logística" and v.score >= 90
    assert rules.title_relevance("Jefe de Logística y Almacén", ["Jefe de TI"]).score < 50
    # «Jefe de tienda tecnología» sigue sin coincidir con «Jefe de TI».
    assert rules.title_relevance("Jefe de Tienda Tecnología", ["Jefe de TI"]).target_match is None
    assert rules.mentions_target("Nueva vacante: JEFE DE LOGÍSTICA en Lima", ["Jefe de Logística"])


def test_add_and_remove_target_title_rescores_offers(monkeypatch, db):
    text = """Jefe de Logística
Distribuidora Ejemplo - San Isidro, Lima
S/. 9,000 a S/. 10,000 por mes
https://pe.indeed.com/rc/clk?jk=abc123
"""
    gm = FakeGmail([make_msg("t1", "donotreply@jobalert.indeed.com", "Alerta", text)])
    c = _client(monkeypatch, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})
    from sqlalchemy import select

    def offer():
        with db.session_scope() as s:
            o = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Logística"))
            return o.score, o.target_match
    before, _ = offer()
    assert before <= 45                                  # fuera de TI: puntaje limitado
    r = c.post("/configuracion/puestos", data={"title": "  Jefe de   Logística "}, follow_redirects=False)
    assert r.status_code == 303 and "msg=puesto" in r.headers["location"]
    score, match = offer()
    assert match == "Jefe de Logística" and score >= 70  # ahora es un puesto que tú buscas
    dup = c.post("/configuracion/puestos", data={"title": "jefe de logística"}, follow_redirects=False)
    assert "puesto_existe" in dup.headers["location"]
    page = c.get("/configuracion").text
    assert "Jefe de Logística" in page and "Agregar puesto" in page
    c.post("/configuracion/puestos/borrar", data={"title": "Jefe de Logística"})
    assert offer() == (before, None)


def test_add_custom_portal_searches_history_and_can_be_removed(monkeypatch, db):
    text = "- Jefe de Infraestructura TI — Banco Ejemplo\n  https://redlaboral.example.pe/oferta/1\n"
    gm = FakeGmail([make_msg("c1", "alertas@redlaboral.example.pe", "Tus avisos de hoy", text)])
    with db.session_scope() as s:
        db.kv_set(s, "reanalisis_ia_v3", "ya")
    c = _client(monkeypatch, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})   # todavía no es una bolsa conocida
    assert "c1" not in gm.labels
    with db.session_scope() as s:
        assert s.get(db.Email, "c1").email_type == "no_empleo"

    bad = c.post("/configuracion/portales", data={"name": "X", "domain": "no es un dominio"}, follow_redirects=False)
    assert "portal_invalido" in bad.headers["location"]
    dup = c.post("/configuracion/portales", data={"domain": "https://www.getonbrd.com"}, follow_redirects=False)
    assert "portal_existe" in dup.headers["location"]

    r = c.post("/configuracion/portales", data={"name": "Red Laboral", "domain": "https://www.redlaboral.example.pe/"},
               follow_redirects=False)
    assert r.status_code == 303 and "msg=portal" in r.headers["location"]
    assert gm.labels["c1"] == ["Pendiente revisión"]            # el correo anterior se analizó al agregarla
    assert "from:redlaboral.example.pe" in gmail_query_for_portals(days=60)
    page = c.get("/configuracion").text
    assert "Red Laboral" in page and "redlaboral.example.pe" in page

    with db.session_scope() as s:
        key = db.kv_get(s, "custom_portals")[0]["key"]
    c.post("/configuracion/portales/borrar", data={"key": key})
    with db.session_scope() as s:
        assert db.kv_get(s, "custom_portals") == []
