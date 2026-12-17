"""Motor de busca de passagens (dados do Google Flights), em BRL.

Provedores, em ordem de preferência:
0. Modo demonstração (ativado na interface): tarifas simuladas, sem custo.
1. SerpApi (https://serpapi.com), se SERPAPI_KEY estiver configurada (250 buscas/mês grátis).
2. SearchApi (https://searchapi.io), se SEARCHAPI_KEY estiver configurada.
3. Acesso direto via fast-flights (opcionalmente pela Bright Data). Funciona em redes
   residenciais, mas o Google costuma exigir verificação anti-robô em IPs de nuvem.

Retorna um DataFrame limpo, uma linha por itinerário, ordenado pelo menor preço.
Falhas viram `FlightSearchError` com mensagem pronta para a interface.
"""

from __future__ import annotations

import json
import time
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Callable

import pandas as pd
import requests
from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query
from fast_flights import fetch_flights_html
from fast_flights.integrations.searchapi import BASE_URL as SEARCHAPI_URL
from fast_flights.parser import parse

from config import get_secret

CLASSES = {"Econômica": "economy", "Executiva": "business"}

# Modo demonstração: definido pela interface a cada execução (por sessão/thread).
MODO_DEMO: ContextVar[bool] = ContextVar("modo_demo", default=False)
SERPAPI_URL = "https://serpapi.com/search.json"
NOME_PROVEDOR = {"demo": "Dados simulados", "serpapi": "SerpApi", "searchapi": "SearchApi",
                 "brightdata": "Bright Data", "direto": "Google direto"}

# Varredura (datas flexíveis / qualquer origem / qualquer destino)
MAX_CONSULTAS = 20
PAUSA_ENTRE_CONSULTAS = 1.0  # segundos entre consultas
CACHE_TTL = 3600  # segundos: repetir a mesma consulta em 1 h não gasta cota

