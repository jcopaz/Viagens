"""Exploração gratuita de datas via Travelpayouts (Aviasales Data API).

Os preços vêm do cache de buscas recentes de usuários da Aviasales (de 48 h a 7 dias),
portanto são aproximados. O app usa este módulo só para descobrir as datas promissoras
da janela de férias; o preço real é confirmado depois pela SerpApi/SearchApi.

Requer TRAVELPAYOUTS_TOKEN (conta de afiliado em travelpayouts.com > perfil > API token).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import requests

API = "https://api.travelpayouts.com/aviasales/v3"
CONFIRMACOES = 3  # quantas datas promissoras confirmar com a API paga


@dataclass(frozen=True)
class Sugestao:
    origem: str
    destino: str
    ida: date
    noites: int  # 0 = só ida
    preco: float


def _meses(inicio: date, fim: date) -> list[str]:
    meses, atual = [], inicio.replace(day=1)
    while atual <= fim:
        meses.append(f"{atual:%Y-%m}")
        atual = (atual + timedelta(days=32)).replace(day=1)
    return meses


def _data(valor: str | None) -> date | None:
    try:
        return date.fromisoformat(str(valor)[:10])
    except (TypeError, ValueError):
        return None


def _get(caminho: str, params: dict, token: str) -> list[dict]:
    """GET na API; devolve a lista de ofertas ([] em qualquer falha: a exploração é opcional)."""
    try:
        resp = requests.get(f"{API}/{caminho}", params=params,
                            headers={"X-Access-Token": token}, timeout=20)
        dados = resp.json()
    except Exception:
        return []
    if not isinstance(dados, dict) or not dados.get("success", True):
        return []
    bruto = dados.get("data") or []
    return list(bruto.values()) if isinstance(bruto, dict) else list(bruto)


def _codigos(local: str) -> list[str]:
    """Códigos aceitos pela API: IATA de 3 letras (aeroporto ou cidade) como está; grupos
    sem código próprio (ORLANDO, EUA, FLORIDA…) viram seus 3 aeroportos principais."""
    if len(local) == 3:
        return [local]
    from flight_search import aeroportos_de  # import tardio: flight_search importa este módulo
    return aeroportos_de(local)[:3]


def datas_promissoras(origem: str, destino: str, inicio: date, fim: date,
                      noites: tuple[int, int] | None, token: str) -> list[Sugestao]:
    """Ofertas em cache dentro da janela (e da faixa de noites), da mais barata à mais cara.
    As sugestões saem com a origem/destino pedidos (o grupo, se for o caso)."""
    pares = [(o, d) for o in _codigos(origem) for d in _codigos(destino) if o != d]
    if len(pares) > 1:
        juntas = [s for o, d in pares
                  for s in _datas_rota(o, d, inicio, fim, noites, token)]
        melhores: dict = {}
        for sg in juntas:
            chave = (sg.ida, sg.noites)
            if chave not in melhores or sg.preco < melhores[chave].preco:
                melhores[chave] = Sugestao(origem, destino, sg.ida, sg.noites, sg.preco)
        return sorted(melhores.values(), key=lambda x: x.preco)
    o, d = pares[0] if pares else (origem, destino)
    return [Sugestao(origem, destino, sg.ida, sg.noites, sg.preco)
            for sg in _datas_rota(o, d, inicio, fim, noites, token)]


def _datas_rota(origem: str, destino: str, inicio: date, fim: date,
                noites: tuple[int, int] | None, token: str) -> list[Sugestao]:
    n_min, n_max = noites if noites else (0, 0)
    ultima_ida = fim - timedelta(days=n_min)
    ofertas: list[dict] = []
    for mes in _meses(inicio, ultima_ida):
        comum = {"origin": origem, "destination": destino, "departure_at": mes,
                 "currency": "brl", "token": token}
        if noites:
            ofertas += _get("grouped_prices", {**comum, "group_by": "departure_at",
                                               "min_trip_duration": n_min,
                                               "max_trip_duration": n_max}, token)
        else:
            ofertas += _get("prices_for_dates", {**comum, "one_way": "true",
                                                 "sorting": "price", "limit": 1000}, token)

    sugestoes = {}
    for of in ofertas:
        ida, volta = _data(of.get("departure_at")), _data(of.get("return_at"))
        preco = of.get("price") or of.get("value")
        if not ida or not preco or ida < max(inicio, date.today()):
            continue
        if noites:
            if not volta:
                continue
            n = (volta - ida).days
            if not (n_min <= n <= n_max) or volta > fim:
                continue
        else:
            n = 0
            if ida > fim:
                continue
        chave = (ida, n)
        if chave not in sugestoes or preco < sugestoes[chave].preco:
            sugestoes[chave] = Sugestao(origem, destino, ida, n, float(preco))
    return sorted(sugestoes.values(), key=lambda s: s.preco)
