from __future__ import annotations

from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import curvas_finos as cf
from . import empacotamento as emp
from . import norma as nbr
from .esquemas import (
    ItemVarredura,
    Material,
    ParametrosCurva,
    ParametrosDosagem,
    ParametrosNorma,
    PontoCurva,
    CenarioSensibilidade,
    RequisicaoCurva,
    RequisicaoSensibilidade,
    RespostaSensibilidade,
    RequisicaoTraco,
    RequisicaoVarreduraQ,
    RespostaTraco,
    RespostaVarreduraQ,
    ResultadoMaterial,
)

app = FastAPI(
    title="API de Dosagem de Concreto — Andreasen & Andersen Modificado",
    version="1.2.0",
    description=(
        "Otimiza as proporções dos materiais para aproximar a granulometria da mistura "
        "à curva de Andreasen modificada (Funk & Dinger) e calcula o consumo por m³."
    ),
)


class ErroCalculo(Exception):
    pass


# --------------------------------------------------------------------------- núcleo
def _preparar(mats: list[Material], curva: ParametrosCurva):
    """Define Dmin/Dmax, grade e matriz de passantes. Devolve também os avisos."""
    avisos: list[str] = []
    if not any(m.eh_aglomerante for m in mats):
        raise ErroCalculo("Informe ao menos um material com 'eh_aglomerante': true.")

    dmin = curva.dmin_um or min(min(m.tamanhos_um) for m in mats)
    if curva.dmax_um:
        dmax = curva.dmax_um
    else:
        d100 = []
        for m in mats:
            pares = sorted(zip(m.tamanhos_um, m.passante_pct))
            d100.append(next((t for t, p in pares if p >= 99.999), pares[-1][0]))
        dmax = max(d100)
    if dmin >= dmax:
        raise ErroCalculo(f"Dmin ({dmin}) deve ser menor que Dmax ({dmax}).")

    for m in mats:
        pares = sorted(zip(m.tamanhos_um, m.passante_pct))
        if m.origem_curva != "ensaio":
            avisos.append(f"{m.nome}: granulometria não medida — {m.origem_curva}.")
        if pares[0][1] > 1:
            avisos.append(
                f"{m.nome}: o menor tamanho informado ({pares[0][0]} µm) tem {pares[0][1]} % passante; "
                "abaixo dele foi assumido 0 %. Informe a curva até o ponto de 0 % para maior precisão."
            )
        if pares[-1][1] < 99.999:
            avisos.append(f"{m.nome}: a curva não chega a 100 % passante; acima do maior tamanho foi assumido 100 %.")

    grade = emp.grade_logaritmica(dmin, dmax, curva.n_pontos)
    matriz = np.column_stack([emp.interpolar_passante(m.tamanhos_um, m.passante_pct, grade) for m in mats])
    return dmin, dmax, grade, matriz, avisos


# Materiais inertes que não contam como aglomerante na NBR 12655, mesmo que o
# usuário os marque como aglomerante. Cimento, sílica ativa, cinza volante,
# metacaulim e escória contam.
INERTES = ("filer", "fíler", "filler", "calcario", "calcário", "po de pedra", "pó de pedra", "quartzo")


def _mascara_nbr(mats: list[Material]) -> tuple[np.ndarray, list[str]]:
    """
    Quais materiais entram no consumo mínimo e na relação a/ag da NBR 12655:
    os aglomerantes (cimento e adições reativas), sem os fíleres inertes.
    """
    avisos, mascara = [], []
    for m in mats:
        if m.conta_na_nbr is not None:
            mascara.append(bool(m.conta_na_nbr))
            continue
        texto = f"{m.nome} {m.curva_tipica or ''}".lower()
        eh = m.eh_aglomerante and not any(a in texto for a in INERTES)
        mascara.append(eh)
        if m.eh_aglomerante and not eh:
            avisos.append(f"{m.nome}: tratado como fíler inerte (não conta como aglomerante na NBR 12655). "
                          "Use 'conta_na_nbr' para mudar.")
    return np.array(mascara, dtype=float), avisos


def _consumo_nbr(dos, mascara) -> float:
    return float((dos["massas_kg"] * mascara).sum())


