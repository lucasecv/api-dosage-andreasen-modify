import json
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from app import empacotamento as emp
from app.main import app

cliente = TestClient(app)
EXEMPLO = json.loads((Path(__file__).parent.parent / "exemplos" / "traco_exemplo.json").read_text(encoding="utf-8"))


def test_curva_extremos():
    c = emp.curva_andreasen_modificada([1, 1000], 1, 1000, 0.25)
    assert np.allclose(c, [0, 100])


def test_curva_valor_conhecido():
    # q=0.5, Dmin=0, aproximando Fuller: D=250 em Dmax=1000 -> ~50 %
    c = emp.curva_andreasen_modificada([250], 1e-9, 1000, 0.5)[0]
    assert abs(c - 50) < 0.01


def test_otimizacao_recupera_mistura_exata():
    grade = emp.grade_logaritmica(1, 1000, 50)
    a = emp.interpolar_passante([1, 30], [0, 100], grade)
    b = emp.interpolar_passante([10, 1000], [0, 100], grade)
    m = np.column_stack([a, b])
    alvo = m @ np.array([0.3, 0.7])
    f = emp.otimizar_proporcoes(m, alvo, [(0, 1), (0, 1)])
    assert np.allclose(f, [0.3, 0.7], atol=1e-4)


def test_endpoint_traco():
    r = cliente.post("/traco", json=EXEMPLO)
    assert r.status_code == 200, r.text
    d = r.json()
    soma = sum(m["fracao_volume_solidos_pct"] for m in d["materiais"])
    assert abs(soma - 100) < 0.01
    v = d["volumes_m3"]
    assert abs(sum(v.values()) - 1) < 1e-3
    assert abs(d["agua_kg_m3"] / d["consumo_aglomerante_kg_m3"] - 0.45) < 1e-2
    silica = next(m for m in d["materiais"] if m["nome"] == "Sílica ativa")
    assert silica["fracao_volume_solidos_pct"] <= 3.0001


def test_sem_aglomerante_da_erro():
    req = json.loads(json.dumps(EXEMPLO))
    for m in req["materiais"]:
        m["eh_aglomerante"] = False
    assert cliente.post("/traco", json=req).status_code == 422


def test_endpoint_curva_alvo():
    r = cliente.post("/curva-alvo", json={"q": 0.25, "dmin_um": 0.1, "dmax_um": 19000, "n_pontos": 10})
    assert r.status_code == 200
    pts = r.json()
    assert pts[0]["alvo_pct"] == 0 and abs(pts[-1]["alvo_pct"] - 100) < 1e-6


def test_rrsb_recupera_quantis():
    from app import curvas_finos as cf
    x, n = cf.rrsb_por_quantis(d10=1.5, d90=30)
    t, p = cf.gerar_curva_rrsb(x, n, 200)
    grade = np.array([1.5, 30.0])
    assert np.allclose(emp.interpolar_passante(t, p, grade), [10, 90], atol=0.5)


def test_material_sem_granulometria():
    req = json.loads((Path(__file__).parent.parent / "exemplos" / "varredura_q_sem_ensaio_finos.json").read_text(encoding="utf-8"))
    r = cliente.post("/traco", json=req)
    assert r.status_code == 200, r.text
    assert any("não medida" in a for a in r.json()["avisos"])


def test_material_sem_nenhuma_curva_da_erro():
    req = json.loads(json.dumps(EXEMPLO))
    for k in ("tamanhos_um", "passante_pct"):
        req["materiais"][0].pop(k)
    assert cliente.post("/traco", json=req).status_code == 422


def test_varredura_q():
    req = json.loads((Path(__file__).parent.parent / "exemplos" / "varredura_q_sem_ensaio_finos.json").read_text(encoding="utf-8"))
    r = cliente.post("/traco/varredura-q", json=req)
    assert r.status_code == 200, r.text
    d = r.json()
    assert [x["q"] for x in d["resultados"]] == [0.21, 0.23, 0.25, 0.27, 0.29, 0.31]
    finos = [x["fracao_finos_lt_125um_pct"] for x in d["resultados"]]
    assert finos[0] > finos[-1]  # q menor -> mais finos


