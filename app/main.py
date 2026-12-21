from __future__ import annotations

from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import bombeamento as bomb
from . import curvas_finos as cf
from . import empacotamento as emp
from . import norma as nbr
from . import reologia
from .esquemas import (
    ItemSubstituicao,
    ItemSubstituicaoOtima,
    ItemVarredura,
    Material,
    ParametrosCurva,
    ParametrosDosagem,
    ParametrosNorma,
    PontoCurva,
    CenarioSensibilidade,
    RequisicaoCurva,
    RequisicaoSensibilidade,
    RequisicaoSubstituicaoOtima,
    RespostaSensibilidade,
    RespostaSubstituicaoOtima,
    RequisicaoTraco,
    RequisicaoVarreduraQ,
    RespostaTraco,
    RespostaVarreduraQ,
    ResultadoMaterial,
)

app = FastAPI(
    title="API de Dosagem de Concreto — Andreasen & Andersen Modificado",
    version="1.4.0",
    description=(
        "Otimiza as proporções dos materiais para aproximar a granulometria da mistura "
        "à curva de Andreasen modificada (Funk & Dinger) e calcula o consumo por m³."
    ),
)


class ErroCalculo(Exception):
    pass


# Menor Dmin automático (µm) quando a curva do material é estimada, e não de ensaio
DMIN_CURVA_ESTIMADA_UM = 0.1

# No teor ótimo, desvios até 0,5 % acima do menor contam como empate (o R² só muda na 4ª casa)
TOLERANCIA_EMPATE = 1.005


# --------------------------------------------------------------------------- núcleo
def _preparar(mats: list[Material], curva: ParametrosCurva):
    """Define Dmin/Dmax, grade e matriz de passantes. Devolve também os avisos."""
    avisos: list[str] = []
    if not any(m.eh_aglomerante for m in mats):
        raise ErroCalculo("Informe ao menos um material com 'eh_aglomerante': true.")

    # A cauda fina de uma curva estimada é matemática, não medida (a da sílica ativa
    # típica chega a 0,003 µm). Ela não pode puxar o Dmin automático para baixo.
    dmin = curva.dmin_um or min(
        min(m.tamanhos_um) if m.origem_curva == "ensaio" else max(min(m.tamanhos_um), DMIN_CURVA_ESTIMADA_UM)
        for m in mats)
    if not curva.dmin_um and min(min(m.tamanhos_um) for m in mats) < dmin:
        avisos.append(f"Dmin automático de {_br(round(dmin, 3))} µm: a parte mais fina das curvas estimadas não foi usada. "
                      "Se você tiver o ensaio a laser, informe a curva ou o Dmin.")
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


def _resolver(mats, grade, matriz, dmin, dmax, q, dosagem: ParametrosDosagem, soma_minima=None,
              igualdades=None):
    """Otimiza para um q e calcula a dosagem."""
    alvo = emp.curva_andreasen_modificada(grade, dmin, dmax, q)
    limites = [(m.fracao_min_pct / 100, m.fracao_max_pct / 100) for m in mats]
    try:
        fracoes = emp.otimizar_proporcoes(matriz, alvo, limites, soma_minima, igualdades)
        mistura = matriz @ fracoes
        dos = emp.dosagem_por_m3(
            fracoes,
            np.array([m.massa_especifica for m in mats]),
            np.array([m.eh_aglomerante for m in mats], dtype=float),
            dosagem.relacao_agua_aglomerante,
            dosagem.teor_ar_pct,
            *dosagem.aditivo_equivalente(),
        )
    except (ValueError, RuntimeError) as e:
        raise ErroCalculo(str(e))
    return alvo, fracoes, mistura, emp.metricas_ajuste(mistura, alvo), dos


