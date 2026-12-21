from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


class Material(BaseModel):
    nome: str = Field(..., examples=["Cimento CP V-ARI"])
    massa_especifica: float = Field(..., gt=0, description="Massa específica real (kg/m³)", examples=[3100])
    eh_aglomerante: bool = Field(False, description="True para cimento e adições que entram na relação a/ag")
    conta_na_nbr: Optional[bool] = Field(
        None,
        description="True se o material conta no consumo mínimo e na relação a/ag da NBR 12655. "
        "Se omitido, vale True para aglomerantes (cimento, sílica ativa, cinza, metacaulim, escória) "
        "e False para fíleres inertes (calcário, quartzo, pó de pedra).",
    )
    fracao_min_pct: float = Field(0, ge=0, le=100, description="Fração volumétrica mínima nos sólidos (%)")
    fracao_max_pct: float = Field(100, ge=0, le=100, description="Fração volumétrica máxima nos sólidos (%)")

    # --- Forma 1: curva medida (peneiramento ou laser)
    tamanhos_um: Optional[list[float]] = Field(None, min_length=2, description="Aberturas/diâmetros em µm")
    passante_pct: Optional[list[float]] = Field(None, min_length=2, description="% passante acumulada")
    # --- Forma 2: diâmetros característicos da ficha técnica (curva RRSB ajustada)
    d10_um: Optional[float] = Field(None, gt=0)
    d50_um: Optional[float] = Field(None, gt=0)
    d90_um: Optional[float] = Field(None, gt=0)
    n_rrsb: float = Field(1.0, gt=0.3, lt=3, description="Uniformidade assumida quando só há um diâmetro")
    # --- Forma 2b: finura Blaine da ficha técnica (só cimentos e escória moída)
    blaine_cm2_g: Optional[float] = Field(
        None, gt=500, lt=20000,
        description="Finura Blaine em cm²/g (ex.: 4500). Se em m²/kg, multiplique por 10. "
        "Usada quando não há curva de ensaio nem D10/D50/D90.",
    )
    # --- Forma 3: curva típica (estimativa grosseira)
    curva_tipica: Optional[str] = Field(
        None, description="Nome de uma curva de GET /curvas-tipicas (ex.: cimento_cp_ii_f, silica_ativa)"
    )

    origem_curva: Optional[str] = Field(None, description="Preenchido pela API")

    @model_validator(mode="after")
    def _validar(self):
        from . import curvas_finos as cf

        if self.tamanhos_um is not None or self.passante_pct is not None:
            if self.tamanhos_um is None or self.passante_pct is None:
                raise ValueError(f"{self.nome}: informe 'tamanhos_um' e 'passante_pct' juntos.")
            self.origem_curva = "ensaio"
        elif self.d10_um or self.d50_um or self.d90_um:
            x, n = cf.rrsb_por_quantis(self.d10_um, self.d50_um, self.d90_um, self.n_rrsb)
            self.tamanhos_um, self.passante_pct = cf.gerar_curva_rrsb(x, n)
            self.origem_curva = f"RRSB ajustada a D10/D50/D90 (x'={x:.3g} µm, n={n:.2f})"
        elif self.blaine_cm2_g:
            x, n = cf.rrsb_por_blaine(self.blaine_cm2_g, self.massa_especifica / 1000, self.n_rrsb)
            self.tamanhos_um, self.passante_pct = cf.gerar_curva_rrsb(x, n)
            self.origem_curva = (f"RRSB estimada pela finura Blaine {self.blaine_cm2_g:.0f} cm²/g "
                                 f"(x'={x:.3g} µm, n={n:.2f} assumido)")
        elif self.curva_tipica:
            if self.curva_tipica not in cf.CURVAS_TIPICAS:
                raise ValueError(f"{self.nome}: curva_tipica inválida. Opções: {', '.join(cf.CURVAS_TIPICAS)}")
            c = cf.CURVAS_TIPICAS[self.curva_tipica]
            self.tamanhos_um, self.passante_pct = cf.gerar_curva_rrsb(c["x_um"], c["n"])
            self.origem_curva = f"curva típica estimada: {c['descricao']}"
        else:
            raise ValueError(
                f"{self.nome}: informe a granulometria (tamanhos_um + passante_pct), "
                "os diâmetros D10/D50/D90 ou uma curva_tipica."
            )

        if len(self.tamanhos_um) != len(self.passante_pct):
            raise ValueError(f"{self.nome}: 'tamanhos_um' e 'passante_pct' precisam ter o mesmo tamanho.")
        if any(t <= 0 for t in self.tamanhos_um):
            raise ValueError(f"{self.nome}: todos os tamanhos devem ser > 0 µm.")
        if self.fracao_min_pct > self.fracao_max_pct:
            raise ValueError(f"{self.nome}: fração mínima maior que a máxima.")
        return self