# ----------------------------------------------------------------- NBR 12655
def _com_norma(classe, ajustar=True, a_ag=0.45, fck=None):
    req = json.loads(json.dumps(EXEMPLO))
    req["dosagem"]["relacao_agua_aglomerante"] = a_ag
    req["norma"] = {"classe_agressividade": classe, "tipo_concreto": "CA", "ajustar_consumo": ajustar}
    if fck is not None:
        req["norma"]["fck_mpa"] = fck
    return req


def test_silica_conta_e_filer_nao_conta_na_nbr():
    req = json.loads(json.dumps(EXEMPLO))
    req["materiais"].append({"nome": "Fíler calcário", "massa_especifica": 2700, "eh_aglomerante": True,
                             "curva_tipica": "filer_calcario", "fracao_min_pct": 3, "fracao_max_pct": 5})
    d = cliente.post("/traco", json=req).json()
    kg = {m["nome"]: m["consumo_kg_m3"] for m in d["materiais"]}
    cim = next(v for k, v in kg.items() if k.startswith("Cimento"))
    assert abs(d["consumo_aglomerante_nbr_kg_m3"] - (cim + kg["Sílica ativa"])) < 0.3
    assert any("fíler inerte" in a for a in d["avisos"])


def test_nbr_sem_ajuste_aponta_falha_e_com_ajuste_atende():
    # q alto -> menos finos -> consumo de aglomerante abaixo de 360 kg/m³ (classe IV)
    req_sem, req_com = _com_norma("IV", ajustar=False), _com_norma("IV", ajustar=True)
    req_sem["curva"]["q"] = req_com["curva"]["q"] = 0.34
    sem = cliente.post("/traco", json=req_sem).json()
    com = cliente.post("/traco", json=req_com).json()
    item = lambda d: next(i for i in d["nbr12655"]["itens"] if "Consumo" in i["requisito"])
    assert not item(sem)["atende"]
    assert item(com)["atende"]
    assert abs(com["consumo_aglomerante_nbr_kg_m3"] - 360) < 2  # ajuste no limite, não acima
    assert com["ajuste"]["r2"] <= sem["ajuste"]["r2"] + 1e-6
    assert abs(sum(com["volumes_m3"].values()) - 1) < 1e-3


def test_nbr_ac_e_fck():
    d = cliente.post("/traco", json=_com_norma("IV", a_ag=0.60, fck=30)).json()
    reprovados = {i["requisito"] for i in d["nbr12655"]["itens"] if not i["atende"]}
    assert "Relação água/aglomerante máxima" in reprovados
    assert "Classe mínima de resistência (fck, MPa)" in reprovados
    assert d["nbr12655"]["atende"] is False


def test_varredura_com_norma():
    req = _com_norma("III")
    req.update({"q_min": 0.22, "q_max": 0.26, "passo": 0.02})
    r = cliente.post("/traco/varredura-q", json=req)
    assert r.status_code == 200, r.text
    for item in r.json()["resultados"]:
        assert item["consumo_aglomerante_nbr_kg_m3"] >= 319.5


def test_tabela_nbr():
    t = cliente.get("/nbr12655").json()
    assert t["requisitos"]["CA"]["II"]["consumo_min_kg_m3"] == 280


# ----------------------------------------------------------------- finos sem ensaio
from app import curvas_finos as cf


def test_correlacao_blaine_exemplo_publicado():
    # exemplo: x' = 30,03 µm, n = 1,16, ρ = 3,15 -> ≈ 3028 cm²/g
    assert abs(cf.blaine_de_rrsb(30.03, 1.16, 3.15) - 3028) < 10
    x, _ = cf.rrsb_por_blaine(3028, 3.15, 1.16)
    assert abs(x - 30.03) < 0.1


def _exemplo_blaine():
    req = json.loads(json.dumps(EXEMPLO))
    cim = req["materiais"][0]
    for k in ("tamanhos_um", "passante_pct"):
        cim.pop(k)
    cim["blaine_cm2_g"] = 4500
    req["materiais"][1] = {"nome": "Sílica ativa", "massa_especifica": 2200, "eh_aglomerante": True,
                           "curva_tipica": "silica_ativa", "fracao_max_pct": 3}
    return req


def test_traco_com_blaine():
    r = cliente.post("/traco", json=_exemplo_blaine())
    assert r.status_code == 200, r.text
    assert any("Blaine" in a for a in r.json()["avisos"])


def test_curvas_tipicas_brasileiras():
    t = cliente.get("/curvas-tipicas").json()
    for k in ("cimento_cp_ii_f", "cimento_cp_ii_e", "cimento_cp_ii_z", "cimento_cp_iv"):
        assert k in t


