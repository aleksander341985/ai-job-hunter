import base64
import json

from fastapi.testclient import TestClient

from app import main
from app.pipeline import Pipeline
from tests.conftest import INDEED_TEXT, FakeGmail, make_msg


def _client(monkeypatch, db, gm):
    monkeypatch.setattr(main.settings, "task_token", "secreto")
    monkeypatch.setattr(main.settings, "pubsub_audience", "")
    monkeypatch.setattr(main.settings, "dashboard_password", "")
    monkeypatch.setattr(main, "_pipeline", lambda: Pipeline(gm, None, dry_run=False))
    return TestClient(main.app)


def test_pubsub_push_requires_auth_and_processes(monkeypatch, db):
    gm = FakeGmail([make_msg("p1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    body = {"message": {"data": base64.b64encode(json.dumps({"emailAddress": "yo@x.com", "historyId": "123"}).encode()).decode()}}
    assert c.post("/pubsub/push", json=body).status_code == 401
    r = c.post("/pubsub/push?token=secreto", json=body)
    assert r.status_code == 200
    r = c.post("/pubsub/push?token=secreto", json=body)  # segunda notificación: usa historyId guardado
    assert r.status_code == 200 and gm.labels["p1"] == ["Pendiente revisión"]


def test_dashboard_pages_render(monkeypatch, db):
    gm = FakeGmail([make_msg("q1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    assert c.post("/tasks/sync", headers={"X-Task-Token": "secreto"}).json()["processed"] == 1
    for url in ["/", "/ofertas", "/ofertas?vista=pendientes", "/ofertas?vista=descartadas", "/ofertas/1",
                "/postulaciones", "/correos", "/configuracion", "/resumen", "/ofertas?preset=Jefe%20de%20Infraestructura%20TI"]:
        assert c.get(url).status_code == 200, url
    assert "Jefe de Infraestructura TI" in c.get("/ofertas?preset=Jefe%20de%20Infraestructura%20TI").text


def test_settings_change_rescores(monkeypatch, db):
    gm = FakeGmail([make_msg("r1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})
    form = {"w_experiencia": 0, "w_tecnica": 0, "w_nivel": 0, "w_remuneracion": 100, "w_modalidad_ubicacion": 0,
            "w_crecimiento": 0, "th_review": 70, "th_alert": 85, "salary_min": 20000, "salary_target": 30000,
            "missing_policy": "redistribute", "modalities": ["hibrido"], "targets": "Jefe de TI", "digest_enabled": "on"}
    assert c.post("/configuracion", data=form, follow_redirects=False).status_code == 303
    with db.session_scope() as s:
        from sqlalchemy import select
        o = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Infraestructura TI"))
        assert o.score < 70  # sueldo S/12-15k frente a un mínimo de S/20k con 100% de peso


def test_connect_gmail_redirects_to_google_with_pkce(monkeypatch, db):
    gm = FakeGmail([])
    c = _client(monkeypatch, db, gm)
    web = {"web": {"client_id": "abc.apps.googleusercontent.com", "client_secret": "x",
                   "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token"}}
    monkeypatch.setattr(main.settings, "google_oauth_client_json", json.dumps(web))
    monkeypatch.setattr(main.settings, "public_url", "https://jobhunter.example.run.app")
    monkeypatch.setattr("app.gmail_client.has_credentials", lambda: False)
    assert "Conectar Gmail" in c.get("/").text
    r = c.get("/oauth/start", follow_redirects=False)
    loc = r.headers["location"]
    assert r.status_code == 303 and loc.startswith("https://accounts.google.com/o/oauth2/auth")
    assert "code_challenge=" in loc and "access_type=offline" in loc and "gmail.modify" in loc
    assert "redirect_uri=https%3A%2F%2Fjobhunter.example.run.app%2Foauth%2Fcallback" in loc
    assert c.get("/oauth/callback?state=otro&code=1", follow_redirects=False).status_code == 400


def test_privacy_page_is_public(monkeypatch, db):
    c = _client(monkeypatch, db, FakeGmail([]))
    monkeypatch.setattr(main.settings, "dashboard_password", "clave")
    r = c.get("/privacidad")
    assert r.status_code == 200 and "Política de privacidad" in r.text and "Uso limitado" in r.text
    assert c.get("/", follow_redirects=False).status_code == 303  # el dashboard sí exige contraseña


def test_expired_gmail_token_asks_to_reconnect(monkeypatch, db):
    from google.auth.exceptions import RefreshError
    from app import gmail_client
    with db.session_scope() as s:
        db.kv_set(s, "gmail_token", {"token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                                     "token_uri": "https://oauth2.googleapis.com/token", "expiry": "2020-01-01T00:00:00Z"})
    def boom(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")
    monkeypatch.setattr("google.oauth2.credentials.Credentials.refresh", boom)
    monkeypatch.setattr(gmail_client.get_settings(), "gmail_token_json", "")
    monkeypatch.setattr(gmail_client.get_settings(), "gmail_token_file", "/nonexistent/token.json")
    import pytest
    with pytest.raises(gmail_client.GmailNotConnected):
        gmail_client.load_credentials()
    assert gmail_client.has_credentials() is False  # el dashboard vuelve a mostrar «Conectar Gmail»


def test_other_host_redirects_to_public_url(monkeypatch, db):
    c = _client(monkeypatch, db, FakeGmail([]))
    monkeypatch.setattr(main.settings, "public_url", "https://ai-job-hunter-abc-uc.a.run.app")
    r = c.get("https://ai-job-hunter-123.us-central1.run.app/oauth/start?x=1", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "https://ai-job-hunter-abc-uc.a.run.app/oauth/start?x=1"
    assert c.get("https://ai-job-hunter-abc-uc.a.run.app/privacidad").status_code == 200
    assert c.get("https://ai-job-hunter-123.us-central1.run.app/healthz").status_code == 200


def test_auto_resume_runs_pending_backfill(monkeypatch, db):
    gm = FakeGmail([make_msg("z1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    _client(monkeypatch, db, gm)
    monkeypatch.setattr("app.gmail_client.has_credentials", lambda: True)
    monkeypatch.setattr(main.settings, "pubsub_topic", "")
    monkeypatch.setattr("time.sleep", lambda s: None)
    main._auto_resume()
    assert gm.labels["z1"] == ["Pendiente revisión"]
    with db.session_scope() as s:
        assert db.kv_get(s, "backfill_done")
    gm.labels.clear()
    main._auto_resume()   # ya terminado: no vuelve a correr
    assert gm.labels == {}


def test_pubsub_does_not_block_while_backfill_runs(monkeypatch, db):
    gm = FakeGmail([make_msg("b1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    body = {"message": {"data": base64.b64encode(json.dumps({"historyId": "9"}).encode()).decode()}}
    import time
    # simula el análisis histórico en curso (el lock no se puede tomar)
    monkeypatch.setattr(main, "_process_lock", type("L", (), {
        "acquire": lambda self, timeout=-1: False, "release": lambda self: None})())
    t0 = time.time()
    r = c.post("/pubsub/push?token=secreto", json=body)
    assert r.status_code == 503 and time.time() - t0 < 5   # responde rápido; Pub/Sub reintentará
    assert c.get("/login").status_code == 200            # el resto de la app sigue respondiendo
    assert c.get("/salud").json() == {"ok": True}


def test_one_time_ai_reanalysis_after_rules_only(monkeypatch, db):
    from tests.test_pipeline import FakeAnalyzer
    gm = FakeGmail([make_msg("r9", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT),
                    make_msg("p9", "noreply@airavirtual.com", "¡Recibimos tu postulación a Jefe de TI en X!", "")])
    c = _client(monkeypatch, db, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})          # 1ª pasada: solo reglas
    with db.session_scope() as s:
        db.kv_set(s, "backfill_done", "ya")
    monkeypatch.setattr(main, "_pipeline", lambda: Pipeline(gm, FakeAnalyzer(), dry_run=False))
    monkeypatch.setattr(main.settings, "ai_enabled", True)
    monkeypatch.setattr(main.settings, "pubsub_topic", "")
    monkeypatch.setattr("app.gmail_client.has_credentials", lambda: True)
    monkeypatch.setattr("time.sleep", lambda s: None)
    main._auto_resume()
    from sqlalchemy import select, func
    with db.session_scope() as s:
        e = s.get(db.Email, "r9")
        assert e.analyzed_with == "ia"
        assert s.scalar(select(func.count()).select_from(db.Application)) == 1   # el proceso no se duplica
        assert s.scalar(select(func.count()).select_from(db.Offer)) == 1          # sin ofertas duplicadas
        assert s.get(db.PortalRow, "indeed").emails_count == 1
    main._auto_resume()   # ya migrado: no repite
    with db.session_scope() as s:
        assert s.get(db.Email, "r9").analyzed_with == "ia"


def test_previously_ignored_ey_email_is_requeued(monkeypatch, db):
    from tests.conftest import ey_html
    with db.session_scope() as s:   # así quedó el correo de EY con la versión anterior
        s.add(db.Email(id="eyold", sender="eyjobalerts@noreply12.jobs2web.com", email_type="no_empleo"))
        s.add(db.Email(id="amigo", sender="amigo@gmail.com", email_type="no_empleo"))
        db.kv_set(s, "backfill_done", "ya")
        db.kv_set(s, "reanalisis_ia_v3", "ya")
    gm = FakeGmail([make_msg("eyold", "EYJobAlerts@noreply12.jobs2web.com", "New jobs posted from careers.ey.com",
                             "", ey_html(["Jefe de Infraestructura TI"]))])
    _client(monkeypatch, db, gm)
    monkeypatch.setattr("app.gmail_client.has_credentials", lambda: True)
    monkeypatch.setattr(main.settings, "pubsub_topic", "")
    monkeypatch.setattr("time.sleep", lambda s: None)
    main._auto_resume()
    assert gm.labels["eyold"] == ["Pendiente revisión"]
    with db.session_scope() as s:
        assert s.get(db.Email, "amigo") is not None          # los correos personales siguen ignorados


def test_cv_flow_button_generate_download_settings(monkeypatch, db):
    import io as _io
    import pypdf
    from app.cv import CVBullet, CVExperience, TailoredCV
    gm = FakeGmail([make_msg("cv1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})
    with db.session_scope() as s:
        from sqlalchemy import select
        oid = s.scalar(select(db.Offer.id).where(db.Offer.title == "Jefe de Infraestructura TI"))
    assert "Generar CV adaptado" in c.get(f"/ofertas/{oid}").text          # botón en el detalle
    assert f"/ofertas/{oid}/cv" in c.get("/ofertas?min_score=0").text       # ícono en la lista
    # Guardar celular y banco de logros
    c.post("/configuracion", data={"w_experiencia": 30, "w_tecnica": 25, "w_nivel": 15, "w_remuneracion": 15,
                                   "w_modalidad_ubicacion": 10, "w_crecimiento": 5, "th_review": 70, "th_alert": 85,
                                   "salary_min": 6000, "salary_target": 13000, "missing_policy": "redistribute",
                                   "modalities": ["hibrido"], "targets": "Jefe de TI", "cv_phone": "+51 900 000 000",
                                   "cv_bank": "Inglés intermedio (B1)"}, follow_redirects=False)
    assert "Inglés intermedio (B1)" in c.get("/configuracion").text

    class FakeTailor:
        def tailor(self, base, offer, description):
            assert offer.title == "Jefe de Infraestructura TI" and "VMware" in description
            assert base["bank"] == [{"id": "B1", "text": "Inglés intermedio (B1)"}]
            return TailoredCV(language="es", headline="Jefe de Infraestructura TI | Continuidad Operativa",
                              summary="Líder de Tecnología con 15 años de experiencia en retail y servicios.",
                              skill_ids=["S15", "S17", "S18"],
                              experiences=[CVExperience(exp_id="E1", bullets=[CVBullet(
                                  text="Consolidé 40 servidores físicos en un clúster Hyper-V de 3 nodos.",
                                  source_ids=["E1.8"])])],
                              additional=[CVBullet(text="Inglés intermedio (B1)", source_ids=["B1"])])
    monkeypatch.setattr(main, "_get_tailor", lambda: FakeTailor())
    monkeypatch.setattr(main.settings, "ai_enabled", True)
    assert c.get(f"/ofertas/{oid}/cv").status_code == 200
    r = c.post(f"/ofertas/{oid}/cv", data={"descripcion": "Requisitos: VMware, ITIL."}, follow_redirects=False)
    assert r.status_code == 303 and "nuevo=" in r.headers["location"]
    page = c.get(r.headers["location"]).text
    assert "Tu CV adaptado está listo" in page
    doc_id = int(r.headers["location"].split("nuevo=")[1])
    pdf = c.get(f"/cv/{doc_id}.pdf?descargar=1")
    assert pdf.headers["content-type"] == "application/pdf"
    assert "CV_Maria_Rios_jefe_de_infraestructura_ti_financiera_andina.pdf" in pdf.headers["content-disposition"]
    reader = pypdf.PdfReader(_io.BytesIO(pdf.content))
    text = "\n".join(p.extract_text() for p in reader.pages)
    assert len(reader.pages) <= 2 and "+51 900 000 000" in text and "clúster Hyper-V de 3 nodos" in text
    assert "Inglés intermedio (B1)" in text
    assert c.post(f"/cv/{doc_id}/borrar", follow_redirects=False).status_code == 303
    assert c.get(f"/cv/{doc_id}.pdf").status_code == 404


def test_pending_work_advances_in_chunks_inside_requests(monkeypatch, db):
    """Con cobro por uso, el trabajo pendiente avanza por tramos dentro de cada solicitud."""
    import time as _t
    msgs = [make_msg(f"pw{i}", "donotreply@jobalert.indeed.com", f"Alerta {i}", INDEED_TEXT) for i in range(6)]
    gm = FakeGmail(msgs)
    c = _client(monkeypatch, db, gm)
    clock = {"t": 1000.0}
    monkeypatch.setattr(_t, "monotonic", lambda: clock["t"])
    real = Pipeline.process_message_id

    def slow(self, mid, alerts=False):
        clock["t"] += 25          # cada correo "tarda" 25 s
        return real(self, mid, alerts)
    monkeypatch.setattr(Pipeline, "process_message_id", slow)
    assert main._pending_work(budget_s=60) == 3                     # primer tramo: 3 correos
    with db.session_scope() as s:
        assert db.kv_get(s, "backfill_done") is None                # sigue pendiente
        assert db.kv_get(s, "backfill_lease") is None               # el candado se liberó
    assert main._pending_work(budget_s=600) == 3                    # segundo tramo: termina
    with db.session_scope() as s:
        assert db.kv_get(s, "backfill_done")
    assert main._pending_work(budget_s=60) == 0                     # nada más que hacer
    assert len(gm.labels) == 6


def test_pending_view_respects_chosen_minimum_score(monkeypatch, db):
    """«Pendientes» parte del umbral (70), pero si eliges ≥ 50 o «Cualquier puntaje» se respeta tu elección."""
    gm = FakeGmail([make_msg("m1", "donotreply@jobalert.indeed.com", "Alerta", INDEED_TEXT)])
    c = _client(monkeypatch, db, gm)
    c.post("/tasks/sync", headers={"X-Task-Token": "secreto"})
    with db.session_scope() as s:
        from sqlalchemy import select
        o = s.scalar(select(db.Offer).where(db.Offer.title == "Jefe de Infraestructura TI"))
        o.score = 60
        row = f'href="/ofertas/{o.id}"'
    default = c.get("/ofertas?vista=pendientes").text
    assert row not in default and '<option value="70" selected' in default
    for v in ("50", "0"):
        page = c.get(f"/ofertas?vista=pendientes&min_score={v}&tech=0").text
        assert row in page and f'<option value="{v}" selected' in page, v
    assert row not in c.get("/ofertas?vista=pendientes&min_score=0&tech=0&status=guardada").text


def test_offers_page_repairs_links_and_offers_search_fallback(monkeypatch, db):
    from tests.test_pipeline import BUMERAN_HTML, BUMERAN_PLAIN
    gm = FakeGmail([make_msg("b9", "no_reply@bumeran.com", "Empleos para ti", BUMERAN_PLAIN, BUMERAN_HTML)])
    c = _client(monkeypatch, db, gm)
    monkeypatch.setattr("app.gmail_client.has_credentials", lambda: True)
    monkeypatch.setattr(main, "_links_repaired", False)
    with db.session_scope() as s:
        s.add(db.Offer(fingerprint="a", title="Jefe de Sistemas", company="Consultora Andina SAC",
                       email_ids=["b9"], portal_key="bumeran", score=88))
        s.add(db.Offer(fingerprint="b", title="Gerente de Innovación", company="Empresa confidencial",
                       email_ids=["borrado"], portal_key="bumeran", score=87))
    html = c.get("/ofertas?tech=0").text  # al abrir la página se recuperan los enlaces
    assert 'href="https://delivery.bumeran.com/NOF?id=AAA111"' in html
    assert "google.com/search?q=%22Gerente+de+Innovaci%C3%B3n%22+site%3Abumeran.com.pe" in html
    assert "confidencial" not in html.split("google.com/search?q=")[1].split('"')[0]