# Locais com vários aeroportos: países, estados/regiões e cidades. Uma consulta cobre
# todos os aeroportos do grupo (a API aceita até 10, separados por vírgula).
# Chave: código metropolitano IATA de 3 letras (SAO, LON…) quando existe; senão um nome
# em maiúsculas com 4+ letras (ORLANDO, FLORIDA…), para não colidir com aeroportos reais.
# Valor: (nome, país, tipo, aeroportos), com o aeroporto mais representativo primeiro.
LOCAIS: dict[str, tuple[str, str, str, list[str]]] = {
    # países
    "ESTADOS_UNIDOS": ("Estados Unidos", "United States", "país",
            ["MIA", "MCO", "JFK", "EWR", "FLL", "ATL", "LAX", "IAH", "DFW", "ORD"]),
    "CANADA": ("Canadá", "Canada", "país", ["YYZ", "YUL", "YVR", "YYC", "YOW"]),
    "MEXICO": ("México", "Mexico", "país", ["MEX", "CUN", "GDL", "SJD", "PVR", "MTY"]),
    "ARGENTINA": ("Argentina", "Argentina", "país",
                  ["EZE", "AEP", "BRC", "MDZ", "COR", "IGR", "USH", "FTE"]),
    "CHILE": ("Chile", "Chile", "país", ["SCL", "PUQ", "PMC", "CJC", "IQQ", "ANF"]),
    "PORTUGAL": ("Portugal", "Portugal", "país", ["LIS", "OPO", "FAO", "FNC", "PDL"]),
    "ESPANHA": ("Espanha", "Spain", "país",
                ["MAD", "BCN", "AGP", "PMI", "VLC", "SVQ", "BIO", "ALC", "IBZ", "TFS"]),
    "FRANCA": ("França", "France", "país",
               ["CDG", "ORY", "NCE", "LYS", "MRS", "BOD", "TLS", "NTE"]),
    "ITALIA": ("Itália", "Italy", "país",
               ["FCO", "MXP", "LIN", "VCE", "NAP", "BLQ", "FLR", "PSA", "CTA", "BGY"]),
    "REINO_UNIDO": ("Reino Unido", "United Kingdom", "país",
                    ["LHR", "LGW", "STN", "LTN", "LCY", "MAN", "EDI", "BHX", "GLA", "BRS"]),
    "ALEMANHA": ("Alemanha", "Germany", "país", ["FRA", "MUC", "DUS", "HAM", "STR", "CGN"]),
    "JAPAO": ("Japão", "Japan", "país", ["HND", "NRT", "KIX", "ITM", "CTS", "FUK", "OKA", "NGO"]),
    "BRASIL": ("Brasil", "Brazil", "país",
               ["GRU", "GIG", "BSB", "SSA", "REC", "FOR", "POA", "CWB", "CNF", "FLN"]),
    # estados e regiões
    "FLORIDA": ("Flórida", "United States", "estado",
                ["MIA", "MCO", "FLL", "TPA", "PBI", "RSW", "JAX", "SFB", "EYW"]),
    "CALIFORNIA": ("Califórnia", "United States", "estado",
                   ["LAX", "SFO", "SAN", "SJC", "OAK", "SNA", "BUR", "SMF", "ONT"]),
    "CARIBE": ("Caribe", "Caribe", "região",
               ["CUN", "PUJ", "SDQ", "MBJ", "NAS", "AUA", "CUR", "SJU", "HAV", "SXM"]),
    "NORDESTE": ("Nordeste", "Brazil", "região",
                 ["SSA", "REC", "FOR", "NAT", "MCZ", "JPA", "AJU", "SLZ", "THE", "BPS"]),
    # cidades
    "SAO": ("São Paulo", "Brazil", "cidade", ["GRU", "CGH", "VCP"]),
    "RIO": ("Rio de Janeiro", "Brazil", "cidade", ["GIG", "SDU"]),
    "BHZ": ("Belo Horizonte", "Brazil", "cidade", ["CNF", "PLU"]),
    "BUE": ("Buenos Aires", "Argentina", "cidade", ["EZE", "AEP"]),
    "NYC": ("Nova York", "United States", "cidade", ["JFK", "EWR", "LGA"]),
    "ORLANDO": ("Orlando", "United States", "cidade", ["MCO", "SFB"]),
    "MIAMI": ("Miami", "United States", "cidade", ["MIA", "FLL"]),
    "SAN_FRANCISCO": ("San Francisco", "United States", "cidade", ["SFO", "OAK", "SJC"]),
    "WAS": ("Washington", "United States", "cidade", ["IAD", "DCA", "BWI"]),
    "CHI": ("Chicago", "United States", "cidade", ["ORD", "MDW"]),
    "YTO": ("Toronto", "Canada", "cidade", ["YYZ", "YTZ"]),
    "LON": ("Londres", "United Kingdom", "cidade", ["LHR", "LGW", "STN", "LTN", "LCY", "SEN"]),
    "PAR": ("Paris", "France", "cidade", ["CDG", "ORY", "BVA"]),
    "MIL": ("Milão", "Italy", "cidade", ["MXP", "LIN", "BGY"]),
    "ROM": ("Roma", "Italy", "cidade", ["FCO", "CIA"]),
    "STO": ("Estocolmo", "Sweden", "cidade", ["ARN", "BMA"]),
    "MOW": ("Moscou", "Russia", "cidade", ["SVO", "DME", "VKO"]),
    "ISTAMBUL": ("Istambul", "Turkey", "cidade", ["IST", "SAW"]),
    "DUBAI": ("Dubai", "United Arab Emirates", "cidade", ["DXB", "DWC"]),
    "BANGKOK": ("Bangkok", "Thailand", "cidade", ["BKK", "DMK"]),
    "XANGAI": ("Xangai", "China", "cidade", ["PVG", "SHA"]),
    "TYO": ("Tóquio", "Japan", "cidade", ["HND", "NRT"]),
    "OSA": ("Osaka", "Japan", "cidade", ["KIX", "ITM"]),
    "SEL": ("Seul", "South Korea", "cidade", ["ICN", "GMP"]),
    "BJS": ("Pequim", "China", "cidade", ["PEK", "PKX"]),
}
# Compatibilidade: {chave: (nome, país, aeroportos)}
METROPOLES: dict[str, tuple[str, str, list[str]]] = {
    k: (nome, pais, aps) for k, (nome, pais, _, aps) in LOCAIS.items()}


def aeroportos_de(codigo: str) -> list[str]:
    """Aeroportos de um código: a lista da cidade ou o próprio aeroporto."""
    return METROPOLES[codigo][2] if codigo in METROPOLES else [codigo]