def _resolver_com_norma(mats, grade, matriz, dmin, dmax, q, dosagem, norma: ParametrosNorma | None, mascara,
                        igualdades=None):
    """
    Resolve o traço. Se o consumo de aglomerante ficar abaixo do mínimo da NBR 12655 e
    ajustar_consumo for True, impõe Σ f(aglomerantes) ≥ v e busca, por bisseção, o menor v
    que atinge o consumo mínimo (o ajuste mais próximo da curva que atende a norma).
    Ou seja: o traço usa o MAIOR entre o consumo do empacotamento e o mínimo da norma.

    Devolve (resultado, aviso, info) — info traz os dois consumos e qual foi usado.
    """
    r = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem, None, igualdades)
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
    limites = [(m.fracao_min_pct / 100, m.fracao_max_pct / 100) for m in mats]
    try:
        v_hi = emp.fracao_maxima(mascara, limites, igualdades)
    except ValueError as e:
        raise ErroCalculo(str(e))
    r_hi = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem, (mascara, v_hi), igualdades)
    if _consumo_nbr(r_hi[4], mascara) < minimo:
        return r_hi, (f"Mesmo com o máximo de aglomerante permitido pelos limites, o consumo não chega a "
                      f"{minimo} kg/m³. Aumente 'fracao_max_pct' dos aglomerantes."), info
    melhor = r_hi
    for _ in range(40):
        v = (v_lo + v_hi) / 2
        rv = _resolver(mats, grade, matriz, dmin, dmax, q, dosagem, (mascara, v), igualdades)
        if _consumo_nbr(rv[4], mascara) >= minimo:
            v_hi, melhor = v, rv
        else:
            v_lo = v
        if v_hi - v_lo < 1e-6:
            break
    return melhor, (f"Consumo de aglomerante ajustado para o mínimo da NBR 12655 ({minimo} kg/m³): "
                    f"fração de aglomerantes nos sólidos ≥ {v_hi * 100:.2f} %. O R² ficou um pouco menor por isso."), info


def _fixar_teores(mats, substituicoes: list[ItemSubstituicao], mascara) -> tuple[list[Material], np.ndarray | None]:
    """
    Devolve os materiais e uma linha por teor fixo, na forma linha · f = 0:
        massa:  ρa·fa − s·Σ ρi·fi = 0        volume:  fa − s·Σ fi = 0
    com a soma sobre os aglomerantes (cimento + adições reativas, sem fíler).
    Com teor fixo, quem manda é o teor: os limites mínimo/máximo da adição são ignorados.
    """
    if not substituicoes:
        return mats, None
    nomes = [m.nome for m in mats]
    pedidos = [s.material for s in substituicoes]
    if len(set(pedidos)) != len(pedidos):
        raise ErroCalculo("Cada adição só pode aparecer uma vez em 'substituicoes'.")
    linhas = []
    for s in substituicoes:
        if nomes.count(s.material) != 1:
            raise ErroCalculo(f"Substituição: deve haver exatamente um material chamado '{s.material}'.")
        i = nomes.index(s.material)
        if not mascara[i]:
            raise ErroCalculo(f"{s.material}: só aglomerantes substituem cimento. Fíler inerte entra como fração livre.")
        peso = np.array([m.massa_especifica / 1000 for m in mats]) if s.base == "massa" else np.ones(len(mats))
        linha = -s.teor_pct / 100 * peso * mascara
        linha[i] += peso[i]
        linhas.append(linha)
    if not any(c and n not in pedidos for n, c in zip(nomes, mascara)):
        raise ErroCalculo("Deixe ao menos um aglomerante (o cimento) sem teor fixo de substituição.")
    livres = {"fracao_min_pct": 0.0, "fracao_max_pct": 100.0}
    return [m.model_copy(update=livres) if m.nome in pedidos else m for m in mats], np.array(linhas)


