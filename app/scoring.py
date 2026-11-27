"""Algoritmo de puntuación 0–100 con pesos configurables.

Cada criterio produce un sub-puntaje 0–100 o ``None`` si la oferta no da información
(p. ej. no publica sueldo). Con la política ``redistribute`` el peso de los criterios sin
dato se reparte proporcionalmente entre los demás, para no castigar una buena oferta
solo porque no publica el sueldo.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .rules import Salary
from .text_utils import normalize

CRITERIA = ("experiencia", "tecnica", "nivel", "remuneracion", "modalidad_ubicacion", "crecimiento")
CRITERIA_LABELS = {
    "experiencia": "Compatibilidad con tu experiencia",
    "tecnica": "Compatibilidad técnica",
    "nivel": "Nivel jerárquico del puesto",
    "remuneracion": "Remuneración",
    "modalidad_ubicacion": "Modalidad y ubicación",
    "crecimiento": "Oportunidad de crecimiento",
}

# Qué tan bien encaja cada nivel con el puesto actual del candidato (perfil de jefatura de TI).
LEVEL_FIT = {
    "jefe": 100, "gerente": 95, "director": 85, "coordinador": 72,
    "especialista": 40, "analista": 25, "asistente": 5, "no_especificado": None,
}
LEVEL_GROWTH = {
    "director": 100, "gerente": 95, "jefe": 70, "coordinador": 45,
    "especialista": 25, "analista": 15, "asistente": 5, "no_especificado": None,
}


@dataclass
class ScoreResult:
    total: int
    category: str
    category_label: str
    recommendation: str
    breakdown: dict[str, int | None]
    effective_weights: dict[str, float]
    notes: list[str] = field(default_factory=list)


def salary_score(salary: Salary | None, prefs: dict) -> int | None:
    if not salary:
        return None
    monthly = salary.monthly_pen(prefs.get("usd_to_pen", 3.75))
    if not monthly:
        return None
    lo, target = float(prefs.get("salary_min", 0)), float(prefs.get("salary_target", 1))
    if monthly >= target:
        return 100
    if monthly >= lo:
        return int(round(60 + 40 * (monthly - lo) / max(target - lo, 1)))
    return int(max(0, round(60 * monthly / max(lo, 1))))


def location_score(location: str | None, modality: str | None, prefs: dict) -> int | None:
    modality = modality or "no_especificada"
    loc = normalize(location or "")
    accepted = [normalize(m) for m in prefs.get("accepted_modalities", [])]
    preferred = [normalize(x) for x in prefs.get("preferred_locations", [])]
    if not loc and modality == "no_especificada":
        return None
    score = 70
    if loc:
        abroad = any(w in loc for w in (", us", "united states", "usa", "espana", "spain", "mexico", "chile",
                                        "colombia", "argentina", "remote, us"))
        if any(p and p in loc for p in preferred):
            score = 100
        elif "peru" in loc or "lima" in loc:
            score = 85
        elif abroad:
            score = 55 if (modality == "remoto" or "remote" in loc) and prefs.get("accept_remote_abroad") else 10
        else:
            score = 40  # otra ciudad del Perú
    if modality != "no_especificada" and accepted and modality not in accepted:
        score = min(score, 20)
    elif modality == "hibrido" and score >= 85:
        score = 100
    return score


def categorize(total: int, thresholds: dict) -> tuple[str, str]:
    c = thresholds.get("categorias", {})
    if total >= c.get("excelente", 90):
        return "excelente", "Excelente oportunidad"
    if total >= c.get("muy_buena", 80):
        return "muy_buena", "Muy buena oportunidad"
    if total >= c.get("interesante", 70):
        return "interesante", "Oportunidad interesante"
    if total >= c.get("revisar", 50):
        return "revisar", "Revisar si existe interés"
    return "descartar", "Descartar"


def recommendation_for(total: int, thresholds: dict) -> str:
    c = thresholds.get("categorias", {})
    if total >= c.get("muy_buena", 80):
        return "POSTULAR"
    if total >= c.get("revisar", 50):
        return "EVALUAR"
    return "DESCARTAR"


def compute_score(sub: dict[str, int | None], profile: dict) -> ScoreResult:
    weights = {k: float(profile.get("weights", {}).get(k, 0)) for k in CRITERIA}
    prefs = profile.get("preferences", {})
    policy = prefs.get("missing_data_policy", "redistribute")
    neutral = float(prefs.get("missing_neutral_score", 60))
    notes: list[str] = []

    values: dict[str, float | None] = {}
    for k in CRITERIA:
        v = sub.get(k)
        if v is None and policy == "neutral":
            v = neutral
            notes.append(f"{CRITERIA_LABELS[k]}: sin dato, se asumió {int(neutral)}")
        values[k] = None if v is None else max(0.0, min(100.0, float(v)))

    usable = {k: w for k, w in weights.items() if values[k] is not None and w > 0}
    total_w = sum(usable.values())
    if total_w <= 0:
        eff = {k: 0.0 for k in CRITERIA}
        total = 0.0
    else:
        eff = {k: (usable.get(k, 0.0) / total_w * 100) for k in CRITERIA}
        total = sum(values[k] * eff[k] / 100 for k in usable)
    missing = [CRITERIA_LABELS[k] for k in CRITERIA if values[k] is None and weights[k] > 0]
    if missing and policy == "redistribute":
        notes.append("Sin dato (peso redistribuido): " + ", ".join(missing))

    total_i = int(round(total))
    thresholds = profile.get("thresholds", {})
    cat, label = categorize(total_i, thresholds)
    return ScoreResult(
        total=total_i,
        category=cat,
        category_label=label,
        recommendation=recommendation_for(total_i, thresholds),
        breakdown={k: (None if values[k] is None else int(round(values[k]))) for k in CRITERIA},
        effective_weights={k: round(v, 1) for k, v in eff.items()},
        notes=notes,
    )


def skills_overlap(text: str, skills: list[str]) -> int | None:
    """Fallback sin IA para 'compatibilidad técnica': % de tus habilidades mencionadas."""
    t = normalize(text)
    if len(t) < 40:
        return None
    hits = [s for s in skills if normalize(s) in t]
    if not hits:
        return 30
    return min(100, 40 + 12 * len(hits))
