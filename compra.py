"""Onde comprar: opções de compra de um voo (companhia aérea e agências), com link direto.

Usa o booking_token que a SerpApi devolve em cada voo: 1 consulta para só ida e
2 para ida e volta (a primeira escolhe a volta mais barata para aquela ida).
Os links passam pelo redirecionamento do Google e abrem o site do vendedor
já com o voo selecionado.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date
from urllib.parse import quote

import pandas as pd

from flight_search import (
    FlightSearchError, SearchParams, _data_hora, params_busca, requisitar_api,
)

COLUNAS = ["vendedor", "tipo", "preco_brl", "bagagem", "voos", "link"]

_BAGAGEM = {
    "free carry-on": "bagagem de mão grátis",
    "carry-on": "bagagem de mão",
    "checked bag": "mala despachada",
    "checked bags": "malas despachadas",
    "1st": "1ª", "2nd": "2ª",
    "free": "grátis",
}


def consultas_necessarias(linha: dict) -> int:
    """Mínimo de consultas (ida e volta pode precisar de +1 se a busca veio do cache)."""
    return 2 if str(linha.get("token_compra") or "").startswith("ida:") else 1


def _traduzir(textos) -> str:
    saida = []
    for t in textos or []:
        t = str(t)
        for en, pt in _BAGAGEM.items():
            t = t.replace(en, pt)
        saida.append(t)
    return " · ".join(saida)


def _link(req: dict | None) -> str | None:
    """O redirecionamento do Google aceita GET com o mesmo corpo do POST."""
    if not req or not req.get("url"):
        return None
    return f"{req['url']}?{req['post_data']}" if req.get("post_data") else req["url"]


def _params_linha(provedor: str, base: SearchParams, linha: dict) -> dict:
    p = replace(base, origem=linha["origem"], destino=linha["destino"],
                data_ida=date.fromisoformat(linha["data_ida"]),
                data_volta=(date.fromisoformat(linha["data_volta"])
                            if linha.get("data_volta") else None))
    return params_busca(provedor, p)


def _tabela(dados: dict) -> pd.DataFrame:
    linhas = []
    for op in dados.get("booking_options") or []:
        partes = [op[k] for k in ("together", "departing", "returning") if op.get(k)]
        if not partes:
            continue
        # "together": uma compra só; "departing"/"returning": ida e volta vendidas separadas.
        preco = sum(p.get("price") or 0 for p in partes)
        if not preco:
            continue
        principal = partes[0]
        separadas = len(partes) > 1
        linhas.append({
            "vendedor": principal.get("book_with") or "—",
            "tipo": ("Companhia aérea" if principal.get("airline") else "Agência")
                    + (" · ida e volta separadas" if separadas else ""),
            "preco_brl": float(preco),
            "bagagem": _traduzir(principal.get("baggage_prices")),
            "voos": ", ".join(principal.get("marketed_as") or []),
            "link": _link(principal.get("booking_request")),
            "link_volta": _link(partes[1].get("booking_request")) if separadas else None,
        })
    df = pd.DataFrame(linhas, columns=[*COLUNAS, "link_volta"])
    return df.sort_values("preco_brl").reset_index(drop=True)


def opcoes_compra(provedor: str, base: SearchParams, linha: dict) -> pd.DataFrame:
    """Vendedores do voo, do mais barato ao mais caro."""
    if provedor == "demo":
        return _simular(linha)
    if provedor != "serpapi":
        raise FlightSearchError("“Onde comprar” precisa da SerpApi (SERPAPI_KEY).", fatal=True)
    token = str(linha.get("token_compra") or "")
    if not token:
        raise FlightSearchError("Este voo não trouxe opções de compra. Refaça a busca.")
    params = _params_linha(provedor, base, linha)

    if token.startswith("ida:"):
        # Ida e volta: a SerpApi primeiro lista as voltas daquela ida (com o preço total).
        voltas = requisitar_api(provedor, {**params, "departure_token": token[4:]})
        if voltas is None:
            # Token vindo de uma busca em cache da SerpApi não vale mais: refaz a busca
            # sem cache, acha o mesmo voo de ida e tenta de novo (+1 consulta).
            novo = _token_atual(provedor, params, linha)
            voltas = requisitar_api(provedor, {**params, "departure_token": novo}) if novo else None
        voltas = voltas or {}
        opcoes = (voltas.get("best_flights") or []) + (voltas.get("other_flights") or [])
        opcoes = [o for o in opcoes if o.get("booking_token") and o.get("price")]
        if not opcoes:
            raise FlightSearchError("O Google não devolveu voos de volta para esta ida.")
        token = min(opcoes, key=lambda o: o["price"])["booking_token"]

    dados = requisitar_api(provedor, {**params, "booking_token": token})
    if not dados:
        raise FlightSearchError("O Google não devolveu opções de compra para este voo.")
    return _tabela(dados)


def _token_atual(provedor: str, params: dict, linha: dict) -> str | None:
    dados = requisitar_api(provedor, {**params, "no_cache": "true"}) or {}
    for it in (dados.get("best_flights") or []) + (dados.get("other_flights") or []):
        seg = it.get("flights") or []
        if not seg or not it.get("departure_token"):
            continue
        cias = " · ".join(dict.fromkeys(x.get("airline", "") for x in seg if x.get("airline")))
        if cias == linha["companhia"] and _data_hora(seg[0]["departure_airport"]) == linha["partida"]:
            return it["departure_token"]
    return None


# ------------------------------------------------------------------ modo demonstração
_AGENCIAS = ["Decolar", "MaxMilhas", "Kiwi.com", "123Milhas", "Zupper", "ViajaNet", "Expedia"]


def _simular(linha: dict) -> pd.DataFrame:
    base = float(linha.get("tarifa_brl") or linha["preco_brl"])
    semente = int(hashlib.md5(f"{linha['companhia']}{linha['partida']}".encode()).hexdigest(), 16)
    cia = str(linha["companhia"]).split(" · ")[0]
    busca = quote(f"voos {linha['origem']} {linha['destino']} {linha['data_ida']}")
    url = linha.get("url_referencia") or f"https://www.google.com/travel/flights?q={busca}"
    linhas = [{"vendedor": cia, "tipo": "Companhia aérea", "preco_brl": base,
               "bagagem": "1 bagagem de mão grátis", "voos": "", "link": url, "link_volta": None}]
    for i, ag in enumerate(_AGENCIAS[: 3 + semente % 4]):
        fator = 0.82 + ((semente >> (i * 5)) % 40) / 100  # de -18% a +21%
        linhas.append({"vendedor": ag, "tipo": "Agência", "preco_brl": round(base * fator),
                       "bagagem": "", "voos": "", "link": url, "link_volta": None})
    return pd.DataFrame(linhas).sort_values("preco_brl").reset_index(drop=True)