def _fixar_otimos(req: RequisicaoTraco, exceto: str | None = None):
    """
    Troca cada adição com otimizar = true pelo seu teor ótimo já calculado.
    Com mais de uma, resolve na ordem da lista: as anteriores já fixas e as seguintes livres.
    Devolve (substituições só com teores fixos, resumo dos ótimos, avisos).
    """
    fixas = [s for s in req.substituicoes if not s.otimizar and s.material != exceto]
    resumo, avisos = [], []
    comum = {k: getattr(req, k) for k in ("materiais", "curva", "dosagem", "norma", "bombeamento")}
    for s in req.substituicoes:
        if not s.otimizar or s.material == exceto:
            continue
        # model_construct: validar de novo marcaria as curvas estimadas como "ensaio"
        o = substituicao_otima(RequisicaoSubstituicaoOtima.model_construct(
            **comum, substituicoes=fixas, material=s.material, base=s.base,
            teor_max_pct=s.teor_max_pct, passo_pct=max(min(1.0, s.teor_max_pct / 10), s.teor_max_pct / 60)))
        fixas = [*fixas, ItemSubstituicao(material=s.material, base=s.base, teor_pct=o.teor_otimo_pct)]
        no_limite = o.faixa_otima_pct[1] >= o.resultados[-1].teor_pct
        resumo.append({"material": s.material, "base": s.base, "teor_pct": o.teor_otimo_pct,
                       "faixa_pct": o.faixa_otima_pct, "no_limite": no_limite})
        if no_limite:
            avisos.append(f"{s.material}: o teor ótimo chegou ao máximo permitido na busca "
                          f"({_br(s.teor_max_pct)} %). Um teor maior ainda poderia ajustar melhor à curva.")
        if o.teor_otimo_pct == 0:
            avisos.append(f"{s.material}: o teor ótimo deu 0 %, então a adição ficou fora do traço.")
    return fixas, resumo, avisos


def _teores(mats, massas, volumes, mascara) -> list[dict]:
    """Participação de cada aglomerante no total, em massa e em volume."""
    mt, vt = float((massas * mascara).sum()), float((volumes * mascara).sum())
    if mt <= 0:
        return []
    return [{"material": m.nome, "massa_pct": round(float(mk / mt * 100), 2), "volume_pct": round(float(v / vt * 100), 2)}
            for m, mk, v, c in zip(mats, massas, volumes, mascara) if c]


def _estado_fresco(mats, dos, mascara, q, bombeamento) -> tuple[dict, dict | None]:
    """IPS, MPT, finos e, no modo bombeável, a verificação das recomendações."""
    massas = dos["massas_kg"]
    volumes = massas / np.array([m.massa_especifica for m in mats])
    liquido = dos["volume_agua_m3"] + dos["volume_aditivo_m3"]
    r = reologia.ips_mpt(mats, volumes, liquido)
    finos = sum(float(mk) * float(reologia.passante_em(m, reologia.D_CORTE_UM)) / 100 for m, mk in zip(mats, massas))
    fresco = {
        "ips_um": None if r["ips_um"] is None else round(r["ips_um"], 4),
        "mpt_um": None if r["mpt_um"] is None else round(r["mpt_um"], 2),
        "finos_lt_125um_kg_m3": round(finos, 1),
        "argamassa_fina_l_m3": round((r["volume_finos_m3"] + liquido) * 1000, 1),
    }
    verif = None
    if bombeamento:
        verif = bomb.verificar(mats, massas, volumes, liquido, q, mascara,
                               bombeamento.diametro_tubo_mm, bombeamento.tipo_agregado)
    return fresco, verif


