# API de Dosagem de Concreto — Andreasen & Andersen Modificado

API REST (FastAPI) que encontra as proporções dos materiais para que a granulometria
da mistura fique o mais próxima possível da curva de Andreasen modificada
(modelo de Funk & Dinger). Depois converte o resultado em consumo por m³.

## O modelo

    CPFT(D) = 100 · (D^q − Dmin^q) / (Dmax^q − Dmin^q)

| Símbolo | Significado |
|---|---|
| CPFT | % acumulada passante (em volume) |
| D, Dmin, Dmax | diâmetro, menor e maior partícula do sistema (µm) |
| q | módulo de distribuição |

Valores usuais de **q**: cerca de 0,21–0,25 para concreto autoadensável, bombeável ou UHPC
(mais finos, maior fluidez); cerca de 0,25–0,30 para concreto vibrado. A máxima densidade
teórica ocorre em q ≈ 0,37.

## Como o cálculo funciona

1. Cada curva granulométrica é interpolada em uma grade logarítmica entre Dmin e Dmax.
   A interpolação é linear em log(D).
2. A curva da mistura é dada por `Σ fᵢ · Pᵢ(D)`, em que `fᵢ` é a fração volumétrica de
   cada material nos sólidos.
3. As frações `fᵢ` minimizam `Σ (Pmistura − Palvo)²` pelo método SLSQP. As restrições são
   `Σ fᵢ = 1` e os limites mínimo/máximo de cada material.
4. Balanço de volumes para 1 m³: `Vsólidos + Vágua + Var + Vaditivo = 1`. A água e o aditivo
   são calculados sobre a massa de aglomerante (`eh_aglomerante: true`).

> Como os ensaios de peneiramento e laser fornecem a curva em massa, a API considera que,
> dentro de cada material, % em massa = % em volume (densidade uniforme). A mistura é
> combinada em volume, como o modelo exige.

## Interface web

Abra `http://localhost:8000/` (ou o endereço publicado). Pela página você:

- vê, junto de cada campo, o mínimo, o máximo ou a faixa recomendada (os obrigatórios têm `*`);
- cadastra os materiais com a granulometria por ensaio, D10/D50/D90, Blaine ou curva típica;
- informa um ou mais aditivos químicos;
- salva e abre listas de materiais em JSON (e elas ficam guardadas no navegador);
- calcula o traço, a varredura de q e a sensibilidade dos finos sem ensaio;
- vê a verificação da NBR 12655 e o gráfico curva alvo × mistura;
- exporta o traço para Excel (CSV).

## Publicar no Render (gratuito)

1. Crie uma conta em https://render.com entrando com o GitHub.
2. Clique em **New > Blueprint** e escolha este repositório. O `render.yaml` já configura tudo.
3. Ao terminar, a interface fica em `https://<nome>.onrender.com/`.

No plano gratuito o serviço "dorme" após 15 min sem uso; o primeiro acesso depois disso
leva cerca de 1 minuto.

## Executar

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
# documentação interativa: http://localhost:8000/docs
```

Com Docker:

```bash
docker build -t api-concreto .
docker run -p 8000:8000 api-concreto
```

Testes: `pytest -q`

## Endpoints

| Método | Rota | Função |
|---|---|---|
| GET | `/saude` | verifica se a API está no ar |
| POST | `/curva-alvo` | gera só a curva teórica (q, dmin_um, dmax_um, n_pontos) |
| POST | `/traco` | otimiza o empacotamento e devolve o traço por m³ |
| POST | `/traco/varredura-q` | recalcula o traço para uma faixa de q |
| POST | `/traco/sensibilidade` | testa o efeito dos finos sem ensaio |
| POST | `/traco/substituicao-otima` | procura o teor ótimo de uma adição no lugar do cimento |
| GET | `/curvas-tipicas` | lista as curvas típicas de finos |

### Exemplo — `/traco`

```bash
curl -X POST http://localhost:8000/traco \
  -H "Content-Type: application/json" \
  -d @exemplos/traco_exemplo.json
