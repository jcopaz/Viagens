"""Radar de Passagens — busca de tarifas, histórico de preços e rotas geodésicas."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import database as db
from config import DATA_DIR
from flight_search import (
    CLASSES, DESTINOS_POR_REGIAO, MAX_CONSULTAS, ORIGENS_BRASIL, FlightSearchError,
    SearchParams, buscar_varredura, datas_no_periodo, provedor_ativo,
)
from route_map import distancia_total_km, figura_rota

st.set_page_config(
    page_title="Radar de Passagens",
    page_icon=":material/flight_takeoff:",
    layout="wide",
    initial_sidebar_state="expanded",
)

CSS = Path(__file__).parent / "assets" / "style.css"
st.html(f"<style>{CSS.read_text(encoding='utf-8')}</style>")

PARADAS = {"Qualquer": None, "Somente diretos": 0, "Até 1 parada": 1, "Até 2 paradas": 2}
BADGE_PARADAS = ["Direto", "1 parada", "2 paradas", "3+ paradas"]
QUALQUER_ORIGEM = "Qualquer origem (principais aeroportos do Brasil)"
QUALQUER_DESTINO = "Qualquer destino (por região)"
PERIODOS = {"Próximos 30 dias": 30, "Próximos 60 dias": 60, "Próximos 90 dias": 90}

AZUL, ROSA, VERDE, CINZA, TEXTO = "#2563EB", "#DB2777", "#10B981", "#94A3B8", "#334155"


# ------------------------------------------------------------------ helpers
def brl(valor: float | None, casas: int = 0) -> str:
    if valor is None or pd.isna(valor):
        return "—"
    txt = f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {txt}"


def km(valor: float | None) -> str:
    return "—" if valor is None else f"{valor:,.0f} km".replace(",", ".")


def badge(texto: str, tipo: str) -> str:
    return f'<span class="badge {tipo}">{texto}</span>'


def data_br(iso: str | None) -> str:
    return "—" if not iso or pd.isna(iso) else f"{date.fromisoformat(iso):%d/%m/%Y}"


def secao(titulo: str) -> None:
    st.html(f'<div class="sidebar-section">{titulo}</div>')


def layout_grafico(fig: go.Figure, altura: int) -> go.Figure:
    fig.update_layout(
        height=altura, margin=dict(l=10, r=10, t=30, b=10),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXTO, family="Inter, sans-serif"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#CBD5E1", font=dict(color="#0F172A")),
        separators=",.",
    )
    fig.update_xaxes(gridcolor="#EEF2F7", linecolor="#E2E8F0", title=None)
    fig.update_yaxes(gridcolor="#EEF2F7", linecolor="#E2E8F0", title=None)
    return fig


@st.cache_data(show_spinner=False)
def carregar_aeroportos() -> pd.DataFrame:
    df = pd.read_csv(DATA_DIR / "airports.csv", dtype={"iata": str})
    df["rotulo"] = df["iata"] + " - " + df["cidade"] + ", " + df["pais"]
    return df


@st.cache_data(ttl=300, show_spinner=False)
def historico_cache(origem: str, destino: str) -> pd.DataFrame:
    return db.historico_rota(origem, destino)


aeroportos = carregar_aeroportos()
rotulos = aeroportos["rotulo"].tolist()


def indice(iata: str, deslocamento: int = 1) -> int:
    pos = aeroportos.index[aeroportos["iata"] == iata]
    return int(pos[0]) + deslocamento if len(pos) else 0


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.html('<div class="sidebar-brand">✈ Radar de Passagens</div>'
            '<div class="sidebar-caption">Tarifas em BRL via Google Flights</div>')

    secao("Rota")
    origem_lbl = st.selectbox("Origem", [QUALQUER_ORIGEM, *rotulos], index=indice("GRU"),
                              placeholder="Digite cidade ou código IATA")
    destino_lbl = st.selectbox("Destino", [QUALQUER_DESTINO, *rotulos], index=indice("LIS"),
                               placeholder="Digite cidade ou código IATA")
    regiao = None
    if destino_lbl == QUALQUER_DESTINO:
        regiao = st.selectbox("Região de destino", list(DESTINOS_POR_REGIAO), index=3)

    secao("Datas")
    tipo = st.segmented_control("Tipo de viagem", ["Só ida", "Ida e volta"],
                                default="Ida e volta", width="stretch") or "Ida e volta"
    ida_e_volta = tipo == "Ida e volta"
    modo_datas = st.segmented_control("Datas", ["Datas fixas", "Datas flexíveis"],
                                      default="Datas fixas", width="stretch") or "Datas fixas"
    flexivel = modo_datas == "Datas flexíveis"

    if not flexivel:
        if ida_e_volta:
            c1, c2 = st.columns(2)
            data_ida = c1.date_input("Ida", value=date.today() + timedelta(days=30),
                                     min_value=date.today(), format="DD/MM/YYYY")
            data_volta = c2.date_input("Volta", value=data_ida + timedelta(days=7),
                                       min_value=data_ida, format="DD/MM/YYYY")
            noites = (data_volta - data_ida).days
        else:
            data_ida = st.date_input("Ida", value=date.today() + timedelta(days=30),
                                     min_value=date.today(), format="DD/MM/YYYY")
            noites = None
    else:
        data_ida = st.date_input("A partir de", value=date.today() + timedelta(days=7),
                                 min_value=date.today(), format="DD/MM/YYYY")
        periodo = PERIODOS[st.selectbox("Período", list(PERIODOS), index=1)]
        n_datas_pedido = st.slider("Datas a consultar", min_value=2, max_value=MAX_CONSULTAS,
                                   value=8, help="Distribuídas igualmente no período. "
                                   "Cada data é uma consulta.")
        noites = (st.number_input("Noites no destino", min_value=1, max_value=60, value=7)
                  if ida_e_volta else None)

    secao("Passageiros e filtros")
    c3, c4 = st.columns(2)
    adultos = c3.number_input("Adultos", min_value=1, max_value=9, value=1, step=1)
    criancas = c4.number_input("Crianças", min_value=0, max_value=8, value=0, step=1)
    paradas_lbl = st.selectbox("Máximo de paradas", list(PARADAS), index=0)
    classe_lbl = st.selectbox("Classe", list(CLASSES), index=0)
    preco_alvo = st.number_input("Preço-alvo (R$)", min_value=0.0, value=3500.0, step=100.0,
                                 format="%.0f",
                                 help="Tarifa total que você considera um bom negócio.")

    # ---- plano de consultas
    origens = ORIGENS_BRASIL if origem_lbl == QUALQUER_ORIGEM else [origem_lbl[:3]]
    destinos = DESTINOS_POR_REGIAO[regiao] if regiao else [destino_lbl[:3]]
    n_rotas = sum(1 for o in origens for d in destinos if o != d)
    ambos_abertos = origem_lbl == QUALQUER_ORIGEM and destino_lbl == QUALQUER_DESTINO
    if flexivel:
        datas = datas_no_periodo(data_ida, periodo,
                                 max(1, min(n_datas_pedido, MAX_CONSULTAS // max(n_rotas, 1))))
    else:
        datas = [data_ida]
    n_consultas = n_rotas * len(datas)

    bloqueio = None
    if ambos_abertos:
        bloqueio = "Escolha ao menos a origem ou o destino."
    elif n_rotas == 0:
        bloqueio = "Origem e destino precisam ser diferentes."
    elif n_consultas > MAX_CONSULTAS:
        bloqueio = f"{n_consultas} consultas: o máximo é {MAX_CONSULTAS}. Reduza a varredura."

    provedor = provedor_ativo()
    if bloqueio:
        st.warning(bloqueio, icon=":material/info:")
    else:
        detalhe = (f"{len(datas)} datas" if len(datas) > 1 else "1 data") + (
            f" × {n_rotas} rotas" if n_rotas > 1 else "")
        cota = " da cota da SearchApi" if provedor == "searchapi" else ""
        if n_consultas > 1:
            st.caption(f":material/travel_explore: {detalhe} = **{n_consultas} consultas**{cota} "
                       f"(~{n_consultas * 4} s). Repetições na mesma hora não gastam cota.")
        elif cota:
            st.caption(f":material/travel_explore: 1 consulta{cota}.")

    buscar = st.button("Buscar passagens", type="primary", icon=":material/search:",
                       width="stretch", disabled=bool(bloqueio))

# Identifica a busca pela rota escolhida: trocar origem/destino descarta o resultado anterior.
chave_rota = (origem_lbl, destino_lbl, regiao)
rotulo_origem = "Qualquer origem" if origem_lbl == QUALQUER_ORIGEM else origem_lbl[:3]
rotulo_destino = f"Qualquer destino ({regiao})" if regiao else destino_lbl[:3]

# ------------------------------------------------------------------ busca
if buscar:
    base = SearchParams(
        origem=origens[0], destino=destinos[0], data_ida=datas[0],
        adultos=int(adultos), criancas=int(criancas),
        max_paradas=PARADAS[paradas_lbl], classe=CLASSES[classe_lbl],
    )
    st.session_state.pop("erro", None)
    barra = st.progress(0.0, text="Preparando consultas…")

    def progresso(i: int, total: int, texto: str) -> None:
        barra.progress(i / total, text=f"Consultando {texto}  ({min(i + 1, total)}/{total})")

    try:
        r = buscar_varredura(base, origens, destinos, datas, noites=noites, progresso=progresso)
        st.session_state["resultado"] = {
            "chave": chave_rota, "voos": r.voos, "consultas": r.consultas,
            "erros": r.erros, "interrompida": r.interrompida,
            "varredura": n_consultas > 1, "ida_e_volta": ida_e_volta,
            "adultos": int(adultos), "criancas": int(criancas),
            "em": datetime.now(timezone.utc),
        }
        if r.voos.empty and r.erros:
            st.session_state["erro"] = r.erros[-1]
        falhas_gravacao = 0
        for (o, d), grupo in r.voos.groupby(["origem", "destino"]):
            try:
                db.salvar_lote(grupo, origem=o, destino=d, data_ida=grupo["data_ida"].iloc[0],
                               data_volta=None, adultos=int(adultos), criancas=int(criancas))
            except Exception:  # falha de banco não derruba a busca
                falhas_gravacao += 1
        if falhas_gravacao:
            st.toast(f"{falhas_gravacao} rota(s) não gravada(s) no histórico.",
                     icon=":material/warning:")
        historico_cache.clear()
    except FlightSearchError as e:
        st.session_state["erro"] = str(e)
        st.session_state.pop("resultado", None)
    finally:
        barra.empty()

resultado = st.session_state.get("resultado")
if resultado and resultado["chave"] != chave_rota:
    resultado = None
voos: pd.DataFrame = resultado["voos"] if resultado else pd.DataFrame()

# Rota "em foco" para histórico e KPIs: a mais barata encontrada, ou a rota fixa escolhida.
if not voos.empty:
    rota_foco = (voos.iloc[0]["origem"], voos.iloc[0]["destino"])
elif len(origens) == 1 and len(destinos) == 1 and n_rotas == 1:
    rota_foco = (origens[0], destinos[0])
else:
    rota_foco = None

hist, erro_hist = pd.DataFrame(), None
if rota_foco:
    try:
        hist = historico_cache(*rota_foco)
    except Exception as e:
        erro_hist = f"{type(e).__name__}: {e}"

# ------------------------------------------------------------------ cabeçalho
if db.backend_ativo() == "supabase":
    status = '<span class="status-dot cloud"></span>Conectado: Supabase'
else:
    status = '<span class="status-dot local"></span>Modo Local: SQLite'
fonte = {
    "searchapi": '<span class="status-dot cloud"></span>Fonte: SearchApi',
    "brightdata": '<span class="status-dot cloud"></span>Fonte: Bright Data',
}.get(provedor, '<span class="status-dot local"></span>Fonte: Google direto')
st.html(f"""
<div class="hero">
  <div>
    <h1>Radar de Passagens</h1>
    <p>Busca de tarifas, monitoramento de preços e rotas geodésicas · {rotulo_origem} → {rotulo_destino}</p>
  </div>
  <div class="status-group">
    <span class="status-pill">{fonte}</span>
    <span class="status-pill">{status}</span>
  </div>
