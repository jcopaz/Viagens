"""Aba "Planejar viagem": compara roteiros pelo custo total da família e recomenda um."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

import demo
import planejador as pl
from flight_search import FlightSearchError, SearchParams, buscar_voos, provedor_ativo

# Grupos do gráfico (categorias somadas) e cores da paleta categórica, em ordem fixa.
GRUPOS = {
    "Passagens": ["Passagens"],
    "Deslocamento e transporte": ["Deslocamento extra", "Transporte local"],
    "Hospedagem": ["Hospedagem"],
    "Alimentação": ["Alimentação"],
    "Passeios e ingressos": ["Passeios"],
    "Seguro, documentos e imprevistos": ["Seguro e documentos", "Imprevistos"],
}
CORES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]


def _brl(v: float) -> str:
    return f"R$ {v:,.0f}".replace(",", ".")


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def cambio_do_dia() -> tuple[dict[str, float], str]:
    try:
        r = requests.get("https://open.er-api.com/v6/latest/BRL", timeout=10).json()
        taxas = {m: round(1 / r["rates"][m], 3) for m in ("USD", "EUR", "GBP")}
        return {"BRL": 1.0, **taxas}, f"câmbio de {r.get('time_last_update_utc', '')[5:16]}"
    except Exception:
        return dict(pl.CAMBIO_PADRAO), "câmbio padrão (sem conexão)"


def _parametros_voo(origem: str, base: pl.Base, ida: date, dias: int, v: pl.Viajantes) -> SearchParams:
    return SearchParams(origem, base.codigo, ida, ida + timedelta(days=dias - 1),
                        adultos=v.pagantes_adulto, criancas=v.criancas)


def _passagem_estimada(p: SearchParams, bebes: int) -> float | None:
    df = demo.gerar(p, "")
    if df.empty:
        return None
    menor = float(df["preco_brl"].min())
    return menor * (1 + 0.1 * bebes / max(1, p.adultos + p.criancas))


def render(origem_padrao: str, data_padrao: date) -> None:
    st.html('<div class="kpi-sub" style="margin-bottom:0.6rem">Compare roteiros pelo <b>custo total '
            'da família</b> (passagens, deslocamentos, hospedagem fora da casa da família, transporte, '
            'alimentação, passeios e seguro) e veja qual dá mais experiência pelo dinheiro.</div>')

    # ---------------------------------------------------------------- entradas
    c1, c2, c3, c4 = st.columns([1.3, 1, 1, 1])
    bases = c1.multiselect("Destinos com casa da família", list(pl.BASES),
                           default=list(pl.BASES), format_func=lambda k: pl.BASES[k].nome)
    ida = c2.date_input("Ida", value=max(data_padrao, date.today() + timedelta(days=7)),
                        min_value=date.today(), format="DD/MM/YYYY", key="plan_ida")
    dias = c3.number_input("Dias de viagem", 7, 40, 15, help="Contando os dias de voo.",
                           key="plan_dias")
    orcamento = c4.number_input("Orçamento total (R$)", 0, 500_000, 0, step=1000,
                                help="0 = ainda não definido: a aba mostra o custo de cada roteiro.",
                                key="plan_orc")
    c1, c2, c3, c4 = st.columns([1.3, 1, 1, 1])
    adultos = c2.number_input("Adultos", 1, 6, 2, key="plan_adultos")
    idades_txt = c1.text_input("Idades das crianças", "10, 7", key="plan_idades",
                               help="Separadas por vírgula. Até 11 anos paga preço de criança na "
                                    "maioria das atrações; menores de 2 não pagam.")
    try:
        idades = tuple(int(x) for x in idades_txt.replace(";", ",").split(",") if x.strip())
    except ValueError:
        st.warning("Idades inválidas: use números separados por vírgula, ex.: 10, 7.")
        idades = ()
    estilo = c3.segmented_control("Estilo", ["Econômico", "Conforto"], default="Econômico",
                                  key="plan_estilo") or "Econômico"
    origem = c4.text_input("Origem do voo", origem_padrao, max_chars=14, key="plan_origem").upper()

    if not bases:
        st.info("Escolha ao menos um destino.")
        return
    v = pl.Viajantes(int(adultos), idades)
    cambio, fonte_cambio = cambio_do_dia()

    with st.expander("Hospedagem, carro, câmbio, seguro e noites fora", icon=":material/tune:"):
        a, b, c, d = st.columns(4)
        hosp = {k: a.checkbox(f"Hospedagem grátis em {pl.BASES[k].nome}", True, key=f"plan_h_{k}")
                for k in pl.BASES}
        carro = {"ORLANDO": b.checkbox("Carro emprestado em Orlando", False, key="plan_carro",
                                       help="Desmarcado: SUV alugado + combustível + pedágios "
                                            "(~US$ 82/dia). Marcado: só combustível.")}
        imprevistos = b.slider("Margem para imprevistos", 0, 25, 10, format="%d%%", key="plan_impr")
        cambio = {"BRL": 1.0,
                  "USD": c.number_input("US$ (R$)", 0.0, 20.0, cambio["USD"], 0.01, key="plan_usd"),
                  "EUR": c.number_input("€ (R$)", 0.0, 20.0, cambio["EUR"], 0.01, key="plan_eur"),
                  "GBP": c.number_input("£ (R$)", 0.0, 20.0, cambio["GBP"], 0.01, key="plan_gbp")}
        c.caption(fonte_cambio)
        seguro = {"europa": d.number_input("Seguro Europa (R$/pessoa/dia)", 0.0, 200.0, 22.0,
                                           key="plan_seg_eu"),
                  "eua": d.number_input("Seguro EUA (R$/pessoa/dia)", 0.0, 200.0, 28.0,
                                        key="plan_seg_us")}
        st.caption("Noites em cada cidade extra")
        extras = [x for k in bases for x in pl.BASES[k].extras]
        colunas = st.columns(min(len(extras), 6))
        noites_extra = {x.chave: colunas[i % len(colunas)].number_input(
            x.nome.split(" (")[0], 1, 10, x.noites, key=f"plan_n_{x.chave}")
            for i, x in enumerate(extras)}

    with st.expander("Passeios e ingressos: marque o que a família pretende fazer",
                     icon=":material/confirmation_number:"):
        st.caption("Valores médios por pessoa na moeda local (ajuste se souber o preço atual). "
                   "Família = custo fixo do grupo, ex.: estacionamento.")
        todos = pl.tabela_passeios()
        todos = todos[todos["base"].isin(bases)].reset_index(drop=True)
        passeios = st.data_editor(
            todos, hide_index=True, width="stretch", key=f"plan_passeios_{'_'.join(bases)}",
            column_order=["incluir", "local", "passeio", "adulto", "crianca", "familia", "moeda"],
            disabled=["local", "passeio", "moeda"],
            column_config={
                "incluir": st.column_config.CheckboxColumn("Fazer?", width="small"),
                "local": st.column_config.TextColumn("Local"),
                "passeio": st.column_config.TextColumn("Passeio", width="large"),
                "adulto": st.column_config.NumberColumn("Adulto", format="%.2f", min_value=0),
                "crianca": st.column_config.NumberColumn("Criança", format="%.2f", min_value=0),
                "familia": st.column_config.NumberColumn("Família", format="%.2f", min_value=0),
                "moeda": st.column_config.TextColumn("Moeda", width="small"),
            })

    passeios = passeios.fillna({"adulto": 0, "crianca": 0, "familia": 0, "incluir": False})
    premissas = pl.Premissas(v, int(dias), conforto=estilo == "Conforto", cambio=cambio,
                             imprevistos=imprevistos / 100, hospedagem_gratis=hosp,
                             carro_proprio={**{k: False for k in pl.BASES}, **carro},
                             seguro_dia=seguro)

    # ---------------------------------------------------------------- passagens
    reais = st.session_state.setdefault("plan_passagens_reais", {})
    passagens, fontes = {}, {}
    for k in bases:
        sp = _parametros_voo(origem, pl.BASES[k], ida, int(dias), v)
        chave = (sp.origem, sp.destino, sp.data_ida, sp.data_volta, sp.adultos, sp.criancas)
        if chave in reais:
            passagens[k], fontes[k] = reais[chave], "preço real"
        else:
            est = _passagem_estimada(sp, v.bebes)
            if est:
                passagens[k], fontes[k] = est, "estimativa"
    faltam = [k for k in bases if fontes.get(k) != "preço real"]
    prov = provedor_ativo()
    linha = st.columns([3, 1.3])
    linha[0].caption(
        "Passagens ida e volta para a família, "
        + " · ".join(f"{pl.BASES[k].nome}: {_brl(passagens[k])} ({fontes[k]})"
                     for k in bases if k in passagens)
        + f" · {ida:%d/%m} a {(ida + timedelta(days=int(dias) - 1)):%d/%m}")
    if faltam and prov in ("serpapi", "searchapi"):
        custo = f"{len(faltam)} consulta{'s' if len(faltam) > 1 else ''}"
        if linha[1].button(f"Usar preço real ({custo})", icon=":material/flight:", key="plan_real"):
            for k in faltam:
                sp = _parametros_voo(origem, pl.BASES[k], ida, int(dias), v)
                try:
                    with st.spinner(f"Buscando passagens para {pl.BASES[k].nome}…"):
                        df = buscar_voos(sp)
                except FlightSearchError as e:
                    st.error(f"{pl.BASES[k].nome}: {e}")
                    continue
                if not df.empty:
                    chave = (sp.origem, sp.destino, sp.data_ida, sp.data_volta, sp.adultos, sp.criancas)
                    reais[chave] = float(df["preco_brl"].min()) * (1 + 0.1 * v.bebes / max(1, sp.adultos + sp.criancas))
            st.rerun()
    if not passagens:
        st.warning("Não foi possível estimar as passagens para essa origem. Use um código como SAO ou GRU.")
        return

    # ---------------------------------------------------------------- cálculo
    cens = pl.cenarios(passagens, premissas, passeios, noites_extra)
    orc = float(orcamento) or None
    tab = pl.tabela(cens, premissas, orc)
    id_rec, texto = pl.recomendar(tab, orc)
    rec = tab.loc[id_rec]

    st.success(texto, icon=":material/lightbulb:")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Roteiro recomendado", _brl(rec["total"]), f"{_brl(rec['por_pessoa'])} por pessoa",
              delta_color="off")
    so_base = tab[tab["novas_cidades"] == 0]
    for col, (_, r) in zip((k2, k3), so_base.iterrows()):
        col.metric(f"Só {r['base']}", _brl(r["total"]), f"{_brl(r['por_pessoa'])} por pessoa",
                   delta_color="off")
    if orc:
        k4.metric("Roteiros no orçamento", f"{int((tab['total'] <= orc).sum())} de {len(tab)}",
                  f"orçamento {_brl(orc)}", delta_color="off")
    else:
        k4.metric("Roteiros comparados", len(tab), f"{len(bases)} destino(s)", delta_color="off")

    # ---------------------------------------------------------------- gráfico
    ordem = tab.sort_values("total")
    fig = go.Figure()
    for (grupo, cats), cor in zip(GRUPOS.items(), CORES):
        valores = ordem[cats].sum(axis=1)
        fig.add_bar(y=ordem["cenario"], x=valores, name=grupo, orientation="h",
                    marker=dict(color=cor, line=dict(color="#FFFFFF", width=2)),
                    hovertemplate=f"<b>%{{y}}</b><br>{grupo}: R$ %{{x:,.0f}}<extra></extra>")
    fig.add_scatter(y=ordem["cenario"], x=ordem["total"], mode="text", showlegend=False,
                    text=[f"  {_brl(t)}" for t in ordem["total"]], textposition="middle right",
                    textfont=dict(color="#334155", size=12), hoverinfo="skip")
    if orc:
        fig.add_vline(x=orc, line=dict(color="#64748B", width=2, dash="dash"),
                      annotation_text=f"orçamento {_brl(orc)}", annotation_position="top")
    fig.update_layout(
        barmode="stack", height=34 * len(ordem) + 120, margin=dict(l=10, r=90, t=40, b=10),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        legend=dict(orientation="h", y=1.02, x=0, yanchor="bottom", font=dict(size=12)),
        xaxis=dict(showgrid=True, gridcolor="#E2E8F0", tickprefix="R$ ", tickformat=",.0f",
                   separatethousands=True),
        yaxis=dict(autorange="reversed", tickfont=dict(size=12)),
        font=dict(color="#334155"), separators=",.")
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    # ---------------------------------------------------------------- tabela
    st.caption("Clique num roteiro para ver o dia a dia e o detalhamento.")
    sel = st.dataframe(
        tab.sort_values("total"), hide_index=True, width="stretch", key="plan_tabela",
        on_select="rerun", selection_mode="single-row",
        column_order=["cenario", "noites", "total", "por_pessoa", "a_mais", "novos_paises",
                      "custo_por_novidade", *(["cabe"] if orc else [])],
        column_config={
            "cenario": st.column_config.TextColumn("Roteiro", width="large"),
            "noites": st.column_config.TextColumn("Noites"),
            "total": st.column_config.NumberColumn("Total", format="R$ %d"),
            "por_pessoa": st.column_config.NumberColumn("Por pessoa", format="R$ %d"),
            "a_mais": st.column_config.NumberColumn("A mais que só a base", format="R$ %d"),
            "novos_paises": st.column_config.NumberColumn("Países novos", width="small"),
            "custo_por_novidade": st.column_config.NumberColumn(
                "Custo por cidade nova", format="R$ %d",
                help="Quanto custa a mais, por cidade conhecida além da base."),
            "cabe": st.column_config.CheckboxColumn("Cabe?", width="small"),
        })
    linhas = sel.selection.rows
    escolhido = int(tab.sort_values("total").iloc[linhas[0]]["id"]) if linhas else id_rec
    _detalhe(cens[escolhido], tab.loc[escolhido], premissas)
    st.caption("Passagens: menor tarifa encontrada para a data (estimativa até clicar em “Usar preço "
               "real”). Trem, hotel, ingressos, alimentação e transporte são médias de mercado na "
               "moeda local, convertidas pelo câmbio do dia; confirme antes de comprar.")


def _detalhe(c: pl.Cenario, r: pd.Series, p: pl.Premissas) -> None:
    st.html(f'<div class="kpi-sub" style="margin:0.8rem 0 0.3rem;font-size:1rem">'
            f'<b>{c.nome}</b> · {_brl(c.total)} · {_brl(c.total / p.viajantes.total)} por pessoa</div>')
    esq, dir_ = st.columns([1.4, 1])
    with esq:
        st.dataframe(pd.DataFrame(pl.roteiro(c, p.dias), columns=["Quando", "O quê"]),
                     hide_index=True, width="stretch",
                     column_config={"O quê": st.column_config.TextColumn(width="large")})
        for x in c.paradas:
            st.caption(f"**{x.nome}**: {x.motivo}" if x.motivo else f"**{x.nome}**")
        if any(x.cidade.tipo == "stopover" for x in c.paradas):
            st.caption("Para o preço exato da parada no caminho, use a aba **Stopover**.")
    with dir_:
        det = pd.DataFrame({"Item": list(c.custos), "Valor": [round(x) for x in c.custos.values()]})
        det = det[det["Valor"] > 0]
        det["Parte"] = det["Valor"] / det["Valor"].sum()
        st.dataframe(det, hide_index=True, width="stretch", column_config={
            "Valor": st.column_config.NumberColumn(format="R$ %d"),
            "Parte": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1),
        })
