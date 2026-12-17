# ✈ Radar de Passagens

Busca de passagens aéreas em **BRL**, monitoramento do **histórico de preços** por rota e
**mapa geodésico** das rotas (arcos de grande círculo no elipsoide WGS84), em uma interface
Streamlit com visual claro e moderno.

- **Busca** de dados do Google Flights pela [SearchApi](https://www.searchapi.io), com a [`fast-flights`](https://github.com/AWeirdDev/fast-flights) montando as consultas. Sem chave, o app tenta o acesso direto ao Google: só ida ou ida e volta, adultos e crianças, máximo de paradas, classe econômica ou executiva.
- **Janela de férias**: informe o primeiro e o último dia disponíveis e a duração desejada (ex.: 7 a 10 noites). O app procura a combinação mais barata dentro do orçamento de consultas que você define. Primeiro espalha consultas pela janela, depois refina em torno da melhor data, testando datas vizinhas e outras durações. Também funciona com *Qualquer destino* (por região) ou *Qualquer origem* (10 principais aeroportos do Brasil). Máximo de 20 consultas por busca.
- **Destinos por país, estado, região ou cidade**: além dos aeroportos individuais, dá para escolher Estados Unidos, Flórida, Califórnia, Caribe, Nordeste, Portugal, Espanha, Itália, Reino Unido e outros países, ou cidades com vários aeroportos (São Paulo, Orlando, Miami, Nova York, Londres, Paris…). Cada grupo tem até 10 aeroportos e custa 1 consulta. Atenção: ORL é o Orlando Executive, sem voos comerciais; para Orlando use o grupo Orlando (MCO + SFB).
- **Onde comprar**: clique num voo da tabela para ver o preço na companhia aérea e em cada agência (Decolar, MaxMilhas, Kiwi…), com link que abre o site do vendedor já com o voo selecionado. Custa 1 consulta (só ida) ou 2 a 3 (ida e volta). Requer SerpApi.
- **Planejar viagem**: no modo "Orçamento + janela de férias" basta informar orçamento, janela e faixa de noites — o app busca as datas de passagem mais baratas para cada destino e calcula o custo completo. Compara roteiros a partir de destinos com hospedagem gratuita (Londres, Orlando) — só a base, + cidade de trem, + voo low-cost, parada no caminho, Miami, Nova York, cruzeiro e combinações — pelo custo total da família (passagens, deslocamento, hospedagem fora, transporte, alimentação, passeios marcáveis, seguro e documentos), com câmbio do dia, roteiro dia a dia e recomendação pelo orçamento. Valores de trem, hotel e ingressos são estimativas ajustáveis.
- **Mala despachada (estimativa)**: informe quantos passageiros levam mala (ex.: 1 de 4). O app soma uma taxa estimada por mala e por trecho, editável (padrão R$ 180 em voo nacional e R$ 450 em internacional), e ordena pelo total. O Google Flights não devolve a taxa real de bagagem pela API: testamos o parâmetro `checked_bags` e os preços não mudaram.
- **Stopover**: a aba lista os programas de parada grátis ou barata (TAP em Lisboa e no Porto, Copa no Panamá, Avianca em Bogotá, Air Europa em Madri, Icelandair, Finnair, Turkish, Etihad, Qatar, Emirates e Singapore) que aparecem nas conexões da busca ou ficam no caminho da rota. O botão *Cotar* consulta o roteiro com parada como multi-destinos na companhia do programa e compara com o preço sem parada (1 ou 2 consultas).
- **Histórico automático**: cada busca é gravada como um lote; o app mostra o menor preço histórico, a média da rota e a variação em relação à busca anterior.
- **Banco híbrido**: usa o **Supabase** quando as chaves existem e cai para **SQLite local** quando não existem, sem mudar nada no código.
- **Mapa da rota**: distância exata e arcos reais com `pyproj.Geod(ellps="WGS84")`, desenhados com Plotly `Scattergeo`.
- **Keep alive**: um GitHub Actions evita que o app (Streamlit Cloud) e o banco (Supabase Free) hibernem.

---

## Arquitetura

```
Viagens/
├── app.py                  # Interface Streamlit (sidebar, KPIs, abas)
├── flight_search.py        # Motor de busca (fast-flights → DataFrame limpo)
├── database.py             # Persistência híbrida Supabase / SQLite + métricas
├── route_map.py            # Geodésicas WGS84 + mapa Plotly
├── stopover.py             # Programas de stopover, candidatos por rota e cotação multi-destinos
├── demo.py                 # Modo demonstração (tarifas simuladas)
├── exploracao.py           # Exploração grátis de datas (Travelpayouts)
├── config.py               # Leitura de segredos (st.secrets → .env)
├── setup_airports.py       # Baixa a base OpenFlights → data/airports.csv
├── schema.sql              # Tabela historico_voos para o Supabase
├── data/
│   ├── airports.csv        # ~6 mil aeroportos com código IATA (versionado)
│   └── voos.db             # SQLite local (criado sob demanda, fora do Git)
├── assets/style.css        # Tema claro: cards, badges, cabeçalho, ocultação do menu
├── .streamlit/
│   ├── config.toml         # Tema claro (#F6F8FC / #FFFFFF, primária #2563EB)
│   └── secrets.toml.example
├── .github/workflows/keep_alive.yml
├── .env.example
└── requirements.txt
```

```mermaid
flowchart LR
    UI[app.py<br/>Streamlit] -->|SearchParams| FS[flight_search.py]
    FS -->|fast-flights| GF[(Google Flights)]
    FS -->|DataFrame| UI
    UI -->|salvar_lote / historico_rota| DB[database.py]
    DB -->|chaves presentes| SB[(Supabase<br/>Postgres)]
    DB -->|sem chaves| SQ[(SQLite<br/>data/voos.db)]
    UI -->|caminho IATA| RM[route_map.py<br/>pyproj WGS84]
    RM --> AP[data/airports.csv]
    GH[GitHub Actions<br/>a cada 6h] -.ping.-> UI
    GH -.GET leve.-> SB
```

### Como as métricas são calculadas

| Métrica | Regra |
|---|---|
| Menor preço atual | Menor tarifa da busca atual |
| Menor preço histórico | Menor tarifa já gravada para a rota (origem → destino) |
| Média da rota | Média dos **menores preços de cada busca** |
| Variação | Menor preço da última busca vs. o da busca anterior |
| Status vs. alvo | Preço atual (ou o histórico, se ainda não houve busca) comparado ao preço-alvo |

Os preços são o **total para todos os passageiros**, como o Google Flights exibe. Em ida e volta,
a tabela lista as opções de ida com o preço da viagem completa.

---

## Rodar localmente

Requisitos: Python 3.11 ou 3.12.

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements.txt
python setup_airports.py      # opcional: o CSV já vem no repositório
streamlit run app.py
```

Sem nenhuma configuração o app roda em **Modo Local: SQLite**. Para usar o Supabase localmente,
copie `.env.example` para `.env` (ou `.streamlit/secrets.toml.example` para
`.streamlit/secrets.toml`) e preencha as chaves.

> **Rede corporativa com inspeção SSL?** Rode `pip install truststore`. O `config.py` o usa
> automaticamente para confiar nos certificados do sistema operacional.

---

## Supabase: criar a tabela

1. Em [supabase.com](https://supabase.com), entre com o GitHub e clique em **New project** (o plano Free basta).
2. Abra **SQL Editor → New query**, cole todo o conteúdo de [`schema.sql`](schema.sql) e clique em **Run**.
   Isso cria a tabela `historico_voos`, o índice `(origem, destino, created_at)` e as políticas de
   RLS que permitem só leitura e inserção com a chave pública.
3. Em **Project Settings → API**, copie:
   - **Project URL** → `SUPABASE_URL`
   - **anon / publishable key** → `SUPABASE_KEY`

> Use a chave **anon/publishable**, nunca a `service_role`: o app e o workflow só precisam ler e inserir.

---

## Deploy no Streamlit Community Cloud

1. Publique este repositório no GitHub.
2. Em [share.streamlit.io](https://share.streamlit.io) → **Create app** → escolha o repositório, branch `main` e arquivo `app.py`.
3. Em **Advanced settings**, escolha Python 3.12 e cole em **Secrets**:

   ```toml
   SUPABASE_URL = "https://SEU-PROJETO.supabase.co"
   SUPABASE_KEY = "sua-chave-anon-ou-publishable"
   SERPAPI_KEY = "sua-chave-da-serpapi"
   TRAVELPAYOUTS_TOKEN = "seu-token-travelpayouts"   # opcional
   ```

4. Clique em **Deploy**. O cabeçalho deve mostrar **Fonte: SerpApi** e **Conectado: Supabase**.

> Sem `SERPAPI_KEY`/`SEARCHAPI_KEY` o app tenta acessar o Google Flights diretamente, e o Google bloqueia
> servidores de nuvem com uma verificação anti-robô. No Streamlit Cloud a chave é necessária.

---

## Keep alive (GitHub Actions)

O workflow [`.github/workflows/keep_alive.yml`](.github/workflows/keep_alive.yml) roda a cada 6 horas
(e também manualmente, pela aba **Actions → Run workflow**). Ele:

1. faz uma requisição HTTP para a URL do app, o que evita a hibernação no Streamlit Community Cloud;
2. faz um `GET` leve em `/rest/v1/historico_voos?select=id&limit=1`, o que evita que o projeto Free do Supabase seja pausado por inatividade.

Cadastre os 3 secrets em **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Valor |
|---|---|
| `STREAMLIT_APP_URL` | URL pública do app, ex.: `https://radar-passagens.streamlit.app` |
| `SUPABASE_URL` | Project URL do Supabase |
| `SUPABASE_KEY` | Chave anon/publishable do Supabase |

Se algum secret faltar, o passo correspondente é pulado com um aviso, sem falhar o workflow.

> O GitHub desativa workflows agendados em repositórios sem commits há 60 dias. Se isso
> acontecer, reative o workflow na aba **Actions**.

---

## Fontes de dados

O app escolhe a fonte automaticamente, nesta ordem:

| Fonte | Secret | Custo | Uso |
|---|---|---|---|
| **Modo demonstração** | interruptor na barra lateral | grátis | Tarifas simuladas, realistas e determinísticas, para testar o app. Não entram no histórico. |
| **SerpApi** | `SERPAPI_KEY` | 250 buscas/mês grátis | Dados do Google Flights. Fonte principal recomendada. |
| **SearchApi** | `SEARCHAPI_KEY` | 100 créditos únicos no cadastro | Mesmos dados. Alternativa ou reserva. |
| **Travelpayouts** | `TRAVELPAYOUTS_TOKEN` | grátis (afiliado) | Só na janela de férias: explora todas as datas de graça (preços do cache da Aviasales, aproximados) e a API paga confirma só as 3 melhores. |
| Google direto | — | grátis | Só funciona em rede residencial; em nuvem o Google bloqueia. |

- Cada combinação de rota e data é **1 consulta**. Repetir a mesma consulta dentro de 1 hora usa o cache e não gasta cota.
- Grupos de aeroportos (país, estado, cidade) custam 1 consulta, porque a API aceita até 10 aeroportos por busca.
- A barra lateral mostra o consumo antes da busca e o saldo da conta.
- Chave inválida ou cota esgotada interrompem a busca na hora, com aviso.
- Com a SerpApi ou a SearchApi, a duração inclui o tempo de conexão, e a aba de tarifas mostra a avaliação do Google (preço baixo, típico ou alto).

## Limitações conhecidas

- Sem `SEARCHAPI_KEY`, o `fast-flights` lê a página pública do Google Flights, e o Google costuma
  responder com uma **verificação anti-robô** em IPs de nuvem e de redes corporativas. Isso
  funciona, na prática, só em redes residenciais. O app também aceita `BRIGHT_DATA_API_KEY`
  (SERP API da [Bright Data](https://brightdata.com)) como alternativa paga.
- A varredura faz uma consulta por combinação de rota e data, com 1 s de pausa entre elas, e
  para na primeira verificação anti-robô. O Explorar do Google Flights (qualquer destino em uma
  única consulta) não está disponível no `fast-flights`.
- No acesso direto (sem SearchApi), a coluna "Duração" soma só os voos e não inclui o tempo de conexão.
- Base de aeroportos: [OpenFlights](https://openflights.org/data.html) (Open Database License).
