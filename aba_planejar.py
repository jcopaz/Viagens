"""Aba "Planejar viagem": compara roteiros pelo custo total da família e recomenda um."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

import demo
import planejador as pl
from flight_search import (
    MODO_DEMO, FlightSearchError, SearchParams, buscar_janela, buscar_voos, provedor_ativo,
)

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


def _ajuste_bebes(preco: float, v: pl.Viajantes) -> float:
    return preco * (1 + 0.1 * v.bebes / max(1, v.pagantes_adulto + v.criancas))


def _passagens_fixas(origem, bases, ida, dias, v, prov):
    """Uma data por destino: preço real se já buscado, senão estimativa (com botão para buscar)."""
    reais = st.session_state.setdefault("plan_passagens_reais", {})
    saida, faltam = [], []
    for k in bases:
        sp = _parametros_voo(origem, pl.BASES[k], ida, dias, v)
        chave = (sp.origem, sp.destino, sp.data_ida, sp.data_volta, sp.adultos, sp.criancas)
        if chave in reais:
            saida.append((k, ida, dias, reais[chave], "preço real"))
            continue
        est = _passagem_estimada(sp, v.bebes)
        if est:
            saida.append((k, ida, dias, est, "estimativa"))
            faltam.append((k, sp, chave))
    linha = st.columns([3, 1.3])
    linha[0].caption("Passagens ida e volta para a família: " + " · ".join(
        f"{pl.BASES[k].nome} {_brl(pr)} ({f})" for k, _, _, pr, f in saida))
    if faltam and prov in ("serpapi", "searchapi"):
        n = len(faltam)
        if linha[1].button(f"Usar preço real ({n} consulta{'s' if n > 1 else ''})",
                           icon=":material/flight:", key="plan_real"):
            for k, sp, chave in faltam:
                try:
                    with st.spinner(f"Buscando passagens para {pl.BASES[k].nome}…"):
                        df = buscar_voos(sp)
                except FlightSearchError as e:
                    st.error(f"{pl.BASES[k].nome}: {e}")
                    continue
                if not df.empty:
                    reais[chave] = _ajuste_bebes(float(df["preco_brl"].min()), v)
            st.rerun()
    return saida


def _passagens_janela(origem, bases, janela, noites, v, prov):
    """Melhores datas de passagem de cada destino dentro da janela (até 5 por destino)."""
    api = prov in ("serpapi", "searchapi")
    chave = (origem, tuple(bases), janela, noites, v.pagantes_adulto, v.criancas)
    guardado = st.session_state.setdefault("plan_janela_res", {})
    linha = st.columns([2.2, 1, 1.3])
    consultas = linha[1].number_input(
        "Consultas por destino", 2, 10, 4, key="plan_consultas",
        help="Quantas buscas de passagem gastar em cada destino para achar as melhores datas.",
        disabled=not api)
    if chave not in guardado:
        rotulo = (f"Buscar tarifas e planejar ({consultas * len(bases)} consultas)" if api
                  else "Planejar com tarifas estimadas (sem custo)")
        linha[0].caption("O sistema procura as datas mais baratas de ida e volta dentro da janela "
                         "para cada destino e calcula o custo completo de cada roteiro.")
        if not linha[2].button(rotulo, icon=":material/travel_explore:", type="primary",
                               key="plan_buscar_janela"):
            return None
        resultado, erros = {}, []
        token = None if api else MODO_DEMO.set(True)  # sem API: modelo de estimativa
        try:
            barra = st.progress(0.0, "Procurando tarifas…")
            for i, k in enumerate(bases):
                b = pl.BASES[k]
                sp = _parametros_voo(origem, b, janela[0], noites[0] + 1, v)
                try:
                    r = buscar_janela(sp, [origem], [b.codigo], janela[0], janela[1], noites,
                                      int(consultas) if api else 8)
                except FlightSearchError as e:
                    erros.append(f"{b.nome}: {e}")
                    continue
                finally:
                    barra.progress((i + 1) / len(bases), f"{b.nome}: tarifas consultadas")
                erros += r.erros
                if r.voos.empty:
                    continue
                melhores = (r.voos.dropna(subset=["data_volta"]).sort_values("preco_brl")
                            .drop_duplicates(["data_ida", "data_volta"]).head(5))
                resultado[k] = [(date.fromisoformat(x.data_ida),
                                 (date.fromisoformat(x.data_volta) - date.fromisoformat(x.data_ida)).days + 1,
                                 _ajuste_bebes(float(x.preco_brl), v)) for x in melhores.itertuples()]
            barra.empty()
        finally:
            if token is not None:
                MODO_DEMO.reset(token)
        fonte = "simulado" if prov == "demo" else ("preço real" if api else "estimativa")
        guardado[chave] = (resultado, fonte, erros)
    resultado, fonte, erros = guardado[chave]
    for e in erros[:3]:
        st.caption(f"⚠ {e}")
    if linha[2].button("Buscar de novo", icon=":material/refresh:", key="plan_rebuscar"):
        guardado.pop(chave, None)
        st.rerun()
    return [(k, ida, dias, preco, fonte) for k, lst in resultado.items() for ida, dias, preco in lst]


def render(origem_padrao: str, data_padrao: date) -> None:
    st.html('<div class="kpi-sub" style="margin-bottom:0.6rem">Compare roteiros pelo <b>custo total '
            'da família</b> (passagens, deslocamentos, hospedagem fora da casa da família, transporte, '
            'alimentação, passeios e seguro) e veja qual dá mais experiência pelo dinheiro.</div>')

    # ---------------------------------------------------------------- entradas
    modo = st.segmented_control(
        "Como planejar", ["Orçamento + janela de férias", "Datas fixas"],
        default="Orçamento + janela de férias", key="plan_modo") or "Orçamento + janela de férias"
    auto = modo.startswith("Orçamento")
    c1, c2, c3, c4 = st.columns([1.3, 1, 1, 1])
    bases = c1.multiselect("Destinos com casa da família", list(pl.BASES),
                           default=list(pl.BASES), format_func=lambda k: pl.BASES[k].nome)
    if auto:
        inicio_padrao = max(data_padrao, date.today() + timedelta(days=7))
        janela = c2.date_input("Janela de férias", value=(inicio_padrao, inicio_padrao + timedelta(days=30)),
                               min_value=date.today(), format="DD/MM/YYYY", key="plan_janela",
                               help="Primeiro dia possível de ida e último dia possível de volta.")
        if not isinstance(janela, tuple) or len(janela) < 2:
            st.info("Escolha a data inicial e a final da janela.")
            return
        noites = c3.slider("Noites fora", 5, 30, (12, 16), key="plan_noites",
                           help="Faixa de duração da viagem (noites entre ida e volta).")
        orcamento = c4.number_input("Orçamento total (R$)", 0, 500_000, 40_000, step=1000,
                                    key="plan_orc_auto")
        ida, dias = janela[0], noites[1] + 1
    else:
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
    prov = provedor_ativo()
    if auto:
        candidatos = _passagens_janela(origem, bases, janela, noites, v, prov)
    else:
        candidatos = _passagens_fixas(origem, bases, ida, int(dias), v, prov)
    if candidatos is None:
        return
    if not candidatos:
        st.warning("Não foi possível obter passagens para essa origem. Use um código como SAO ou GRU.")
        return

    # ---------------------------------------------------------------- cálculo
    orc = float(orcamento) or None
    itens: dict[int, tuple[pl.Cenario, pl.Premissas]] = {}
    tabelas = []
    for base_k, ida_c, dias_c, preco, fonte in candidatos:
        prem = replace(premissas, dias=dias_c)
        cens = pl.cenarios({base_k: preco}, prem, passeios, noites_extra)
        t = pl.tabela(cens, prem, orc)
        t["id"] = t["id"] + len(itens)
        for i, c in zip(t["id"], cens):
            itens[int(i)] = (c, prem)
        t["ida"], t["volta"], t["fonte"] = ida_c, ida_c + timedelta(days=dias_c - 1), fonte
        tabelas.append(t)
    todas = pd.concat(tabelas, ignore_index=True)
    # Para cada roteiro, a data de passagem que deixa o total mais barato.
    tab = (todas.sort_values("total").drop_duplicates("cenario").set_index("id", drop=False))
    tab.index.name = None
    tab.attrs["pessoas"] = v.total
    id_rec, texto = pl.recomendar(tab, orc)
    rec = tab.loc[id_rec]
    if auto:
        texto += (f" Melhor data: ida {rec['ida']:%d/%m} e volta {rec['volta']:%d/%m} "
                  f"({(rec['volta'] - rec['ida']).days} noites).")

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
    fontes = sorted(set(tab["fonte"]))
    st.caption("Passagens: " + ", ".join(fontes) + (" · em cada roteiro, a data mais barata encontrada"
                                                     if auto else ""))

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
        column_order=["cenario", "ida", "volta", "noites", "total", "por_pessoa", "a_mais",
                      "novos_paises", "custo_por_novidade", *(["cabe"] if orc else [])],
        column_config={
            "cenario": st.column_config.TextColumn("Roteiro", width="large"),
            "noites": st.column_config.TextColumn("Noites"),
            "ida": st.column_config.DateColumn("Ida", format="DD/MM/YY", width="small"),
            "volta": st.column_config.DateColumn("Volta", format="DD/MM/YY", width="small"),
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
    _detalhe(*itens[escolhido])
    st.caption(("Passagens: as datas mais baratas encontradas na janela. " if auto else
                "Passagens: menor tarifa encontrada para a data (estimativa até clicar em “Usar preço "
                "real”). ") + "Trem, hotel, ingressos, alimentação e transporte são médias de mercado na "
               "moeda local, convertidas pelo câmbio do dia; confirme antes de comprar.")


def _detalhe(c: pl.Cenario, p: pl.Premissas) -> None:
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
