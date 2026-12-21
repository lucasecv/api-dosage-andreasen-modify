"""
Requisitos de durabilidade da ABNT NBR 12655 (Tabela 2 — correspondência entre a
classe de agressividade ambiental e a qualidade do concreto).

CA = componentes e elementos estruturais de concreto armado
CP = componentes e elementos estruturais de concreto protendido

Critério adotado neste projeto: o "consumo de cimento" e a "relação água/cimento"
da tabela são aplicados à soma dos aglomerantes (cimento + adições reativas como
sílica ativa, cinza volante, metacaulim e escória). Fíleres inertes não entram.

Os valores estão nesta tabela para facilitar a conferência com a edição da norma
que você usa. Se a sua edição trouxer valores diferentes, altere só aqui.
"""
from __future__ import annotations

REQUISITOS = {
    "CA": {
        "I": {"ac_max": 0.65, "fck_min_mpa": 20, "consumo_min_kg_m3": 260},
        "II": {"ac_max": 0.60, "fck_min_mpa": 25, "consumo_min_kg_m3": 280},
        "III": {"ac_max": 0.55, "fck_min_mpa": 30, "consumo_min_kg_m3": 320},
        "IV": {"ac_max": 0.45, "fck_min_mpa": 40, "consumo_min_kg_m3": 360},
    },
    "CP": {
        "I": {"ac_max": 0.60, "fck_min_mpa": 25, "consumo_min_kg_m3": 260},
        "II": {"ac_max": 0.55, "fck_min_mpa": 30, "consumo_min_kg_m3": 280},
        "III": {"ac_max": 0.50, "fck_min_mpa": 35, "consumo_min_kg_m3": 320},
        "IV": {"ac_max": 0.45, "fck_min_mpa": 40, "consumo_min_kg_m3": 360},
    },
}

DESCRICAO_CLASSES = {
    "I": "Fraca — rural ou submersa (risco de deterioração insignificante)",
    "II": "Moderada — urbana (risco pequeno)",
    "III": "Forte — marinha ou industrial (risco grande)",
    "IV": "Muito forte — industrial química ou respingos de maré (risco elevado)",
}


def requisitos(tipo_concreto: str, classe: str) -> dict:
    return REQUISITOS[tipo_concreto][classe]


def verificar(tipo_concreto: str, classe: str, consumo_aglomerante: float, agua: float,
              fck_mpa: float | None) -> dict:
    """Confere o traço contra a Tabela 2. Devolve requisitos, valores e itens não atendidos."""
    req = requisitos(tipo_concreto, classe)
    ac = agua / consumo_aglomerante if consumo_aglomerante > 0 else float("inf")
    itens = [
        {
            "requisito": "Consumo mínimo de aglomerante (kg/m³)",
            "limite": req["consumo_min_kg_m3"],
            "valor": round(consumo_aglomerante, 1),
            "atende": consumo_aglomerante >= req["consumo_min_kg_m3"] - 0.05,
        },
        {
            "requisito": "Relação água/aglomerante máxima",
            "limite": req["ac_max"],
            "valor": round(ac, 3),
            "atende": ac <= req["ac_max"] + 1e-4,
        },
    ]
    if fck_mpa is not None:
        itens.append({
            "requisito": "Classe mínima de resistência (fck, MPa)",
            "limite": req["fck_min_mpa"],
            "valor": fck_mpa,
            "atende": fck_mpa >= req["fck_min_mpa"],
        })
    return {
        "norma": "ABNT NBR 12655 — Tabela 2",
        "tipo_concreto": tipo_concreto,
        "classe_agressividade": classe,
        "descricao_classe": DESCRICAO_CLASSES[classe],
        "itens": itens,
        "atende": all(i["atende"] for i in itens),
    }
