import datetime as dt
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AI_ENABLED", "false")
# Las pruebas usan siempre los archivos de ejemplo (candidata ficticia), nunca datos personales.
os.environ["PROFILE_PATH"] = str(ROOT / "config" / "profile.example.yaml")
os.environ["CV_BASE_PATH"] = str(ROOT / "config" / "cv_base.example.yaml")

from app.gmail_client import GmailMessage  # noqa: E402

INDEED_TEXT = """Alerta de empleo de Indeed
13 puestos disponibles de gerente de ti en Lima, Lima

Ve los resultados coincidentes en Indeed: https://pe.indeed.com/jobs?q=jefe+de+tecnologia

Jefe de Infraestructura TI
Financiera Andina - San Isidro, Lima
S/.12,000 a S/.15,000 por mes
Postulación vía Indeed
Administración de Windows Server, VMware y redes. Gestión de proveedores y presupuesto. ITIL.
hace 2 días
https://pe.indeed.com/rc/clk/dl?jk=aaa111&from=ja

Jefe/a de Eventos y Protocolo
Universidad XYZ - Barranco, Lima
Postulación vía Indeed
Elaborar el plan anual de eventos institucionales.
hace 1 día
https://pe.indeed.com/rc/clk/dl?jk=bbb222&from=ja

INSPECTOR DE SOLDADURA
Zgroup S.A.C. - Callao, Callao
S/.1,900 a S/.2,900 por mes
Postulación vía Indeed
Conocimientos sólidos de procesos de soldadura.
hace 2 días
https://pe.indeed.com/rc/clk/dl?jk=ccc333&from=ja

Cancelar suscripción a esta alerta de empleo: https://subscriptions.indeed.com/alerts/cancel?token=x
"""

INDEED_JUNK_TEXT = """Alerta de empleo de Indeed
INSPECTOR DE SOLDADURA
Zgroup S.A.C. - Callao, Callao
S/.1,900 a S/.2,900 por mes
https://pe.indeed.com/rc/clk/dl?jk=ccc333&from=ja

AUXILIAR DE ALMACEN
INDUSTRIAL BETA S.A - Ate, Lima
S/.1,230 a S/.1,400 por mes
https://pe.indeed.com/rc/clk/dl?jk=ddd444&from=ja
"""

LINKEDIN_TEXT = """Tu alerta de empleo para Jefe(a) de Tecnología (TI) en Lima
IT Operations Manager
Banco del Sur
Lima, Perú (híbrido)

Esta empresa busca personal activamente
Ver anuncio de empleo: https://www.linkedin.com/comm/jobs/view/4489585171/?trackingId=x

---------------------------------------------------------

Technical Lead (React Native y Java)
Stefanini Group
Surquillo

Ver anuncio de empleo: https://www.linkedin.com/comm/jobs/view/4489585999/?trackingId=y

Darse de baja: https://www.linkedin.com/job-alert-email-unsubscribe?x=1
"""

GETONBRD_TEXT = """Hey María!

Creemos que estos empleos hacen buen match contigo 😏
Más empleos para ti
- Chief Product & Technology Officer (Cpto) — Niuro
  https://www.getonbrd.com/empleos/innovacion-agilidad/chief-product-technology-officer-cpto-niuro-remote?utm_content=x&utm_medium=email_interesting_jobs&utm_source=gob
- Jefe de Infraestructura TI — Andes Cloud
  https://www.getonbrd.com/empleos/sysadmin-devops-qa/jefe-de-infraestructura-ti-andes-cloud-lima?utm_medium=email_interesting_jobs
Ver más empleos: https://www.getonbrd.com/misempleos?utm_content=MoreJobs&utm_medium=email_interesting_jobs&utm_source=gob

--
Dejar de recibir estos correos
https://www.getonbrd.com/webpros/XYZ/unsubscribe"""

