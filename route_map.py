"""Rotas geodésicas (grande círculo, elipsoide WGS84) e mapa Plotly em estilo radar."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from pyproj import Geod

GEOD = Geod(ellps="WGS84")

# Paleta "radar executivo"
COR_FUNDO = "#0E1117"
COR_TERRA = "#161B22"
COR_OCEANO = "#0A1628"
COR_FRONTEIRA = "#2A3646"
COR_ROTA = "#00B4D8"
COR_ORIGEM = "#00B4D8"
COR_DESTINO = "#F72585"
COR_CONEXAO = "#FFB703"
GRADIENTE = [[0.0, "#00B4D8"], [0.5, "#8E7DFF"], [1.0, "#F72585"]]


@dataclass
class Trecho:
    de: str
    para: str
    km: float
    lats: np.ndarray
    lons: np.ndarray


def arco_geodesico(lat1: float, lon1: float, lat2: float, lon2: float,
                   pontos: int = 96) -> tuple[np.ndarray, np.ndarray, float]:
    """Pontos do arco de grande círculo e distância em km (WGS84)."""
    _, _, metros = GEOD.inv(lon1, lat1, lon2, lat2)
    intermediarios = GEOD.npts(lon1, lat1, lon2, lat2, pontos)
    lons = np.array([lon1, *(p[0] for p in intermediarios), lon2])
    lats = np.array([lat1, *(p[1] for p in intermediarios), lat2])
    return lats, lons, metros / 1000.0


def calcular_trechos(caminho: list[str], aeroportos: pd.DataFrame) -> list[Trecho]:
    """Arcos de cada perna do caminho (ex.: ['GRU', 'LIS', 'FCO'])."""
    idx = aeroportos.set_index("iata")
    faltando = [c for c in caminho if c not in idx.index]
    if faltando:
        raise KeyError(f"Aeroporto(s) sem coordenadas: {', '.join(faltando)}")
    trechos = []
    for a, b in zip(caminho, caminho[1:]):
        lats, lons, km = arco_geodesico(
            idx.at[a, "latitude"], idx.at[a, "longitude"],
            idx.at[b, "latitude"], idx.at[b, "longitude"],
        )
        trechos.append(Trecho(a, b, km, lats, lons))
    return trechos


def distancia_total_km(caminho: list[str], aeroportos: pd.DataFrame) -> float:
    return float(sum(t.km for t in calcular_trechos(caminho, aeroportos)))


def _brl(valor: float | None) -> str:
    if valor is None or pd.isna(valor):
        return "—"
    return "R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def figura_rota(caminho: list[str], aeroportos: pd.DataFrame, *,
                companhia: str | None = None, menor_tarifa: float | None = None,
                altura: int = 560) -> tuple[go.Figure, list[Trecho]]:
    """Mapa interativo do caminho com arcos geodésicos em gradiente."""
    trechos = calcular_trechos(caminho, aeroportos)
    total_km = sum(t.km for t in trechos)
    fig = go.Figure()

    for t in trechos:
        info = (
            f"<b>{t.de} → {t.para}</b><br>{t.km:,.0f} km".replace(",", ".")
            + (f"<br>{companhia}" if companhia else "")
        )
        # Halo (glow) largo e translúcido
        fig.add_trace(go.Scattergeo(
            lat=t.lats, lon=t.lons, mode="lines",
            line=dict(width=9, color="rgba(0,180,216,0.12)"),
            hoverinfo="skip", showlegend=False,
        ))
        # Linha principal
        fig.add_trace(go.Scattergeo(
            lat=t.lats, lon=t.lons, mode="lines",
            line=dict(width=2.2, color=COR_ROTA),
            hoverinfo="skip", showlegend=False,
        ))
        # Pontos em gradiente ao longo do arco (efeito de trajetória)
        fig.add_trace(go.Scattergeo(
            lat=t.lats[::3], lon=t.lons[::3], mode="markers",
            marker=dict(size=4, color=np.linspace(0, 1, len(t.lats[::3])),
                        colorscale=GRADIENTE, opacity=0.95),
            hovertemplate=info + "<extra></extra>", showlegend=False,
        ))

    idx = aeroportos.set_index("iata")
    for i, cod in enumerate(caminho):
        if i == 0:
            cor, papel = COR_ORIGEM, "Origem"
        elif i == len(caminho) - 1:
            cor, papel = COR_DESTINO, "Destino"
        else:
            cor, papel = COR_CONEXAO, "Conexão"
        linha = idx.loc[cod]
        tooltip = f"<b>{cod}</b> · {papel}<br>{linha['nome']}<br>{linha['cidade']}, {linha['pais']}"
        if papel == "Destino":
            tooltip += f"<br>Distância total: {total_km:,.0f} km".replace(",", ".")
            if companhia:
                tooltip += f"<br>Companhia: {companhia}"
            tooltip += f"<br>Menor tarifa: {_brl(menor_tarifa)}"
        fig.add_trace(go.Scattergeo(
            lat=[linha["latitude"]], lon=[linha["longitude"]],
            mode="markers+text", text=[cod], textposition="top center",
            textfont=dict(color="#E6EDF3", size=13, family="Inter, sans-serif"),
            marker=dict(size=13 if papel != "Conexão" else 10, color=cor,
                        line=dict(width=2, color="rgba(255,255,255,0.85)")),
            hovertemplate=tooltip + "<extra></extra>", name=papel, showlegend=False,
        ))

    fig.update_geos(
        projection_type="natural earth",
        showland=True, landcolor=COR_TERRA,
        showocean=True, oceancolor=COR_OCEANO,
        showcountries=True, countrycolor=COR_FRONTEIRA, countrywidth=0.5,
        showcoastlines=True, coastlinecolor=COR_FRONTEIRA, coastlinewidth=0.6,
        showlakes=False, showframe=False,
        lataxis=dict(showgrid=True, gridcolor="rgba(0,180,216,0.06)", dtick=15),
        lonaxis=dict(showgrid=True, gridcolor="rgba(0,180,216,0.06)", dtick=15),
        bgcolor=COR_FUNDO,
        fitbounds="locations",
    )
    fig.update_layout(
        height=altura,
        margin=dict(l=0, r=0, t=0, b=0),
        paper_bgcolor=COR_FUNDO,
        hoverlabel=dict(bgcolor="#161B22", bordercolor=COR_ROTA,
                        font=dict(color="#E6EDF3", family="Inter, sans-serif")),
    )
    return fig, trechos