def _resolver(mats, grade, matriz, dmin, dmax, q, dosagem: ParametrosDosagem, soma_minima=None):
    """Otimiza para um q e calcula a dosagem."""
    alvo = emp.curva_andreasen_modificada(grade, dmin, dmax, q)
    limites = [(m.fracao_min_pct / 100, m.fracao_max_pct / 100) for m in mats]
    try:
        fracoes = emp.otimizar_proporcoes(matriz, alvo, limites, soma_minima)
        mistura = matriz @ fracoes
        dos = emp.dosagem_por_m3(
            fracoes,
            np.array([m.massa_especifica for m in mats]),
            np.array([m.eh_aglomerante for m in mats], dtype=float),
            dosagem.relacao_agua_aglomerante,
            dosagem.teor_ar_pct,
            dosagem.teor_aditivo_pct,
            dosagem.massa_especifica_aditivo,
        )
    except (ValueError, RuntimeError) as e:
        raise ErroCalculo(str(e))
    return alvo, fracoes, mistura, emp.metricas_ajuste(mistura, alvo), dos


def _resolver_com_norma(mats, grade, matriz, dmin, dmax, q, dosagem, norma: ParametrosNorma | None, mascara):
    """
    Resolve o traço. Se o consumo de aglomerante ficar abaixo do mínimo da NBR 12655 e
    ajustar_consumo for True, impõe Σ f(aglomerantes) ≥ v e busca, por bisseção, o menor v
    que atinge o consumo mínimo (o ajuste mais próximo da curva que atende a norma).
    Ou seja: o traço usa o MAIOR entre o consumo do empacotamento e o mínimo da norma.

    Devolve (resultado, aviso, info) — info traz os dois consumos e qual foi usado.
    """
    r = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem)
    calc = _consumo_nbr(r[4], mascara)
    info = {"empacotamento_kg_m3": round(calc, 1), "minimo_norma_kg_m3": None, "usado": "empacotamento"}
    if norma is None or not mascara.any():
        return r, None, info
    minimo = nbr.requisitos(norma.tipo_concreto, norma.classe_agressividade)["consumo_min_kg_m3"]
    info["minimo_norma_kg_m3"] = float(minimo)
    if calc >= minimo or not norma.ajustar_consumo:
        return r, None, info
    info["usado"] = "norma"

    v_lo = float(mascara @ r[1])
    v_hi = float(sum(m.fracao_max_pct / 100 for m, c in zip(mats, mascara) if c))
    v_hi = min(v_hi, 1.0)
    r_hi = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem, (mascara, v_hi))
    if _consumo_nbr(r_hi[4], mascara) < minimo:
        return r_hi, (f"Mesmo com o máximo de aglomerante permitido pelos limites, o consumo não chega a "
                      f"{minimo} kg/m³. Aumente 'fracao_max_pct' dos aglomerantes."), info
    melhor = r_hi
    for _ in range(40):
        v = (v_lo + v_hi) / 2
        rv = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem, (mascara, v))
        if _consumo_nbr(rv[4], mascara) >= minimo:
            v_hi, melhor = v, rv
        else:
            v_lo = v
        if v_hi - v_lo < 1e-6:
            break
    return melhor, (f"Consumo de aglomerante ajustado para o mínimo da NBR 12655 ({minimo} kg/m³): "
                    f"fração de aglomerantes nos sólidos ≥ {v_hi * 100:.2f} %. O R² ficou um pouco menor por isso."), info


def _pontos_curva(grade, alvo, mistura):
    return [
        PontoCurva(diametro_um=round(float(g), 3), alvo_pct=round(float(a), 2), mistura_pct=round(float(x), 2))
        for g, a, x in zip(grade, alvo, mistura)
    ]


# --------------------------------------------------------------------------- endpoints
PAGINA = Path(__file__).parent / "static" / "index.html"


app.mount("/static", StaticFiles(directory=PAGINA.parent), name="static")


@app.get("/", include_in_schema=False)
def interface():
    """Interface web para dosar."""
    return FileResponse(PAGINA)


@app.get("/saude")
def saude():
    return {"status": "ok"}


@app.get("/curvas-tipicas")
def listar_curvas_tipicas():
    """Curvas típicas de finos disponíveis (estimativas para quando não há ensaio)."""
    return {k: v["descricao"] for k, v in cf.CURVAS_TIPICAS.items()}


@app.get("/nbr12655")
def tabela_nbr12655():
    """Requisitos da Tabela 2 da NBR 12655 usados na verificação."""
    return {"requisitos": nbr.REQUISITOS, "classes": nbr.DESCRICAO_CLASSES}