def rota_valida(origem: str, destino: str) -> bool:
    """Origem e destino distintos e sem aeroporto em comum (ex.: SAO x GRU)."""
    return not set(aeroportos_de(origem)) & set(aeroportos_de(destino))


ORIGENS_BRASIL = ["SAO", "RIO", "BSB", "BHZ", "SSA", "REC", "FOR", "POA", "CWB"]
DESTINOS_POR_REGIAO = {
    "Brasil": ["RIO", "SAO", "BSB", "SSA", "REC", "FOR", "POA", "CWB", "BHZ", "FLN", "NAT", "MCZ"],
    "América do Sul": ["BUE", "SCL", "MVD", "LIM", "BOG", "ASU", "UIO", "BRC"],
    "América do Norte e Caribe": ["MIAMI", "ORLANDO", "NYC", "LAX", "CUN", "PUJ", "MEX", "YTO"],
    "Europa": ["LIS", "OPO", "MAD", "BCN", "PAR", "ROM", "LON", "AMS", "FRA", "MIL"],
}

COLUNAS = [
    "origem", "destino", "data_ida", "data_volta",
    "companhia", "rota", "conexoes", "paradas", "duracao", "duracao_min",
    "partida", "chegada", "preco_brl", "url_referencia",
    "token_compra",  # SerpApi: booking_token, ou "ida:<departure_token>" em ida e volta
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
        for local in (self.origem, self.destino):
            if local not in LOCAIS and len(local) != 3:
                raise FlightSearchError(f"Local desconhecido: {local}.")
        if not rota_valida(self.origem, self.destino):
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
    """'demo', 'serpapi', 'searchapi', 'brightdata' ou 'direto'."""
    if MODO_DEMO.get():
        return "demo"
    if get_secret("SERPAPI_KEY"):
        return "serpapi"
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
    # O acesso direto aceita um aeroporto por trecho: usa o principal da cidade.
    o, d = aeroportos_de(p.origem)[0], aeroportos_de(p.destino)[0]
    trechos = [FlightQuery(date=p.data_ida.isoformat(), from_airport=o, to_airport=d)]
    if p.data_volta:
        trechos.append(FlightQuery(date=p.data_volta.isoformat(), from_airport=d, to_airport=o))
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
           minutos: int, partida: str, chegada: str, preco: float,
           token_compra: str = "") -> dict:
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
        "token_compra": token_compra,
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


# ------------------------------------------------------------------ APIs (SerpApi / SearchApi)
def _data_hora(aeroporto: dict) -> str:
    """'dd/mm HH:MM' a partir de {'date','time'} (SearchApi) ou {'time': 'AAAA-MM-DD HH:MM'} (SerpApi)."""
    data_iso, hora = aeroporto.get("date", ""), str(aeroporto.get("time", ""))
    if not data_iso and " " in hora:
        data_iso, hora = hora.split(" ", 1)
    try:
        return f"{date.fromisoformat(data_iso):%d/%m} {hora}".strip()
    except (TypeError, ValueError):
        return hora or "—"


def requisitar_api(provedor: str, params: dict) -> dict | None:
    """Chama SerpApi ou SearchApi; devolve o JSON, None se não houver resultados, ou levanta erro."""
    nome = NOME_PROVEDOR[provedor]
    chave_env = "SERPAPI_KEY" if provedor == "serpapi" else "SEARCHAPI_KEY"
    url = SERPAPI_URL if provedor == "serpapi" else SEARCHAPI_URL
    try:
        resp = requests.get(url, params={**params, "api_key": get_secret(chave_env)}, timeout=60)
    except requests.RequestException as e:
        raise FlightSearchError(f"Não foi possível conectar à {nome} ({type(e).__name__}).") from e

    try:
        dados = resp.json()
    except ValueError:
        dados = {}
    erro = str(dados.get("error") or "") if isinstance(dados, dict) else ""
    baixo = erro.lower()
    if resp.status_code == 401 or "invalid api key" in baixo:
        raise FlightSearchError(f"{nome}: chave inválida. Confira o secret {chave_env}.", fatal=True)
    if resp.status_code == 429 or "run out of searches" in baixo or "limit" in baixo:
        raise FlightSearchError(
            f"{nome}: cota de consultas esgotada ou limite por hora atingido. "
            f"Veja o consumo no painel da {nome}.", fatal=True)
    if "result" in baixo:
        return None  # "sem resultados" para a rota/data
    if resp.status_code >= 400 or erro:
        raise FlightSearchError(f"{nome}: {erro or f'HTTP {resp.status_code}'}")
    return dados


