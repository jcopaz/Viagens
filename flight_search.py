"""Motor de busca de passagens (Google Flights via fast-flights), em BRL.

Retorna um DataFrame limpo, uma linha por itinerário, ordenado pelo menor preço.
Erros de rede, bloqueio do Google e mudanças no formato da página viram
`FlightSearchError` com mensagem legível para a interface.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date

import pandas as pd
from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query
from fast_flights import fetch_flights_html
from fast_flights.parser import parse

from config import get_secret

CLASSES = {"Econômica": "economy", "Executiva": "business"}

COLUNAS = [
    "companhia", "rota", "conexoes", "paradas", "duracao", "duracao_min",
    "partida", "chegada", "preco_brl", "url_referencia",
]


class FlightSearchError(RuntimeError):
    """Falha na busca, com mensagem pronta para exibir ao usuário."""


@dataclass(frozen=True)
class SearchParams:
    origem: str
    destino: str
    data_ida: date
    data_volta: date | None = None
    adultos: int = 1
    criancas: int = 0
    max_paradas: int | None = None  # None = qualquer
    classe: str = "economy"  # "economy" | "business"

    def validar(self) -> None:
        if len(self.origem) != 3 or len(self.destino) != 3:
            raise FlightSearchError("Informe origem e destino com código IATA de 3 letras.")
        if self.origem == self.destino:
            raise FlightSearchError("Origem e destino precisam ser diferentes.")
        if self.data_ida < date.today():
            raise FlightSearchError("A data de ida já passou.")
        if self.data_volta and self.data_volta < self.data_ida:
            raise FlightSearchError("A volta precisa ser no mesmo dia ou depois da ida.")
        if self.adultos < 1:
            raise FlightSearchError("É preciso ao menos 1 adulto.")
        if self.adultos + self.criancas > 9:
            raise FlightSearchError("O Google Flights aceita no máximo 9 passageiros.")


def formatar_duracao(minutos: int | float | None) -> str:
    if minutos is None or pd.isna(minutos) or minutos <= 0:
        return "—"
    h, m = divmod(int(minutos), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _montar_query(p: SearchParams):
    trechos = [FlightQuery(date=p.data_ida.isoformat(), from_airport=p.origem, to_airport=p.destino)]
    if p.data_volta:
        trechos.append(
            FlightQuery(date=p.data_volta.isoformat(), from_airport=p.destino, to_airport=p.origem)
        )
    return create_query(
        flights=trechos,
        trip="round-trip" if p.data_volta else "one-way",
        seat=p.classe,
        passengers=Passengers(adults=p.adultos, children=p.criancas),
        max_stops=p.max_paradas,
        language="pt-BR",
        currency="BRL",
    )


def _baixar_html(query, tentativas: int = 2) -> str:
    """Baixa a página de resultados; repete só em falha de rede."""
    integracao = None
    chave_bd = get_secret("BRIGHT_DATA_API_KEY")
    if chave_bd:
        from fast_flights.integrations import BrightData

        integracao = BrightData(api_key=chave_bd)

    ultimo_erro: Exception | None = None
    for i in range(tentativas):
        try:
            return fetch_flights_html(query, fetch_integration=integracao)
        except Exception as e:  # erros de rede do primp/requests
            ultimo_erro = e
            time.sleep(1.5 * (i + 1))
    raise FlightSearchError(
        f"Não foi possível conectar ao Google Flights ({type(ultimo_erro).__name__})."
    ) from ultimo_erro


def _hhmm(dt) -> str:
    try:
        (a, mo, d), (h, mi) = dt.date, dt.time
        return f"{d:02d}/{mo:02d} {h:02d}:{mi:02d}"
    except Exception:
        return "—"


def _normalizar(resultados, url: str) -> pd.DataFrame:
    linhas = []
    for voo in resultados:
        trechos = list(getattr(voo, "flights", None) or [])
        preco = pd.to_numeric(getattr(voo, "price", None), errors="coerce")
        if not trechos or pd.isna(preco) or preco <= 0:
            continue
        aeroportos = [trechos[0].from_airport.code] + [t.to_airport.code for t in trechos]
        minutos = sum(int(t.duration or 0) for t in trechos)
        companhias = list(dict.fromkeys(str(c) for c in (voo.airlines or []) if c))
        linhas.append({
            "companhia": " · ".join(companhias) or "—",
            "rota": " → ".join(aeroportos),
            "conexoes": ",".join(aeroportos[1:-1]),
            "paradas": len(trechos) - 1,
            "duracao": formatar_duracao(minutos),
            "duracao_min": minutos,
            "partida": _hhmm(trechos[0].departure),
            "chegada": _hhmm(trechos[-1].arrival),
            "preco_brl": float(preco),
            "url_referencia": url,
        })

    df = pd.DataFrame(linhas, columns=COLUNAS)
    if df.empty:
        return df
    return (
        df.drop_duplicates(subset=["companhia", "rota", "partida", "preco_brl"])
        .sort_values(["preco_brl", "duracao_min"])
        .reset_index(drop=True)
    )


def buscar_voos(p: SearchParams) -> pd.DataFrame:
    """Busca voos e devolve DataFrame ordenado pelo menor preço (vazio se nada achado)."""
    p.validar()
    query = _montar_query(p)
    html = _baixar_html(query)

    if "<title>Verifying" in html or "ds:1" not in html:
        raise FlightSearchError(
            "O Google Flights pediu verificação anti-robô e não devolveu resultados. "
            "Tente novamente em alguns minutos ou configure BRIGHT_DATA_API_KEY."
        )
    try:
        resultados = parse(html)
    except FlightsNotFound:
        return pd.DataFrame(columns=COLUNAS)
    except Exception as e:
        raise FlightSearchError(
            "O formato da página do Google Flights mudou e não pôde ser lido. "
            "Atualize o pacote fast-flights."
        ) from e

    df = _normalizar(resultados, query.url())
    if p.max_paradas is not None and not df.empty:
        df = df[df["paradas"] <= p.max_paradas].reset_index(drop=True)
    return df
