"""
Geração de curvas granulométricas para finos quando não há ensaio a laser completo.

Usa a distribuição de Rosin-Rammler-Sperling-Bennett (RRSB), que descreve bem
cimentos, adições e fíleres moídos:

    P(d) = 100 · [1 − exp(−(d / x')^n)]

x' = diâmetro característico (63,2 % passante), n = coeficiente de uniformidade.

ATENÇÃO: as curvas típicas abaixo são estimativas de ordem de grandeza tiradas
de faixas comuns na literatura/fichas técnicas. Elas variam muito entre
fabricantes e lotes. Use-as para estudo preliminar e substitua por ensaio
(granulometria a laser) ou pelos D10/D50/D90 da ficha técnica do fornecedor.
"""
from __future__ import annotations

import math

import numpy as np

# --------------------------------------------------------------------------- Blaine
# Correlação empírica entre a finura Blaine e os parâmetros RRSB de cimentos
# (artigo da ZKG do início dos anos 1980, precisão declarada de ±5 %):
#     S [cm²/g] = 41048 · x'^-0,394 · n^-0,198 · ρ^-1,078      (x' em µm, ρ em g/cm³)
# Foi obtida para cimentos moídos. Para adições muito diferentes (sílica ativa,
# metacaulim) ela não vale. Observação: com o D50 fixo, o Blaine quase não varia
# com n (±7 % entre n = 0,5 e 2), então Blaine + D50 não servem para estimar n.
_K_BLAINE, _A_X, _A_N, _A_RHO = 41048.0, 0.394, 0.198, 1.078


def blaine_de_rrsb(x_um: float, n: float, rho_g_cm3: float) -> float:
    return _K_BLAINE * x_um ** -_A_X * n ** -_A_N * rho_g_cm3 ** -_A_RHO


def rrsb_por_blaine(blaine_cm2_g: float, rho_g_cm3: float, n: float = 1.0) -> tuple[float, float]:
    """x' a partir da finura Blaine, com n assumido."""
    if blaine_cm2_g <= 0 or rho_g_cm3 <= 0:
        raise ValueError("Blaine e massa específica devem ser positivos.")
    x = (_K_BLAINE * n ** -_A_N * rho_g_cm3 ** -_A_RHO / blaine_cm2_g) ** (1 / _A_X)
    return x, n


# Cimentos brasileiros: curvas obtidas pela correlação acima, a partir de valores
# típicos de Blaine e massa específica de cada tipo (NBR 16697 exige só mínimos;
# os valores abaixo são ordens de grandeza comuns em fichas técnicas).
_CIMENTOS_BR = {
    # nome: (Blaine cm²/g, ρ g/cm³, descrição)
    "cimento_cp_ii_f": (3800, 3.05, "CP II-F (com fíler)"),
    "cimento_cp_ii_e": (3800, 3.02, "CP II-E (com escória)"),
    "cimento_cp_ii_z": (4000, 2.98, "CP II-Z (com pozolana)"),
    "cimento_cp_iv": (4500, 2.80, "CP IV (pozolânico)"),
}

# (x' em µm, n) — valores aproximados, apenas para estudo preliminar
CURVAS_TIPICAS: dict[str, dict] = {
    "cimento_cp_v_ari": {"x_um": 13.0, "n": 1.0, "descricao": "CP V-ARI, D50 ≈ 9-10 µm"},
    "cimento_cp_ii": {"x_um": 20.0, "n": 0.95, "descricao": "CP II (E/F/Z), D50 ≈ 14-15 µm"},
    "cimento_cp_iii": {"x_um": 17.0, "n": 0.95, "descricao": "CP III, D50 ≈ 12 µm"},
    "silica_ativa": {"x_um": 0.25, "n": 1.2, "descricao": "Sílica ativa dispersa, D50 ≈ 0,2 µm"},
    "metacaulim": {"x_um": 9.0, "n": 0.9, "descricao": "Metacaulim, D50 ≈ 6 µm"},
    "cinza_volante": {"x_um": 30.0, "n": 0.95, "descricao": "Cinza volante, D50 ≈ 20 µm"},
    "filer_calcario": {"x_um": 25.0, "n": 0.8, "descricao": "Fíler calcário, D50 ≈ 16 µm"},
    "escoria_alto_forno": {"x_um": 18.0, "n": 1.0, "descricao": "Escória moída, D50 ≈ 12 µm"},
}


for _k, (_b, _rho, _desc) in _CIMENTOS_BR.items():
    _x, _n = rrsb_por_blaine(_b, _rho, 1.0)
    CURVAS_TIPICAS[_k] = {
        "x_um": round(_x, 2), "n": _n,
        "descricao": f"{_desc}, Blaine típico ≈ {_b} cm²/g, D50 ≈ {_x * math.log(2):.0f} µm (estimado)",
    }


def rrsb_por_d50(d50: float, n: float = 1.0) -> tuple[float, float]:
    """x' a partir do D50 e de um n assumido."""
    return d50 / math.log(2) ** (1 / n), n


def rrsb_por_dois_pontos(d1: float, p1: float, d2: float, p2: float) -> tuple[float, float]:
    """Ajusta x' e n por dois pontos (diâmetro, fração passante 0-1). Ex.: D10 e D90."""
    if d1 == d2 or not (0 < p1 < 1 and 0 < p2 < 1):
        raise ValueError("Pontos inválidos para ajustar a curva RRSB.")
    a1, a2 = -math.log(1 - p1), -math.log(1 - p2)
    n = math.log(a1 / a2) / math.log(d1 / d2)
    if n <= 0:
        raise ValueError("Os diâmetros característicos informados são incoerentes (Dx deve crescer com x).")
    x = d1 / a1 ** (1 / n)
    return x, n


def rrsb_por_quantis(d10=None, d50=None, d90=None, n_padrao: float = 1.0) -> tuple[float, float]:
    pts = [(d, p) for d, p in ((d10, 0.1), (d50, 0.5), (d90, 0.9)) if d]
    if not pts:
        raise ValueError("Informe ao menos o D50.")
    if len(pts) == 1:
        d, p = pts[0]
        x = d / (-math.log(1 - p)) ** (1 / n_padrao)
        return x, n_padrao
    if len(pts) == 2:
        (d1, p1), (d2, p2) = pts
        return rrsb_por_dois_pontos(d1, p1, d2, p2)
    # três pontos: regressão linear em ln(d) × ln(−ln(1−P))
    X = np.log([d for d, _ in pts])
    Y = np.log([-math.log(1 - p) for _, p in pts])
    n, b = np.polyfit(X, Y, 1)
    if n <= 0:
        raise ValueError("D10/D50/D90 incoerentes.")
    return float(math.exp(-b / n)), float(n)


def gerar_curva_rrsb(x_um: float, n: float, n_pontos: int = 40) -> tuple[list[float], list[float]]:
    """Curva (tamanhos µm, % passante) truncada em ~0,5 % e ~99,5 %."""
    d_ini = x_um * (-math.log(1 - 0.005)) ** (1 / n)
    d_fim = x_um * (-math.log(0.005)) ** (1 / n)
    d = np.geomspace(d_ini, d_fim, n_pontos)
    p = 100 * (1 - np.exp(-((d / x_um) ** n)))
    p[0], p[-1] = 0.0, 100.0
    return [float(v) for v in d], [float(v) for v in p]