@app.post("/curva-alvo", response_model=list[PontoCurva])
def curva_alvo(req: RequisicaoCurva):
    """Gera apenas a curva teórica de Andreasen modificada."""
    if req.dmin_um >= req.dmax_um:
        raise HTTPException(422, "Dmin deve ser menor que Dmax.")
    grade = emp.grade_logaritmica(req.dmin_um, req.dmax_um, req.n_pontos)
    alvo = emp.curva_andreasen_modificada(grade, req.dmin_um, req.dmax_um, req.q)
    return [PontoCurva(diametro_um=float(d), alvo_pct=float(a)) for d, a in zip(grade, alvo)]


@app.post("/traco", response_model=RespostaTraco)
def calcular_traco(req: RequisicaoTraco):
    """Otimiza o empacotamento e devolve o traço por m³."""
    mats, d = req.materiais, req.dosagem
    try:
        dmin, dmax, grade, matriz, avisos = _preparar(mats, req.curva)
        mascara, av_cim = _mascara_nbr(mats)
        avisos += av_cim
        (alvo, fracoes, mistura, ajuste, dos), aviso_norma, info_consumo = _resolver_com_norma(
            mats, grade, matriz, dmin, dmax, req.curva.q, d, req.norma, mascara)
    except ErroCalculo as e:
        raise HTTPException(422, str(e))
    if aviso_norma:
        avisos.append(aviso_norma)

    m_ag = dos["consumo_aglomerante_kg"]
    m_cim = _consumo_nbr(dos, mascara)
    verif = None
    if req.norma:
        if not mascara.any():
            avisos.append("Nenhum material foi identificado como aglomerante: a NBR 12655 não pôde ser verificada.")
        else:
            verif = nbr.verificar(req.norma.tipo_concreto, req.norma.classe_agressividade,
                                  m_cim, dos["agua_kg"], req.norma.fck_mpa)
            for i in verif["itens"]:
                if not i["atende"]:
                    avisos.append(f"NBR 12655 não atendida — {i['requisito']}: {i['valor']} (limite {i['limite']}).")
    if ajuste["r2"] < 0.95:
        avisos.append(
            f"Ajuste fraco (R² = {ajuste['r2']:.3f}). Os materiais disponíveis não cobrem bem a curva; "
            "considere incluir uma fração intermediária ou revisar q/Dmin/Dmax."
        )

    return RespostaTraco(
        parametros={"q": req.curva.q, "dmin_um": dmin, "dmax_um": dmax, **d.model_dump()},
        materiais=[
            ResultadoMaterial(
                nome=m.nome,
                fracao_volume_solidos_pct=round(float(f) * 100, 3),
                consumo_kg_m3=round(float(mk), 1),
                traco_unitario=round(float(mk / m_ag), 3),
            )
            for m, f, mk in zip(mats, fracoes, dos["massas_kg"])
        ],
        agua_kg_m3=round(dos["agua_kg"], 1),
        aditivo_kg_m3=round(dos["aditivo_kg"], 2),
        consumo_aglomerante_kg_m3=round(m_ag, 1),
        massa_especifica_fresco_kg_m3=round(dos["massa_especifica_fresco_kg_m3"], 1),
        volumes_m3={
            "solidos": round(dos["volume_solidos_m3"], 4),
            "agua": round(dos["volume_agua_m3"], 4),
            "ar": round(dos["volume_ar_m3"], 4),
            "aditivo": round(dos["volume_aditivo_m3"], 4),
        },
        ajuste={k: round(v, 4) for k, v in ajuste.items()},
        curva=_pontos_curva(grade, alvo, mistura),
        consumo_aglomerante_nbr_kg_m3=round(m_cim, 1),
        consumo_aglomerante_comparacao=info_consumo,
        relacao_agua_aglomerante_nbr=round(dos["agua_kg"] / m_cim, 3) if m_cim > 0 else 0.0,
        nbr12655=verif,
        avisos=avisos,
    )


