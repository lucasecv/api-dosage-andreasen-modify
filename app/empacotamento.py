"""
Núcleo de cálculo: modelo de Andreasen & Andersen modificado (Funk & Dinger).

    CPFT(D) = 100 * (D^q - Dmin^q) / (Dmax^q - Dmin^q)

CPFT  = porcentagem acumulada passante (em volume)
D     = diâmetro da partícula (µm)
Dmin  = menor diâmetro do sistema (µm)
Dmax  = maior diâmetro do sistema (µm)
q     = módulo de distribuição
        (~0,21-0,25 para concretos autoadensáveis / bombeáveis;
         ~0,25-0,30 para concretos vibrados; 0,37 = máxima densidade teórica)
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import linprog, minimize


def curva_andreasen_modificada(d, dmin: float, dmax: float, q: float) -> np.ndarray:
    """% passante acumulada alvo para os diâmetros d (µm)."""
    if not (0 < dmin < dmax):
        raise ValueError("É necessário 0 < Dmin < Dmax.")
    if q <= 0:
        raise ValueError("O módulo q deve ser positivo.")
    d = np.clip(np.asarray(d, dtype=float), dmin, dmax)
    return 100.0 * (d**q - dmin**q) / (dmax**q - dmin**q)


def grade_logaritmica(dmin: float, dmax: float, n_pontos: int = 80) -> np.ndarray:
    """Diâmetros igualmente espaçados em escala log entre Dmin e Dmax."""
    return np.geomspace(dmin, dmax, n_pontos)


def interpolar_passante(tamanhos, passantes, grade) -> np.ndarray:
    """
    Interpola a granulometria de um material (% passante acumulada) na grade,
    linearmente em log(D). Abaixo do menor tamanho informado: 0 %;
    acima do maior: 100 %.
    """
    t = np.asarray(tamanhos, dtype=float)
    p = np.asarray(passantes, dtype=float)
    ordem = np.argsort(t)
    t, p = t[ordem], p[ordem]
    p = np.maximum.accumulate(np.clip(p, 0, 100))  # garante curva monotônica
    return np.interp(np.log(grade), np.log(t), p, left=0.0, right=100.0)


def otimizar_proporcoes(
    matriz_passantes: np.ndarray,
    curva_alvo: np.ndarray,
    limites: list[tuple[float, float]],
    soma_minima: tuple[np.ndarray, float] | None = None,
    igualdades: np.ndarray | None = None,
) -> np.ndarray:
    """
    Encontra as frações volumétricas (somando 1) que minimizam a soma dos
    quadrados dos resíduos entre a curva da mistura e a curva alvo.

    matriz_passantes: (n_pontos, n_materiais), % passante de cada material.
    limites: (mín, máx) de fração volumétrica de cada material (0-1).
    soma_minima: (máscara, valor) opcional — exige Σ f[máscara] ≥ valor
                 (usado para garantir o consumo mínimo de cimento).
    igualdades: (n_restrições, n_materiais) opcional — exige linha · f = 0 para cada
                linha (usado para fixar o teor de substituição do cimento).
    """
    n = matriz_passantes.shape[1]
    lo = np.array([a for a, _ in limites])
    hi = np.array([b for _, b in limites])
    if lo.sum() > 1 + 1e-9 or hi.sum() < 1 - 1e-9:
        raise ValueError("Os limites mínimo/máximo dos materiais são incompatíveis (não somam 100 %).")

    # trabalha em fração (0-1) e média por ponto para um problema bem escalonado
    A = matriz_passantes / 100.0
    y = curva_alvo / 100.0
    m = A.shape[0]

    def residuo(f):
        return A @ f - y

    def objetivo(f):
        r = residuo(f)
        return float(r @ r) / m

    def gradiente(f):
        return 2.0 * A.T @ residuo(f) / m

    # ponto inicial viável: partir dos mínimos e distribuir o restante
    x0 = lo.copy()
    folga = hi - lo
    if folga.sum() > 0:
        x0 = x0 + folga * (1 - lo.sum()) / folga.sum()

    restricoes = [{"type": "eq", "fun": lambda f: f.sum() - 1.0, "jac": lambda f: np.ones(n)}]
    if soma_minima is not None:
        mascara = np.asarray(soma_minima[0], dtype=float)
        valor = float(soma_minima[1])
        if float((hi * mascara).sum()) < valor - 1e-9:
            raise ValueError("Os limites máximos dos materiais impedem atingir o consumo mínimo de cimento.")
        restricoes.append({"type": "ineq", "fun": lambda f: mascara @ f - valor, "jac": lambda f: mascara})
        x0 = _ponto_inicial_com_soma(lo, hi, mascara, valor, x0)
    if igualdades is not None and len(igualdades):
        E = np.asarray(igualdades, dtype=float)
        restricoes.append({"type": "eq", "fun": lambda f: E @ f, "jac": lambda f: E})
        x0 = _ponto_viavel(lo, hi, E, soma_minima)

    res = minimize(
        objetivo,
        x0,
        jac=gradiente,
        method="SLSQP",
        bounds=list(zip(lo, hi)),
        constraints=restricoes,
        options={"ftol": 1e-12, "maxiter": 1000},
    )
    viavel = abs(res.x.sum() - 1) < 1e-6 and (
        soma_minima is None or float(np.asarray(soma_minima[0], float) @ res.x) >= soma_minima[1] - 1e-6
    ) and np.all(res.x >= lo - 1e-8) and np.all(res.x <= hi + 1e-8) and (
        igualdades is None or np.all(np.abs(np.asarray(igualdades, float) @ res.x) < 1e-6)
    )
    if not (res.success or viavel):
        raise RuntimeError(f"A otimização não convergiu: {res.message}")
    f = np.clip(res.x, 0, None)
    return f / f.sum()


def _ponto_viavel(lo, hi, igualdades, soma_minima=None) -> np.ndarray:
    """Ponto que respeita limites, soma 1, igualdades e soma mínima (programação linear)."""
    n = len(lo)
    res = linprog(
        np.zeros(n),
        A_ub=None if soma_minima is None else -np.asarray(soma_minima[0], float)[None, :],
        b_ub=None if soma_minima is None else [-soma_minima[1] + 1e-9],
        A_eq=np.vstack([np.ones(n), igualdades]),
        b_eq=np.r_[1.0, np.zeros(len(igualdades))],
        bounds=list(zip(lo, hi)),
    )
    if not res.success:
        raise ValueError("O teor de substituição pedido não cabe nos limites mínimo/máximo dos materiais.")
    return res.x


def fracao_maxima(mascara, limites, igualdades=None) -> float:
    """Maior Σ f[máscara] possível dentro dos limites e das igualdades."""
    n = len(limites)
    A = np.ones((1, n)) if igualdades is None else np.vstack([np.ones(n), igualdades])
    res = linprog(-np.asarray(mascara, float), A_eq=A, b_eq=np.r_[1.0, np.zeros(len(A) - 1)], bounds=limites)
    if not res.success:
        raise ValueError("Os limites mínimo/máximo e o teor de substituição são incompatíveis.")
    return float(-res.fun)


def _ponto_inicial_com_soma(lo, hi, mascara, valor, x0):
    """Ajusta o ponto inicial para que Σ f[máscara] ≥ valor, mantendo Σ f = 1."""
    m = mascara > 0
    atual = x0[m].sum()
    if atual >= valor:
        return x0
    x = x0.copy()
    falta = valor - atual
    folga_sobe = (hi - x)[m]
    x[m] += folga_sobe * min(1.0, falta / max(folga_sobe.sum(), 1e-12))
    excesso = x.sum() - 1.0
    folga_desce = (x - lo)[~m]
    if folga_desce.sum() > 0:
        x[~m] -= folga_desce * min(1.0, excesso / folga_desce.sum())
    return x


def metricas_ajuste(curva_mistura: np.ndarray, curva_alvo: np.ndarray) -> dict:
    r = curva_mistura - curva_alvo
    sqr = float(r @ r)
    sqt = float(((curva_alvo - curva_alvo.mean()) ** 2).sum())
    return {
        "soma_quadrados_residuos": sqr,
        "r2": 1 - sqr / sqt if sqt > 0 else 1.0,
        "desvio_maximo_pp": float(np.abs(r).max()),
        "desvio_medio_pp": float(np.abs(r).mean()),
    }


def dosagem_por_m3(
    fracoes_solidos: np.ndarray,
    massas_especificas: np.ndarray,
    eh_aglomerante: np.ndarray,
    relacao_agua_aglomerante: float,
    teor_ar_pct: float,
    teor_aditivo_pct: float = 0.0,
    massa_especifica_aditivo: float = 1100.0,
    massa_especifica_agua: float = 1000.0,
) -> dict:
    """
    Converte frações volumétricas de sólidos em consumo por m³.

    Balanço de volumes (1 m³):
        Vs + Vágua + Var + Vaditivo = 1
    com  Mag (aglomerante) = Vs * B,  B = Σ fi·ρi (somente aglomerantes)
         Vágua    = a/ag · Mag / ρágua
         Vaditivo = ad · Mag / ρaditivo
    """
    B = float((fracoes_solidos * massas_especificas * eh_aglomerante).sum())
    if B <= 0:
        raise ValueError("Nenhum material aglomerante na mistura otimizada.")
    var = teor_ar_pct / 100.0
    ad = teor_aditivo_pct / 100.0
    vs = (1 - var) / (1 + relacao_agua_aglomerante * B / massa_especifica_agua + ad * B / massa_especifica_aditivo)

    massas = fracoes_solidos * vs * massas_especificas
    m_aglom = vs * B
    m_agua = relacao_agua_aglomerante * m_aglom
    m_aditivo = ad * m_aglom
    return {
        "volume_solidos_m3": vs,
        "volume_agua_m3": m_agua / massa_especifica_agua,
        "volume_ar_m3": var,
        "volume_aditivo_m3": m_aditivo / massa_especifica_aditivo,
        "massas_kg": massas,
        "consumo_aglomerante_kg": m_aglom,
        "agua_kg": m_agua,
        "aditivo_kg": m_aditivo,
        "massa_especifica_fresco_kg_m3": float(massas.sum() + m_agua + m_aditivo),
    }
