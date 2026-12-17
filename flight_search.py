"""Motor de busca de passagens (dados do Google Flights), em BRL.

Provedores, em ordem de preferência:
1. SearchApi (https://searchapi.io), se SEARCHAPI_KEY estiver configurada. Funciona em
   servidores de nuvem como o Streamlit Cloud.
2. Acesso direto via fast-flights (opcionalmente pela Bright Data). Funciona em redes
   residenciais, mas o Google costuma exigir verificação anti-robô em IPs de nuvem.

Retorna um DataFrame limpo, uma linha por itinerário, ordenado pelo menor preço.
Falhas viram `FlightSearchError` com mensagem pronta para a interface.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Callable

import pandas as pd
import requests
from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query
from fast_flights import fetch_flights_html
from fast_flights.integrations.searchapi import BASE_URL as SEARCHAPI_URL
from fast_flights.integrations.searchapi import params_from_query, to_result_model
from fast_flights.parser import parse

from config import get_secret

CLASSES = {"Econômica": "economy", "Executiva": "business"}

# Varredura (datas flexíveis / qualquer origem / qualquer destino)
MAX_CONSULTAS = 20
PAUSA_ENTRE_CONSULTAS = 1.0  # segundos entre consultas
CACHE_TTL = 3600  # segundos: repetir a mesma consulta em 1 h não gasta cota

ORIGENS_BRASIL = ["GRU", "GIG", "BSB", "CNF", "VCP", "SSA", "REC", "FOR", "POA", "CWB"]
DESTINOS_POR_REGIAO = {
    "Brasil": ["GIG", "BSB", "SSA", "REC", "FOR", "POA", "CWB", "CNF", "FLN", "NAT", "MCZ", "BEL"],
    "América do Sul": ["EZE", "SCL", "MVD", "LIM", "BOG", "ASU", "UIO", "BRC"],
    "América do Norte e Caribe": ["MIA", "MCO", "JFK", "LAX", "CUN", "PUJ", "MEX", "YYZ"],
    "Europa": ["LIS", "OPO", "MAD", "BCN", "CDG", "FCO", "LHR", "AMS", "FRA", "MXP"],
}

COLUNAS = [
    "origem", "destino", "data_ida", "data_volta",
    "companhia", "rota", "conexoes", "paradas", "duracao", "duracao_min",
    "partida", "chegada", "preco_brl", "url_referencia",
]

NIVEL_PRECO = {"low": "baixo", "typical": "típico", "high": "alto"}


class FlightSearchError(RuntimeError):
    """Falha na busca, com mensagem pronta para exibir ao usuário.

    `fatal=True` indica que as próximas consultas também falhariam (bloqueio,
    chave inválida, cota esgotada): a varredura deve parar.
    """

    def __init__(self, mensagem: str, *, fatal: bool = False):
        super().__init__(mensagem)
        self.fatal = fatal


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


def provedor_ativo() -> str:
    """'searchapi', 'brightdata' ou 'direto'."""
    if get_secret("SEARCHAPI_KEY"):
        return "searchapi"
    if get_secret("BRIGHT_DATA_API_KEY"):
        return "brightdata"
    return "direto"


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


def _linha(p: SearchParams, url: str, *, companhias: list[str], aeroportos: list[str],
           minutos: int, partida: str, chegada: str, preco: float) -> dict:
    return {
        "origem": p.origem,
        "destino": p.destino,
        "data_ida": p.data_ida.isoformat(),
        "data_volta": p.data_volta.isoformat() if p.data_volta else None,
        "companhia": " · ".join(dict.fromkeys(c for c in companhias if c)) or "—",
        "rota": " → ".join(aeroportos),
        "conexoes": ",".join(aeroportos[1:-1]),
        "paradas": len(aeroportos) - 2,
        "duracao": formatar_duracao(minutos),
        "duracao_min": minutos,
        "partida": partida,
        "chegada": chegada,
        "preco_brl": float(preco),
        "url_referencia": url,
    }


def _montar_df(linhas: list[dict], p: SearchParams) -> pd.DataFrame:
    df = pd.DataFrame(linhas, columns=COLUNAS)
    if df.empty:
        return df
    if p.max_paradas is not None:
        df = df[df["paradas"] <= p.max_paradas]
    return (
        df.drop_duplicates(subset=["companhia", "rota", "partida", "preco_brl"])
        .sort_values(["preco_brl", "duracao_min"])
        .reset_index(drop=True)
    )


# ------------------------------------------------------------------ SearchApi
def _data_hora(data_iso: str, hora: str) -> str:
    try:
        return f"{date.fromisoformat(data_iso):%d/%m} {hora}".strip()
    except (TypeError, ValueError):
        return hora or "—"


def _buscar_searchapi(p: SearchParams, query, chave: str) -> pd.DataFrame:
    params = params_from_query(query, chave)
    try:
        resp = requests.get(SEARCHAPI_URL, params=params, timeout=60)
    except requests.RequestException as e:
        raise FlightSearchError(
            f"Não foi possível conectar à SearchApi ({type(e).__name__})."
        ) from e

    try:
        dados = resp.json()
    except ValueError:
        dados = {}
    erro = dados.get("error") if isinstance(dados, dict) else None
    if resp.status_code == 401:
        raise FlightSearchError("SearchApi: chave inválida. Confira o secret SEARCHAPI_KEY.",
                                fatal=True)
    if resp.status_code == 429:
        raise FlightSearchError(
            "SearchApi: cota de consultas esgotada ou limite por minuto atingido. "
            "Veja o consumo no painel da SearchApi.", fatal=True)
    if erro and "result" in str(erro).lower():
        return pd.DataFrame(columns=COLUNAS)  # "sem resultados" para a rota/data
    if resp.status_code >= 400 or erro:
        raise FlightSearchError(f"SearchApi: {erro or f'HTTP {resp.status_code}'}")

    resultado = to_result_model(dados)
    linhas = []
    for voo in resultado.flights:
        seg = voo.segments
        if not seg or not voo.price or voo.price <= 0:
            continue
        linhas.append(_linha(
            p, query.url(),
            companhias=[s.airline for s in seg],
            aeroportos=[seg[0].departure.code] + [s.arrival.code for s in seg],
            minutos=int(voo.duration_min or sum(s.duration_min or 0 for s in seg)),
            partida=_data_hora(seg[0].departure.date, seg[0].departure.time),
            chegada=_data_hora(seg[-1].arrival.date, seg[-1].arrival.time),
            preco=voo.price,
        ))

    df = _montar_df(linhas, p)
    pi = resultado.price_insights
    df.attrs["nivel_preco"] = NIVEL_PRECO.get(pi.price_level or "", None)
    df.attrs["faixa_tipica"] = pi.typical_price_range
    return df


# ------------------------------------------------------------------ acesso direto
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
        except Exception as e:  # erros de rede do primp
            ultimo_erro = e
            time.sleep(1.5 * (i + 1))
    raise FlightSearchError(
        f"Não foi possível conectar ao Google Flights ({type(ultimo_erro).__name__})."
    ) from ultimo_erro


def _hhmm(dt) -> str:
    try:
        (_, mo, d), (h, mi) = dt.date, dt.time
        return f"{d:02d}/{mo:02d} {h:02d}:{mi:02d}"
    except Exception:
        return "—"


def _buscar_direto(p: SearchParams, query) -> pd.DataFrame:
    html = _baixar_html(query)
    if "<title>Verifying" in html or "ds:1" not in html:
        raise FlightSearchError(
            "O Google Flights pediu verificação anti-robô e não devolveu resultados. "
            "Configure SEARCHAPI_KEY para buscar a partir de servidores de nuvem.",
            fatal=True,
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

    linhas = []
    for voo in resultados:
        trechos = list(getattr(voo, "flights", None) or [])
        preco = pd.to_numeric(getattr(voo, "price", None), errors="coerce")
        if not trechos or pd.isna(preco) or preco <= 0:
            continue
        linhas.append(_linha(
            p, query.url(),
            companhias=[str(c) for c in (voo.airlines or [])],
            aeroportos=[trechos[0].from_airport.code] + [t.to_airport.code for t in trechos],
            minutos=sum(int(t.duration or 0) for t in trechos),  # sem tempo de conexão
            partida=_hhmm(trechos[0].departure),
            chegada=_hhmm(trechos[-1].arrival),
            preco=preco,
        ))
    return _montar_df(linhas, p)


# ------------------------------------------------------------------ busca
_cache: dict[tuple, tuple[float, pd.DataFrame]] = {}


def buscar_voos(p: SearchParams) -> pd.DataFrame:
    """Busca voos e devolve DataFrame ordenado pelo menor preço (vazio se nada achado)."""
    p.validar()
    provedor = provedor_ativo()
    chave_cache = (p, provedor)
    em_cache = _cache.get(chave_cache)
    if em_cache and time.time() - em_cache[0] < CACHE_TTL:
        return em_cache[1].copy()

    query = _montar_query(p)
    if provedor == "searchapi":
        df = _buscar_searchapi(p, query, get_secret("SEARCHAPI_KEY"))
    else:
        df = _buscar_direto(p, query)

    _cache[chave_cache] = (time.time(), df.copy())
    return df


# ------------------------------------------------------------------ varredura
def datas_no_periodo(inicio: date, dias: int, quantidade: int) -> list[date]:
    """`quantidade` datas distribuídas de forma uniforme em [inicio, inicio + dias)."""
    dias, quantidade = max(1, dias), max(1, min(quantidade, dias))
    if quantidade == 1:
        return [inicio]
    passo = (dias - 1) / (quantidade - 1)
    return sorted({inicio + timedelta(days=round(i * passo)) for i in range(quantidade)})


@dataclass
class ResultadoVarredura:
    voos: pd.DataFrame
    consultas: int
    erros: list[str]
    interrompida: bool  # parou por erro fatal (bloqueio, chave, cota)


def buscar_varredura(
    base: SearchParams,
    origens: list[str],
    destinos: list[str],
    datas_ida: list[date],
    noites: int | None = None,
    progresso: Callable[[int, int, str], None] | None = None,
) -> ResultadoVarredura:
    """Busca todas as combinações origem × destino × data (até MAX_CONSULTAS).

    `noites` define a volta (ida + noites) em viagens de ida e volta.
    Para no primeiro erro fatal: as consultas seguintes falhariam igual.
    """
    combos = [(o, d, dt) for o in origens for d in destinos for dt in datas_ida if o != d]
    if not combos:
        raise FlightSearchError("Nenhuma combinação válida de origem e destino.")
    if len(combos) > MAX_CONSULTAS:
        raise FlightSearchError(
            f"A busca geraria {len(combos)} consultas (máximo {MAX_CONSULTAS}). "
            "Fixe a origem ou o destino, ou reduza o período."
        )

    partes, erros = [], []
    for i, (o, d, dt) in enumerate(combos):
        if progresso:
            progresso(i, len(combos), f"{o} → {d} · {dt:%d/%m}")
        volta = dt + timedelta(days=noites) if noites is not None else None
        p = replace(base, origem=o, destino=d, data_ida=dt, data_volta=volta)
        try:
            df = buscar_voos(p)
            if not df.empty:
                partes.append(df)
        except FlightSearchError as e:
            erros.append(f"{o} → {d} em {dt:%d/%m}: {e}")
            if e.fatal:
                return ResultadoVarredura(_juntar(partes), i + 1, erros, True)
        if i < len(combos) - 1:
            time.sleep(PAUSA_ENTRE_CONSULTAS)
    if progresso:
        progresso(len(combos), len(combos), "concluído")
    return ResultadoVarredura(_juntar(partes), len(combos), erros, False)


def _juntar(partes: list[pd.DataFrame]) -> pd.DataFrame:
    if not partes:
        return pd.DataFrame(columns=COLUNAS)
    if len(partes) == 1:
        return partes[0]  # preserva attrs (avaliação de preço do Google)
    return (
        pd.concat(partes, ignore_index=True)
        .sort_values(["preco_brl", "duracao_min"])
        .reset_index(drop=True)
    )