GETONBRD_HTML = """<div class="gb-results-list"><div class="job"><table><tr><td><a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fempleos%2Finnovacion-agilidad%2Fchief-product-technology-officer-cpto-niuro-remote/1/x"><img alt="Niuro" src="https://x/logo.png"></a></td>
<td><a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fempleos%2Finnovacion-agilidad%2Fchief-product-technology-officer-cpto-niuro-remote/2/x"><strong>Chief Product &amp; Technology Officer (Cpto)</strong>
<span>Expert | Full time</span><br><span><strong>Niuro</strong></span></a></td></tr></table>
<a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fempleos%2Finnovacion-agilidad%2Fchief-product-technology-officer-cpto-niuro-remote/3/x">Postular</a></div></div>
<a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fmisempleos/1/x">Ver más empleos</a>
<a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fperks-for-professionals%2F65/1/x"><div>65% de descuento en los cursos de Open English</div></a>
<a href="https://t.awstrack.me/L0/https:%2F%2Fwww.getonbrd.com%2Fquizzes%2Fadaptability/1/x">¡Toma este test!</a>"""

COMPUTRABAJO_HTML = """<html><body>
<a href="https://go.computrabajo.com/go/app/o_detail?url=https%3A%2F%2Fpe.computrabajo.com%2Fofertas-de-trabajo%2Foferta-de-trabajo-de-jefe-de-sistemas%26oi%3D9DC10F7CBDA3CC6361373E686DCF3405">
 <table><tr><td>Vacante con alta revisión de CVs</td></tr><tr><td>Jefe de Sistemas</td></tr><tr><td>Grupo Retail SAC</td></tr>
 <tr><td>Miraflores, Lima</td></tr><tr><td>S/. 10.000,00 (Mensual)</td></tr><tr><td>Hoy</td></tr></table></a>
<a href="https://go.computrabajo.com/go/app/o_detail?url=https%3A%2F%2Fpe.computrabajo.com%2Fofertas-de-trabajo%2Foferta-de-trabajo-de-maitre%26oi%3D11110F7CBDA3CC6361373E686DCF3405">
 <table><tr><td>Jefe de servicio / Maitre para Restaurante</td></tr><tr><td>Importante empresa del sector</td></tr><tr><td>Miraflores, Lima</td></tr><tr><td>Hace 2 días</td></tr></table></a>
<a href="https://go.computrabajo.com/go/u?unsubscribe=1">Cancelar la suscripción</a>
</body></html>"""


def make_msg(mid, sender, subject, text="", html="", name="", date=None):
    return GmailMessage(id=mid, thread_id=mid, sender=sender, sender_name=name, subject=subject,
                        date=date or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0), label_ids=["INBOX"], text=text, html=html)


class FakeGmail:
    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}
        self.labels: dict[str, list[str]] = {}
        self.sent: list[tuple[str, str]] = []

    def profile(self):
        return {"emailAddress": "yo@example.com", "historyId": "100"}

    def get_message(self, mid):
        return self.messages[mid]

    def list_message_ids(self, query, max_results=5000):
        return list(self.messages)

    def modify_labels(self, mid, add=(), remove=()):
        self.labels[mid] = list(add)

    def send_html(self, to, subject, html, text=""):
        self.sent.append((to, subject))

    def history_message_ids(self, start):
        return list(self.messages), "200"


@pytest.fixture()
def db(tmp_path):
    from app import db as dbmod
    from app.portals import set_custom_portals
    set_custom_portals([])  # las bolsas agregadas por el usuario viven en la base de datos de cada prueba
    pg = os.getenv("TEST_DATABASE_URL")  # p. ej. postgresql://… para probar contra PostgreSQL/Neon
    if pg:
        from sqlalchemy import create_engine
        from app.config import normalize_db_url
        eng = create_engine(normalize_db_url(pg))
        dbmod.Base.metadata.drop_all(eng)
        eng.dispose()
        dbmod.init_db(normalize_db_url(pg))
    else:
        dbmod.init_db(f"sqlite:///{tmp_path / 'test.db'}")
    yield dbmod


def ey_html(titles):
    items = "".join(
        f'<span class="agentjoblink_bullet"></span> <a class="agentjoblink" '
        f'href="https://careers.ey.com/ey/job/Lima-x-15073/14{i}/?from=email&locale=en_US">{t} - Lima, PE, 15073</a><br/>'
        for i, t in enumerate(titles))
    return ("You are receiving this email because you joined the EY Talent Community. "
            '<b>Your Job Agent (Consultor Senior de TI, Lima PE) matched the following jobs at '
            '<a class="agentsitelink" href="https://careers.ey.com/?from=email">careers.ey.com</a>.</b>'
            + items +
            '<a class="agentunsubscribelink" href="https://careers.ey.com/unsubscribe/?from=email">Unsubscribe</a>')
