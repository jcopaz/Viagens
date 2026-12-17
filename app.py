"""Radar de Passagens — busca de tarifas, histórico de preços e rotas geodésicas."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import database as db
from config import DATA_DIR, get_secret
import aba_planejar
import compra
import stopover
from flight_search import (
    CLASSES, DESTINOS_POR_REGIAO, LOCAIS, MAX_CONSULTAS, ORIGENS_BRASIL, FlightSearchError,
    MODO_DEMO, NOME_PROVEDOR, SearchParams, buscar_janela, buscar_varredura, provedor_ativo,
    rota_valida, saldo_api,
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


def com_noites(df: pd.DataFrame) -> pd.DataFrame:
    volta = pd.to_datetime(df["data_volta"], errors="coerce")
    return df.assign(noites=(volta - pd.to_datetime(df["data_ida"])).dt.days)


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
    # Países, estados/regiões e cidades com vários aeroportos entram no topo da lista,
    # com as coordenadas do aeroporto principal (usadas no mapa sem itinerário).
    coords = df.set_index("iata")
    icones = {"país": "🌎 País", "estado": "🗺 Estado", "região": "🗺 Região",
              "cidade": "🏙 Cidade"}
    ordem = {"país": 0, "estado": 1, "região": 1, "cidade": 2}
    cidades = [
        {"iata": cod, "nome": "Todos os aeroportos: " + ", ".join(aps), "cidade": nome,
         "pais": pais, "latitude": coords.at[aps[0], "latitude"],
         "longitude": coords.at[aps[0], "longitude"],
         "rotulo": f"{icones[tipo]}: {nome} · {len(aps)} aeroportos ({', '.join(aps)})"}
        for cod, (nome, pais, tipo, aps) in sorted(
            LOCAIS.items(), key=lambda kv: (ordem[kv[1][2]], kv[1][0]))
    ]
    return pd.concat([pd.DataFrame(cidades), df], ignore_index=True)


@st.cache_data(ttl=120, show_spinner=False)
def saldo_cache(provedor: str) -> int | None:
    return saldo_api(provedor)


@st.cache_data(ttl=300, show_spinner=False)
def historico_cache(origem: str, destino: str) -> pd.DataFrame:
    return db.historico_rota(origem, destino)


aeroportos = carregar_aeroportos()
rotulos = aeroportos["rotulo"].tolist()
CODIGO_DO_ROTULO = dict(zip(aeroportos["rotulo"], aeroportos["iata"]))


def nome_local(codigo: str) -> str:
    return LOCAIS[codigo][0] if codigo in LOCAIS else codigo


def indice(iata: str, deslocamento: int = 1) -> int:
    pos = aeroportos.index[aeroportos["iata"] == iata]
    return int(pos[0]) + deslocamento if len(pos) else 0


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.html('<div class="sidebar-brand">✈ Radar de Passagens</div>'
            '<div class="sidebar-caption">Tarifas em BRL via Google Flights</div>')
    modo_demo = st.toggle(
        "Modo demonstração", value=False,
        help="Tarifas simuladas (realistas, mas não reais) para testar o app sem gastar "
             "consultas. Os resultados não entram no histórico.")
    MODO_DEMO.set(modo_demo)

    secao("Rota")
    origem_lbl = st.selectbox("Origem", [QUALQUER_ORIGEM, *rotulos], index=indice("SAO"),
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
    modo_datas = st.segmented_control("Datas", ["Datas fixas", "Janela de férias"],
                                      default="Datas fixas", width="stretch") or "Datas fixas"
    janela_modo = modo_datas == "Janela de férias"

    noites, noites_faixa, jan_ini, jan_fim = None, None, None, None
    if not janela_modo:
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
    else:
        janela = st.date_input(
            "Janela de férias",
            value=(date.today() + timedelta(days=30), date.today() + timedelta(days=60)),
            min_value=date.today(), format="DD/MM/YYYY",
            help="Primeiro e último dia disponíveis: ida e volta precisam caber na janela.")
        if isinstance(janela, (tuple, list)) and len(janela) == 2:
            jan_ini, jan_fim = janela
        dias_janela = (jan_fim - jan_ini).days if jan_ini else 0
        if ida_e_volta:
            teto = max(2, min(30, dias_janela))
            noites_faixa = st.slider("Noites no destino", min_value=1, max_value=teto,
                                     value=(min(7, teto), min(10, teto)),
                                     help="Duração mínima e máxima da viagem.")
        data_ida = jan_ini or date.today()

    secao("Passageiros e filtros")
    c3, c4 = st.columns(2)
    adultos = c3.number_input("Adultos", min_value=1, max_value=9, value=1, step=1)
    criancas = c4.number_input("Crianças", min_value=0, max_value=8, value=0, step=1)
    n_pax = int(adultos) + int(criancas)
    n_malas = st.number_input(
        "Passageiros com mala despachada", min_value=0, max_value=n_pax, value=0, step=1,
        help="Tarifas mais baratas costumam incluir só a bagagem de mão. O custo das malas é "
             "uma estimativa somada ao preço; mudar este campo não gasta consulta.")
    if n_malas:
        with st.expander("Valor estimado por mala", icon=":material/luggage:"):
            st.caption("Por mala, por trecho (ida e volta = 2 trechos). Ajuste conforme a "
                       "companhia: compra antecipada no site costuma sair mais barata.")
            taxa_nacional = st.number_input("Voo nacional (R$)", min_value=0, value=180, step=10)
            taxa_internacional = st.number_input("Voo internacional (R$)", min_value=0,
                                                 value=450, step=10)
    else:
        taxa_nacional, taxa_internacional = 180, 450
    paradas_lbl = st.selectbox("Máximo de paradas", list(PARADAS), index=0)
    classe_lbl = st.selectbox("Classe", list(CLASSES), index=0)
    preco_alvo = st.number_input("Preço-alvo (R$)", min_value=0.0, value=3500.0, step=100.0,
                                 format="%.0f",
                                 help="Tarifa total que você considera um bom negócio.")

    # ---- plano de consultas
    origens = ORIGENS_BRASIL if origem_lbl == QUALQUER_ORIGEM else [CODIGO_DO_ROTULO[origem_lbl]]
    destinos = DESTINOS_POR_REGIAO[regiao] if regiao else [CODIGO_DO_ROTULO[destino_lbl]]
    n_rotas = sum(1 for o in origens for d in destinos if rota_valida(o, d))
    ambos_abertos = origem_lbl == QUALQUER_ORIGEM and destino_lbl == QUALQUER_DESTINO
    provedor = provedor_ativo()

    api_paga = provedor in ("serpapi", "searchapi")
    exploracao_gratis = janela_modo and api_paga and bool(get_secret("TRAVELPAYOUTS_TOKEN"))
    orcamento = n_rotas
    if janela_modo and not ambos_abertos and 0 < n_rotas < MAX_CONSULTAS:
        orcamento = st.slider(
            "Consultas a gastar", min_value=n_rotas, max_value=MAX_CONSULTAS,
            value=min(MAX_CONSULTAS, max(8, n_rotas + 4)),
            help="Mais consultas cobrem melhor a janela. Parte delas refina a busca em "
                 "torno da data mais barata encontrada.")
    n_consultas = orcamento

    bloqueio = None
    if ambos_abertos:
        bloqueio = "Escolha ao menos a origem ou o destino."
    elif n_rotas == 0:
        bloqueio = "Origem e destino precisam ser diferentes."
    elif janela_modo and not jan_ini:
        bloqueio = "Selecione o primeiro e o último dia da janela."
    elif janela_modo and noites_faixa and dias_janela < noites_faixa[0]:
        bloqueio = "A janela é menor que a duração mínima da viagem."
    elif n_consultas > MAX_CONSULTAS:
        bloqueio = f"{n_consultas} consultas: o máximo é {MAX_CONSULTAS}. Reduza a busca."

    cota = f" da cota da {NOME_PROVEDOR[provedor]}" if api_paga else ""
    if bloqueio:
        st.warning(bloqueio, icon=":material/info:")
    elif provedor == "demo":
        st.caption(f":material/science: Modo demonstração: {n_consultas} consulta(s) "
                   "simulada(s), sem custo.")
    elif exploracao_gratis:
        st.caption(":material/travel_explore: Exploração **grátis** da janela (Travelpayouts) "
                   f"+ até **{min(n_consultas, 3)} consultas**{cota} para confirmar o preço real.")
    elif janela_modo:
        st.caption(f":material/travel_explore: Até **{n_consultas} consultas**{cota} "
                   f"(~{n_consultas * 5} s): explora a janela e refina perto da melhor data.")
    elif n_consultas > 1:
        st.caption(f":material/travel_explore: {n_rotas} rotas = **{n_consultas} consultas**{cota}.")
    elif cota:
        st.caption(f":material/travel_explore: 1 consulta{cota}.")
    if provedor == "direto":
        st.warning("**Nenhuma API configurada** (SERPAPI_KEY ou SEARCHAPI_KEY). Sem ela o Google "
                   "costuma bloquear as buscas. Use o modo demonstração para testar.",
                   icon=":material/key_off:")
    if api_paga:
        saldo = saldo_cache(provedor)
        if saldo is not None:
            st.caption(f":material/toll: Saldo {NOME_PROVEDOR[provedor]}: **{saldo}** consultas. "
                       "Repetir a mesma busca em 1 h não gasta cota.")

    buscar = st.button("Buscar passagens", type="primary", icon=":material/search:",
                       width="stretch", disabled=bool(bloqueio))

# Identifica a busca pela rota escolhida: trocar origem/destino descarta o resultado anterior.
chave_rota = (origem_lbl, destino_lbl, regiao)
rotulo_origem = "Qualquer origem" if origem_lbl == QUALQUER_ORIGEM else nome_local(CODIGO_DO_ROTULO[origem_lbl])
rotulo_destino = f"Qualquer destino ({regiao})" if regiao else nome_local(CODIGO_DO_ROTULO[destino_lbl])

# ------------------------------------------------------------------ busca
if buscar:
    base = SearchParams(
        origem=origens[0], destino=destinos[0], data_ida=data_ida,
        adultos=int(adultos), criancas=int(criancas),
        max_paradas=PARADAS[paradas_lbl], classe=CLASSES[classe_lbl],
    )
    st.session_state.pop("erro", None)
    st.session_state.pop("cotacoes", None)
    barra = st.progress(0.0, text="Preparando consultas…")

    def progresso(i: int, total: int, texto: str) -> None:
        barra.progress(i / total, text=f"Consultando {texto}  ({min(i + 1, total)}/{total})")

    try:
        if janela_modo:
            r = buscar_janela(base, origens, destinos, jan_ini, jan_fim,
                              tuple(noites_faixa) if ida_e_volta else None, orcamento,
                              progresso=progresso)
        else:
            r = buscar_varredura(base, origens, destinos, [data_ida], noites=noites,
                                 progresso=progresso)
        st.session_state["resultado"] = {
            "chave": chave_rota, "voos": r.voos, "consultas": r.consultas, "base": base,
            "explorados": r.explorados, "demo": provedor == "demo",
            "erros": r.erros, "interrompida": r.interrompida,
            "varredura": n_consultas > 1, "ida_e_volta": ida_e_volta,
            "adultos": int(adultos), "criancas": int(criancas),
            "em": datetime.now(timezone.utc),
        }
        if r.voos.empty and r.erros:
            st.session_state["erro"] = r.erros[-1]
        falhas_gravacao = 0
        gravar = r.voos if provedor != "demo" else r.voos.iloc[0:0]  # simulado não vai ao histórico
        for (o, d), grupo in gravar.groupby(["origem", "destino"]):
            try:
                db.salvar_lote(grupo, origem=o, destino=d, data_ida=grupo["data_ida"].iloc[0],
                               data_volta=None, adultos=int(adultos), criancas=int(criancas))
            except Exception:  # falha de banco não derruba a busca
                falhas_gravacao += 1
        if falhas_gravacao:
            st.toast(f"{falhas_gravacao} rota(s) não gravada(s) no histórico.",
                     icon=":material/warning:")
        historico_cache.clear()
        saldo_cache.clear()
    except FlightSearchError as e:
        st.session_state["erro"] = str(e)
        st.session_state.pop("resultado", None)
    finally:
        barra.empty()

resultado = st.session_state.get("resultado")
if resultado and resultado["chave"] != chave_rota:
    resultado = None
voos: pd.DataFrame = resultado["voos"] if resultado else pd.DataFrame()

PAIS = aeroportos.drop_duplicates("iata").set_index("iata")["pais"]


def aplicar_malas(df: pd.DataFrame, ida_e_volta: bool) -> pd.DataFrame:
    """Soma a estimativa de malas ao preço e reordena pelo total.

    `tarifa_brl` guarda o preço do Google; `preco_brl` passa a ser o total com malas,
    para que KPIs, gráficos e ranking usem o custo real da viagem.
    """
    df = df.copy()
    df["tarifa_brl"] = df["preco_brl"]
    nacional = (df["origem"].map(PAIS) == "Brazil") & (df["destino"].map(PAIS) == "Brazil")
    taxa = nacional.map({True: taxa_nacional, False: taxa_internacional})
    df["malas_brl"] = n_malas * taxa * (2 if ida_e_volta else 1)
    df["preco_brl"] = df["tarifa_brl"] + df["malas_brl"]
    return df.sort_values(["preco_brl", "duracao_min"]).reset_index(drop=True)


if not voos.empty:
    voos = aplicar_malas(voos, resultado["ida_e_volta"])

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
cor_fonte = "cloud" if provedor in ("serpapi", "searchapi", "brightdata") else "local"
fonte = (f'<span class="status-dot {cor_fonte}"></span>Fonte: {NOME_PROVEDOR[provedor]}')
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

if provedor == "demo":
    st.info("**Modo demonstração:** preços simulados para testar o app. Não são tarifas reais "
            "e não entram no histórico.", icon=":material/science:")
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
    sub1 = badge(f"{melhor['origem']} → {melhor['destino']}", "info") + (
        f" ida {data_br(melhor['data_ida'])[:5]}")
    if melhor["data_volta"] and not pd.isna(melhor["data_volta"]):
        n_noites = (date.fromisoformat(melhor["data_volta"])
                    - date.fromisoformat(melhor["data_ida"])).days
        sub1 += f" · volta {data_br(melhor['data_volta'])[:5]} ({n_noites} noites)"
elif n_malas:
    melhor = voos.iloc[0]
    sub1 = (f"tarifa {brl(melhor['tarifa_brl'])} + "
            + badge(f"{n_malas} mala(s) ≈ {brl(melhor['malas_brl'])}", "info"))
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
def painel_compra(tabela: pd.DataFrame, linhas_sel: list[int]) -> None:
    """Onde comprar o voo selecionado: companhia aérea e agências, com link direto."""
    st.html('<div class="kpi-sub" style="margin:0.4rem 0 0.2rem"><b>Onde comprar</b> · '
            'clique numa linha da tabela para ver os preços na companhia aérea e nas agências, '
            'com link direto para a compra.</div>')
    if not linhas_sel:
        return
    linha = tabela.iloc[linhas_sel[0]].to_dict()
    prov = "demo" if resultado.get("demo") else provedor_ativo()
    if prov not in ("demo", "serpapi"):
        st.info("“Onde comprar” usa a SerpApi. Configure SERPAPI_KEY nos Secrets.")
        return
    n = compra.consultas_necessarias(linha)
    chave = (linha["origem"], linha["destino"], linha["data_ida"], linha.get("data_volta"),
             linha["companhia"], linha["partida"], linha["preco_brl"])
    cache = st.session_state.setdefault("opcoes_compra", {})
    descr = (f"{linha['companhia']} · {linha['rota']} · {data_br(linha['data_ida'])}"
             + (f" a {data_br(linha['data_volta'])}" if linha.get("data_volta") else ""))
    if chave not in cache:
        custo = "sem custo" if prov == "demo" else f"{n} consulta{'s' if n > 1 else ''}"
        if st.button(f"Ver onde comprar ({custo})", icon=":material/shopping_cart:",
                     help=descr, key="btn_onde_comprar"):
            try:
                with st.spinner("Consultando vendedores…"):
                    cache[chave] = compra.opcoes_compra(prov, resultado["base"], linha)
            except FlightSearchError as e:
                st.error(str(e))
                return
        else:
            st.caption(descr)
            return
    ops = cache[chave]
    if ops.empty:
        st.info("Nenhum vendedor encontrado para este voo.")
        return
    cia = ops[ops["tipo"].str.startswith("Companhia")]
    mais_barato = ops.iloc[0]
    c1, c2, c3 = st.columns(3)
    c1.metric("Mais barato", brl(mais_barato["preco_brl"]), mais_barato["vendedor"],
              delta_color="off")
    if not cia.empty:
        dif = cia.iloc[0]["preco_brl"] - mais_barato["preco_brl"]
        c2.metric("Direto na companhia", brl(cia.iloc[0]["preco_brl"]),
                  cia.iloc[0]["vendedor"] + (f" · {brl(dif)} a mais" if dif > 0 else ""),
                  delta_color="off")
    c3.metric("Vendedores", len(ops))
    st.caption(descr + " · tarifa sem malas despachadas"
               + (" · SIMULADO" if prov == "demo" else ""))
    st.dataframe(
        ops, hide_index=True, width="stretch",
        column_order=["vendedor", "tipo", "preco_brl", "bagagem", "voos", "link", "link_volta"],
        column_config={
            "vendedor": st.column_config.TextColumn("Vendedor", width="medium"),
            "tipo": st.column_config.TextColumn("Tipo", width="medium"),
            "preco_brl": st.column_config.NumberColumn("Preço", format="R$ %.2f", width="small"),
            "bagagem": st.column_config.TextColumn("Bagagem", width="medium"),
            "voos": st.column_config.TextColumn("Voos", width="small"),
            "link": st.column_config.LinkColumn("Comprar", display_text="Comprar ↗",
                                                width="small"),
            "link_volta": st.column_config.LinkColumn(
                "Volta", display_text="Comprar volta ↗", width="small",
                help="Quando a ida e a volta são vendidas separadamente."),
        },
    )


aba_tarifas, aba_mapa, aba_hist, aba_stop, aba_plan = st.tabs(
    [":material/sell: Melhores Tarifas", ":material/public: Mapa da Rota",
     ":material/monitoring: Histórico & Tendência", ":material/hotel: Stopover",
     ":material/family_restroom: Planejar viagem"]
)


def estado_vazio(titulo: str, texto: str) -> None:
    st.html(f'<div class="empty-state"><b>{titulo}</b><br>{texto}</div>')


def grafico_varredura(df: pd.DataFrame) -> go.Figure | None:
    """Barras com o menor preço por destino/origem ou por data, conforme o que variou."""
    varia_rota = df[["origem", "destino"]].drop_duplicates().shape[0] > 1
    varia_data = df["data_ida"].nunique() > 1
    if not (varia_rota or varia_data):
        return None
    df = com_noites(df)
    if not varia_rota and df["noites"].nunique() > 1:
        g = (df.groupby(["data_ida", "data_volta", "noites"], as_index=False)["preco_brl"].min()
             .assign(dia=lambda x: pd.to_datetime(x["data_ida"])))
        menor = g["preco_brl"].min()
        fig = go.Figure(go.Scatter(
            x=g["dia"], y=g["noites"], mode="markers+text",
            text=g["preco_brl"].map(lambda v: brl(v).replace("R$ ", "")),
            textposition="top center", textfont=dict(size=11, color=TEXTO),
            marker=dict(size=[26 if v == menor else 18 for v in g["preco_brl"]],
                        color=g["preco_brl"], colorscale=[[0, VERDE], [0.5, "#F59E0B"],
                                                          [1, "#EF4444"]],
                        line=dict(width=[3 if v == menor else 1 for v in g["preco_brl"]],
                                  color="#0F172A"),
                        colorbar=dict(title="R$", thickness=10, tickprefix="R$ ")),
            customdata=g[["data_volta"]].map(data_br),
            hovertemplate="Ida %{x|%d/%m} · volta %{customdata[0]}<br>%{y} noites"
                          "<br><b>R$ %{marker.color:,.0f}</b><extra></extra>",
        ))
        fig.update_xaxes(tickformat="%d/%m")
        fig.update_yaxes(dtick=1, title="noites")
        fig.update_layout(title=dict(text="Janela de férias: preço por data de ida e duração "
                                          "(maior marcador = mais barato)",
                                     font=dict(size=14, color="#0F172A"), x=0.01))
        return layout_grafico(fig, 380)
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
                     "<b>Buscar passagens</b>. Use <b>Janela de férias</b> ou "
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
            ("SIMULADO · " if resultado.get("demo") else "")
            + (f"{resultado['explorados']} datas exploradas grátis · "
               if resultado.get("explorados") else "")
            + f"{len(tabela)} itinerários em {resultado['consultas']} consulta(s) · "
            f"{resultado['adultos']} adulto(s)"
            + (f", {resultado['criancas']} criança(s)" if resultado["criancas"] else "")
            + f" · {'ida e volta' if resultado['ida_e_volta'] else 'só ida'} · preço total em BRL"
            + (f" · {n_malas} mala(s) despachada(s) estimada(s)" if n_malas else "")
        )
        nivel, faixa = voos.attrs.get("nivel_preco"), voos.attrs.get("faixa_tipica")
        if nivel:
            tipo_badge = {"baixo": "down", "alto": "up"}.get(nivel, "neutral")
            texto_faixa = (f" · faixa típica da rota: {brl(faixa[0])} a {brl(faixa[1])}"
                           if faixa else "")
            st.html(f'<div class="kpi-sub" style="margin:-0.3rem 0 0.6rem">Avaliação do Google: '
                    f'{badge("preço " + nivel, tipo_badge)}{texto_faixa}</div>')
        tabela = com_noites(tabela)
        colunas = ["ida_fmt"] + (["volta_fmt", "noites"] if resultado["ida_e_volta"] else []) + [
            "companhia", "rota", "paradas_badge", "duracao", "partida", "chegada",
            *(["tarifa_brl", "malas_brl"] if n_malas else []),
            "preco_brl", "faixa", "url_referencia"]
        sel = st.dataframe(
            tabela,
            hide_index=True,
            width="stretch",
            height=min(38 * len(tabela) + 40, 560),
            column_order=colunas,
            on_select="rerun",
            selection_mode="single-row",
            key="tabela_tarifas",
            column_config={
                "ida_fmt": st.column_config.TextColumn("Ida", width="small"),
                "volta_fmt": st.column_config.TextColumn("Volta", width="small"),
                "noites": st.column_config.NumberColumn("Noites", width="small"),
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
                "tarifa_brl": st.column_config.NumberColumn("Tarifa", format="R$ %.2f",
                                                            width="small"),
                "malas_brl": st.column_config.NumberColumn(
                    "Malas (estim.)", format="R$ %.2f", width="small",
                    help="Estimativa: passageiros com mala × valor por mala × trechos."),
                "preco_brl": st.column_config.NumberColumn(
                    "Total c/ malas" if n_malas else "Preço", format="R$ %.2f", width="small"),
                "faixa": st.column_config.ProgressColumn(
                    "Faixa de preço", format="R$ %.0f", min_value=pmin,
                    max_value=pmax if pmax > pmin else pmin + 1, color="primary"),
                "url_referencia": st.column_config.LinkColumn(
                    "Google Flights", display_text="Abrir ↗", width="small"),
            },
        )
        painel_compra(tabela, sel.selection.rows)
        st.download_button(
            "Exportar CSV", icon=":material/download:",
            data=voos.drop(columns=["duracao_min", "token_compra"], errors="ignore")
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


# ------------------------------------------------------------------ stopover
with aba_stop:
    if not rota_foco:
        estado_vazio("Stopover por rota",
                     "Defina origem e destino (ou faça uma busca) para ver as paradas possíveis.")
    else:
        # Referência: a melhor combinação encontrada (mesma rota e mesmas datas).
        melhor = voos.iloc[0] if not voos.empty else None
        mesmas_datas = (
            voos[(voos["origem"] == melhor["origem"]) & (voos["destino"] == melhor["destino"])
                 & (voos["data_ida"] == melhor["data_ida"])
                 & (voos["data_volta"].fillna("") == (melhor["data_volta"] or ""))]
            if melhor is not None else None)
        cand = stopover.candidatos(*rota_foco, aeroportos, mesmas_datas)

        st.caption(
            f"Programas de stopover para {rota_foco[0]} → {rota_foco[1]}: companhias que deixam "
            "você ficar alguns dias na cidade da conexão sem custo extra na passagem ou com "
            "hotel grátis ou com desconto. As condições mudam: confira no site da companhia.")
        if cand.empty:
            estado_vazio("Nenhum programa de stopover no caminho desta rota",
                         "Os programas conhecidos ficam longe demais do trajeto direto.")
        else:
            st.dataframe(
                cand, hide_index=True, width="stretch",
                column_order=["companhia", "cidade", "hub", "programa", "beneficio", "visto",
                              "desvio_pct", "preco_base", "site"],
                column_config={
                    "companhia": st.column_config.TextColumn("Companhia", width="small"),
                    "cidade": st.column_config.TextColumn("Parada", width="small"),
                    "hub": st.column_config.TextColumn("Aeroporto", width="small"),
                    "programa": st.column_config.TextColumn("Programa", width="small"),
                    "beneficio": st.column_config.TextColumn("Benefício", width="large"),
                    "visto": st.column_config.CheckboxColumn(
                        "Nos resultados", help="A companhia tem voo com conexão nesse "
                        "aeroporto entre os resultados da sua busca."),
                    "desvio_pct": st.column_config.NumberColumn(
                        "Desvio da rota", format="%.0f%%",
                        help="Distância extra de ir pelo hub em vez da rota direta."),
                    "preco_base": st.column_config.NumberColumn(
                        "Sem parada (busca)", format="R$ %.0f",
                        help="Menor tarifa da companhia via esse hub na sua busca, sem malas."),
                    "site": st.column_config.LinkColumn("Condições", display_text="Site ↗"),
                },
            )

            if provedor not in ("serpapi", "searchapi", "demo"):
                st.info("A cotação com stopover usa a SerpApi ou a SearchApi (ou o modo "
                        "demonstração).",
                        icon=":material/key_off:")
            elif melhor is None:
                st.info("Faça uma busca: a cotação usa as datas da melhor opção encontrada.",
                        icon=":material/info:")
            else:
                ida = date.fromisoformat(melhor["data_ida"])
                volta = (date.fromisoformat(melhor["data_volta"])
                         if melhor["data_volta"] and not pd.isna(melhor["data_volta"]) else None)
                st.markdown(f"**Cotar com parada** · ida {ida:%d/%m}"
                            + (f", volta {volta:%d/%m}" if volta else "")
                            + f" · {resultado['adultos'] + resultado['criancas']} passageiro(s)")
                c1, c2, c3 = st.columns([3, 1.2, 1.4], vertical_alignment="bottom")
                i = c1.selectbox(
                    "Parada", cand.index,
                    format_func=lambda k: (f"{cand.at[k, 'cidade']} ({cand.at[k, 'hub']}) · "
                                           f"{cand.at[k, 'companhia']}"))
                linha = cand.loc[i]
                limite = int(linha["noites_max"])
                if volta:
                    limite = max(1, min(limite, (volta - ida).days - 1))
                noites_st = c2.number_input("Noites na parada", min_value=1, max_value=limite,
                                            value=min(3, limite))
                base_conhecida = pd.notna(linha["preco_base"])
                custo = 1 if base_conhecida else 2
                rotulo_cotar = ("Cotar (sem custo)" if provedor == "demo"
                                else f"Cotar ({custo} consulta{'s' if custo > 1 else ''})")
                if c3.button(rotulo_cotar,
                             type="primary", icon=":material/request_quote:", width="stretch"):
                    base_cot = replace(resultado["base"], origem=melhor["origem"],
                                       destino=melhor["destino"], data_ida=ida, data_volta=volta)
                    try:
                        with st.spinner(f"Cotando parada em {linha['cidade']}…"):
                            cot = stopover.cotar(
                                base_cot, linha["hub"], int(noites_st), linha["cia"],
                                float(linha["preco_base"]) if base_conhecida else None)
                        st.session_state.setdefault("cotacoes", []).insert(
                            0, {"cot": cot, "cidade": linha["cidade"],
                                "companhia": linha["companhia"], "ida": ida, "volta": volta})
                        saldo_cache.clear()
                    except FlightSearchError as e:
                        st.error(str(e), icon=":material/error:")

            for item in st.session_state.get("cotacoes", []):
                cot = item["cot"]
                rotulo, tipo_badge = stopover.classificar(cot)
                saida = item["ida"] + timedelta(days=cot.noites)
                with st.container(border=True):
                    st.html(
                        f"<b>{item['cidade']} ({cot.hub})</b> · {item['companhia']} · "
                        f"{cot.noites} noite(s): chega {item['ida']:%d/%m}, segue viagem "
                        f"{saida:%d/%m} &nbsp;{badge(rotulo, tipo_badge)}")
                    m1, m2, m3 = st.columns(3)
                    m1.metric("Sem parada", brl(cot.preco_sem_parada))
                    m2.metric("Com parada", brl(cot.preco_com_parada))
                    if cot.diferenca is not None:
                        m3.metric("Diferença", brl(abs(cot.diferenca)),
                                  delta=f"{cot.diferenca_pct:+.1f}%", delta_color="inverse",
                                  help="Positivo = a parada custa mais.")
                    st.caption("Preço total do roteiro para todos os passageiros, sem malas, "
                               f"só na {item['companhia']}. Confirme na compra: o Google pode "
                               "mostrar a tarifa de uma combinação de voos diferente.")

with aba_plan:
    aba_planejar.render(origens[0], data_ida)
