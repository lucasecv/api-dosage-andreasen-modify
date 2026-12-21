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

- cadastra os materiais com a granulometria por ensaio, D10/D50/D90, Blaine ou curva típica;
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
são calculados a partir das curvas, junto com `n_pontos`.
`dosagem`: `relacao_agua_aglomerante`, `teor_ar_pct`, `teor_aditivo_pct`, `massa_especifica_aditivo`.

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

## Limitações / próximos passos

- A água de absorção dos agregados e a água contida no aditivo não são descontadas.
  A água informada é a efetiva.
- Não há verificação de resistência. Use a relação a/ag da sua curva de Abrams ou de
  Walz. O método otimiza o esqueleto granular, não a resistência.
- Ideias: varrer q automaticamente, incluir o fator de eficiência *k* das adições e
  incluir as exigências da Tabela 3 da NBR 12655 (condições especiais de exposição).
