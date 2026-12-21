"""
Modo "bombeável": confere o traço contra recomendações publicadas para bombeamento.

São recomendações, não requisitos de norma (exceto a relação tubo/agregado da
NBR 14931). Todos os limites estão aqui para facilitar a revisão.

Fontes
- q: Ramal Jr. et al., Cerâmica 48(308), 2002, e Pileggi & Pandolfelli, Cerâmica 48(305),
  2002 (q = 0,21 e 0,26 adequados ao bombeamento, 0,31 perde coesão). São concretos
  REFRATÁRIOS; o limite de 0,30 para mistura fluida é o citado por Vanderlei (2004) para
  concreto de cimento Portland.
- Finos < 125 µm e argamassa fina: Sika Concrete Handbook, Tabelas 4.1.1 e 4.2.1.
- Tubo × agregado: ABNT NBR 14931:2004, item 9.4 (tubo ≥ 4 × Dmax) e ACI 304.2R-96, 4.2.1
  (Dmax ≤ 1/3 do tubo para brita, 2/5 para seixo).
- Finura da areia: ACI 304.2R-96, 4.2.2 (15-30 % < 300 µm e 5-10 % < 150 µm).
"""
from __future__ import annotations

import numpy as np

from .reologia import D_CORTE_UM, passante_em

Q_MIN, Q_MAX, Q_LIMITE = 0.21, 0.26, 0.30
ARGAMASSA_FINA_L_M3 = (280.0, 320.0)
# finos mínimos (kg/m³) por Dmax; entre 16 e 32 mm interpola-se
FINOS_MIN_KG_M3 = {"britado": {16: 425.0, 32: 375.0}, "seixo": {16: 400.0, 32: 375.0}}
FATOR_TUBO_NBR = 4.0
FRACAO_TUBO_ACI = {"britado": 1 / 3, "seixo": 2 / 5}
AREIA_300 = (15.0, 30.0)
AREIA_150 = (5.0, 10.0)

RESUMOS = {"ok": "atende às recomendações", "atencao": "atende com ressalvas", "fora": "não atende"}


def dimensao_maxima_um(material) -> float:
    """Dimensão máxima característica: menor abertura informada com pelo menos 95 % passante."""
    pares = sorted(zip(material.tamanhos_um, material.passante_pct))
    return next((t for t, p in pares if p >= 95), pares[-1][0])


def _num(v, casas=0) -> str:
    return f"{v:.{casas}f}".replace(".", ",")


def _faixa(valor, minimo, maximo, abaixo, acima) -> str:
    if valor < minimo:
        return abaixo
    return acima if valor > maximo else "ok"


def verificar(mats, massas, volumes, volume_liquido, q, eh_ligante, diametro_tubo_mm, tipo_agregado) -> dict:
    """massas em kg/m³ e volumes em m³/m³ de concreto, na ordem de mats."""
    p125 = np.array([float(passante_em(m, D_CORTE_UM)) / 100 for m in mats])
    finos_kg = float((massas * p125).sum())
    argamassa_l = float((volumes * p125).sum() + volume_liquido) * 1000
    dmax = max(dimensao_maxima_um(m) for m, v in zip(mats, volumes) if v > 1e-4) / 1000
    pts = FINOS_MIN_KG_M3[tipo_agregado]
    finos_min = float(np.interp(dmax, list(pts), list(pts.values())))
    lim_nbr = diametro_tubo_mm / FATOR_TUBO_NBR
    lim_aci = diametro_tubo_mm * FRACAO_TUBO_ACI[tipo_agregado]

    itens = []

    def item(requisito, valor, recomendado, situacao, fonte, dica=""):
        itens.append({"requisito": requisito, "valor": valor, "recomendado": recomendado,
                      "situacao": situacao, "fonte": fonte, "dica": "" if situacao == "ok" else dica})

    s = "atencao" if q < Q_MIN or Q_MAX < q <= Q_LIMITE else _faixa(q, Q_MIN, Q_MAX, "atencao", "fora")
    item("Módulo q", round(q, 3), f"{_num(Q_MIN, 2)} a {_num(Q_MAX, 2)}", s, "Ramal Jr. et al. (2002); Vanderlei (2004)",
         "Reduza q: acima de 0,26 a mistura perde finos e coesão." if q > Q_MAX
         else "q muito baixo: mistura viscosa e com mais finos que o necessário.")
    item(f"Finos < 0,125 mm (kg/m³), Dmax {_num(dmax, 1)} mm", round(finos_kg, 1), f"≥ {_num(finos_min)}",
         "ok" if finos_kg >= finos_min else "fora", "Sika Concrete Handbook, Tab. 4.1.1 e 4.2.1",
         "Reduza q ou acrescente fíler ou adição.")
    a, b = ARGAMASSA_FINA_L_M3
    item("Argamassa fina: finos + água + aditivo (L/m³)", round(argamassa_l, 1), f"{_num(a)} a {_num(b)}",
         _faixa(argamassa_l, a, b, "fora", "atencao"), "Sika Concrete Handbook, Tab. 4.2.1",
         "Falta pasta para lubrificar o tubo: reduza q ou aumente os finos." if argamassa_l < a
         else "Bombeia, mas com mais pasta que o necessário (custo e retração): aumente q ou reduza a relação a/ag.")
    item(f"Dmax do agregado (mm) para tubo de {_num(diametro_tubo_mm)} mm", round(dmax, 1), f"≤ {_num(lim_nbr, 1)}",
         "ok" if dmax <= lim_nbr + 1e-9 else "atencao" if dmax <= lim_aci + 1e-9 else "fora",
         "NBR 14931:2004, 9.4; ACI 304.2R-96, 4.2.1",
         f"Acima de 1/4 do tubo (NBR 14931); o limite do ACI é {_num(lim_aci, 1)} mm. Use brita menor ou tubo maior.")

    # areia = agregado miúdo: sem ligantes nem fíleres (a maior parte acima de 125 µm) e Dmax ≤ 4,8 mm
    areia = np.array([not lig and p < 0.5 and dimensao_maxima_um(m) <= 4800
                      for m, lig, p in zip(mats, eh_ligante, p125)], dtype=float)
    kg_areia = float((massas * areia).sum())
    if kg_areia > 0:
        for d, (lo, hi) in ((300.0, AREIA_300), (150.0, AREIA_150)):
            p = float(sum(mk * ar * float(passante_em(m, d)) for m, mk, ar in zip(mats, massas, areia)) / kg_areia)
            item(f"Areia passante em {_num(d / 1000, 2)} mm (%)", round(p, 1), f"{_num(lo)} a {_num(hi)}",
                 _faixa(p, lo, hi, "atencao", "atencao"), "ACI 304.2R-96, 4.2.2",
                 "Areia grossa: os finos do cimento, da adição ou do fíler podem compensar." if p < lo
                 else "Areia muito fina: pode aumentar a demanda de água.")

    pior = next((s for s in ("fora", "atencao") if any(i["situacao"] == s for i in itens)), "ok")
    return {"situacao": pior, "resumo": RESUMOS[pior], "diametro_tubo_mm": diametro_tubo_mm,
            "tipo_agregado": tipo_agregado, "itens": itens}