def _br(v: float) -> str:
    """Número com vírgula decimal, sem zeros à direita."""
    return f"{v:g}".replace(".", ",")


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
    fixas, otimos, av_otimos = _fixar_otimos(req)
    try:
        dmin, dmax, grade, matriz, avisos = _preparar(mats, req.curva)
        mascara, av_cim = _mascara_nbr(mats)
        avisos += av_cim + av_otimos
        mats, igualdades = _fixar_teores(mats, fixas, mascara)
        (alvo, fracoes, mistura, ajuste, dos), aviso_norma, info_consumo = _resolver_com_norma(
            mats, grade, matriz, dmin, dmax, req.curva.q, d, req.norma, mascara, igualdades)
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
    fresco, verif_bomb = _estado_fresco(mats, dos, mascara, req.curva.q, req.bombeamento)
    for nome, chave in (("IPS", "ips_um"), ("MPT", "mpt_um")):
        if fresco[chave] is not None and fresco[chave] <= 0:
            avisos.append(f"{nome} negativo: a água/pasta não preenche os vazios entre as partículas; a mistura não flui.")
    if fresco["ips_um"] is not None and 0 < fresco["ips_um"] < reologia.IPS_CONFORTO_UM:
        avisos.append(f"IPS de {_br(fresco['ips_um'])} µm: pouca água para separar os finos. A literatura sugere no mínimo "
                      "0,04 a 0,10 µm. Reduza a adição mais fina ou aumente a relação a/ag.")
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
        aditivos=[{"nome": a.nome, "teor_pct": a.teor_pct, "consumo_kg_m3": round(a.teor_pct / 100 * m_ag, 2),
                   "volume_l_m3": round(a.teor_pct / 100 * m_ag / a.massa_especifica * 1000, 2)}
                  for a in d.lista_aditivos()],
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
        reologia=fresco,
        teores_otimos=otimos,
        teores_adicoes=_teores(mats, dos["massas_kg"],
                               dos["massas_kg"] / np.array([m.massa_especifica for m in mats]), mascara),
        bombeamento=verif_bomb,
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
    fixas, otimos, av_otimos = _fixar_otimos(req)
    try:
        dmin, dmax, grade, matriz, avisos = _preparar(mats, req.curva)
        mascara, av_cim = _mascara_nbr(mats)
        avisos += av_cim + av_otimos
        mats, igualdades = _fixar_teores(mats, fixas, mascara)
    except ErroCalculo as e:
        raise HTTPException(422, str(e))

    rho = np.array([m.massa_especifica for m in mats])
    aglom = np.array([m.eh_aglomerante for m in mats])
    log_grade = np.log(grade)
    d_finos = float(np.clip(125.0, dmin, dmax))

    resultados: list[ItemVarredura] = []
    ressalvas: dict[float, int] = {}  # itens de bombeamento fora do recomendado, por q
    for q in qs:
        try:
            (alvo, fracoes, mistura, ajuste, dos), aviso_norma, info_consumo = _resolver_com_norma(
                mats, grade, matriz, dmin, dmax, float(q), d, req.norma, mascara, igualdades)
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
        fresco, verif_bomb = _estado_fresco(mats, dos, mascara, float(q), req.bombeamento)
        if verif_bomb:
            ressalvas[float(q)] = sum(i["situacao"] != "ok" for i in verif_bomb["itens"])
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
                ips_um=fresco["ips_um"],
                mpt_um=fresco["mpt_um"],
                finos_lt_125um_kg_m3=fresco["finos_lt_125um_kg_m3"],
                situacao_bombeamento=verif_bomb["situacao"] if verif_bomb else None,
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

    q_bomb = None
    if req.bombeamento:
        # menos ressalvas primeiro; no empate, o melhor ajuste
        candidatos = [r for r in resultados if r.situacao_bombeamento != "fora"]
        if candidatos:
            q_bomb = min(candidatos, key=lambda r: (ressalvas[r.q], -r.r2)).q
            n = ressalvas[q_bomb]
            obs.insert(0, f"Para bombear, use q = {_br(q_bomb)}: " + (
                "atende a todas as recomendações." if n == 0 else
                f"é o que tem menos ressalvas ({n}). Calcule o traço com esse q para ver quais são."))
        else:
            obs.insert(0, "Nenhum q da faixa atende às recomendações de bombeamento. Calcule o traço para ver o que falta.")

    for o in otimos:
        obs.append(f"{o['material']}: teor fixo de {_br(o['teor_pct'])} % em {o['base']}, o ótimo para q = {_br(req.curva.q)}.")

    return RespostaVarreduraQ(
        parametros={"q_min": req.q_min, "q_max": req.q_max, "passo": req.passo,
                    "dmin_um": dmin, "dmax_um": dmax, **d.model_dump()},
        resultados=resultados,
        q_melhor_ajuste=melhor.q,
        q_recomendado_bombeavel=q_bomb,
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
    fixas, otimos, av_otimos = _fixar_otimos(req)
    avisos += av_otimos

    def calcular(lista, material, cenario):
        dmin, dmax, grade, matriz, _ = _preparar(lista, req.curva)
        lista, igualdades = _fixar_teores(lista, fixas, mascara)
        (alvo, fracoes, mistura, ajuste, dos), _, _ = _resolver_com_norma(
            lista, grade, matriz, dmin, dmax, req.curva.q, d, req.norma, mascara, igualdades)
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


@app.post("/traco/substituicao-otima", response_model=RespostaSubstituicaoOtima)
def substituicao_otima(req: RequisicaoSubstituicaoOtima):
    """
    Testa vários teores de uma adição no lugar do cimento e aponta o ótimo.

    criterio = "empacotamento" (padrão): o teor de menor desvio em relação à curva. Entre os
    que ficam a até 0,5 % desse desvio, vence o de maior MPT e, se ainda empatar, o de maior IPS.

    criterio = "pesos": o teor de maior índice
        p_emp · (menor desvio / desvio) + p_ips · (IPS / maior IPS) + p_mpt · (MPT / maior MPT)

    Os dois são critérios deste projeto, não de norma. Nenhum considera resistência,
    atividade pozolânica, calor ou durabilidade.
    """
    if req.teor_min_pct >= req.teor_max_pct:
        raise HTTPException(422, "O teor mínimo deve ser menor que o máximo.")
    teores = np.round(np.arange(req.teor_min_pct, req.teor_max_pct + 1e-9, req.passo_pct), 3)
    if len(teores) < 2 or len(teores) > 61:
        raise HTTPException(422, "Use entre 2 e 61 teores: ajuste a faixa ou o passo.")

    mats, d = req.materiais, req.dosagem
    outros, _, _ = _fixar_otimos(req, exceto=req.material)
    itens, falhas = [], []
    try:
        dmin, dmax, grade, matriz, avisos = _preparar(mats, req.curva)
        mascara, av_cim = _mascara_nbr(mats)
        avisos += av_cim
        # valida nomes e materiais uma vez, para o erro não se repetir em cada teor
        _fixar_teores(mats, [*outros, ItemSubstituicao(material=req.material, base=req.base, teor_pct=0)], mascara)
    except ErroCalculo as e:
        raise HTTPException(422, str(e))

    rho = np.array([m.massa_especifica for m in mats])
    for t in teores:
        subs = [*outros, ItemSubstituicao(material=req.material, base=req.base, teor_pct=float(t))]
        try:
            mats_t, igualdades = _fixar_teores(mats, subs, mascara)
            (_, _, _, ajuste, dos), _, _ = _resolver_com_norma(
                mats_t, grade, matriz, dmin, dmax, req.curva.q, d, req.norma, mascara, igualdades)
        except ErroCalculo as e:
            falhas.append((float(t), str(e)))
            continue
        fresco, verif = _estado_fresco(mats, dos, mascara, req.curva.q, req.bombeamento)
        m_ag = _consumo_nbr(dos, mascara)
        teor = next(x for x in _teores(mats, dos["massas_kg"], dos["massas_kg"] / rho, mascara)
                    if x["material"] == req.material)
        itens.append(ItemSubstituicaoOtima(
            teor_pct=float(t), teor_massa_pct=teor["massa_pct"], teor_volume_pct=teor["volume_pct"], indice=0,
            r2=round(ajuste["r2"], 4),
            desvio_rms_pp=round(float(np.sqrt(ajuste["soma_quadrados_residuos"] / len(grade))), 3),
            ips_um=fresco["ips_um"], mpt_um=fresco["mpt_um"],
            consumo_aglomerante_nbr_kg_m3=round(m_ag, 1), agua_kg_m3=round(dos["agua_kg"], 1),
            finos_lt_125um_kg_m3=fresco["finos_lt_125um_kg_m3"],
            situacao_bombeamento=verif["situacao"] if verif else None,
            atende_nbr12655=nbr.verificar(req.norma.tipo_concreto, req.norma.classe_agressividade, m_ag,
                                          dos["agua_kg"], req.norma.fck_mpa)["atende"] if req.norma else None,
            materiais={m.nome: round(float(mk), 1) for m, mk in zip(mats, dos["massas_kg"])},
        ))
    if not itens:
        raise HTTPException(422, f"Nenhum teor pôde ser calculado. {falhas[0][1]}")
    if falhas:
        avisos.append(f"Teores sem solução ({', '.join(f'{_br(t)} %' for t, _ in falhas)}): {falhas[0][1]}")

    por_empacotamento = req.criterio == "empacotamento"
    pesos = {"empacotamento": 1.0, "ips": 0.0, "mpt": 0.0} if por_empacotamento else req.pesos.model_dump()
    total = sum(pesos.values())
    pesos = {k: v / total for k, v in pesos.items()}
    desvio_min = max(min(i.desvio_rms_pp for i in itens), 0.001)
    ips_max = max(i.ips_um or 0 for i in itens)
    mpt_max = max(i.mpt_um or 0 for i in itens)

    def razao(v, maximo):
        return max(v or 0, 0) / maximo if maximo > 0 else 0.0

    for i in itens:
        i.indice = round(pesos["empacotamento"] * desvio_min / max(i.desvio_rms_pp, 0.001)
                         + pesos["ips"] * razao(i.ips_um, ips_max) + pesos["mpt"] * razao(i.mpt_um, mpt_max), 4)

    # quando há verificações ligadas, só concorrem os teores que as atendem (se houver algum)
    # e os que têm água para separar os finos
    aptos = [i for i in itens if i.situacao_bombeamento != "fora" and i.atende_nbr12655 is not False
             and (i.ips_um is None or i.ips_um >= reologia.IPS_MINIMO_UM)]
    obs = []
    if not aptos:
        obs.append("Nenhum teor atende a todas as verificações (bombeamento, NBR 12655 e IPS mínimo); "
                   "o ótimo abaixo compara os teores mesmo assim.")
    elif len(aptos) < len(itens):
        obs.append("Teores que não atendem ao bombeamento, à NBR 12655 ou ao IPS mínimo ficaram fora da escolha do ótimo.")
    aptos = aptos or itens
    if por_empacotamento:
        limite = min(i.desvio_rms_pp for i in aptos) * TOLERANCIA_EMPATE
        empatados = [i for i in aptos if i.desvio_rms_pp <= limite]
        otimo = max(empatados, key=lambda i: (i.mpt_um or 0, i.ips_um or 0))
        bom = [i in empatados for i in itens]
    else:
        otimo = max(aptos, key=lambda i: i.indice)
        bom = [i in aptos and i.indice >= otimo.indice - 0.01 for i in itens]
    # faixa contígua em torno do ótimo
    k = k0 = k1 = itens.index(otimo)
    while k0 > 0 and bom[k0 - 1]:
        k0 -= 1
    while k1 < len(itens) - 1 and bom[k1 + 1]:
        k1 += 1

    obs.insert(0, f"Teor ótimo de {req.material}: {_br(otimo.teor_pct)} % em {req.base} do total de aglomerantes "
                  f"({_br(otimo.teor_massa_pct)} % em massa, {_br(otimo.teor_volume_pct)} % em volume).")
    if itens[k0].teor_pct != itens[k1].teor_pct:
        obs.append(f"Entre {_br(itens[k0].teor_pct)} % e {_br(itens[k1].teor_pct)} % o resultado é praticamente o mesmo.")
    if por_empacotamento and len(empatados) > 1:
        obs.append("Entre teores com o mesmo ajuste à curva, foi escolhido o de maior MPT (mistura mais fluida).")
    if k1 == len(itens) - 1:
        obs.append("O ótimo chegou ao maior teor testado: quem limita é a faixa escolhida, e não o empacotamento.")
    elif otimo.teor_pct == 0:
        obs.append("Por este critério, a adição não melhora a mistura. Ela ainda pode valer por resistência ou durabilidade.")
    obs.append("O cálculo mantém a relação a/ag constante. Resistência, atividade pozolânica e "
               "demanda de aditivo precisam ser conferidas na betonada experimental.")

    por_criterio = {"empacotamento": min(itens, key=lambda i: i.desvio_rms_pp).teor_pct,
                    "ips": max(itens, key=lambda i: i.ips_um or 0).teor_pct if ips_max > 0 else None,
                    "mpt": max(itens, key=lambda i: i.mpt_um or 0).teor_pct if mpt_max > 0 else None}
    if not por_empacotamento and len({t for t in por_criterio.values() if t is not None}) > 1:
        obs.append("Os critérios apontam teores diferentes (" + ", ".join(
            f"{n}: {_br(por_criterio[c])} %" for n, c in (("empacotamento", "empacotamento"), ("IPS", "ips"), ("MPT", "mpt"))
            if por_criterio[c] is not None) + "), então o ótimo depende dos pesos escolhidos.")
    return RespostaSubstituicaoOtima(
        material=req.material, base=req.base, criterio=req.criterio, pesos={k: round(v, 3) for k, v in pesos.items()},
        teor_otimo_pct=otimo.teor_pct, faixa_otima_pct=[itens[k0].teor_pct, itens[k1].teor_pct],
        otimos_por_criterio=por_criterio, resultados=itens, observacoes=obs, avisos=avisos,
    )
