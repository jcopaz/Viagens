"""Radar de Passagens — busca de tarifas, histórico de preços e rotas geodésicas."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import database as db
from config import DATA_DIR
from flight_search import CLASSES, FlightSearchError, SearchParams, buscar_voos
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


def indice(iata: str) -> int:
    pos = aeroportos.index[aeroportos["iata"] == iata]
    return int(pos[0]) if len(pos) else 0


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.html('<div class="sidebar-brand">✈ Radar de Passagens</div>'
            '<div class="sidebar-caption">Tarifas em BRL via Google Flights</div>')
    tipo = st.segmented_control("Tipo de viagem", ["Ida e volta", "Só ida"],
                                default="Ida e volta", width="stretch")
    with st.form("busca", border=False):
        origem_lbl = st.selectbox("Origem", rotulos, index=indice("GRU"),
                                  placeholder="Digite cidade ou código IATA")
        destino_lbl = st.selectbox("Destino", rotulos, index=indice("LIS"),
                                   placeholder="Digite cidade ou código IATA")
        c1, c2 = st.columns(2)
        data_ida = c1.date_input("Ida", value=date.today() + timedelta(days=30),
                                 min_value=date.today(), format="DD/MM/YYYY")
        data_volta = c2.date_input("Volta", value=date.today() + timedelta(days=37),
                                   min_value=date.today(), format="DD/MM/YYYY",
                                   disabled=(tipo == "Só ida"))
        c3, c4 = st.columns(2)
        adultos = c3.number_input("Adultos", min_value=1, max_value=9, value=1, step=1)
        criancas = c4.number_input("Crianças", min_value=0, max_value=8, value=0, step=1)
        paradas_lbl = st.selectbox("Máximo de paradas", list(PARADAS), index=0)
        classe_lbl = st.selectbox("Classe", list(CLASSES), index=0)
        preco_alvo = st.number_input("Preço-alvo (R$)", min_value=0.0, value=3500.0,
                                     step=100.0, format="%.0f",
                                     help="Tarifa total que você considera um bom negócio.")
        buscar = st.form_submit_button("Buscar passagens", type="primary",
                                       icon=":material/search:", width="stretch")

origem = origem_lbl[:3]
destino = destino_lbl[:3]
ida_e_volta = tipo != "Só ida"

# ------------------------------------------------------------------ busca
if buscar:
    params = SearchParams(
        origem=origem, destino=destino, data_ida=data_ida,
        data_volta=data_volta if ida_e_volta else None,
        adultos=int(adultos), criancas=int(criancas),
        max_paradas=PARADAS[paradas_lbl], classe=CLASSES[classe_lbl],
    )
    st.session_state.pop("erro", None)
    try:
        with st.spinner(f"Consultando tarifas {origem} → {destino}…"):
            voos = buscar_voos(params)
        st.session_state["resultado"] = {"params": params, "voos": voos,
                                         "em": datetime.now(timezone.utc)}
        if not voos.empty:
            try:
                db.salvar_lote(
                    voos, origem=origem, destino=destino,
                    data_ida=data_ida.isoformat(),
                    data_volta=data_volta.isoformat() if ida_e_volta else None,
                    adultos=int(adultos), criancas=int(criancas),
                )
                historico_cache.clear()
            except Exception as e:  # falha de banco não derruba a busca
                st.toast(f"Resultados não gravados no histórico: {type(e).__name__}",
                         icon=":material/warning:")
    except FlightSearchError as e:
        st.session_state["erro"] = str(e)
        st.session_state.pop("resultado", None)

resultado = st.session_state.get("resultado")
if resultado and (resultado["params"].origem, resultado["params"].destino) != (origem, destino):
    resultado = None  # rota mudou: não mistura resultados antigos
voos: pd.DataFrame = resultado["voos"] if resultado else pd.DataFrame()

try:
    hist = historico_cache(origem, destino)
    erro_hist = None
except Exception as e:
    hist, erro_hist = pd.DataFrame(), f"{type(e).__name__}: {e}"

# ------------------------------------------------------------------ cabeçalho
if db.backend_ativo() == "supabase":
    status = '<span class="status-dot cloud"></span>Conectado: Supabase'
else:
    status = '<span class="status-dot local"></span>Modo Local: SQLite'
st.html(f"""
<div class="hero">
  <div>
    <h1>Radar de Passagens</h1>
    <p>Busca de tarifas, monitoramento de preços e rotas geodésicas · {origem} → {destino}</p>
  </div>
  <span class="status-pill">{status}</span>