</div>""")

if st.session_state.get("erro"):
    st.error(st.session_state["erro"], icon=":material/error:")
if resultado and resultado["interrompida"] and not voos.empty:
    st.warning(f"Varredura interrompida após {resultado['consultas']} consultas: "
               f"{resultado['erros'][-1].split(': ', 1)[-1]} Mostrando o que foi encontrado até aí.",
               icon=":material/pause_circle:")
if erro_hist:
    st.warning(f"Não foi possível ler o histórico: {erro_hist}", icon=":material/database:")

# ------------------------------------------------------------------ KPIs
preco_atual = float(voos["preco_brl"].min()) if not voos.empty else None
menor_hist = db.menor_preco_historico(hist)
media_hist = db.media_rota(hist)
variacao = db.variacao_ultima_busca(hist) if resultado else None

melhor_caminho = voos.iloc[0]["rota"].split(" → ") if not voos.empty else (
    list(rota_foco) if rota_foco else None)
try:
    distancia = distancia_total_km(melhor_caminho, aeroportos) if melhor_caminho else None
except KeyError:
    distancia = None

# Card 1 — menor preço atual
if not resultado:
    sub1 = "Faça uma busca"
elif voos.empty:
    sub1 = badge("nada encontrado", "neutral")
elif resultado["varredura"]:
    melhor = voos.iloc[0]
    sub1 = badge(f"{melhor['origem']} → {melhor['destino']}", "info") + \
        f" em {data_br(melhor['data_ida'])}"
elif variacao is None:
    sub1 = badge("primeira busca da rota", "neutral")
else:
    seta = "▼" if variacao < 0 else "▲"
    sub1 = badge(f"{seta} {abs(variacao):.1f}%", "down" if variacao <= 0 else "up") + \
        " vs. última busca"

# Card 2 — histórico
if menor_hist is not None:
    quando = hist.loc[hist["preco_brl"].idxmin(), "created_at"].tz_convert("America/Sao_Paulo")
    sub2 = f"{rota_foco[0]} → {rota_foco[1]} · {quando:%d/%m/%Y} · média {brl(media_hist)}"
else:
    sub2 = "Sem histórico para a rota" if rota_foco else "Varredura sem rota definida"

# Card 3 — distância
if melhor_caminho:
    n_trechos = len(melhor_caminho) - 1
    sub3 = badge("geodésica WGS84", "info") + (
        " voo direto" if n_trechos == 1 else f" {n_trechos} trechos")
else:
    sub3 = "Definida após a busca"

# Card 4 — status vs alvo
referencia = preco_atual if preco_atual is not None else menor_hist
if not preco_alvo:
    valor4, sub4 = "—", "Defina um preço-alvo"
elif referencia is None:
    valor4, sub4 = brl(preco_alvo), badge("aguardando busca", "neutral")
else:
    dif = (referencia - preco_alvo) / preco_alvo * 100
    if referencia <= preco_alvo:
        valor4 = "Abaixo do alvo"
        sub4 = badge(f"▼ {abs(dif):.1f}%", "down") + f" alvo {brl(preco_alvo)}"
    else:
        valor4 = "Acima do alvo"
        sub4 = badge(f"▲ {dif:.1f}%", "up") + f" alvo {brl(preco_alvo)}"
    if preco_atual is None:
        sub4 += " · base: histórico"

st.html(f"""
<div class="kpi-grid">
  <div class="kpi-card"><div class="kpi-label">Menor preço atual</div>
    <div class="kpi-value">{brl(preco_atual)}</div><div class="kpi-sub">{sub1}</div></div>
  <div class="kpi-card"><div class="kpi-label">Menor preço histórico</div>
    <div class="kpi-value">{brl(menor_hist)}</div><div class="kpi-sub">{sub2}</div></div>
  <div class="kpi-card"><div class="kpi-label">Distância da rota</div>
    <div class="kpi-value">{km(distancia)}</div><div class="kpi-sub">{sub3}</div></div>
  <div class="kpi-card"><div class="kpi-label">Status vs. preço-alvo</div>
    <div class="kpi-value">{valor4}</div><div class="kpi-sub">{sub4}</div></div>
