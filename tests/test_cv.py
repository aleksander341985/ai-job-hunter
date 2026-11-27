import io
import json
import types

import anthropic
import httpx2 as httpx
import pytest

from app.cv import (CVBullet, CVExperience, CVTailor, TailoredCV, build_cv_content, load_cv_base, make_pdf,
                    pdf_filename)

pypdf = pytest.importorskip("pypdf")


def _offer(**kw):
    base = dict(id=1, title="Jefe de Infraestructura TI", company="Banco Andino", location="Lima",
                knowledge=["SAP", "VMware", "Windows Server"], management=["ITIL", "PMP"],
                responsibilities=["Gestionar el data center"], summary="")
    base.update(kw)
    return types.SimpleNamespace(**base)


def _pdf_text(pdf: bytes) -> tuple[str, int]:
    r = pypdf.PdfReader(io.BytesIO(pdf))
    return "\n".join(p.extract_text() for p in r.pages), len(r.pages)


def test_invented_facts_are_rejected():
    base = load_cv_base({"bank": "Inglés intermedio (B1)"})
    ai = TailoredCV(
        language="es",
        headline="Jefe de Infraestructura TI | ITSM | Continuidad Operativa",
        summary="Líder con certificación PMP y más de 20 años en SAP.",          # inventado → original
        skill_ids=["S15", "S18", "S99", "S17", "S15"],
        experiences=[CVExperience(exp_id="E1", bullets=[
            CVBullet(text="Implanté Jira Service Management (ITSM): -30% en tiempo medio de atención y 92% de cumplimiento de SLA.",
                     source_ids=["E1.7"]),                                     # válida
            CVBullet(text="Implementé SAP S/4HANA para todas las áreas.", source_ids=["E1.3"]),   # SAP no está en el CV
            CVBullet(text="Reduje costos de infraestructura en 60%.", source_ids=["E1.6"]),       # cifra inventada
            CVBullet(text="Administré firewalls Cisco.", source_ids=["E3.1"]),                    # fuente de otra experiencia
        ])],
        additional=[CVBullet(text="Inglés intermedio (B1)", source_ids=["B1"]),
                    CVBullet(text="Inglés avanzado (C1)", source_ids=["X"])],
    )
    c = build_cv_content(base, ai, offer=_offer(), description="Requisitos: SAP, AWS, PMP, ITIL.")
    e1 = c["experiences"][0]["bullets"]
    assert e1[0].startswith("Implanté Jira Service Management")
    assert not any("SAP" in b or "60%" in b for b in e1)
    assert "Administré firewalls Cisco." not in e1
    assert base["experience"][0]["bullets"][2]["es"] in e1      # se usó el texto original de E1.3
    assert base["experience"][0]["bullets"][5]["es"] in e1      # y el original de E1.6
    assert "PMP" not in c["summary"] and c["summary"] == base["summary"]["es"]
    assert c["headline"].startswith("Jefe de Infraestructura TI")
    assert c["skills"][:2] == ["Infraestructura y redes", "Disaster Recovery"]
    assert c["additional"] == ["Inglés intermedio (B1)"]
    assert len(c["experiences"]) == 4 and all(x["bullets"] for x in c["experiences"])
    assert c["experiences"][0]["dates"] == "Ene 2021 – Oct 2026"          # las fechas vienen del CV base
    assert len(c["warnings"]) >= 4


def test_pdf_two_pages_with_contact_and_english():
    base = load_cv_base({"phone": "+51 900 000 000"})
    for lang, label in (("es", "EXPERIENCIA PROFESIONAL"), ("en", "PROFESSIONAL EXPERIENCE")):
        c = build_cv_content(base, None, language=lang)
        text, pages = _pdf_text(make_pdf(c))
        assert pages <= 2 and label in text
        assert "+51 900 000 000" in text and "maria.rios@example.com" in text
    assert "IT Systems Manager" in text and "Jan 2021" in text


def test_long_content_is_trimmed_to_two_pages():
    base = load_cv_base()
    c = build_cv_content(base, None, language="es")
    c["experiences"][0]["bullets"] = c["experiences"][0]["bullets"] * 4     # forzar exceso
    _, pages = _pdf_text(make_pdf(c))
    assert pages <= 2


def test_filename():
    assert pdf_filename(_offer(title="Jefe de Infraestructura TI", company="Banco Andino S.A.")) == \
        "CV_Maria_Rios_jefe_de_infraestructura_ti_banco_andino_s_a.pdf"


def test_tailor_request_shape_and_fallback():
    calls = []
    good = TailoredCV(language="en", headline="IT Systems Manager", summary="Technology leader.",
                      skill_ids=["S1"], experiences=[], additional=[])

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        if "format" in body.get("output_config", {}):
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": "Schema is too complex."}})
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
                                         "content": [{"type": "text", "text": good.model_dump_json()}],
                                         "stop_reason": "end_turn", "stop_sequence": None,
                                         "usage": {"input_tokens": 1, "output_tokens": 1}})

    t = CVTailor(client=anthropic.Anthropic(api_key="x", max_retries=0,
                                            http_client=httpx.Client(transport=httpx.MockTransport(handler))))
    res = t.tailor(load_cv_base(), _offer(), "IT Manager position. Requirements: ITIL.")
    assert res.language == "en" and len(calls) == 2 and t.use_structured is False
    first = calls[0]
    assert first["model"] == "claude-sonnet-5-5" and first["output_config"]["effort"] == "medium"
    assert first["fallbacks"] == "default"                       # Sonnet sí usa el respaldo del servidor
    assert "anyOf" not in json.dumps(first["output_config"]["format"]["schema"])
    assert "E1.7" in first["system"][0]["text"]                     # el CV base va en el prompt (con caché)
    assert "IT Manager position" in first["messages"][0]["content"]