</div>""")

if st.session_state.get("erro"):
    st.error(st.session_state["erro"], icon=":material/error:")
if erro_hist:
    st.warning(f"Não foi possível ler o histórico: {erro_hist}", icon=":material/database:")

# ------------------------------------------------------------------ KPIs
preco_atual = float(voos["preco_brl"].min()) if not voos.empty else None
menor_hist = db.menor_preco_historico(hist)
media_hist = db.media_rota(hist)
variacao = db.variacao_ultima_busca(hist) if resultado else None

melhor_caminho = (voos.iloc[0]["rota"].split(" → ") if not voos.empty else [origem, destino])
try:
    distancia = distancia_total_km(melhor_caminho, aeroportos)
except KeyError:
    distancia = None

# Card 1 — menor preço atual
if variacao is None:
    sub1 = badge("primeira busca da rota", "neutral") if resultado else "Faça uma busca"
else:
    seta = "▼" if variacao < 0 else "▲"
    sub1 = badge(f"{seta} {abs(variacao):.1f}%", "down" if variacao <= 0 else "up") + " vs. última busca"

# Card 2 — histórico
if menor_hist is not None:
    quando = hist.loc[hist["preco_brl"].idxmin(), "created_at"].tz_convert("America/Sao_Paulo")
    sub2 = f"em {quando:%d/%m/%Y} · média {brl(media_hist)}"
else:
    sub2 = "Sem histórico para a rota"

# Card 3 — distância
n_trechos = len(melhor_caminho) - 1
sub3 = badge("geodésica WGS84", "info") + (" voo direto" if n_trechos == 1 else f" {n_trechos} trechos")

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


with aba_tarifas:
    if not resultado:
        estado_vazio("Nenhuma busca nesta sessão",
                     "Escolha a rota na barra lateral e clique em <b>Buscar passagens</b>.")
    elif voos.empty:
        estado_vazio("Nenhum voo encontrado", "Tente outras datas ou relaxe o filtro de paradas.")
    else:
        p = resultado["params"]
        tabela = voos.copy()
        tabela["paradas_badge"] = tabela["paradas"].clip(upper=3).map(
            lambda n: [BADGE_PARADAS[int(n)]])
        tabela["faixa"] = tabela["preco_brl"]
        pmin, pmax = float(tabela["preco_brl"].min()), float(tabela["preco_brl"].max())

        st.caption(
            f"{len(tabela)} itinerários · {p.adultos} adulto(s)"
            + (f", {p.criancas} criança(s)" if p.criancas else "")
            + f" · {'ida e volta' if p.data_volta else 'só ida'} · preço total em BRL"
        )
        st.dataframe(
            tabela,
            hide_index=True,
            width="stretch",
            height=min(38 * len(tabela) + 40, 560),
            column_order=["companhia", "rota", "paradas_badge", "duracao", "partida",
                          "chegada", "preco_brl", "faixa", "url_referencia"],
            column_config={
                "companhia": st.column_config.TextColumn("Companhia", width="medium"),
                "rota": st.column_config.TextColumn("Rota (ida)", width="medium"),
                "paradas_badge": st.column_config.MultiselectColumn(
                    "Paradas", options=BADGE_PARADAS,
                    color=["#2EC4B6", "#FFB703", "#FF7F51", "#FF5D73"], width="small"),
                "duracao": st.column_config.TextColumn("Tempo de voo", width="small",
                                                       help="Soma dos trechos de ida, sem escalas."),
                "partida": st.column_config.TextColumn("Partida", width="small"),
                "chegada": st.column_config.TextColumn("Chegada", width="small"),
                "preco_brl": st.column_config.NumberColumn("Preço", format="R$ %.2f",
                                                           width="small"),
                "faixa": st.column_config.ProgressColumn(
                    "Faixa de preço", format="R$ %.0f", min_value=pmin,
                    max_value=pmax if pmax > pmin else pmin + 1, color="primary"),
                "url_referencia": st.column_config.LinkColumn("Google Flights",
                                                              display_text="Abrir ↗",
                                                              width="small"),
            },
        )
        exportar = voos.drop(columns=["duracao_min"])
        st.download_button(
            "Exportar CSV", icon=":material/download:",
            data=exportar.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
            file_name=f"tarifas_{origem}_{destino}_{p.data_ida:%Y%m%d}.csv",
            mime="text/csv",
        )

with aba_mapa:
    companhia_sel, tarifa_sel, caminho = None, menor_hist, [origem, destino]
    if not voos.empty:
        opcoes = voos.head(20).reset_index(drop=True)
        escolha = st.selectbox(
            "Itinerário", opcoes.index,
            format_func=lambda i: (f"{brl(opcoes.at[i, 'preco_brl'])} · "
                                  f"{opcoes.at[i, 'companhia']} · {opcoes.at[i, 'rota']}"),
        )
        linha = opcoes.loc[escolha]
        caminho = linha["rota"].split(" → ")
        companhia_sel, tarifa_sel = linha["companhia"], float(linha["preco_brl"])
    else:
        st.caption("Sem busca ativa: exibindo a rota direta por grande círculo.")

    try:
        fig, trechos = figura_rota(caminho, aeroportos, companhia=companhia_sel,
                                   menor_tarifa=tarifa_sel)
        total = sum(t.km for t in trechos)
        pernas = "".join(
            f'<div class="trip-leg"><b>{t.de} → {t.para}</b> · {km(t.km)}</div>' for t in trechos
        )
        st.html(f'<div class="trip-strip">{pernas}'
                f'<div class="trip-leg">Total <b>{km(total)}</b></div></div>')
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    except KeyError as e:
        st.warning(f"{e.args[0]}. Rode `python setup_airports.py` para atualizar a base.")

with aba_hist:
    buscas = db.resumo_por_busca(hist)
    if buscas.empty:
        estado_vazio("Sem histórico para esta rota",
                     "Cada busca é gravada automaticamente e passa a compor a tendência.")
    else:
        fuso = "America/Sao_Paulo"
        buscas["quando"] = buscas["created_at"].dt.tz_convert(fuso)
        pontos = hist.assign(quando=hist["created_at"].dt.tz_convert(fuso))

        fig_h = go.Figure()
        fig_h.add_trace(go.Scatter(
            x=pontos["quando"], y=pontos["preco_brl"], mode="markers", name="Ofertas",
            marker=dict(size=5, color="rgba(144,224,239,0.22)"),
            customdata=pontos[["companhia"]],
            hovertemplate="%{x|%d/%m %H:%M}<br>R$ %{y:,.0f}<br>%{customdata[0]}<extra></extra>",
        ))
        fig_h.add_trace(go.Scatter(
            x=buscas["quando"], y=buscas["menor_preco"], mode="lines+markers",
            name="Menor preço da busca", line=dict(color="#00B4D8", width=3, shape="spline"),
            marker=dict(size=8, color="#00B4D8", line=dict(width=2, color="#0E1117")),
            fill="tozeroy", fillcolor="rgba(0,180,216,0.06)",
            hovertemplate="%{x|%d/%m/%Y %H:%M}<br><b>R$ %{y:,.0f}</b><extra></extra>",
        ))
        if media_hist:
            fig_h.add_hline(y=media_hist, line=dict(color="#8B98A9", dash="dash", width=1.5),
                            annotation_text=f"Média {brl(media_hist)}",
                            annotation_position="top left",
                            annotation_font=dict(color="#8B98A9", size=11))
        if preco_alvo:
            fig_h.add_hline(y=preco_alvo, line=dict(color="#3DDC97", dash="dash", width=1.5),
                            annotation_text=f"Alvo {brl(preco_alvo)}",
                            annotation_position="bottom left",
                            annotation_font=dict(color="#3DDC97", size=11))
        y_min = min(buscas["menor_preco"].min(), preco_alvo or float("inf"))
        y_max = max(pontos["preco_brl"].quantile(0.95), preco_alvo or 0)
        fig_h.update_layout(
            height=440, margin=dict(l=10, r=10, t=30, b=10),
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#C9D4E0", family="Inter, sans-serif"),
            legend=dict(orientation="h", y=1.08, x=0, bgcolor="rgba(0,0,0,0)"),
            hovermode="closest",
            xaxis=dict(gridcolor="rgba(255,255,255,0.05)", title=None),
            yaxis=dict(gridcolor="rgba(255,255,255,0.05)", title=None, tickprefix="R$ ",
                       separatethousands=True, range=[y_min * 0.9, y_max * 1.08]),
            separators=",.",
        )
        st.plotly_chart(fig_h, width="stretch", config={"displayModeBar": False})
        st.caption(f"{len(buscas)} busca(s) · {len(hist)} ofertas gravadas para {origem} → {destino}"
                   " · banco: " + db.backend_ativo())
