"""Stopover: aproveitar a conexão para passar alguns dias em outra cidade.

Algumas companhias permitem parar na cidade-hub sem custo extra na passagem (ou dão hotel).
Este módulo:
1. lista os programas conhecidos;
2. aponta os candidatos para uma rota: hubs vistos nas conexões dos resultados ou
   que ficam "no caminho" (desvio geodésico pequeno);
3. cota o roteiro com parada como multi-destinos na companhia do programa e compara
   com o mesmo trajeto sem parada.

As condições dos programas mudam: o app mostra o benefício resumido e o link para conferir.
O preço é o do Google Flights (via SearchApi), que é o dado objetivo da comparação.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta

import pandas as pd
from pyproj import Geod

from config import get_secret
from flight_search import (
    FlightSearchError, SearchParams, aeroportos_de, requisitar_searchapi,
)

GEOD = Geod(ellps="WGS84")
DESVIO_MAX = 0.25  # hub "no caminho": até 25% a mais de distância que a rota direta


@dataclass(frozen=True)
class Programa:
    cia: str            # código IATA da companhia
    nome_cia: str
    nomes: tuple[str, ...]  # como a companhia aparece nos resultados
    hubs: tuple[str, ...]
    cidade: str
    programa: str
    beneficio: str
    tipo: str           # "passagem" (parada sem custo extra) | "hotel" (hotel grátis/desconto)
    noites_max: int
    site: str


PROGRAMAS: list[Programa] = [
    Programa("TP", "TAP Air Portugal", ("tap",), ("LIS", "OPO"), "Lisboa / Porto",
             "Portugal Stopover", "Até 10 noites em Lisboa ou no Porto sem custo extra na passagem",
             "passagem", 10, "https://www.flytap.com"),
    Programa("CM", "Copa Airlines", ("copa",), ("PTY",), "Cidade do Panamá",
             "Panama Stopover", "Parada no Panamá sem custo extra na passagem",
             "passagem", 7, "https://www.copaair.com"),
    Programa("AV", "Avianca", ("avianca",), ("BOG",), "Bogotá",
             "Avianca Stopover", "Parada em Bogotá sem custo extra na passagem (rotas elegíveis)",
             "passagem", 7, "https://www.avianca.com"),
    Programa("UX", "Air Europa", ("air europa",), ("MAD",), "Madri",
             "Stopover Air Europa", "Parada em Madri sem custo extra na passagem (rotas elegíveis)",
             "passagem", 7, "https://www.aireuropa.com"),
    Programa("FI", "Icelandair", ("icelandair",), ("KEF",), "Reykjavík",
             "Icelandair Stopover", "Até 7 noites na Islândia sem custo extra na passagem",
             "passagem", 7, "https://www.icelandair.com"),
    Programa("AY", "Finnair", ("finnair",), ("HEL",), "Helsinque",
             "Finnair Stopover", "Até 5 noites em Helsinque sem custo extra na passagem",
             "passagem", 5, "https://www.finnair.com"),
    Programa("TK", "Turkish Airlines", ("turkish",), ("IST",), "Istambul",
             "Stopover in Istanbul", "Hotel grátis em conexões longas (1 noite econômica, 2 executiva)",
             "hotel", 2, "https://www.turkishairlines.com"),
    Programa("EY", "Etihad", ("etihad",), ("AUH",), "Abu Dhabi",
             "Abu Dhabi Stopover", "Até 2 noites de hotel grátis",
             "hotel", 2, "https://www.etihad.com"),
    Programa("QR", "Qatar Airways", ("qatar",), ("DOH",), "Doha",
             "Qatar Stopover", "Pacotes de hotel com desconto em Doha",
             "hotel", 4, "https://www.qatarairways.com"),
    Programa("EK", "Emirates", ("emirates",), ("DXB",), "Dubai",
             "Dubai Stopover", "Pacotes de hotel com desconto em Dubai",
             "hotel", 4, "https://www.emirates.com"),
    Programa("SQ", "Singapore Airlines", ("singapore",), ("SIN",), "Singapura",
             "Singapore Stopover Holiday", "Pacotes de hotel e atrações com desconto",
             "hotel", 4, "https://www.singaporeair.com"),
]


def _coords(codigo: str, aeroportos: pd.DataFrame) -> tuple[float, float] | None:
    idx = aeroportos.drop_duplicates("iata").set_index("iata")
    for c in [codigo, *aeroportos_de(codigo)]:
        if c in idx.index:
            return float(idx.at[c, "latitude"]), float(idx.at[c, "longitude"])
    return None


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return GEOD.inv(a[1], a[0], b[1], b[0])[2] / 1000


def _da_cia(companhia: str, prog: Programa) -> bool:
    return any(n in str(companhia).lower() for n in prog.nomes)


def candidatos(origem: str, destino: str, aeroportos: pd.DataFrame,
               voos: pd.DataFrame | None = None) -> pd.DataFrame:
    """Programas aplicáveis à rota, do mais promissor ao menos.

    Um hub entra se apareceu numa conexão da companhia nos resultados ou se o desvio
    geodésico (O→hub→D vs. O→D) for de até DESVIO_MAX.
    """
    o, d = _coords(origem, aeroportos), _coords(destino, aeroportos)
    if not (o and d):
        return pd.DataFrame()
    direta = _km(o, d)
    extremos = set(aeroportos_de(origem)) | set(aeroportos_de(destino))
    linhas = []
    for prog in PROGRAMAS:
        for hub in prog.hubs:
            if hub in extremos:
                continue
            h = _coords(hub, aeroportos)
            if not h:
                continue
            desvio = (_km(o, h) + _km(h, d)) / direta - 1 if direta else 9
            visto, preco_base = False, None
            if voos is not None and not voos.empty:
                via = voos[voos["rota"].str.contains(f"→ {hub} →", regex=False)
                           & voos["companhia"].map(lambda c, p=prog: _da_cia(c, p))]
                if not via.empty:
                    visto = True
                    col = "tarifa_brl" if "tarifa_brl" in via else "preco_brl"
                    preco_base = float(via[col].min())
            if visto or desvio <= DESVIO_MAX:
                linhas.append({
                    "cia": prog.cia, "companhia": prog.nome_cia, "hub": hub,
                    "cidade": prog.cidade, "programa": prog.programa,
                    "beneficio": prog.beneficio, "tipo": prog.tipo,
                    "noites_max": prog.noites_max, "site": prog.site,
                    "visto": visto, "desvio_pct": round(desvio * 100, 1),
                    "preco_base": preco_base,
                })
    df = pd.DataFrame(linhas)
    if df.empty:
        return df
    df["prioridade"] = (~df["visto"]).astype(int) * 2 + (df["tipo"] != "passagem").astype(int)
    return df.sort_values(["prioridade", "desvio_pct"]).drop(columns="prioridade").reset_index(drop=True)


@dataclass
class Cotacao:
    cia: str
    hub: str
    noites: int
    preco_com_parada: float | None
    preco_sem_parada: float | None
    consultas: int

    @property
    def diferenca(self) -> float | None:
        if self.preco_com_parada is None or self.preco_sem_parada is None:
            return None
        return self.preco_com_parada - self.preco_sem_parada

    @property
    def diferenca_pct(self) -> float | None:
        dif = self.diferenca
        return None if dif is None or not self.preco_sem_parada else dif / self.preco_sem_parada * 100


def _menor_preco(dados: dict | None) -> float | None:
    if not dados:
        return None
    precos = [f.get("price") for f in dados.get("best_flights", []) + dados.get("other_flights", [])]
    precos = [p for p in precos if p]
    return float(min(precos)) if precos else None


def cotar(base: SearchParams, hub: str, noites: int, cia: str,
          preco_sem_parada: float | None = None) -> Cotacao:
    """Cota O→hub (ida) + hub→D (ida + noites) [+ D→O na volta] na companhia `cia`.

    Se `preco_sem_parada` não vier dos resultados, faz 1 consulta extra para obtê-lo
    na mesma companhia. Gasta 1 ou 2 consultas da SearchApi.
    """
    chave = get_secret("SEARCHAPI_KEY")
    if not chave:
        raise FlightSearchError("A cotação de stopover precisa da SEARCHAPI_KEY.")
    saida_hub = base.data_ida + timedelta(days=noites)
    if base.data_volta and saida_hub >= base.data_volta:
        raise FlightSearchError("A parada não cabe antes da data de volta: reduza as noites.")

    o, d = ",".join(aeroportos_de(base.origem)), ",".join(aeroportos_de(base.destino))
    trechos = [
        {"departure_id": o, "arrival_id": hub, "outbound_date": base.data_ida.isoformat()},
        {"departure_id": hub, "arrival_id": d, "outbound_date": saida_hub.isoformat()},
    ]
    if base.data_volta:
        trechos.append({"departure_id": d, "arrival_id": o,
                        "outbound_date": base.data_volta.isoformat()})
    comum = {
        "engine": "google_flights", "api_key": chave, "currency": "BRL", "hl": "pt-BR",
        "adults": base.adultos, "children": base.criancas, "included_airlines": cia,
        "travel_class": {"business": "business"}.get(base.classe, "economy"),
    }
    consultas = 1
    com_parada = _menor_preco(requisitar_searchapi(
        {**comum, "flight_type": "multi_city", "multi_city_json": json.dumps(trechos)}))

    if preco_sem_parada is None:
        consultas += 1
        sem = requisitar_searchapi({
            **comum, "departure_id": o, "arrival_id": d,
            "outbound_date": base.data_ida.isoformat(),
            "flight_type": "round_trip" if base.data_volta else "one_way",
            **({"return_date": base.data_volta.isoformat()} if base.data_volta else {}),
        })
        preco_sem_parada = _menor_preco(sem)

    return Cotacao(cia, hub, noites, com_parada, preco_sem_parada, consultas)


def classificar(cot: Cotacao) -> tuple[str, str]:
    """(rótulo, tipo de badge) para a diferença de preço."""
    pct = cot.diferenca_pct
    if pct is None:
        return "sem preço para comparar", "neutral"
    if pct <= 3:
        return ("mais barato com a parada" if pct < -1 else "parada grátis"), "down"
    if pct <= 15:
        return "parada de baixo custo", "info"
    return "parada cara", "up"