```

Campos de cada material:

| Campo | Descrição |
|---|---|
| `nome` | identificação |
| `massa_especifica` | kg/m³ (massa específica real) |
| `eh_aglomerante` | `true` para cimento e adições que entram na relação a/ag |
| `tamanhos_um` / `passante_pct` | curva granulométrica (µm, % passante acumulada). Inclua o ponto de 0 % |
| `fracao_min_pct` / `fracao_max_pct` | limites opcionais (% em volume dos sólidos) |

`curva`: `q` (padrão 0,25), `dmin_um` e `dmax_um`, ambos opcionais. Se forem omitidos,
são calculados a partir das curvas, junto com `n_pontos`. No cálculo automático do Dmin, as curvas
estimadas (sem ensaio) contam só a partir de 0,1 µm, porque a cauda mais fina delas não é medida.
`dosagem`: `relacao_agua_aglomerante`, `teor_ar_pct` e `aditivos`, com um ou mais aditivos químicos (teor em %
sobre a massa de aglomerante). Para um só, `teor_aditivo_pct` e `massa_especifica_aditivo` continuam valendo.

```json
"aditivos": [{"nome": "Superplastificante", "teor_pct": 0.8, "massa_especifica": 1080},
             {"nome": "Retardador de pega", "teor_pct": 0.3, "massa_especifica": 1150}]
