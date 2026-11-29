"""Análisis inteligente de correos de empleo con Claude (salida estructurada)."""
from __future__ import annotations

import json
import logging
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from .config import fallback_kwargs, get_settings

log = logging.getLogger(__name__)


# Esquema SIMPLE a propósito: todos los campos son obligatorios y no anulables ("" / 0 = sin dato).
# Los campos opcionales/anulables multiplican el costo de compilar la gramática de salida estructurada
# (error "Grammar compilation timed out").
class AIOffer(BaseModel):
    title: str = Field(description="Título exacto del puesto")
    company: str = Field(description="Empresa contratante; cadena vacía si no figura")
    sector: str = Field(description="Sector de la empresa si se puede inferir; vacío si no")
    location: str = Field(description="Ubicación; vacío si no figura")
    modality: Literal["presencial", "hibrido", "remoto", "no_especificada"]
    salary_min: float = Field(description="Sueldo mínimo publicado; 0 si no se publica")
    salary_max: float = Field(description="Sueldo máximo publicado; 0 si no se publica")
    salary_currency: Literal["PEN", "USD", "NINGUNA"]
    salary_period: Literal["mensual", "anual", "hora", "NINGUNO"]
    experience_years: float = Field(description="Años de experiencia pedidos; 0 si no se indican")
    knowledge: list[str] = Field(description="Conocimientos técnicos pedidos")
    management: list[str] = Field(description="Competencias de gestión pedidas (ITIL, presupuestos…)")
    responsibilities: list[str] = Field(description="Responsabilidades principales (máx. 5)")
    level: Literal["director", "gerente", "jefe", "coordinador", "especialista", "analista", "asistente", "no_especificado"]
    is_technology: bool = Field(description="true si el puesto es del área de Tecnología/TI/Sistemas")
    link_ref: str = Field(description="Marcador del enlace para postular, p. ej. 'L3'; vacío si no hay")
    experience_fit: int = Field(description="0-100: encaje de la experiencia del candidato")
    technical_fit: int = Field(description="0-100: encaje técnico")
    growth: int = Field(description="0-100: oportunidad de crecimiento")
    evaluation: list[str] = Field(description="2 a 4 viñetas breves en español")
    summary: str = Field(description="Resumen de una línea")


class AIEmailAnalysis(BaseModel):
    email_type: Literal["alerta_ofertas", "oferta_individual", "proceso_seleccion", "publicidad", "otro"]
    process_company: str = Field(description="Solo si es proceso_seleccion: empresa; si no, vacío")
    process_position: str = Field(description="Solo si es proceso_seleccion: puesto; si no, vacío")
    process_stage: str = Field(description="Solo si es proceso_seleccion: etapa; si no, vacío")
    offers: list[AIOffer]


def offer_to_dict(o: AIOffer) -> dict:
    """Convierte los valores centinela ("" / 0 / NINGUNA) en None para el resto de la app."""
    d = o.model_dump()
    for k in ("company", "sector", "location", "link_ref", "summary"):
        d[k] = (d.get(k) or "").strip() or None
    for k in ("salary_min", "salary_max", "experience_years"):
        d[k] = d.get(k) or None
    d["salary_currency"] = None if d.get("salary_currency") == "NINGUNA" else d.get("salary_currency")
    d["salary_period"] = None if d.get("salary_period") == "NINGUNO" else d.get("salary_period")
    for k in ("experience_fit", "technical_fit", "growth"):
        d[k] = max(0, min(100, int(d.get(k) or 0)))
    d["ai"] = True
    return d


SYSTEM_TEMPLATE = """Eres "AI Job Hunter", un reclutador personal experto en puestos de Tecnología en Perú y Latinoamérica.
Analizas correos que llegan de portales de empleo (Indeed, LinkedIn, Computrabajo, Glassdoor, AIRA, HiringRoom, etc.)
y evalúas cada oferta frente al perfil del candidato.

PERFIL DEL CANDIDATO
Puesto actual/último: {current_title}
Años de experiencia: {years} (de ellos {mgmt_years} en jefatura)
Ubicación: {location}
Resumen: {summary}
Habilidades: {skills}
Puestos objetivo: {targets}

INSTRUCCIONES
1. Clasifica el correo en email_type:
   - alerta_ofertas: listado de una o varias ofertas sugeridas por el portal.
   - oferta_individual: invitación a una vacante concreta.
   - proceso_seleccion: el candidato YA postuló (confirmación, pruebas, entrevista, cuestionario, avance o rechazo).
   - publicidad: promociones, cursos, consejos, sin ofertas concretas.
2. Extrae TODAS las ofertas concretas del correo (no inventes ofertas; ignora "ver más empleos").
   Para proceso_seleccion devuelve offers vacío y completa process_company/process_position/process_stage.
3. Los enlaces aparecen como marcadores [L1], [L2]…; en link_ref pon el marcador del enlace que lleva a la oferta.
4. Puntajes (0-100) desde la óptica del candidato descrito arriba:
   - experience_fit: 90+ si el puesto es de gestión de TI/infraestructura/soporte/proyectos TI acorde a su trayectoria;
     40-60 si es de TI pero operativo o de otra especialidad (desarrollo, datos); <20 si no es de Tecnología.
     Excepción: si el puesto coincide con uno de sus «Puestos objetivo», considéralo alineado a su búsqueda
     (experience_fit 80+) aunque no sea de Tecnología, y marca is_technology=true.
   - technical_fit: coincidencia de conocimientos pedidos con sus habilidades. Si el correo no detalla requisitos,
     estima por el título.
   - growth: 80+ si es un paso arriba (gerencia/dirección) o empresa/rol de mayor alcance; ~60 lateral; <40 retroceso.
5. evaluation: 2-4 viñetas concretas en español (coincidencias, brechas, qué validar). Sin relleno.
6. Si un dato no aparece (sueldo, experiencia, modalidad), déjalo en null / "no_especificada". Nunca lo inventes.
"""