@app.post("/traco/varredura-q", response_model=RespostaVarreduraQ)
def varredura_q(req: RequisicaoVarreduraQ):
    """
    Recalcula o traço para cada q entre q_min e q_max e mostra como as proporções,
    o consumo de aglomerante, o volume de pasta e o teor de finos variam.
    """
    if req.q_min >= req.q_max:
        raise HTTPException(422, "q_min deve ser menor que q_max.")
    qs = np.round(np.arange(req.q_min, req.q_max + req.passo / 2, req.passo), 4)
    if len(qs) > 100:
        raise HTTPException(422, "Faixa muito grande: no máximo 100 valores de q por varredura.")

    mats, d = req.materiais, req.dosagem
    try:
        dmin, dmax, grade, matriz, avisos = _preparar(mats, req.curva)
    except ErroCalculo as e:
        raise HTTPException(422, str(e))
    mascara, av_cim = _mascara_nbr(mats)
    avisos += av_cim

    rho = np.array([m.massa_especifica for m in mats])
    aglom = np.array([m.eh_aglomerante for m in mats])
    log_grade = np.log(grade)
    d_finos = float(np.clip(125.0, dmin, dmax))

    resultados: list[ItemVarredura] = []
    for q in qs:
        try:
            (alvo, fracoes, mistura, ajuste, dos), aviso_norma, info_consumo = _resolver_com_norma(
                mats, grade, matriz, dmin, dmax, float(q), d, req.norma, mascara)
        except ErroCalculo as e:
            avisos.append(f"q = {q}: {e}")
            continue
        if aviso_norma:
            avisos.append(f"q = {q}: {aviso_norma}")
        m_cim = _consumo_nbr(dos, mascara)
        atende = None
        if req.norma and mascara.any():
            atende = nbr.verificar(req.norma.tipo_concreto, req.norma.classe_agressividade,
                                   m_cim, dos["agua_kg"], req.norma.fck_mpa)["atende"]
        vol_aglom = float((dos["massas_kg"][aglom] / rho[aglom]).sum())
        vol_pasta = vol_aglom + dos["volume_agua_m3"] + dos["volume_ar_m3"] + dos["volume_aditivo_m3"]
        resultados.append(
            ItemVarredura(
                q=float(q),
                r2=round(ajuste["r2"], 4),
                desvio_maximo_pp=round(ajuste["desvio_maximo_pp"], 2),
                consumo_aglomerante_kg_m3=round(dos["consumo_aglomerante_kg"], 1),
                agua_kg_m3=round(dos["agua_kg"], 1),
                consumo_aglomerante_nbr_kg_m3=round(m_cim, 1),
                consumo_empacotamento_kg_m3=info_consumo["empacotamento_kg_m3"],
                criterio_consumo=info_consumo["usado"],
                atende_nbr12655=atende,
                volume_pasta_l_m3=round(vol_pasta * 1000, 1),
                fracao_finos_lt_125um_pct=round(float(np.interp(np.log(d_finos), log_grade, mistura)), 2),
                materiais={m.nome: round(float(mk), 1) for m, mk in zip(mats, dos["massas_kg"])},
                fracoes_volume_pct={m.nome: round(float(f) * 100, 2) for m, f in zip(mats, fracoes)},
                curva=_pontos_curva(grade, alvo, mistura) if req.incluir_curvas else None,
            )
        )

    if not resultados:
        raise HTTPException(422, "Nenhum valor de q pôde ser calculado. " + " | ".join(avisos))

    melhor = max(resultados, key=lambda r: r.r2)
    primeiro, ultimo = resultados[0], resultados[-1]
    obs = [
        f"Os materiais disponíveis se ajustam melhor à curva com q = {melhor.q} (R² = {melhor.r2}).",
        f"De q = {primeiro.q} para q = {ultimo.q}: aglomerante {primeiro.consumo_aglomerante_kg_m3} → "
        f"{ultimo.consumo_aglomerante_kg_m3} kg/m³; volume de pasta {primeiro.volume_pasta_l_m3} → "
        f"{ultimo.volume_pasta_l_m3} L/m³; finos < 125 µm {primeiro.fracao_finos_lt_125um_pct} → "
        f"{ultimo.fracao_finos_lt_125um_pct} %.",
        "q menor → mais finos e pasta (maior fluidez/coesão, típico de CAA); "
        "q maior → esqueleto mais graúdo, menos pasta (concreto vibrado, menor custo).",
    ]
    if any(r.r2 < 0.95 for r in resultados):
        obs.append("Alguns valores de q tiveram R² < 0,95: os materiais não conseguem seguir bem essa curva.")

    return RespostaVarreduraQ(
        parametros={"q_min": req.q_min, "q_max": req.q_max, "passo": req.passo,
                    "dmin_um": dmin, "dmax_um": dmax, **d.model_dump()},
        resultados=resultados,
        q_melhor_ajuste=melhor.q,
        observacoes=obs,
        avisos=avisos,
    )