def test_sensibilidade():
    req = _exemplo_blaine()
    req["norma"] = {"classe_agressividade": "II"}
    r = cliente.post("/traco/sensibilidade", json=req)
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["cenarios"]) == 4  # 2 materiais estimados × 2 cenários
    assert d["conclusao"].startswith("Sensibilidade")
    for c in d["cenarios"]:
        assert c["consumo_aglomerante_nbr_kg_m3"] >= 279.5


def test_sensibilidade_tudo_ensaio():
    req = json.loads(json.dumps(EXEMPLO))
    d = cliente.post("/traco/sensibilidade", json=req).json()
    assert d["cenarios"] == []


def test_interface_web():
    r = cliente.get("/")
    assert r.status_code == 200 and "Dosagem de concreto" in r.text


def test_usa_o_maior_consumo_e_mostra_os_dois():
    req = _com_norma("IV")
    req["curva"]["q"] = 0.34
    d = cliente.post("/traco", json=req).json()
    c = d["consumo_aglomerante_comparacao"]
    assert c["usado"] == "norma" and c["minimo_norma_kg_m3"] == 360
    assert c["empacotamento_kg_m3"] < 360
    assert abs(d["consumo_aglomerante_nbr_kg_m3"] - 360) < 2

    d2 = cliente.post("/traco", json=_com_norma("I")).json()
    c2 = d2["consumo_aglomerante_comparacao"]
    assert c2["usado"] == "empacotamento"
    assert c2["empacotamento_kg_m3"] > c2["minimo_norma_kg_m3"]
    assert abs(d2["consumo_aglomerante_nbr_kg_m3"] - c2["empacotamento_kg_m3"]) < 0.2


# ----------------------------------------------------------------- IPS/MPT e bombeamento
from app import bombeamento as bomb
from app import reologia
from app.esquemas import Material


def test_porosidade_westman_hugill():
    # uma só classe: perto da porosidade de esferas iguais
    assert abs(reologia.porosidade_westman_hugill([1.0]) - 0.40 * (1 - 1 / reologia.ALFA)) < 1e-12
    # distribuição ideal (Andreasen infinita com q = 0,37): porosidade quase nula
    r = reologia.RAZAO_CLASSES ** -0.37
    x = (1 - r) * r ** np.arange(400)
    assert reologia.porosidade_westman_hugill(x) < 1e-6


def test_ips_mpt_confere_com_a_equacao():
    # dois materiais quase monodispersos: 10 µm e 1000 µm
    a = Material(nome="fino", massa_especifica=3000, tamanhos_um=[9.9, 10.1], passante_pct=[0, 100])
    b = Material(nome="grosso", massa_especifica=2700, tamanhos_um=[990, 1010], passante_pct=[0, 100])
    r = reologia.ips_mpt([a, b], [0.15, 0.60], 0.25)
    por = reologia.porosidade_westman_hugill([1.0])
    ips = 2 / (6 / 10) * (0.40 / 0.15 - 1 / (1 - por))
    mpt = 2 / (6 / 1000) * (1 / 0.60 - 1 / (1 - por))
    assert abs(r["ips_um"] / ips - 1) < 0.1  # o diâmetro médio da classe ⁴√2 difere até ~9 %
    assert abs(r["mpt_um"] / mpt - 1) < 0.1


def _bombeavel(**extra):
    req = json.loads(json.dumps(EXEMPLO))
    req["bombeamento"] = {"diametro_tubo_mm": 125, "tipo_agregado": "britado", **extra}
    return req


def _item(d, texto):
    return next(i for i in d["bombeamento"]["itens"] if texto in i["requisito"])


def test_bombeamento_so_quando_pedido():
    d = cliente.post("/traco", json=EXEMPLO).json()
    assert d["bombeamento"] is None
    assert d["reologia"]["ips_um"] > 0 and d["reologia"]["mpt_um"] > 0


def test_bombeamento_dmax_contra_tubo():
    # Dmax 19 mm: tubo 125 atende a NBR (1/4), tubo 60 só o ACI (1/3), tubo 50 nenhum
    for tubo, esperado in ((125, "ok"), (60, "atencao"), (50, "fora")):
        d = cliente.post("/traco", json=_bombeavel(diametro_tubo_mm=tubo)).json()
        i = _item(d, "Dmax do agregado")
        assert i["valor"] == 19 and i["situacao"] == esperado
    assert d["bombeamento"]["situacao"] == "fora"