</div>""")

# ------------------------------------------------------------------ abas
aba_tarifas, aba_mapa, aba_hist = st.tabs(
    [":material/sell: Melhores Tarifas", ":material/public: Mapa da Rota",
     ":material/monitoring: Histórico & Tendência"]
)


def estado_vazio(titulo: str, texto: str) -> None:
    st.html(f'<div class="empty-state"><b>{titulo}</b><br>{texto}</div>')


def grafico_varredura(df: pd.DataFrame) -> go.Figure | None:
    """Barras com o menor preço por destino/origem ou por data, conforme o que variou."""
    varia_rota = df[["origem", "destino"]].drop_duplicates().shape[0] > 1
    varia_data = df["data_ida"].nunique() > 1
    if not (varia_rota or varia_data):
        return None
    if varia_rota:
        idx = df.groupby(["origem", "destino"])["preco_brl"].idxmin()
        g = df.loc[idx].sort_values("preco_brl").head(15)
        g = g.assign(rotulo=g["origem"] + " → " + g["destino"],
                     quando=g["data_ida"].map(data_br))
        fig = go.Figure(go.Bar(
            x=g["preco_brl"], y=g["rotulo"], orientation="h",
            marker=dict(color=[VERDE] + [AZUL] * (len(g) - 1), cornerradius=6),
            customdata=g[["quando", "companhia"]],
            text=g["preco_brl"].map(brl), textposition="outside", cliponaxis=False,
            hovertemplate="<b>%{y}</b><br>R$ %{x:,.0f}<br>%{customdata[0]} · %{customdata[1]}"
                          "<extra></extra>",
        ))
        fig.update_yaxes(autorange="reversed")
        fig.update_xaxes(tickprefix="R$ ", separatethousands=True)
        titulo = "Menor preço por rota"
        altura = 90 + 34 * len(g)
    else:
        g = df.groupby("data_ida", as_index=False)["preco_brl"].min().sort_values("data_ida")
        g["dia"] = pd.to_datetime(g["data_ida"])
        menor = g["preco_brl"].min()
        fig = go.Figure(go.Bar(
            x=g["dia"], y=g["preco_brl"],
            marker=dict(color=[VERDE if v == menor else AZUL for v in g["preco_brl"]],
                        cornerradius=6),
            text=g["preco_brl"].map(brl), textposition="outside", cliponaxis=False,
            hovertemplate="%{x|%a, %d/%m/%Y}<br><b>R$ %{y:,.0f}</b><extra></extra>",
        ))
        fig.update_xaxes(tickformat="%d/%m")
        fig.update_yaxes(tickprefix="R$ ", separatethousands=True,
                         range=[0, g["preco_brl"].max() * 1.15])
        titulo = "Calendário de preços (menor tarifa por data de ida)"
        altura = 360
    fig.update_layout(title=dict(text=titulo, font=dict(size=14, color="#0F172A"), x=0.01))
    return layout_grafico(fig, altura)


with aba_tarifas:
    if not resultado:
        estado_vazio("Nenhuma busca nesta sessão",
                     "Escolha a rota e as datas na barra lateral e clique em "
                     "<b>Buscar passagens</b>. Use <b>Datas flexíveis</b> ou "
                     "<b>Qualquer destino</b> para achar o menor preço.")
    elif voos.empty:
        estado_vazio("Nenhum voo encontrado", "Tente outras datas ou relaxe o filtro de paradas.")
    else:
        fig_v = grafico_varredura(voos)
        if fig_v is not None:
            st.plotly_chart(fig_v, width="stretch", config={"displayModeBar": False})

        tabela = voos.copy()
        tabela["paradas_badge"] = tabela["paradas"].clip(upper=3).map(
            lambda n: [BADGE_PARADAS[int(n)]])
        tabela["ida_fmt"] = tabela["data_ida"].map(data_br)
        tabela["volta_fmt"] = tabela["data_volta"].map(data_br)
        tabela["faixa"] = tabela["preco_brl"]
        pmin, pmax = float(tabela["preco_brl"].min()), float(tabela["preco_brl"].max())

        st.caption(
            f"{len(tabela)} itinerários em {resultado['consultas']} consulta(s) · "
            f"{resultado['adultos']} adulto(s)"
            + (f", {resultado['criancas']} criança(s)" if resultado["criancas"] else "")
            + f" · {'ida e volta' if resultado['ida_e_volta'] else 'só ida'} · preço total em BRL"
        )
        nivel, faixa = voos.attrs.get("nivel_preco"), voos.attrs.get("faixa_tipica")
        if nivel:
            tipo_badge = {"baixo": "down", "alto": "up"}.get(nivel, "neutral")
            texto_faixa = (f" · faixa típica da rota: {brl(faixa[0])} a {brl(faixa[1])}"
                           if faixa else "")
            st.html(f'<div class="kpi-sub" style="margin:-0.3rem 0 0.6rem">Avaliação do Google: '
                    f'{badge("preço " + nivel, tipo_badge)}{texto_faixa}</div>')
        colunas = ["ida_fmt"] + (["volta_fmt"] if resultado["ida_e_volta"] else []) + [
            "companhia", "rota", "paradas_badge", "duracao", "partida", "chegada",
            "preco_brl", "faixa", "url_referencia"]
        st.dataframe(
            tabela,
            hide_index=True,
            width="stretch",
            height=min(38 * len(tabela) + 40, 560),
            column_order=colunas,
            column_config={
                "ida_fmt": st.column_config.TextColumn("Ida", width="small"),
                "volta_fmt": st.column_config.TextColumn("Volta", width="small"),
                "companhia": st.column_config.TextColumn("Companhia", width="medium"),
                "rota": st.column_config.TextColumn("Rota (ida)", width="medium"),
                "paradas_badge": st.column_config.MultiselectColumn(
                    "Paradas", options=BADGE_PARADAS,
                    color=["#10B981", "#F59E0B", "#F97316", "#EF4444"], width="small"),
                "duracao": st.column_config.TextColumn(
                    "Duração (ida)", width="small",
                    help="Via SearchApi: total com conexões. Acesso direto: soma dos voos."),
                "partida": st.column_config.TextColumn("Partida", width="small"),
                "chegada": st.column_config.TextColumn("Chegada", width="small"),
                "preco_brl": st.column_config.NumberColumn("Preço", format="R$ %.2f",
                                                           width="small"),
                "faixa": st.column_config.ProgressColumn(
                    "Faixa de preço", format="R$ %.0f", min_value=pmin,
                    max_value=pmax if pmax > pmin else pmin + 1, color="primary"),
                "url_referencia": st.column_config.LinkColumn(
                    "Google Flights", display_text="Abrir ↗", width="small"),
            },
        )
        st.download_button(
            "Exportar CSV", icon=":material/download:",
            data=voos.drop(columns=["duracao_min"])
            .to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
            file_name=f"tarifas_{datetime.now():%Y%m%d_%H%M}.csv",
            mime="text/csv",
        )
        if resultado["erros"]:
            with st.expander(f"{len(resultado['erros'])} consulta(s) com falha"):
                for e in resultado["erros"]:
                    st.caption(e)

with aba_mapa:
    companhia_sel, tarifa_sel, caminho = None, menor_hist, melhor_caminho
    if not voos.empty:
        opcoes = voos.head(20).reset_index(drop=True)
        escolha = st.selectbox(
            "Itinerário", opcoes.index,
            format_func=lambda i: (f"{brl(opcoes.at[i, 'preco_brl'])} · "
                                  f"{data_br(opcoes.at[i, 'data_ida'])} · "
                                  f"{opcoes.at[i, 'companhia']} · {opcoes.at[i, 'rota']}"),
        )
        linha = opcoes.loc[escolha]
        caminho = linha["rota"].split(" → ")
        companhia_sel, tarifa_sel = linha["companhia"], float(linha["preco_brl"])
    elif caminho:
        st.caption("Sem busca ativa: exibindo a rota direta por grande círculo.")

    if not caminho:
        estado_vazio("Mapa disponível após a busca",
                     "Com origem ou destino em aberto, a rota aparece quando houver resultado.")
    else:
        try:
            fig, trechos = figura_rota(caminho, aeroportos, companhia=companhia_sel,
                                       menor_tarifa=tarifa_sel)
            total = sum(t.km for t in trechos)
            pernas = "".join(
                f'<div class="trip-leg"><b>{t.de} → {t.para}</b> · {km(t.km)}</div>'
                for t in trechos)
            st.html(f'<div class="trip-strip">{pernas}'
                    f'<div class="trip-leg">Total <b>{km(total)}</b></div></div>')
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
        except KeyError as e:
            st.warning(f"{e.args[0]}. Rode `python setup_airports.py` para atualizar a base.")

with aba_hist:
    buscas = db.resumo_por_busca(hist)
    if not rota_foco:
        estado_vazio("Histórico por rota",
                     "Faça uma busca: o histórico mostra a rota mais barata encontrada.")
    elif buscas.empty:
        estado_vazio(f"Sem histórico para {rota_foco[0]} → {rota_foco[1]}",
                     "Cada busca é gravada automaticamente e passa a compor a tendência.")
    else:
        fuso = "America/Sao_Paulo"
        buscas["quando"] = buscas["created_at"].dt.tz_convert(fuso)
        pontos = hist.assign(quando=hist["created_at"].dt.tz_convert(fuso))

        fig_h = go.Figure()
        fig_h.add_trace(go.Scatter(
            x=pontos["quando"], y=pontos["preco_brl"], mode="markers", name="Ofertas",
            marker=dict(size=5, color="rgba(100,116,139,0.28)"),
            customdata=pontos[["companhia"]],
            hovertemplate="%{x|%d/%m %H:%M}<br>R$ %{y:,.0f}<br>%{customdata[0]}<extra></extra>",
        ))
        fig_h.add_trace(go.Scatter(
            x=buscas["quando"], y=buscas["menor_preco"], mode="lines+markers",
            name="Menor preço da busca", line=dict(color=AZUL, width=3, shape="spline"),
            marker=dict(size=8, color=AZUL, line=dict(width=2, color="#FFFFFF")),
            fill="tozeroy", fillcolor="rgba(37,99,235,0.07)",
            hovertemplate="%{x|%d/%m/%Y %H:%M}<br><b>R$ %{y:,.0f}</b><extra></extra>",
        ))
        if media_hist:
            fig_h.add_hline(y=media_hist, line=dict(color=CINZA, dash="dash", width=1.5),
                            annotation_text=f"Média {brl(media_hist)}",
                            annotation_position="top left",
                            annotation_font=dict(color="#64748B", size=11))
        if preco_alvo:
            fig_h.add_hline(y=preco_alvo, line=dict(color=VERDE, dash="dash", width=1.5),
                            annotation_text=f"Alvo {brl(preco_alvo)}",
                            annotation_position="bottom left",
                            annotation_font=dict(color="#047857", size=11))
        y_min = min(buscas["menor_preco"].min(), preco_alvo or float("inf"))
        y_max = max(pontos["preco_brl"].quantile(0.95), preco_alvo or 0)
        fig_h.update_layout(
            title=dict(text=f"{rota_foco[0]} → {rota_foco[1]}",
                       font=dict(size=14, color="#0F172A"), x=0.01),
            legend=dict(orientation="h", y=1.1, x=1, xanchor="right", bgcolor="rgba(0,0,0,0)"),
            hovermode="closest",
        )
        fig_h.update_yaxes(tickprefix="R$ ", separatethousands=True,
                           range=[y_min * 0.9, y_max * 1.08])
        st.plotly_chart(layout_grafico(fig_h, 440), width="stretch",
                        config={"displayModeBar": False})
        st.caption(f"{len(buscas)} busca(s) · {len(hist)} ofertas gravadas · "
                   f"banco: {db.backend_ativo()}")