class ParametrosCurva(BaseModel):
    q: float = Field(0.25, gt=0, lt=1, description="Módulo de distribuição")
    dmin_um: Optional[float] = Field(None, gt=0, description="Se omitido: menor tamanho informado; em curvas estimadas, no mínimo 0,1 µm")
    dmax_um: Optional[float] = Field(None, gt=0, description="Se omitido: menor tamanho em que todos passam 100 %")
    n_pontos: int = Field(80, ge=10, le=500)


class Aditivo(BaseModel):
    nome: str = Field(..., min_length=1, examples=["Superplastificante"])
    teor_pct: float = Field(..., ge=0, lt=10, description="% sobre a massa de aglomerante")
    massa_especifica: float = Field(1100, gt=0, description="kg/m³")


class ParametrosDosagem(BaseModel):
    relacao_agua_aglomerante: float = Field(..., gt=0, lt=2, examples=[0.45])
    teor_ar_pct: float = Field(2.0, ge=0, lt=30)
    teor_aditivo_pct: float = Field(0.0, ge=0, lt=10, description="% sobre a massa de aglomerante")
    massa_especifica_aditivo: float = Field(1100, gt=0)
    aditivos: list[Aditivo] = Field(
        default_factory=list, max_length=10,
        description="Um ou mais aditivos químicos. Substitui teor_aditivo_pct, que continua valendo para um só")

    @model_validator(mode="after")
    def _validar(self):
        if self.aditivos and self.teor_aditivo_pct > 0:
            raise ValueError("Use 'aditivos' ou 'teor_aditivo_pct', não os dois.")
        nomes = [a.nome for a in self.aditivos]
        if len(set(nomes)) != len(nomes):
            raise ValueError("Cada aditivo precisa de um nome diferente.")
        if sum(a.teor_pct for a in self.aditivos) >= 20:
            raise ValueError("A soma dos teores de aditivo deve ser menor que 20 %.")
        return self

    def lista_aditivos(self) -> list[Aditivo]:
        if self.aditivos:
            return self.aditivos
        if self.teor_aditivo_pct > 0:
            return [Aditivo(nome="Aditivo", teor_pct=self.teor_aditivo_pct, massa_especifica=self.massa_especifica_aditivo)]
        return []

    def aditivo_equivalente(self) -> tuple[float, float]:
        """Teor total (%) e massa específica que dá o mesmo volume que a soma dos aditivos."""
        itens = self.lista_aditivos()
        teor = sum(a.teor_pct for a in itens)
        volume = sum(a.teor_pct / a.massa_especifica for a in itens)
        return teor, teor / volume if volume > 0 else self.massa_especifica_aditivo


class ParametrosNorma(BaseModel):
    classe_agressividade: Literal["I", "II", "III", "IV"] = Field(..., examples=["II"])
    tipo_concreto: Literal["CA", "CP"] = Field("CA", description="CA = armado, CP = protendido")
    fck_mpa: Optional[float] = Field(None, gt=0, description="fck de projeto, para conferir a classe mínima")
    ajustar_consumo: bool = Field(
        True,
        description="Se o consumo de aglomerante ficar abaixo do mínimo, reotimiza o empacotamento "
        "com a restrição de consumo mínimo",
    )


class ParametrosBombeamento(BaseModel):
    diametro_tubo_mm: float = Field(125, gt=20, le=300, description="Menor diâmetro interno da tubulação ou mangote")
    tipo_agregado: Literal["britado", "seixo"] = "britado"