def test_bombeamento_q_e_finos():
    req = _bombeavel()
    req["curva"]["q"] = 0.34
    d = cliente.post("/traco", json=req).json()
    assert _item(d, "Módulo q")["situacao"] == "fora"
    assert _item(d, "Finos <")["situacao"] == "fora"


def test_varredura_recomenda_q_bombeavel():
    d = cliente.post("/traco/varredura-q", json={**_bombeavel(), "q_min": 0.21, "q_max": 0.35, "passo": 0.02}).json()
    sit = {r["q"]: r["situacao_bombeamento"] for r in d["resultados"]}
    assert sit[d["q_recomendado_bombeavel"]] != "fora"
    assert sit[0.35] == "fora"
    assert 0.21 <= d["q_recomendado_bombeavel"] <= 0.26


# ----------------------------------------------------------------- substituição do cimento
def _teor(d, nome="Sílica ativa"):
    return next(t for t in d["teores_adicoes"] if t["material"] == nome)


def test_substituicao_fixa_massa_e_volume():
    for base, chave in (("massa", "massa_pct"), ("volume", "volume_pct")):
        req = _com_norma("IV")
        req["curva"]["q"] = 0.34  # força também o ajuste do consumo mínimo
        req["substituicoes"] = [{"material": "Sílica ativa", "base": base, "teor_pct": 8}]
        r = cliente.post("/traco", json=req)
        assert r.status_code == 200, r.text
        d = r.json()
        assert abs(_teor(d)[chave] - 8) < 0.02
        assert abs(d["consumo_aglomerante_nbr_kg_m3"] - 360) < 2
        assert abs(sum(d["volumes_m3"].values()) - 1) < 1e-3


def test_teor_fixo_ignora_limites_da_adicao():
    req = json.loads(json.dumps(EXEMPLO))  # sílica com fracao_max_pct = 3
    req["substituicoes"] = [{"material": "Sílica ativa", "teor_pct": 25}]
    d = cliente.post("/traco", json=req).json()
    assert abs(_teor(d)["massa_pct"] - 25) < 0.02
    assert next(m for m in d["materiais"] if m["nome"] == "Sílica ativa")["fracao_volume_solidos_pct"] > 3


def test_substituicao_invalida():
    for subs in ([{"material": "Areia fina", "teor_pct": 10}],
                 [{"material": "Não existe", "teor_pct": 10}],
                 [{"material": "Sílica ativa", "teor_pct": 10}, {"material": "Cimento CP V-ARI", "teor_pct": 90}]):
        assert cliente.post("/traco", json={**EXEMPLO, "substituicoes": subs}).status_code == 422


def test_substituicao_otima():
    req = {**_bombeavel(), "material": "Sílica ativa", "teor_max_pct": 15}
    r = cliente.post("/traco/substituicao-otima", json=req)
    assert r.status_code == 200, r.text
    d = r.json()
    assert [i["teor_pct"] for i in d["resultados"]] == list(range(16))
    assert all(abs(i["teor_massa_pct"] - i["teor_pct"]) < 0.02 for i in d["resultados"])
    otimo = next(i for i in d["resultados"] if i["teor_pct"] == d["teor_otimo_pct"])
    aptos = [i for i in d["resultados"] if i["situacao_bombeamento"] != "fora"]
    menor = min(i["desvio_rms_pp"] for i in aptos)
    empatados = [i for i in aptos if i["desvio_rms_pp"] <= menor * 1.005]
    assert otimo["mpt_um"] == max(i["mpt_um"] for i in empatados)
    assert d["faixa_otima_pct"][0] <= d["teor_otimo_pct"] <= d["faixa_otima_pct"][1]


def test_substituicao_otima_com_um_so_peso():
    base = {**EXEMPLO, "material": "Sílica ativa", "teor_max_pct": 15}
    for criterio in ("empacotamento", "ips", "mpt"):
        pesos = {"empacotamento": 0, "ips": 0, "mpt": 0, criterio: 1}
        d = cliente.post("/traco/substituicao-otima", json={**base, "criterio": "pesos", "pesos": pesos}).json()
        assert d["teor_otimo_pct"] == d["otimos_por_criterio"][criterio]
    zero = {"empacotamento": 0, "ips": 0, "mpt": 0}
    assert cliente.post("/traco/substituicao-otima", json={**base, "pesos": zero}).status_code == 422


