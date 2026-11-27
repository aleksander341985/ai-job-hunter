"""Prueba el analizador contra una API de Anthropic simulada a nivel HTTP (SDK real)."""
import json

import anthropic
import httpx2 as httpx

from app.ai_analyzer import AIAnalyzer, offer_to_dict
from app.config import load_profile

ANALYSIS = {
    "email_type": "alerta_ofertas", "process_company": "", "process_position": "", "process_stage": "",
    "offers": [{
        "title": "Jefe de TI", "company": "", "sector": "", "location": "Lima", "modality": "hibrido",
        "salary_min": 0, "salary_max": 0, "salary_currency": "NINGUNA", "salary_period": "NINGUNO",
        "experience_years": 0, "knowledge": ["ITIL"], "management": [], "responsibilities": [],
        "level": "jefe", "is_technology": True, "link_ref": "L1", "experience_fit": 95, "technical_fit": 90,
        "growth": 70, "evaluation": ["Muy alineado"], "summary": "",
    }],
}


def _msg(text):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 10}}


def _analyzer(handler):
    a = AIAnalyzer(load_profile())
    a.client = anthropic.Anthropic(api_key="test", max_retries=0,
                                   http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return a


def test_structured_request_and_parse():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        seen["beta"] = req.headers.get("anthropic-beta", "")
        return httpx.Response(200, json=_msg(json.dumps(ANALYSIS)))

    res = _analyzer(handler).analyze("x@indeed.com", "Alerta", "Jefe de TI [L1]")
    body = seen["body"]
    # Modo mixto: los correos se analizan con Haiku 5.5, que no admite el parámetro de respaldo.
    assert body["model"] == "claude-haiku-5-5" and "fallbacks" not in body
    assert body["output_config"]["effort"] == "low" and body["output_config"]["format"]["type"] == "json_schema"
    assert "anyOf" not in json.dumps(body["output_config"]["format"]["schema"])
    assert "server-side-fallback" not in seen["beta"]
    d = offer_to_dict(res.offers[0])
    assert d["company"] is None and d["salary_min"] is None and d["salary_currency"] is None and d["link_ref"] == "L1"


def test_grammar_timeout_falls_back_to_json_mode():
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        if "format" in body.get("output_config", {}):
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": "Grammar compilation timed out"}})
        return httpx.Response(200, json=_msg("Aquí está:\n```json\n" + json.dumps(ANALYSIS) + "\n```"))

    a = _analyzer(handler)
    res = a.analyze("x@indeed.com", "Alerta", "Jefe de TI [L1]")
    assert res is not None and res.offers[0].title == "Jefe de TI"
    assert a.use_structured is False and len(calls) == 2
    a.analyze("x@indeed.com", "Alerta 2", "Jefe de TI")   # siguientes correos: directo a modo JSON
    assert len(calls) == 3 and "format" not in calls[2]["output_config"]