class ItemSubstituicao(BaseModel):
    material: str = Field(..., description="Nome da adição (igual ao da lista de materiais)")
    base: Literal["massa", "volume"] = Field("massa", description="Base em que o teor é contado")
    teor_pct: Optional[float] = Field(
        None, ge=0, lt=100, description="% da adição no total de aglomerantes (cimento + adições)")
    otimizar: bool = Field(
        False, description="Calcula primeiro o teor ótimo (pelo empacotamento) e o fixa no traço, no lugar de 'teor_pct'")
    teor_max_pct: float = Field(30, gt=0, lt=100, description="Maior teor testado quando 'otimizar' é true")

    @model_validator(mode="after")
    def _validar(self):
        if not self.otimizar and self.teor_pct is None:
            raise ValueError(f"{self.material}: informe 'teor_pct' ou use 'otimizar': true.")
        return self


class RequisicaoTraco(BaseModel):
    materiais: list[Material] = Field(..., min_length=2)
    curva: ParametrosCurva = ParametrosCurva()
    dosagem: ParametrosDosagem
    norma: Optional[ParametrosNorma] = Field(None, description="Verificação da NBR 12655 (opcional)")
    bombeamento: Optional[ParametrosBombeamento] = Field(
        None, description="Modo bombeável: confere o traço contra as recomendações para bombeamento (opcional)")
    substituicoes: list[ItemSubstituicao] = Field(
        default_factory=list,
        description="Adições com teor fixo de substituição do cimento. Quem não está na lista tem fração livre. "
        "Com teor fixo, fracao_min_pct e fracao_max_pct da adição são ignorados.",
    )


class RequisicaoCurva(BaseModel):
    q: float = Field(..., gt=0, lt=1)
    dmin_um: float = Field(..., gt=0)
    dmax_um: float = Field(..., gt=0)
    n_pontos: int = Field(40, ge=2, le=500)


class PontoCurva(BaseModel):
    diametro_um: float
    alvo_pct: float
    mistura_pct: Optional[float] = None


class ResultadoMaterial(BaseModel):
    nome: str
    fracao_volume_solidos_pct: float
    consumo_kg_m3: float
    traco_unitario: float = Field(..., description="Massa por unidade de massa de aglomerante")


class RespostaTraco(BaseModel):
    parametros: dict
    materiais: list[ResultadoMaterial]
    agua_kg_m3: float
    aditivo_kg_m3: float = Field(..., description="Soma dos aditivos")
    aditivos: list[dict] = Field([], description="Consumo de cada aditivo")
    consumo_aglomerante_kg_m3: float
    massa_especifica_fresco_kg_m3: float
    volumes_m3: dict
    ajuste: dict
    curva: list[PontoCurva]
    consumo_aglomerante_nbr_kg_m3: float = Field(..., description="Consumo de aglomerante usado no traço")
    consumo_aglomerante_comparacao: dict = Field(
        ..., description="empacotamento_kg_m3 (só pela curva), minimo_norma_kg_m3 e usado "
        "('empacotamento' ou 'norma'): o traço usa o maior dos dois")
    relacao_agua_aglomerante_nbr: float
    nbr12655: Optional[dict] = None
    reologia: dict = Field(..., description="IPS e MPT (µm), finos < 125 µm e argamassa fina")
    teores_adicoes: list[dict] = Field([], description="Teor de cada aglomerante no total, em massa e em volume")
    teores_otimos: list[dict] = Field([], description="Adições cujo teor foi otimizado antes do traço")
    bombeamento: Optional[dict] = None
    avisos: list[str] = []


class RequisicaoVarreduraQ(RequisicaoTraco):
    q_min: float = Field(0.20, gt=0, lt=1)
    q_max: float = Field(0.33, gt=0, lt=1)
    passo: float = Field(0.01, gt=0.001, le=0.1)
    incluir_curvas: bool = Field(False, description="Devolve a curva ponto a ponto de cada q")


class RequisicaoSensibilidade(RequisicaoTraco):
    fator_fino: float = Field(0.7, gt=0.2, lt=1, description="Multiplica os diâmetros: curva mais fina")
    fator_grosso: float = Field(1.4, gt=1, lt=5, description="Multiplica os diâmetros: curva mais grossa")


class CenarioSensibilidade(BaseModel):
    material: str
    cenario: str
    r2: float
    consumo_aglomerante_nbr_kg_m3: float
    consumo_aglomerante_kg_m3: float
    materiais: dict[str, float]
    fracoes_volume_pct: dict[str, float]