# ----------------------------------------------------------------- Dmin automático
def test_dmin_automatico_ignora_cauda_estimada():
    req = _exemplo_blaine()
    d = cliente.post("/traco", json=req).json()
    assert d["parametros"]["dmin_um"] == 0.1
    assert any("Dmin automático" in a for a in d["avisos"])
    # o valor informado e o de ensaio continuam valendo
    req["curva"]["dmin_um"] = 0.02
    assert cliente.post("/traco", json=req).json()["parametros"]["dmin_um"] == 0.02
    assert cliente.post("/traco", json=EXEMPLO).json()["parametros"]["dmin_um"] == 0.05


def test_traco_com_teor_otimo_fixado():
    for req in (json.loads(json.dumps(EXEMPLO)), _exemplo_blaine()):  # curvas de ensaio e estimadas
        busca = cliente.post("/traco/substituicao-otima", json={**req, "material": "Sílica ativa", "teor_max_pct": 30}).json()
        r = cliente.post("/traco", json={**req, "substituicoes": [{"material": "Sílica ativa", "otimizar": True}]})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["teores_otimos"][0]["teor_pct"] == busca["teor_otimo_pct"]
        assert abs(_teor(d)["massa_pct"] - busca["teor_otimo_pct"]) < 0.02
        linha = next(i for i in busca["resultados"] if i["teor_pct"] == busca["teor_otimo_pct"])
        assert d["ajuste"]["r2"] == linha["r2"]  # o traço é o mesmo da busca


def test_teor_otimo_no_limite_avisa():
    req = {**EXEMPLO, "substituicoes": [{"material": "Sílica ativa", "otimizar": True, "teor_max_pct": 5}]}
    d = cliente.post("/traco", json=req).json()
    assert d["teores_otimos"][0]["teor_pct"] == 5 and d["teores_otimos"][0]["no_limite"]
    assert any("máximo permitido" in a for a in d["avisos"])
    sem_teor = {**EXEMPLO, "substituicoes": [{"material": "Sílica ativa"}]}
    assert cliente.post("/traco", json=sem_teor).status_code == 422


# ----------------------------------------------------------------- vários aditivos
def test_varios_aditivos():
    req = json.loads(json.dumps(EXEMPLO))
    req["dosagem"] = {"relacao_agua_aglomerante": 0.45, "teor_ar_pct": 2, "aditivos": [
        {"nome": "Superplastificante", "teor_pct": 0.8, "massa_especifica": 1080},
        {"nome": "Retardador", "teor_pct": 0.3, "massa_especifica": 1200}]}
    r = cliente.post("/traco", json=req)
    assert r.status_code == 200, r.text
    d = r.json()
    mag = d["consumo_aglomerante_kg_m3"]
    assert [a["nome"] for a in d["aditivos"]] == ["Superplastificante", "Retardador"]
    assert abs(d["aditivos"][0]["consumo_kg_m3"] - 0.008 * mag) < 0.01
    assert abs(d["aditivo_kg_m3"] - 0.011 * mag) < 0.02
    assert abs(d["volumes_m3"]["aditivo"] - mag * (0.008 / 1080 + 0.003 / 1200)) < 1e-4
    assert abs(sum(d["volumes_m3"].values()) - 1) < 1e-3


def test_aditivo_unico_continua_igual():
    novo = json.loads(json.dumps(EXEMPLO))
    novo["dosagem"].pop("teor_aditivo_pct")
    novo["dosagem"]["aditivos"] = [{"nome": "Aditivo", "teor_pct": 0.8}]
    a, b = (cliente.post("/traco", json=x).json() for x in (EXEMPLO, novo))
    assert a["materiais"] == b["materiais"] and a["aditivos"] == b["aditivos"]
    novo["dosagem"]["teor_aditivo_pct"] = 0.5
    assert cliente.post("/traco", json=novo).status_code == 422


def test_ips_baixo_avisa():
    req = json.loads(json.dumps(_exemplo_blaine()))
    req["dosagem"]["relacao_agua_aglomerante"] = 0.25
    req["substituicoes"] = [{"material": "Sílica ativa", "teor_pct": 15}]
    d = cliente.post("/traco", json=req).json()
    assert d["reologia"]["ips_um"] < 0.10
    assert any("IPS" in a for a in d["avisos"])