# Compatibilidade com o nome antigo
def requisitar_searchapi(params: dict) -> dict | None:
    return requisitar_api("searchapi", params)


_PARADAS_API = {
    "searchapi": {None: "any", 0: "nonstop", 1: "one_stop_or_fewer", 2: "two_stops_or_fewer"},
    "serpapi": {None: 0, 0: 1, 1: 2, 2: 3},
}


def params_api(provedor: str, *, passageiros: SearchParams) -> dict:
    """Parâmetros comuns (moeda, idioma, passageiros, classe) no dialeto de cada API."""
    p = passageiros
    comum = {"engine": "google_flights", "currency": "BRL",
             "adults": p.adultos, "children": p.criancas}
    if provedor == "serpapi":
        return {**comum, "hl": "en", "gl": "br",
                "travel_class": 3 if p.classe == "business" else 1}
    return {**comum, "hl": "pt-BR",
            "travel_class": "business" if p.classe == "business" else "economy"}


def params_multi(provedor: str, base: SearchParams, trechos: list[tuple[str, str, date]],
                 cia: str | None = None) -> dict:
    """Busca multi-destinos (stopover). `trechos`: (origem, destino, data) com códigos já expandidos."""
    chave_data = "date" if provedor == "serpapi" else "outbound_date"
    legs = [{"departure_id": o, "arrival_id": d, chave_data: dt.isoformat()} for o, d, dt in trechos]
    params = {**params_api(provedor, passageiros=base), "multi_city_json": json.dumps(legs)}
    if provedor == "serpapi":
        params["type"] = 3
        if cia:
            params["include_airlines"] = cia
    else:
        params["flight_type"] = "multi_city"
        if cia:
            params["included_airlines"] = cia
    return params


def menor_preco_api(dados: dict | None) -> float | None:
    if not dados:
        return None
    precos = [f.get("price") for f in dados.get("best_flights", []) + dados.get("other_flights", [])]
    precos = [x for x in precos if x]
    return float(min(precos)) if precos else None


def params_busca(provedor: str, p: SearchParams) -> dict:
    """Parâmetros completos de uma busca (também usados para pedir as opções de compra)."""
    params = {
        **params_api(provedor, passageiros=p),
        # Até 10 aeroportos separados por vírgula: a cidade inteira em 1 consulta.
        "departure_id": ",".join(aeroportos_de(p.origem)),
        "arrival_id": ",".join(aeroportos_de(p.destino)),
        "outbound_date": p.data_ida.isoformat(),
        "stops": _PARADAS_API[provedor].get(p.max_paradas, _PARADAS_API[provedor][None]),
    }
    if p.data_volta:
        params["return_date"] = p.data_volta.isoformat()
    if provedor == "serpapi":
        params["type"] = 1 if p.data_volta else 2
    else:
        params["flight_type"] = "round_trip" if p.data_volta else "one_way"
    return params


