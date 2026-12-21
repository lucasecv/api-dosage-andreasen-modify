"""
IPS e MPT — parâmetros que ligam o empacotamento à reologia do concreto fresco.

    IPS = 2/VSA  · [1/Vs  − 1/(1 − Pof)]      separação média entre as partículas finas
    MPT = 2/VSAg · [1/Vsg − 1/(1 − Pofg)]     espessura média de pasta entre os agregados

VSA, VSAg = área superficial por volume de sólidos dos finos / dos grossos (µm²/µm³)
Vs        = volume de finos / (finos + água + aditivo)
Vsg       = volume de grossos / (sólidos + água + aditivo), sem o ar
Pof, Pofg = porosidade mínima de cada fração, compactada e sem líquido

Fontes
- Equações: Funk & Dinger (1994); forma acima em Betioli et al., Ambiente Construído 20(3),
  385-402, 2020, DOI 10.1590/s1678-86212020000300435.
- Porosidade: Westman & Hugill modificado por Funk & Dinger, como em Damineli, Pileggi e John,
  Rev. IBRACON de Estruturas e Materiais 10(5), 2017, DOI 10.1590/S1983-41952017000500004: classes de razão ⁴√2,
  α = 1/(1 − (1/⁴√2)^0,37) e porosidade = 0,40·(1 − 1/Vα).
- Corte finos/grossos: 125 µm, comum em concreto de cimento Portland (nos refratários usa-se 100 µm).

Simplificação deste projeto: a área superficial é geométrica (esferas, a partir da
granulometria), e não BET. Por isso os valores servem para comparar traços calculados
aqui, e não para comparar diretamente com valores publicados com área BET.
"""
from __future__ import annotations

import numpy as np

D_CORTE_UM = 125.0

# Piso do IPS. O filme de água de Kwan e colaboradores, WFT = (excesso de água) / (área dos
# sólidos), tem a mesma forma do IPS: na pasta de finos, com os mesmos sólidos, IPS = 2 · WFT.
# Não vale para o WFT de argamassas, que divide pela área de todos os sólidos. Em pastas, a
# resistência máxima ocorreu com WFT de 0,02 a 0,05 µm, valor sugerido como mínimo de dosagem
# (Kwan e Chen, J. Adv. Concr. Technol. 10(10), 332-344, 2012, DOI 10.3151/jact.10.332).
# Lá a compacidade é medida; aqui é estimada, então o piso é uma referência.
IPS_MINIMO_UM = 0.04
IPS_CONFORTO_UM = 0.10
RAZAO_CLASSES = 2 ** 0.25
Q_MAX_DENSIDADE = 0.37
POROSIDADE_MONODISPERSA = 0.40
ALFA = 1 / (1 - (1 / RAZAO_CLASSES) ** Q_MAX_DENSIDADE)


def passante_em(material, d_um) -> np.ndarray:
    """% passante de um material nos diâmetros d (interpolação em log D)."""
    pares = sorted(zip(material.tamanhos_um, material.passante_pct))
    t, p = np.array(pares, dtype=float).T
    p = np.maximum.accumulate(np.clip(p, 0, 100))
    return np.interp(np.log(d_um), np.log(t), p, left=0.0, right=100.0)


def porosidade_westman_hugill(x) -> float:
    """Porosidade mínima. x = frações volumétricas por classe ⁴√2, da MAIOR para a menor."""
    x = np.asarray(x, dtype=float)
    x = x / x.sum()
    maiores = np.concatenate([[0.0], np.cumsum(x)[:-1]])
    v_alfa = max(1.0, float((maiores + ALFA * x).max()))
    return POROSIDADE_MONODISPERSA * (1 - 1 / v_alfa)


def _fracao(mats, volumes, d_inf, d_sup):
    """(volume, área superficial volumétrica em 1/µm, porosidade) entre d_inf e d_sup."""
    n = int(np.ceil(np.log(d_sup / d_inf) / np.log(RAZAO_CLASSES) - 1e-9))
    bordas = d_sup / RAZAO_CLASSES ** np.arange(n + 1)
    bordas[-1] = d_inf  # não deixa a última classe passar do limite inferior
    acumulado = sum(v * passante_em(m, bordas) / 100 for m, v in zip(mats, volumes))
    x = -np.diff(acumulado)
    total = float(x.sum())
    if total <= 1e-9:
        return 0.0, 0.0, 0.0
    d_medio = np.sqrt(bordas[:-1] * bordas[1:])
    return total, float(6 * (x / total / d_medio).sum()), porosidade_westman_hugill(x)


def ips_mpt(mats, volumes, volume_liquido: float) -> dict:
    """
    volumes: volume absoluto de cada material (m³/m³ de concreto).
    volume_liquido: água + aditivo (m³/m³ de concreto).
    Um valor negativo indica que o líquido (ou a pasta) não preenche nem os vazios.
    """
    volumes = np.asarray(volumes, dtype=float)
    usados = [m for m, v in zip(mats, volumes) if v > 1e-9]
    # 0,999: garante que o ponto de 0 % caia fora da última classe
    d_min = min(min(m.tamanhos_um) for m in usados) * 0.999
    d_max = max(max(m.tamanhos_um) for m in usados)
    ips = mpt = None
    vf = vg = 0.0
    if d_min < D_CORTE_UM:
        vf, area, pof = _fracao(mats, volumes, d_min, min(D_CORTE_UM, d_max))
        if vf > 0:
            vs = vf / (vf + volume_liquido)
            ips = 2 / area * (1 / vs - 1 / (1 - pof))
    if d_max > D_CORTE_UM:
        vg, area_g, pofg = _fracao(mats, volumes, max(D_CORTE_UM, d_min), d_max)
        if vg > 0:
            vsg = vg / (float(volumes.sum()) + volume_liquido)
            mpt = 2 / area_g * (1 / vsg - 1 / (1 - pofg))
    return {"ips_um": ips, "mpt_um": mpt, "volume_finos_m3": vf, "volume_grossos_m3": vg}