```

A resposta traz:

- fração volumétrica, consumo em kg/m³ e traço unitário de cada material (em relação ao aglomerante);
- água, aditivo e massa específica do concreto fresco;
- volumes;
- métricas de ajuste (R², desvio máximo e médio em p.p.);
- a curva alvo × mistura ponto a ponto, pronta para gráfico;
- avisos.

## Quando não há granulometria dos finos

O mesmo campo de material aceita três formas. Use a primeira disponível:

1. **Ensaio:** `tamanhos_um` + `passante_pct` (granulometria a laser ou peneiramento).
2. **Ficha técnica:** `d10_um`, `d50_um` e/ou `d90_um`. A API ajusta uma curva
   Rosin-Rammler (RRSB), `P(d) = 100·[1 − exp(−(d/x')ⁿ)]`.
   - Com três valores, a curva vem de uma regressão.
   - Com dois valores, a curva passa exatamente pelos dois pontos.
   - Só com o D50, a API usa `n_rrsb` (padrão 1,0).
3. **Finura Blaine:** `"blaine_cm2_g": 4500` (se a ficha der m²/kg, multiplique por 10). A API usa
   uma correlação empírica para cimentos (ZKG, ±5 %):
   `S = 41048 · x'^-0,394 · n^-0,198 · ρ^-1,078` (S em cm²/g, x' em µm, ρ em g/cm³), com n = `n_rrsb`
   (padrão 1,0). Vale para cimentos e escória moída, não para sílica ativa ou metacaulim.
4. **Curva típica:** `"curva_tipica": "cimento_cp_ii_f"`. A lista completa está em `GET /curvas-tipicas`
   e inclui CP II-F, CP II-E, CP II-Z, CP III, CP IV, CP V-ARI e as adições usuais.
   As curvas de CP II-F/E/Z e CP IV vêm da correlação acima com valores de Blaine típicos.
   É só uma estimativa para estudo preliminar.

```json
{"nome": "Cimento", "massa_especifica": 3100, "eh_aglomerante": true,
 "d10_um": 1.5, "d50_um": 9, "d90_um": 30}
```

A resposta inclui um aviso para cada material cuja curva não veio de ensaio.

## Sensibilidade aos finos sem ensaio — `POST /traco/sensibilidade`

O corpo é igual ao de `/traco` (aceita `norma`), com `fator_fino` (padrão 0,7) e `fator_grosso`
(padrão 1,4). Para cada material cuja curva não veio de ensaio, a API recalcula o traço com a
curva deslocada para mais fina (diâmetros × 0,7) e para mais grossa (× 1,4), mantendo os
demais materiais. A resposta mostra cada cenário, a maior variação de consumo e de fração
volumétrica e uma conclusão:

- **baixa** (aglomerante varia < 3 % e frações < 2 p.p.): pode dosar sem o ensaio;
- **moderada** (< 8 % e < 5 p.p.): use, mas confirme na betonada experimental;
- **alta**: vale conseguir o ensaio a laser ou os D10/D50/D90 do fornecedor.

```bash
curl -X POST http://localhost:8000/traco/sensibilidade \
  -H "Content-Type: application/json" \
  -d @exemplos/sensibilidade_blaine.json
```

## Varredura de q — `POST /traco/varredura-q`

O corpo é igual ao de `/traco`, com estes campos a mais:

- `q_min`, `q_max` e `passo`;
- `incluir_curvas`, opcional, para receber a curva de cada q.

Para cada q, a resposta traz:

- R² e desvio máximo;
- consumo de aglomerante e de água;
- volume de pasta (L/m³);
- % de finos < 125 µm;
- consumo e fração volumétrica de cada material.

A resposta também traz `q_melhor_ajuste`, o q que os materiais disponíveis conseguem
seguir com mais fidelidade, além de observações sobre a tendência.

```bash
curl -X POST http://localhost:8000/traco/varredura-q \
  -H "Content-Type: application/json" \
  -d @exemplos/varredura_q_sem_ensaio_finos.json
```

## Verificação da NBR 12655 — campo `norma`

Inclua no corpo de `/traco` ou de `/traco/varredura-q`:

```json
"norma": {"classe_agressividade": "II", "tipo_concreto": "CA", "fck_mpa": 30, "ajustar_consumo": true}
```

A API confere o traço contra a Tabela 2 da NBR 12655 (consulte em `GET /nbr12655`):

| Classe | a/ag máx. CA / CP | fck mín. CA / CP (MPa) | Consumo mín. de aglomerante (kg/m³) |
|---|---|---|---|
| I | 0,65 / 0,60 | 20 / 25 | 260 |
| II | 0,60 / 0,55 | 25 / 30 | 280 |
| III | 0,55 / 0,50 | 30 / 35 | 320 |
| IV | 0,45 / 0,45 | 40 / 40 | 360 |

- **Aglomerantes × fíler:** o consumo mínimo e a relação a/c máxima da tabela são aplicados à
  **soma dos aglomerantes** (cimento + sílica ativa, cinza volante, metacaulim, escória). Fíleres
  inertes (calcário, quartzo, pó de pedra) não entram, mesmo que marcados como aglomerante.
  Use `"conta_na_nbr": true/false` no material para definir isso explicitamente.
- **Ajuste automático:** com `ajustar_consumo: true` (padrão), se o consumo de aglomerante ficar abaixo
  do mínimo, a API reotimiza o empacotamento com a restrição *fração de aglomerantes ≥ v*. Ela procura
  o menor *v* que atinge o mínimo, ou seja, o traço mais próximo da curva que ainda atende a norma.
- **O traço usa o maior valor** entre o consumo de aglomerante calculado pelo empacotamento e o
  mínimo da norma. A resposta traz os dois em `consumo_aglomerante_comparacao`
  (`empacotamento_kg_m3`, `minimo_norma_kg_m3`, `usado`), e a interface mostra os dois lado a lado.
- A relação a/ag e o fck não são ajustados automaticamente; a API só avisa quando não atendem.
- A resposta traz `consumo_aglomerante_nbr_kg_m3`, `relacao_agua_aglomerante_nbr` e o bloco `nbr12655` item a item.
- Os valores ficam em `app/norma.py`. Confira com a edição da norma que você usa.

## Concreto bombeável — campo `bombeamento`

Opcional em `/traco`, `/traco/varredura-q` e `/traco/substituicao-otima`:

```json
"bombeamento": {"diametro_tubo_mm": 125, "tipo_agregado": "britado"}
```

| Item | Recomendado | Fonte |
|---|---|---|
| Módulo q | 0,21 a 0,26 (ressalva até 0,30) | Ramal Jr. et al., Cerâmica 48(308), 2002; Vanderlei (2004) |
| Finos < 0,125 mm | Dmax 32: 375 kg/m³; Dmax 16: 425 (brita) ou 400 (seixo); interpola | Sika Concrete Handbook, Tab. 4.1.1 e 4.2.1 |
| Argamassa fina (finos + água + aditivo) | 280 a 320 L/m³ (acima disso, ressalva) | Sika Concrete Handbook, Tab. 4.2.1 |
| Dmax × tubo | tubo ≥ 4 × Dmax; ressalva até 1/3 do tubo (brita) ou 2/5 (seixo) | NBR 14931:2004, 9.4; ACI 304.2R-96, 4.2.1 |
| Areia | 15 a 30 % < 0,30 mm e 5 a 10 % < 0,15 mm | ACI 304.2R-96, 4.2.2 |

A faixa de q vem de concretos **refratários**; confirme no seu concreto. A API confere e aponta o que
ajustar, mas não muda o traço. Na varredura, `q_recomendado_bombeavel` é o q com menos ressalvas.
Os limites ficam em `app/bombeamento.py`.

## IPS e MPT — bloco `reologia`

    IPS = 2/VSA  · [1/Vs  − 1/(1 − Pof)]     distância média entre as partículas finas (µm)
    MPT = 2/VSAg · [1/Vsg − 1/(1 − Pofg)]    espessura média de pasta entre os agregados (µm)

- Corte entre finos e grossos: 125 µm.
- `Pof` e `Pofg`: porosidade de Westman & Hugill modificada por Funk & Dinger, em classes ⁴√2.
- `Vs` = finos / (finos + água + aditivo); `Vsg` = grossos / (sólidos + água + aditivo), sem o ar.
- `VSA` é geométrica (esferas, pela granulometria), não BET. Use os valores para **comparar traços
  calculados aqui**. Não há limite publicado de IPS/MPT para bombear concreto de cimento Portland.

## Adições no lugar do cimento — campo `substituicoes`

- **Fração livre** (padrão): o otimizador escolhe o volume de cada adição.
- **Teor fixo:** em massa ou em volume, sobre o total de aglomerantes (cimento + adições, sem fíler).
  Os limites `fracao_min_pct`/`fracao_max_pct` dessa adição são ignorados.

```json
"substituicoes": [{"material": "Sílica ativa", "base": "massa", "teor_pct": 8}]
```

**Teor ótimo no traço:** a API calcula primeiro o teor ótimo e o usa como teor fixo. Vale também para a
varredura de q e a sensibilidade, com o ótimo do `q` informado em `curva`.

```json
"substituicoes": [{"material": "Sílica ativa", "base": "massa", "otimizar": true, "teor_max_pct": 10}]
```

**Comparar os teores — `POST /traco/substituicao-otima`** (exemplo em `exemplos/substituicao_otima.json`).
Recalcula o traço para cada teor, com a/ag constante. Dois critérios:

- `"criterio": "empacotamento"` (padrão): menor desvio em relação à curva. Entre teores a até 0,5 % desse
  desvio, vence o de maior MPT e, se ainda empatar, o de maior IPS.
- `"criterio": "pesos"`: maior `p_emp · (menor desvio / desvio) + p_ips · (IPS / maior IPS) + p_mpt · (MPT / maior MPT)`.

Teores que não atendem ao bombeamento, à NBR 12655 ou ao IPS mínimo não concorrem, se houver outros.
Resistência e atividade pozolânica não entram na conta.

### O que a literatura diz sobre IPS, MPT e empacotamento

Não encontramos publicação com pesos numéricos para combinar R², IPS e MPT. Os pesos (0,6 / 0,1 / 0,3) são
deste projeto. O que existe são estudos com o filme de água (WFT) e o filme de pasta (PFT), que têm a mesma
forma do IPS e do MPT. Na pasta de finos, com os mesmos sólidos, **IPS = 2 · WFT**. Em argamassas a igualdade
não vale: o WFT delas divide pela área de todos os sólidos, e o PFT separa finos e grossos em 75 µm, não em 125 µm.

- Fluidez: o WFT é o fator mais importante e o PFT é o segundo (Kwan e Li, *Combined effects of water film
  thickness and paste film thickness on rheology of mortar*, DOI 10.1617/s11527-012-9837-y).
- Resistência: o máximo ocorreu com WFT pequeno e positivo, de 0,02 a 0,05 µm em pastas (Kwan e
  Chen, *J. Adv. Concr. Technol.* 10(10), 332-344, 2012, DOI 10.3151/jact.10.332) e perto de 0 em argamassas (Li, Chen e
  Kwan, *Advances in Cement Research* 25(3), 171-182, 2013, DOI 10.1680/adcr.12.00003).

Por isso o IPS entra como **mínimo** (0,04 µm; aviso abaixo de 0,10 µm), e não como algo a maximizar ou
minimizar. Nesses estudos a compacidade é medida; aqui é estimada, então o limite é uma referência.

## Limitações / próximos passos

- A água de absorção dos agregados e a água contida no aditivo não são descontadas.
  A água informada é a efetiva.
- Não há verificação de resistência. Use a relação a/ag da sua curva de Abrams ou de
  Walz. O método otimiza o esqueleto granular, não a resistência.
- Ideias: varrer q automaticamente, incluir o fator de eficiência *k* das adições e
  incluir as exigências da Tabela 3 da NBR 12655 (condições especiais de exposição).