def _buscar_api(provedor: str, p: SearchParams, url_google: str) -> pd.DataFrame:
    dados = requisitar_api(provedor, params_busca(provedor, p))
    if dados is None:
        return pd.DataFrame(columns=COLUNAS)

    linhas = []
    for it in dados.get("best_flights", []) + dados.get("other_flights", []):
        seg = it.get("flights") or []
        preco = it.get("price")
        if not seg or not preco or preco <= 0:
            continue
        linhas.append(_linha(
            p, url_google,
            companhias=[s.get("airline", "") for s in seg],
            aeroportos=[seg[0]["departure_airport"].get("id", "?")]
                       + [s["arrival_airport"].get("id", "?") for s in seg],
            minutos=int(it.get("total_duration") or sum(s.get("duration") or 0 for s in seg)),
            partida=_data_hora(seg[0]["departure_airport"]),
            chegada=_data_hora(seg[-1]["arrival_airport"]),
            preco=preco,
            token_compra=(it.get("booking_token")
                          or (f"ida:{it['departure_token']}" if it.get("departure_token") else "")),
        ))

    df = _montar_df(linhas, p)
    pi = dados.get("price_insights") or {}
    faixa = pi.get("typical_price_range")
    if isinstance(faixa, dict):
        faixa = (faixa.get("low_price"), faixa.get("high_price"))
    df.attrs["nivel_preco"] = NIVEL_PRECO.get(pi.get("price_level") or "", None)
    df.attrs["faixa_tipica"] = tuple(faixa) if faixa and None not in faixa else None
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
            "O Google Flights devolveu uma página que não pôde ser lida (acesso direto, "
            "sem SearchApi). Configure o secret SEARCHAPI_KEY.",
            fatal=True,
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
    if provedor == "demo":
        import demo  # import tardio: demo depende deste módulo

        return demo.gerar(p, query.url())  # simulado: sem cache
    if provedor in ("serpapi", "searchapi"):
        df = _buscar_api(provedor, p, query.url())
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
    explorados: int = 0  # datas avaliadas de graça na exploração (Travelpayouts)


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
    combos = [(o, d, dt) for o in origens for d in destinos for dt in datas_ida
              if rota_valida(o, d)]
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
        if i < len(combos) - 1 and provedor_ativo() != "demo":
            time.sleep(PAUSA_ENTRE_CONSULTAS)
    if progresso:
        progresso(len(combos), len(combos), "concluído")
    return ResultadoVarredura(_juntar(partes), len(combos), erros, False)


def saldo_api(provedor: str | None = None) -> int | None:
    """Consultas restantes na conta do provedor (os endpoints de conta não consomem cota)."""
    provedor = provedor or provedor_ativo()
    try:
        if provedor == "serpapi":
            resp = requests.get("https://serpapi.com/account.json",
                                params={"api_key": get_secret("SERPAPI_KEY")}, timeout=15)
            conta = resp.json()
            return int(conta.get("total_searches_left", conta.get("plan_searches_left")))
        if provedor == "searchapi":
            resp = requests.get(SEARCHAPI_URL.rsplit("/", 1)[0] + "/me",
                                params={"api_key": get_secret("SEARCHAPI_KEY")}, timeout=15)
            return int(resp.json()["account"]["remaining_searches"])
    except Exception:
        return None
    return None


saldo_searchapi = saldo_api  # compatibilidade


# ------------------------------------------------------------------ janela de férias
def plano_janela_minimo(origens: list[str], destinos: list[str]) -> int:
    """Mínimo de consultas para cobrir cada rota uma vez."""
    return sum(1 for o in origens for d in destinos if rota_valida(o, d))


