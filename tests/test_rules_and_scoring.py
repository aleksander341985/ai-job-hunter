import pytest

from app import rules
from app.config import load_profile
from app.scoring import compute_score, location_score, salary_score
from tests.conftest import COMPUTRABAJO_HTML, INDEED_TEXT, LINKEDIN_TEXT

TARGETS = load_profile()["target_titles"]


@pytest.mark.parametrize("title,attractive", [
    ("Jefe de Infraestructura TI", True),
    ("IT Operations Manager", True),
    ("Gerente de TI", True),
    ("Coordinador de Soporte Técnico", True),
    ("Jefe de sistemas de la información ( TI)", True),
    ("Gerente de Operaciones y Transformación Digital", True),
    ("Supervisor de Mesa de Ayuda", True),
    ("Director IT Finance", True),
    ("Encargado / Jefe / Administrador/ Modulo/ Tienda Tecnología/ Real Plaza Salaverry", False),
    ("Jefe/a de Eventos y Protocolo", False),
    ("INSPECTOR DE SOLDADURA", False),
    ("COORDINADOR DE ALMACEN / CD ATLANTIS", False),
    ("Technical Lead (React Native y Java)", False),
    ("Analista de Planeamiento y Control de Gestión", False),
])
def test_title_relevance(title, attractive):
    v = rules.title_relevance(title, TARGETS)
    assert (v.score >= 70) is attractive, (title, v)


def test_classify_process_vs_alert():
    assert rules.classify_email_type("¡Gracias por postularte a Deloitte Spanish Latin America!", "") == "proceso_seleccion"
    assert rules.classify_email_type("Preguntas sobre la vacante JEFE DE PROYECTO - TIC", "") == "proceso_seleccion"
    assert rules.classify_email_type("AUNA - Felicitaciones! Avanzaste a la siguiente etapa para: Jefe de Proyectos", "") == "proceso_seleccion"
    assert rules.classify_email_type("María, solicita ya el empleo de Coordinador de TI en PARISCORP", "") == "alerta_ofertas"
    assert rules.classify_email_type("Jefe de Proyectos en Falabella Retail Perú. 12 empleos gerente de ti más", "") == "alerta_ofertas"


def test_process_position():
    pos, co = rules.process_position("¡Recibimos tu postulación a Jefe de Infraestructura IT en Falabella Perú!", "")
    assert pos == "Jefe de Infraestructura IT" and co == "Falabella Perú"


def test_salary_parsing():
    s = rules.parse_salary("S/.1,900 a S/.2,900 por mes")
    assert (s.min, s.max, s.currency, s.period) == (1900, 2900, "PEN", "mensual")
    s = rules.parse_salary("S/. 10.000,00 (Mensual)")
    assert s.min == 10000
    s = rules.parse_salary("$80,000 - $95,000 a year")
    assert s.currency == "USD" and s.period == "anual"
    assert round(s.monthly_pen(3.75)) == round(87500 * 3.75 / 12)


def test_extract_indeed_text():
    offers = rules.extract_from_text(INDEED_TEXT, "indeed")
    titles = [o.title for o in offers]
    assert titles == ["Jefe de Infraestructura TI", "Jefe/a de Eventos y Protocolo", "INSPECTOR DE SOLDADURA"]
    assert offers[0].company == "Financiera Andina" and "San Isidro" in offers[0].location
    assert offers[0].salary_text and offers[0].link.startswith("https://pe.indeed.com/rc/clk")


def test_extract_linkedin_text():
    offers = rules.extract_from_text(LINKEDIN_TEXT, "linkedin")
    assert [o.title for o in offers] == ["IT Operations Manager", "Technical Lead (React Native y Java)"]
    assert offers[0].company == "Banco del Sur"


def test_extract_computrabajo_html():
    offers = rules.extract_from_html(COMPUTRABAJO_HTML, "computrabajo")
    assert [o.title for o in offers] == ["Jefe de Sistemas", "Jefe de servicio / Maitre para Restaurante"]
    assert offers[0].company == "Grupo Retail SAC" and offers[0].salary_text


def test_salary_and_location_scores():
    prefs = load_profile()["preferences"]
    assert salary_score(rules.Salary(13000, 15000, "PEN", "mensual"), prefs) == 100
    assert salary_score(rules.Salary(1500, None, "PEN", "mensual"), prefs) < 20
    assert salary_score(rules.Salary(6000, None, "PEN", "mensual"), prefs) == 60  # tu mínimo
    assert salary_score(None, prefs) is None
    assert location_score("San Isidro, Lima", "hibrido", prefs) == 100
    assert location_score("Remote, US", "remoto", prefs) == 55
    assert location_score(None, "no_especificada", prefs) is None


def test_missing_salary_is_redistributed_not_penalized():
    profile = load_profile()
    sub = {"experiencia": 95, "tecnica": 90, "nivel": 100, "remuneracion": None, "modalidad_ubicacion": 100, "crecimiento": 70}
    r = compute_score(sub, profile)
    assert r.total >= 90 and r.category == "excelente"
    assert r.effective_weights["remuneracion"] == 0
    assert abs(sum(r.effective_weights.values()) - 100) < 0.5
    neutral = compute_score(sub, {**profile, "preferences": {**profile["preferences"], "missing_data_policy": "neutral"}})
    assert neutral.total < r.total


def test_weights_are_configurable():
    profile = load_profile()
    sub = {"experiencia": 100, "tecnica": 0, "nivel": 100, "remuneracion": None, "modalidad_ubicacion": 100, "crecimiento": 100}
    base = compute_score(sub, profile).total
    heavy_tech = compute_score(sub, {**profile, "weights": {**profile["weights"], "tecnica": 80}}).total
    assert heavy_tech < base


def test_gmail_parse_message_multipart():
    import base64
    from app.gmail_client import GmailClient
    enc = lambda s: base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")
    raw = {"id": "abc", "threadId": "t1", "internalDate": "1794718671000", "labelIds": ["INBOX"], "snippet": "x",
           "payload": {"mimeType": "multipart/alternative", "headers": [
               {"name": "From", "value": "Indeed <donotreply@jobalert.indeed.com>"},
               {"name": "Subject", "value": "Jefe de TI en Banco. 3 empleos más"}],
               "parts": [{"mimeType": "text/plain", "body": {"data": enc("Jefe de TI ñ")}},
                         {"mimeType": "text/html", "body": {"data": enc("<b>Jefe de TI</b>")}}]}}
    m = GmailClient.parse_message(raw)
    assert m.sender == "donotreply@jobalert.indeed.com" and m.sender_name == "Indeed"
    assert m.text == "Jefe de TI ñ" and m.html == "<b>Jefe de TI</b>" and m.date.year == 2026


def test_portal_query_and_detection():
    from app.portals import detect_known_portal, gmail_query_for_portals
    assert detect_known_portal("noreply@airavirtual.com").key == "aira"
    assert detect_known_portal("system@successfactors.eu").key == "deloitte"
    assert detect_known_portal("no-reply@joinus.gilat.com").key == "joinus"
    assert detect_known_portal("amigo@gmail.com") is None
    q = gmail_query_for_portals(days=60)
    assert q.startswith("newer_than:60d (") and "from:computrabajo.com" in q


def test_neon_url_normalization():
    from app.config import normalize_db_url
    u = normalize_db_url("psql 'postgresql://u:p@ep-x.sa-east-1.aws.neon.tech/neondb?sslmode=require'")
    assert u == "postgresql+psycopg://u:p@ep-x.sa-east-1.aws.neon.tech/neondb?sslmode=require"