class RespostaSensibilidade(BaseModel):
    base: CenarioSensibilidade
    cenarios: list[CenarioSensibilidade]
    variacao_maxima: dict = Field(..., description="Maior diferença em relação ao traço base")
    conclusao: str
    avisos: list[str] = []


class ItemVarredura(BaseModel):
    q: float
    r2: float
    desvio_maximo_pp: float
    consumo_aglomerante_kg_m3: float
    agua_kg_m3: float
    consumo_aglomerante_nbr_kg_m3: float
    consumo_empacotamento_kg_m3: float
    criterio_consumo: str
    atende_nbr12655: Optional[bool] = None
    ips_um: Optional[float] = None
    mpt_um: Optional[float] = None
    finos_lt_125um_kg_m3: float
    situacao_bombeamento: Optional[Literal["ok", "atencao", "fora"]] = None
    volume_pasta_l_m3: float = Field(..., description="Aglomerantes + água + aditivo + ar, em litros")
    fracao_finos_lt_125um_pct: float = Field(..., description="% em volume dos sólidos com D < 125 µm")
    materiais: dict[str, float] = Field(..., description="Consumo de cada material em kg/m³")
    fracoes_volume_pct: dict[str, float]
    curva: Optional[list[PontoCurva]] = None


class RespostaVarreduraQ(BaseModel):
    parametros: dict
    resultados: list[ItemVarredura]
    q_melhor_ajuste: float = Field(..., description="q em que os materiais disponíveis melhor se encaixam")
    q_recomendado_bombeavel: Optional[float] = Field(
        None, description="Modo bombeável: q de melhor ajuste entre os que atendem às recomendações")
    observacoes: list[str]
    avisos: list[str] = []


class PesosOtimo(BaseModel):
    """
    O IPS pesa pouco por padrão: ele cai sempre que entra um material mais fino que o
    cimento e só se liga à viscosidade em condições específicas (Ortega et al.,
    Cerâmica 45(295), 1999).
    """

    empacotamento: float = Field(0.6, ge=0)
    ips: float = Field(0.1, ge=0)
    mpt: float = Field(0.3, ge=0)

    @model_validator(mode="after")
    def _validar(self):
        if self.empacotamento + self.ips + self.mpt <= 0:
            raise ValueError("Ao menos um peso deve ser maior que zero.")
        return self


class RequisicaoSubstituicaoOtima(RequisicaoTraco):
    material: str = Field(..., description="Adição cujo teor será otimizado")
    base: Literal["massa", "volume"] = "massa"
    teor_min_pct: float = Field(0, ge=0, lt=100)
    teor_max_pct: float = Field(30, gt=0, lt=100, description="Limite da busca; use o limite técnico da adição")
    passo_pct: float = Field(1, gt=0, le=20)
    criterio: Literal["empacotamento", "pesos"] = Field(
        "empacotamento",
        description="empacotamento: menor desvio em relação à curva, com MPT e IPS só no desempate. "
        "pesos: maior índice ponderado",
    )
    pesos: PesosOtimo = Field(PesosOtimo(), description="Só usados com criterio = 'pesos'")


class ItemSubstituicaoOtima(BaseModel):
    teor_pct: float
    teor_massa_pct: float
    teor_volume_pct: float
    indice: float = Field(..., description="0 a 1; maior é melhor")
    r2: float
    desvio_rms_pp: float
    ips_um: Optional[float]
    mpt_um: Optional[float]
    consumo_aglomerante_nbr_kg_m3: float
    agua_kg_m3: float
    finos_lt_125um_kg_m3: float
    situacao_bombeamento: Optional[Literal["ok", "atencao", "fora"]] = None
    atende_nbr12655: Optional[bool] = None
    materiais: dict[str, float]


class RespostaSubstituicaoOtima(BaseModel):
    material: str
    base: str
    criterio: str
    pesos: dict = Field(..., description="Pesos normalizados (somam 1)")
    teor_otimo_pct: float
    faixa_otima_pct: list[float] = Field(..., description="Teores vizinhos com resultado praticamente igual")
    otimos_por_criterio: dict = Field(..., description="Teor ótimo olhando cada critério sozinho")
    resultados: list[ItemSubstituicaoOtima]
    observacoes: list[str]
    avisos: list[str] = []