def buscar_janela(
    base: SearchParams,
    origens: list[str],
    destinos: list[str],
    inicio: date,
    fim: date,
    noites: tuple[int, int] | None,
    orcamento: int,
    progresso: Callable[[int, int, str], None] | None = None,
) -> ResultadoVarredura:
    """Procura a combinação mais barata dentro da janela [inicio, fim] gastando até `orcamento` consultas.

    1. Exploração: para cada rota, datas de ida espalhadas pela janela, com a duração média.
    2. Refinamento: em torno da melhor combinação, testa as durações mínima/máxima e datas vizinhas.
    `noites=None` significa só ida (a janela vale para a data de ida).
    """
    rotas = [(o, d) for o in origens for d in destinos if rota_valida(o, d)]
    if not rotas:
        raise FlightSearchError("Nenhuma combinação válida de origem e destino.")
    orcamento = min(orcamento, MAX_CONSULTAS)
    if orcamento < len(rotas):
        raise FlightSearchError(f"O orçamento precisa de ao menos {len(rotas)} consultas.")

    n_min, n_max = noites if noites else (0, 0)
    n_med = round((n_min + n_max) / 2)
    ultima_ida = fim - timedelta(days=n_min)
    if ultima_ida < inicio:
        raise FlightSearchError("A janela é menor que a duração mínima da viagem.")

    def cabe(ida: date, n: int) -> bool:
        return inicio <= ida and ida + timedelta(days=n) <= fim and ida >= date.today()

    feitos: set[tuple[str, str, date, int]] = set()
    partes, erros = [], []

    def executar(item, i_atual: int, total: int) -> bool:
        """Roda uma consulta; devolve False se a busca deve parar."""
        o, d, ida, n = item
        feitos.add(item)
        if progresso:
            volta_txt = f" + {n} noites" if noites else ""
            progresso(i_atual, total, f"{o} → {d} · {ida:%d/%m}{volta_txt}")
        p = replace(base, origem=o, destino=d, data_ida=ida,
                    data_volta=ida + timedelta(days=n) if noites else None)
        try:
            df = buscar_voos(p)
            if not df.empty:
                partes.append(df)
        except FlightSearchError as e:
            erros.append(f"{o} → {d} em {ida:%d/%m}: {e}")
            if e.fatal:
                return False
        if provedor_ativo() != "demo":
            time.sleep(PAUSA_ENTRE_CONSULTAS)
        return True

    # Exploração gratuita (Travelpayouts): acha as datas promissoras sem gastar cota e
    # usa as consultas pagas só para confirmar o preço real das melhores.
    token_tp = get_secret("TRAVELPAYOUTS_TOKEN")
    if token_tp and provedor_ativo() in ("serpapi", "searchapi"):
        import exploracao

        sugestoes = []
        for o, d in rotas:
            sugestoes += exploracao.datas_promissoras(o, d, inicio, fim, noites, token_tp)
        sugestoes.sort(key=lambda x: x.preco)
        confirmar = min(orcamento, exploracao.CONFIRMACOES)
        plano_tp = []
        for sg in sugestoes:
            item = (sg.origem, sg.destino, sg.ida, sg.noites)
            if item not in plano_tp and cabe(sg.ida, sg.noites):
                plano_tp.append(item)
            if len(plano_tp) >= confirmar:
                break
        if plano_tp:
            for item in plano_tp:
                if not executar(item, len(feitos), len(plano_tp)):
                    return ResultadoVarredura(_juntar(partes), len(feitos), erros, True)
            if progresso:
                progresso(len(plano_tp), len(plano_tp), "concluído")
            r = ResultadoVarredura(_juntar(partes), len(feitos), erros, False)
            r.explorados = len(sugestoes)
            return r

    # ~40% do orçamento refina a melhor combinação; o resto explora a janela.
    refinar = min(round(orcamento * 0.4), 6) if orcamento - len(rotas) >= 2 else 0
    por_rota = max(1, (orcamento - refinar) // len(rotas))
    ultima_ida_med = max(inicio, fim - timedelta(days=n_med))
    vao = (ultima_ida_med - inicio).days + 1

    plano: list[tuple[str, str, date, int]] = []
    for o, d in rotas:
        if por_rota == 1:  # amostra única: o meio da janela é mais representativo
            datas_ida = [inicio + timedelta(days=(vao - 1) // 2)]
        else:
            datas_ida = datas_no_periodo(inicio, vao, por_rota)
        plano.extend((o, d, ida, n_med) for ida in datas_ida)

    # Fase 1 — exploração
    for item in plano[:orcamento]:
        if not executar(item, len(feitos), orcamento):
            return ResultadoVarredura(_juntar(partes), len(feitos), erros, True)

    # Fase 2 — refinamento em torno da melhor combinação
    while len(feitos) < orcamento and partes:
        atual = _juntar(partes).iloc[0]
        o, d = atual["origem"], atual["destino"]
        ida = date.fromisoformat(atual["data_ida"])
        n = (date.fromisoformat(atual["data_volta"]) - ida).days if noites else 0
        # Datas vizinhas pesam mais no preço que a duração: testa-as primeiro.
        candidatos = [
            (o, d, ida - timedelta(days=2), n), (o, d, ida + timedelta(days=2), n),
            (o, d, ida - timedelta(days=1), n), (o, d, ida + timedelta(days=1), n),
            (o, d, ida, n_min), (o, d, ida, n_max),
            (o, d, ida - timedelta(days=4), n), (o, d, ida + timedelta(days=4), n),
        ]
        proximo = next((c for c in candidatos if c not in feitos and cabe(c[2], c[3])), None)
        if proximo is None:
            break
        if not executar(proximo, len(feitos), orcamento):
            return ResultadoVarredura(_juntar(partes), len(feitos), erros, True)

    if progresso:
        progresso(orcamento, orcamento, "concluído")
    return ResultadoVarredura(_juntar(partes), len(feitos), erros, False)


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
