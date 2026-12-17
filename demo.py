"""Modo demonstração: tarifas simuladas, realistas e determinísticas, sem consumir API.

Serve para testar a interface (janela de férias, qualquer destino, malas, stopover, mapa)
sem gastar cota. O modelo de preço considera distância, conexões, temporada, dia da semana,
antecedência, passageiros e classe. Nada aqui é preço real.
"""

from __future__ import annotations

import hashlib
from datetime import date
from functools import lru_cache

import pandas as pd
from pyproj import Geod

from config import DATA_DIR
from flight_search import METROPOLES, SearchParams, _linha, _montar_df, aeroportos_de

GEOD = Geod(ellps="WGS84")

# (companhia, hub de conexão ou None para voo direto da origem)
COMPANHIAS = [
    ("LATAM", None), ("Gol", None), ("Azul", None),
    ("LATAM", "GRU"), ("Gol", "GRU"), ("Azul", "VCP"),
    ("Tap Air Portugal", "LIS"), ("Tap Air Portugal", "OPO"), ("Iberia", "MAD"),
    ("Air Europa", "MAD"), ("Air France", "CDG"), ("KLM", "AMS"), ("Lufthansa", "FRA"),
    ("ITA", "FCO"), ("Turkish Airlines", "IST"), ("Emirates", "DXB"), ("Qatar Airways", "DOH"),
    ("Copa Airlines", "PTY"), ("Avianca", "BOG"), ("American", "MIA"), ("United", "IAH"),
    ("Delta", "ATL"), ("Aerolineas Argentinas", "EZE"), ("LATAM", "LIM"), ("LATAM", "SCL"),
]


@lru_cache(maxsize=1)
def _base() -> pd.DataFrame:
    return pd.read_csv(DATA_DIR / "airports.csv", dtype={"iata": str})


@lru_cache(maxsize=1)
def _coords() -> dict[str, tuple[float, float]]:
    return {r.iata: (r.latitude, r.longitude) for r in _base().itertuples()}


def _pais(codigo: str) -> str | None:
    if codigo in METROPOLES:
        return METROPOLES[codigo][1]
    linha = _base().loc[_base()["iata"] == codigo, "pais"]
    return linha.iloc[0] if len(linha) else None


def _km(a: str, b: str) -> float | None:
    c = _coords()
    if a not in c or b not in c:
        return None
    (la1, lo1), (la2, lo2) = c[a], c[b]
    return GEOD.inv(lo1, la1, lo2, la2)[2] / 1000


def _ruido(*partes) -> float:
    """Número determinístico em [0, 1) a partir das partes."""
    h = hashlib.md5("|".join(map(str, partes)).encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def _fator_data(ida: date) -> float:
    fator = 1.0
    if ida.month in (12, 1, 7):
        fator *= 1.22  # alta temporada
    if ida.weekday() in (4, 6):
        fator *= 1.08  # sexta e domingo
    antecedencia = (ida - date.today()).days
    if antecedencia < 14:
        fator *= 1.35
    elif antecedencia < 45:
        fator *= 1.10
    elif antecedencia > 200:
        fator *= 1.05
    return fator


def _hora(minutos: int) -> str:
    minutos %= 24 * 60
    return f"{minutos // 60:02d}:{minutos % 60:02d}"


def gerar(p: SearchParams, url: str) -> pd.DataFrame:
    """Itinerários simulados para os parâmetros dados."""
    origens, destinos = aeroportos_de(p.origem), aeroportos_de(p.destino)
    o0, d0 = origens[0], destinos[0]
    direta = _km(o0, d0)
    if not direta:
        return _montar_df([], p)

    nacional = _pais(p.origem) == "Brazil" and _pais(p.destino) == "Brazil"
    linhas = []
    for cia, hub in COMPANHIAS:
        o = origens[int(_ruido(cia, hub, "o") * len(origens))]
        d = destinos[int(_ruido(cia, hub, "d") * len(destinos))]
        if hub is None:
            if not ((nacional and cia in ("LATAM", "Gol", "Azul"))
                    or (not nacional and cia == "LATAM" and direta < 11000)):
                continue
            caminho, km_total = [o, d], direta
        else:
            if hub in (o, d) or hub in origens or hub in destinos:
                continue
            k1, k2 = _km(o, hub), _km(hub, d)
            if not (k1 and k2):
                continue
            km_total = k1 + k2
            limite = 1.30 if not nacional else 1.6
            if km_total / direta > limite:
                continue
            if nacional and cia not in ("LATAM", "Gol", "Azul"):
                continue
            caminho = [o, hub, d]

        base = 170 + 0.29 * km_total
        if len(caminho) == 2:
            base *= 1.15  # voo direto costuma ser mais caro
        preco = base * _fator_data(p.data_ida) * (0.82 + 0.36 * _ruido(cia, hub, p.data_ida, p.data_volta))
        if p.data_volta:
            preco *= 1.6 * _fator_data(p.data_volta) ** 0.5
        if p.classe == "business":
            preco *= 3.6
        preco *= p.adultos + 0.9 * p.criancas

        voo_min = int(km_total / 820 * 60) + 35 * (len(caminho) - 1)
        conexao = int(70 + 180 * _ruido(cia, hub, "lay")) if len(caminho) > 2 else 0
        total = voo_min + conexao
        saida = int(300 + 1080 * _ruido(cia, hub, p.data_ida, "h")) // 5 * 5
        linhas.append(_linha(
            p, url, companhias=[cia], aeroportos=caminho, minutos=total,
            partida=f"{p.data_ida:%d/%m} {_hora(saida)}",
            chegada=f"{'+1 ' if saida + total >= 1440 else ''}{_hora(saida + total)}",
            preco=round(preco, 0),
        ))

    df = _montar_df(linhas, p)
    if not df.empty:
        tipico = (df["preco_brl"].median() * 0.95, df["preco_brl"].median() * 1.25)
        menor = df["preco_brl"].min()
        df.attrs["nivel_preco"] = ("baixo" if menor < tipico[0] else
                                   "alto" if menor > tipico[1] else "típico")
        df.attrs["faixa_tipica"] = (float(round(tipico[0], -1)), float(round(tipico[1], -1)))
    return df