@app.post("/traco/sensibilidade", response_model=RespostaSensibilidade)
def sensibilidade(req: RequisicaoSensibilidade):
    """
    Mostra se a falta de ensaio dos finos muda o traço. Para cada material cuja curva
    não veio de ensaio, refaz o cálculo com a curva mais fina (diâmetros × fator_fino)
    e mais grossa (× fator_grosso), mantendo os demais materiais como estão.
    """
    mats, d = req.materiais, req.dosagem
    estimados = [i for i, m in enumerate(mats) if m.origem_curva != "ensaio"]
    mascara, avisos = _mascara_nbr(mats)

    def calcular(lista, material, cenario):
        dmin, dmax, grade, matriz, _ = _preparar(lista, req.curva)
        (alvo, fracoes, mistura, ajuste, dos), _, _ = _resolver_com_norma(
            lista, grade, matriz, dmin, dmax, req.curva.q, d, req.norma, mascara)
        return CenarioSensibilidade(
            material=material, cenario=cenario, r2=round(ajuste["r2"], 4),
            consumo_aglomerante_nbr_kg_m3=round(_consumo_nbr(dos, mascara), 1),
            consumo_aglomerante_kg_m3=round(dos["consumo_aglomerante_kg"], 1),
            materiais={m.nome: round(float(mk), 1) for m, mk in zip(lista, dos["massas_kg"])},
            fracoes_volume_pct={m.nome: round(float(f) * 100, 2) for m, f in zip(lista, fracoes)},
        )

    try:
        base = calcular(mats, "—", "base")
        cenarios = []
        for i in estimados:
            for nome_cen, fator in (("mais fina", req.fator_fino), ("mais grossa", req.fator_grosso)):
                lista = list(mats)
                lista[i] = mats[i].model_copy(update={"tamanhos_um": [t * fator for t in mats[i].tamanhos_um]})
                cenarios.append(calcular(lista, mats[i].nome, f"{nome_cen} (×{fator})"))
    except ErroCalculo as e:
        raise HTTPException(422, str(e))

    if not estimados:
        return RespostaSensibilidade(
            base=base, cenarios=[], variacao_maxima={},
            conclusao="Todas as curvas vieram de ensaio: não há o que testar.", avisos=avisos)

    def var_pct(a, b):
        return abs(a - b) / b * 100 if b else 0.0

    var_cim = max(var_pct(c.consumo_aglomerante_nbr_kg_m3, base.consumo_aglomerante_nbr_kg_m3) for c in cenarios)
    var_agl = max(var_pct(c.consumo_aglomerante_kg_m3, base.consumo_aglomerante_kg_m3) for c in cenarios)
    var_frac = max(abs(c.fracoes_volume_pct[k] - v) for c in cenarios for k, v in base.fracoes_volume_pct.items())
    pior = max(cenarios, key=lambda c: var_pct(c.consumo_aglomerante_kg_m3, base.consumo_aglomerante_kg_m3))
    if var_agl < 3 and var_frac < 2:
        conclusao = ("Sensibilidade baixa: a curva estimada dos finos quase não muda o traço. "
                     "Dá para dosar sem o ensaio de granulometria.")
    elif var_agl < 8 and var_frac < 5:
        conclusao = ("Sensibilidade moderada: o traço muda um pouco conforme a finura real dos finos. "
                     "Use o resultado, mas confirme a trabalhabilidade na betonada experimental.")
    else:
        conclusao = (f"Sensibilidade alta: o traço depende da finura real de '{pior.material}'. "
                     "Vale conseguir o ensaio a laser ou ao menos D10/D50/D90 do fornecedor.")
    return RespostaSensibilidade(
        base=base,
        cenarios=cenarios,
        variacao_maxima={
            "consumo_aglomerante_nbr_pct": round(var_cim, 2),
            "consumo_aglomerante_pct": round(var_agl, 2),
            "fracao_volume_pp": round(var_frac, 2),
            "cenario_mais_critico": f"{pior.material} — {pior.cenario}",
        },
        conclusao=conclusao,
        avisos=avisos,
    )