class AIAnalyzer:
    def __init__(self, profile: dict):
        self.settings = get_settings()
        self.client = anthropic.Anthropic(max_retries=3)
        c = profile["candidate"]
        self.system = SYSTEM_TEMPLATE.format(
            current_title=c["current_title"],
            years=c["years_experience"],
            mgmt_years=c.get("years_in_management", ""),
            location=c["location"],
            summary=" ".join(c["summary"].split()),
            skills=", ".join(c["skills"]),
            targets=", ".join(profile.get("target_titles", [])),
        )
        self.use_structured = True
        self._schema_json = json.dumps(AIEmailAnalysis.model_json_schema(), ensure_ascii=False)

    def analyze(self, sender: str, subject: str, compact_text: str) -> AIEmailAnalysis | None:
        user = (
            f"Remitente: {sender}\nAsunto: {subject}\n\n"
            f"Contenido del correo (enlaces como marcadores):\n<correo>\n{compact_text}\n</correo>"
        )
        if self.use_structured:
            try:
                return self._analyze_structured(user, subject)
            except anthropic.BadRequestError as e:
                msg = str(e).lower()
                if "grammar" in msg or "schema" in msg:
                    # El modo estructurado no pudo compilar el esquema: usar JSON validado en código.
                    log.warning("Salida estructurada no disponible (%s); usando modo JSON.", e.message)
                    self.use_structured = False
                else:
                    log.error("Claude: error 400: %s", e.message)
                    return None
            except (anthropic.RateLimitError, anthropic.APIConnectionError) as e:
                log.warning("Claude no disponible ahora (%s); se usarán reglas para este correo", type(e).__name__)
                return None
            except anthropic.APIStatusError as e:
                log.error("Claude: error %s: %s", e.status_code, e.message)
                return None
        return self._analyze_json(user, subject)

    def _common(self) -> dict:
        return dict(
            model=self.settings.ai_model,
            max_tokens=16000,
            # El perfil va en el system prompt con caché: se reutiliza en cada correo.
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            **fallback_kwargs(self.settings.ai_model),
        )

    def _analyze_structured(self, user: str, subject: str) -> AIEmailAnalysis | None:
        resp = self.client.beta.messages.parse(
            messages=[{"role": "user", "content": user}],
            output_format=AIEmailAnalysis,
            output_config={"effort": self.settings.ai_effort},
            **self._common(),
        )
        if resp.stop_reason == "refusal":
            log.warning("Claude rechazó analizar el correo «%s»", subject)
            return None
        if resp.parsed_output is not None:
            return resp.parsed_output
        return _parse_json_text(_text_of(resp), subject)

    def _analyze_json(self, user: str, subject: str) -> AIEmailAnalysis | None:
        instructions = (
            "\n\nResponde ÚNICAMENTE con un objeto JSON válido (sin texto adicional ni bloques de código) "
            "que cumpla este JSON Schema; usa \"\" o 0 cuando un dato no aparezca:\n" + self._schema_json
        )
        try:
            resp = self.client.beta.messages.create(
                messages=[{"role": "user", "content": user + instructions}],
                output_config={"effort": self.settings.ai_effort},
                **self._common(),
            )
        except (anthropic.RateLimitError, anthropic.APIConnectionError) as e:
            log.warning("Claude no disponible ahora (%s); se usarán reglas para este correo", type(e).__name__)
            return None
        except anthropic.APIStatusError as e:
            log.error("Claude: error %s: %s", e.status_code, e.message)
            return None
        if resp.stop_reason == "refusal":
            log.warning("Claude rechazó analizar el correo «%s»", subject)
            return None
        return _parse_json_text(_text_of(resp), subject)


def _text_of(resp) -> str:
    return "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")


def _parse_json_text(text: str, subject: str) -> AIEmailAnalysis | None:
    t = (text or "").strip()
    if "{" in t and "}" in t:
        t = t[t.index("{"): t.rindex("}") + 1]
    try:
        return AIEmailAnalysis.model_validate(json.loads(t))
    except Exception as e:  # noqa: BLE001
        log.error("No se pudo interpretar la respuesta de Claude para «%s»: %s", subject, str(e)[:200])
        return None
