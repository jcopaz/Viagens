"""Baixa a base pública de aeroportos do OpenFlights e gera data/airports.csv.

Uso:
    python setup_airports.py

Fonte: https://openflights.org/data.html (Open Database License).
Mantém apenas aeroportos com código IATA válido.
"""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
import requests

import config  # noqa: F401  (aplica certificados do sistema em redes corporativas)

URL = "https://raw.githubusercontent.com/jpatokal/openflights/master/data/airports.dat"
DESTINO = Path(__file__).parent / "data" / "airports.csv"

# Layout oficial do airports.dat (sem cabeçalho)
COLUNAS_ORIGEM = [
    "id", "nome", "cidade", "pais", "iata", "icao", "latitude", "longitude",
    "altitude", "fuso", "dst", "tz", "tipo", "fonte",
]


def baixar_aeroportos(url: str = URL) -> pd.DataFrame:
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    df = pd.read_csv(
        io.StringIO(resp.content.decode("utf-8")),
        header=None,
        names=COLUNAS_ORIGEM,
        na_values=["\\N"],
        keep_default_na=False,
    )
    df = df[df["iata"].fillna("").str.fullmatch(r"[A-Z]{3}")]
    df = df[["iata", "nome", "cidade", "pais", "latitude", "longitude"]].copy()
    df["cidade"] = df["cidade"].fillna("").str.strip()
    df.loc[df["cidade"] == "", "cidade"] = df["nome"]
    df = df.drop_duplicates(subset="iata").sort_values("iata").reset_index(drop=True)
    return df


def main() -> None:
    df = baixar_aeroportos()
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(DESTINO, index=False, encoding="utf-8")
    print(f"{len(df):,} aeroportos salvos em {DESTINO}")


if __name__ == "__main__":
    main()
