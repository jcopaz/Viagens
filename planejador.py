"""Planejador de viagem: compara roteiros (destino-base + extras) pelo custo total da família.

Destino-base: cidade onde a família tem hospedagem gratuita (Londres, Orlando).
Extras: cidade de trem, voo low-cost, parada no caminho (stopover), carro, cruzeiro.

Custos considerados: passagem internacional, deslocamento até o extra (com escolha do
modo de transporte), hospedagem fora da base, transporte local, alimentação, passeios,
seguro, documentos e uma margem para imprevistos. Valores de trem, hotel, ingressos
etc. são ESTIMATIVAS médias (moeda local) e podem ser ajustados na tela.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

# ------------------------------------------------------------------ viajantes


@dataclass(frozen=True)
class Viajantes:
    adultos: int
    idades: tuple[int, ...] = ()  # idades das crianças

    @property
    def pagantes_adulto(self) -> int:
        """Adultos + jovens de 12 anos ou mais (pagam como adulto quase sempre)."""
        return self.adultos + sum(1 for i in self.idades if i >= 12)

    @property
    def criancas(self) -> int:
        """De 2 a 11 anos."""
        return sum(1 for i in self.idades if 2 <= i < 12)

    @property
    def bebes(self) -> int:
        return sum(1 for i in self.idades if i < 2)

    @property
    def total(self) -> int:
        return self.adultos + len(self.idades)

    def preco(self, adulto: float, crianca: float, familia: float = 0.0) -> float:
        """Preço por pessoa aplicado à família (bebês não pagam)."""
        return adulto * self.pagantes_adulto + crianca * self.criancas + familia


# ------------------------------------------------------------------ dados (estimativas)


@dataclass(frozen=True)
class Modo:
    """Forma de ir da base até o extra (ida e volta)."""
    nome: str
    tipo: str  # trem | voo | carro | cruzeiro | stopover
    horas: float  # porta a porta, por trecho
    adulto: float  # ida e volta por pessoa (moeda do modo)
    crianca: float
    familia: float = 0.0  # malas despachadas, traslados, combustível, gorjetas…
    moeda: str = "GBP"
    premio_passagem: float = 0.0  # stopover: acréscimo sobre a passagem internacional
    obs: str = ""


@dataclass(frozen=True)
class Cidade:
    chave: str
    nome: str
    pais: str
    moeda: str
    hotel: tuple[float, float]  # por noite, família (econômico, conforto)
    transporte_dia: tuple[float, float]  # por pessoa (adulto, criança)
    comida_dia: tuple[float, float]  # por pessoa (adulto, criança), comendo fora
    passeios: tuple[tuple[str, float, float, bool], ...]  # (nome, adulto, criança, incluir)
    modos: tuple[Modo, ...] = ()
    noites: int = 3
    familia_dia: float = 0.0  # custo diário da família (ex.: carro alugado)
    tipo: str = "cidade"  # cidade | stopover | cruzeiro


@dataclass(frozen=True)
class Base:
    chave: str
    nome: str
    codigo: str  # código de busca de voo (LON, ORLANDO)
    pais: str
    moeda: str
    regiao_seguro: str  # europa | eua
    comida_casa: tuple[float, float]  # por pessoa/dia, comendo em casa com a família
    transporte_dia: tuple[float, float]
    familia_dia: float  # carro alugado etc.
    familia_dia_carro_proprio: float  # se a família empresta o carro (só combustível)
    passeios: tuple[tuple[str, float, float, bool], ...]
    documentos: tuple[tuple[str, float, bool], ...]  # (nome, por pessoa, incluir)
    extras: tuple[Cidade, ...] = field(default_factory=tuple)


_MALAS_LOWCOST = 2 * 2 * 35  # 2 malas despachadas × ida e volta × ~£35

LONDRES = Base(
    chave="LONDRES", nome="Londres", codigo="LON", pais="Reino Unido", moeda="GBP",
    regiao_seguro="europa",
    comida_casa=(12, 7), transporte_dia=(9.0, 0.0),  # menores de 11 não pagam metrô/ônibus
    familia_dia=0, familia_dia_carro_proprio=0,
    passeios=(
        ("British Museum / Natural History / Science Museum", 0, 0, True),
        ("Torre de Londres", 35, 17.5, True),
        ("London Eye", 33, 28, True),
        ("Warner Bros. Studio Tour (Harry Potter)", 53, 42, False),
        ("Abadia de Westminster", 30, 13, False),
        ("Madame Tussauds", 40, 35, False),
        ("Bate-volta: Oxford (trem)", 30, 8, True),
        ("Bate-volta: Windsor (castelo + trem)", 43, 22, False),
        ("Bate-volta: Stonehenge + Bath (excursão)", 85, 75, False),
        ("Bate-volta: Cambridge (trem)", 25, 7, False),
    ),
    documentos=(("ETA Reino Unido (autorização eletrônica)", 16, True),),
    extras=(
        Cidade("PARIS", "Paris", "França", "EUR", hotel=(170, 260), transporte_dia=(16, 8),
               comida_dia=(40, 22), noites=3,
               passeios=(("Torre Eiffel (topo)", 36, 9, True), ("Museu do Louvre", 22, 0, True),
                         ("Cruzeiro no Sena", 17, 8, True), ("Palácio de Versalhes", 21, 0, False),
                         ("Disneyland Paris (1 dia)", 105, 100, False)),
               modos=(Modo("Trem Eurostar", "trem", 3.5, 170, 130,
                           obs="centro a centro, malas incluídas"),
                      Modo("Voo low-cost", "voo", 5.0, 90, 90, _MALAS_LOWCOST + 80,
                           obs="+ malas despachadas e traslados de aeroporto"))),
        Cidade("AMSTERDA", "Amsterdã", "Holanda", "EUR", hotel=(180, 270), transporte_dia=(15, 7.5),
               comida_dia=(40, 22), noites=3,
               passeios=(("Rijksmuseum", 25, 0, True), ("Museu Van Gogh", 22, 0, True),
                         ("Passeio de barco nos canais", 20, 12, True),
                         ("Casa de Anne Frank", 16, 1, False)),
               modos=(Modo("Trem Eurostar", "trem", 5.0, 190, 150,
                           obs="centro a centro, malas incluídas"),
                      Modo("Voo low-cost", "voo", 5.0, 90, 90, _MALAS_LOWCOST + 80,
                           obs="+ malas despachadas e traslados de aeroporto"))),
        Cidade("EDIMBURGO", "Edimburgo", "Reino Unido (Escócia)", "GBP", hotel=(150, 230),
               transporte_dia=(5, 2.5), comida_dia=(32, 18), noites=2,
               passeios=(("Castelo de Edimburgo", 22, 13, True), ("Royal Mile / Arthur's Seat", 0, 0, True),
                         ("Royal Yacht Britannia", 20, 10, False)),
               modos=(Modo("Trem LNER", "trem", 5.0, 110, 55,
                           obs="centro a centro, malas incluídas"),
                      Modo("Voo low-cost", "voo", 4.5, 70, 70, _MALAS_LOWCOST + 60,
                           obs="+ malas despachadas e traslados de aeroporto"))),
        Cidade("LISBOA", "Lisboa", "Portugal", "EUR", hotel=(110, 170), transporte_dia=(7, 3.5),
               comida_dia=(30, 16), noites=3,
               passeios=(("Oceanário", 25, 15, True), ("Mosteiro dos Jerónimos", 18, 0, True),
                         ("Sintra: Palácio da Pena + trem", 25, 20, True), ("Torre de Belém", 12, 0, False)),
               modos=(Modo("Voo low-cost", "voo", 5.0, 110, 110, _MALAS_LOWCOST + 60,
                           obs="+ malas despachadas e traslados de aeroporto"),)),
        Cidade("ROMA", "Roma", "Itália", "EUR", hotel=(140, 210), transporte_dia=(7, 0),
               comida_dia=(35, 20), noites=3,
               passeios=(("Coliseu + Fórum Romano", 18, 0, True), ("Museus Vaticanos", 20, 8, True),
                         ("Basílica de São Pedro (cúpula)", 10, 10, False)),
               modos=(Modo("Voo low-cost", "voo", 5.5, 120, 120, _MALAS_LOWCOST + 70,
                           obs="+ malas despachadas e traslados de aeroporto"),)),
        Cidade("BARCELONA", "Barcelona", "Espanha", "EUR", hotel=(150, 230), transporte_dia=(11, 5.5),
               comida_dia=(35, 20), noites=3,
               passeios=(("Sagrada Família", 26, 0, True), ("Park Güell", 18, 13.5, True),
                         ("Camp Nou / museu do Barça", 28, 21, False)),
               modos=(Modo("Voo low-cost", "voo", 5.0, 100, 100, _MALAS_LOWCOST + 70,
                           obs="+ malas despachadas e traslados de aeroporto"),)),
        Cidade("STOP_LISBOA", "Lisboa (parada no caminho)", "Portugal", "EUR", hotel=(110, 170),
               transporte_dia=(7, 3.5), comida_dia=(30, 16), noites=3, tipo="stopover",
               passeios=(("Oceanário", 25, 15, True), ("Mosteiro dos Jerónimos", 18, 0, True),
                         ("Sintra: Palácio da Pena + trem", 25, 20, False)),
               modos=(Modo("Stopover TAP (Brasil → Lisboa → Londres)", "stopover", 0, 0, 0,
                           premio_passagem=0.05,
                           obs="parada sem passagem extra; tarifa ~5% maior. Confira na aba Stopover"),)),
        Cidade("STOP_MADRI", "Madri (parada no caminho)", "Espanha", "EUR", hotel=(130, 200),
               transporte_dia=(8, 4), comida_dia=(32, 18), noites=3, tipo="stopover",
               passeios=(("Museu do Prado", 15, 0, True), ("Palácio Real", 14, 7, True),
                         ("Estádio Santiago Bernabéu (tour)", 30, 22, False)),
               modos=(Modo("Stopover Iberia/Air Europa (Brasil → Madri → Londres)", "stopover", 0, 0, 0,
                           premio_passagem=0.08,
                           obs="parada no caminho; tarifa ~8% maior. Confira na aba Stopover"),)),
    ),
)

ORLANDO = Base(
    chave="ORLANDO", nome="Orlando", codigo="ORLANDO", pais="Estados Unidos", moeda="USD",
    regiao_seguro="eua",
    comida_casa=(15, 9), transporte_dia=(0, 0),
    familia_dia=82, familia_dia_carro_proprio=15,  # SUV alugado + combustível + pedágios
    passeios=(
        ("Magic Kingdom (1 dia)", 159, 154, True),
        ("Epcot (1 dia)", 139, 134, False),
        ("Hollywood Studios (1 dia)", 149, 144, True),
        ("Animal Kingdom (1 dia)", 129, 124, False),
        ("Universal: 2 parques (1 dia)", 219, 214, True),
        ("Epic Universe (1 dia)", 159, 154, False),
        ("Estacionamento dos parques (3 dias)", 0, 0, True),
        ("Kennedy Space Center", 75, 65, False),
        ("Outlets e compras", 0, 0, True),
    ),
    documentos=(("Visto americano (só se ainda não tiver)", 185, False),),
    extras=(
        Cidade("MIAMI", "Miami", "Estados Unidos", "USD", hotel=(190, 280), transporte_dia=(0, 0),
               comida_dia=(45, 25), noites=2, familia_dia=82,  # o carro alugado segue junto
               passeios=(("Everglades (airboat)", 35, 25, True), ("South Beach / Wynwood", 0, 0, True),
                         ("Key West (bate-volta)", 0, 0, False)),
               modos=(Modo("Carro (3h30)", "carro", 3.5, 0, 0, 65 + 2 * 35, moeda="USD",
                           obs="combustível, pedágios e estacionamento do hotel"),)),
        Cidade("NOVA_YORK", "Nova York", "Estados Unidos", "USD", hotel=(300, 420), transporte_dia=(7, 7),
               comida_dia=(55, 30), noites=4,
               passeios=(("Top of the Rock", 45, 40, True), ("Estátua da Liberdade (balsa)", 25, 15, True),
                         ("Museu de História Natural", 28, 16, True), ("Central Park / Times Square", 0, 0, True),
                         ("Musical na Broadway", 120, 120, False)),
               modos=(Modo("Voo doméstico", "voo", 5.0, 220, 220, 2 * 2 * 40 + 80, moeda="USD",
                           obs="+ malas despachadas e traslados de aeroporto"),)),
        Cidade("BAHAMAS", "Cruzeiro Bahamas (3 noites)", "Bahamas", "USD", hotel=(0, 0),
               transporte_dia=(0, 0), comida_dia=(0, 0), noites=3, tipo="cruzeiro",
               passeios=(("Excursão em Nassau", 60, 45, True), ("Bebidas / pacote de refrigerante", 0, 0, False)),
               modos=(Modo("Cruzeiro saindo de Port Canaveral", "cruzeiro", 1.5, 450, 300,
                           16 * 4 * 3 + 25 * 3, moeda="USD",
                           obs="cabine e refeições incluídas; + gorjetas e estacionamento no porto"),)),
    ),
)

BASES = {b.chave: b for b in (LONDRES, ORLANDO)}
SEGURO_DIA_BRL = {"europa": 22.0, "eua": 28.0}  # por pessoa/dia
CAMBIO_PADRAO = {"BRL": 1.0, "USD": 5.77, "EUR": 6.18, "GBP": 7.36}
FAMILIA_FIXA_PASSEIOS = {"Estacionamento dos parques (3 dias)": 90}  # por família, moeda da base


# ------------------------------------------------------------------ passeios editáveis


def tabela_passeios() -> pd.DataFrame:
    """Todos os passeios (base e extras), para o usuário marcar e ajustar."""
    linhas = []
    for b in BASES.values():
        for n, a, c, inc in b.passeios:
            linhas.append({"base": b.chave, "local": b.nome, "passeio": n, "adulto": a,
                           "crianca": c, "familia": FAMILIA_FIXA_PASSEIOS.get(n, 0.0),
                           "moeda": b.moeda, "incluir": inc})
        for x in b.extras:
            for n, a, c, inc in x.passeios:
                linhas.append({"base": b.chave, "local": x.nome, "passeio": n, "adulto": a,
                               "crianca": c, "familia": 0.0, "moeda": x.moeda, "incluir": inc})
    return pd.DataFrame(linhas)


# ------------------------------------------------------------------ cálculo


@dataclass
class Premissas:
    viajantes: Viajantes
    dias: int  # dias totais, contando os de voo
    conforto: bool = False
    cambio: dict[str, float] = field(default_factory=lambda: dict(CAMBIO_PADRAO))
    imprevistos: float = 0.10
    hospedagem_gratis: dict[str, bool] = field(default_factory=lambda: {k: True for k in BASES})
    carro_proprio: dict[str, bool] = field(default_factory=lambda: {k: False for k in BASES})
    seguro_dia: dict[str, float] = field(default_factory=lambda: dict(SEGURO_DIA_BRL))
    hotel_base: dict[str, tuple[float, float]] = field(
        default_factory=lambda: {"LONDRES": (220, 330), "ORLANDO": (160, 240)})

    def brl(self, valor: float, moeda: str) -> float:
        return valor * self.cambio.get(moeda, 1.0)

    @property
    def noites_destino(self) -> int:
        return max(self.dias - 2, 1)  # 1 noite de voo na ida e outra na volta


def escolher_modo(cidade: Cidade, p: Premissas) -> tuple[Modo, str]:
    """Trem quando é até ~1h mais longo e no máximo 25% mais caro que o voo; senão o mais barato."""
    def custo(m: Modo) -> float:
        return p.brl(p.viajantes.preco(m.adulto, m.crianca, m.familia), m.moeda)

    if len(cidade.modos) == 1:
        return cidade.modos[0], cidade.modos[0].obs
    custos = {m.nome: custo(m) for m in cidade.modos}
    trem = next((m for m in cidade.modos if m.tipo == "trem"), None)
    voo = next((m for m in cidade.modos if m.tipo == "voo"), None)
    if trem and voo:
        ct, cv = custos[trem.nome], custos[voo.nome]
        if trem.horas <= voo.horas + 1 and ct <= cv * 1.25:
            dif = cv - ct
            comp = (f"o voo low-cost sairia {_brl(abs(dif))} mais caro" if dif >= 0
                    else f"o voo low-cost sairia só {_brl(-dif)} mais barato")
            return trem, (f"trem: {trem.horas:.1f}h porta a porta contra {voo.horas:.1f}h do voo, "
                          f"malas incluídas; {comp} (com malas e traslados)")
        return voo, (f"voo low-cost: {_brl(ct - cv)} mais barato que o trem, "
                     f"já com malas despachadas e traslados")
    m = min(cidade.modos, key=custo)
    return m, m.obs


def _brl(v: float, sinal: bool = False) -> str:
    s = f"R$ {abs(v):,.0f}".replace(",", ".")
    return ("+" if v >= 0 else "−") + s if sinal else s


def _passeios(df: pd.DataFrame, local: str, p: Premissas) -> tuple[float, list[str]]:
    sel = df[(df["local"] == local) & df["incluir"]]
    total = sum(p.brl(p.viajantes.preco(r.adulto, r.crianca, r.familia), r.moeda)
                for r in sel.itertuples())
    return total, sel["passeio"].tolist()


@dataclass
class Parada:
    cidade: Cidade
    noites: int
    modo: Modo
    motivo: str
    passeios: list[str]

    @property
    def nome(self) -> str:
        return self.cidade.nome.split(" (")[0]


@dataclass
class Cenario:
    base: str
    nome: str
    paradas: list[Parada]  # stopover (se houver) primeiro
    noites_base: int
    custos: dict[str, float]  # categoria -> BRL
    passeios: list[str]  # na base
    novos_paises: int

    @property
    def total(self) -> float:
        return sum(self.custos.values())

    @property
    def novas_cidades(self) -> int:
        return len(self.paradas)

    @property
    def noites_fora(self) -> int:
        return sum(x.noites for x in self.paradas)


CATEGORIAS = ["Passagens", "Deslocamento extra", "Hospedagem", "Transporte local",
              "Alimentação", "Passeios", "Seguro e documentos", "Imprevistos"]


def montar_cenario(base: Base, extras: list[tuple[Cidade, int]], passagem_brl: float,
                   p: Premissas, passeios: pd.DataFrame) -> Cenario:
    v, conf = p.viajantes, int(p.conforto)
    mult_comida = 1.3 if p.conforto else 1.0
    c = dict.fromkeys(CATEGORIAS, 0.0)
    paradas: list[Parada] = []
    premio = 0.0
    for cidade, noites in sorted(extras, key=lambda e: e[0].tipo != "stopover"):
        modo, motivo = escolher_modo(cidade, p)
        premio += modo.premio_passagem
        if modo.adulto or modo.crianca or modo.familia:
            c["Deslocamento extra"] += p.brl(v.preco(modo.adulto, modo.crianca, modo.familia), modo.moeda)
        c["Hospedagem"] += p.brl(cidade.hotel[conf] * noites, cidade.moeda)
        c["Transporte local"] += p.brl(v.preco(*cidade.transporte_dia) * noites
                                       + cidade.familia_dia * noites, cidade.moeda)
        c["Alimentação"] += p.brl(v.preco(*cidade.comida_dia) * noites * mult_comida, cidade.moeda)
        tot, nomes = _passeios(passeios, cidade.nome, p)
        c["Passeios"] += tot
        paradas.append(Parada(cidade, noites, modo, motivo, nomes))
    c["Passagens"] = passagem_brl * (1 + premio)

    noites_base = max(p.noites_destino - sum(x.noites for x in paradas), 1)
    if not p.hospedagem_gratis.get(base.chave, True):
        c["Hospedagem"] += p.brl(p.hotel_base[base.chave][conf] * noites_base, base.moeda)
    carro = base.familia_dia_carro_proprio if p.carro_proprio.get(base.chave) else base.familia_dia
    c["Transporte local"] += p.brl((v.preco(*base.transporte_dia) + carro) * noites_base, base.moeda)
    c["Alimentação"] += p.brl(v.preco(*base.comida_casa) * noites_base * mult_comida, base.moeda)
    tot_base, nomes_base = _passeios(passeios, base.nome, p)
    c["Passeios"] += tot_base

    docs = sum(p.brl(valor * v.total, base.moeda) for _, valor, inc in base.documentos if inc)
    c["Seguro e documentos"] = p.seguro_dia[base.regiao_seguro] * v.total * p.dias + docs
    c["Imprevistos"] = p.imprevistos * sum(c.values())

    paises = {x.cidade.pais.split(" (")[0] for x in paradas} - {base.pais}
    partes = []
    for x in paradas:
        if x.cidade.tipo == "stopover":
            partes.insert(0, f"{x.nome} → ")
        else:
            sufixo = "" if x.cidade.tipo == "cruzeiro" else f" ({x.modo.tipo})"
            partes.append(f" + {x.nome}{sufixo}")
    pre = "".join(p_ for p_ in partes if p_.endswith("→ "))
    pos = "".join(p_ for p_ in partes if not p_.endswith("→ "))
    return Cenario(base.chave, f"{pre}{base.nome}{pos}", paradas, noites_base, c, nomes_base,
                   len(paises))


def cenarios(passagens_brl: dict[str, float], p: Premissas, passeios: pd.DataFrame,
             noites_extra: dict[str, int] | None = None) -> list[Cenario]:
    """Por base: só a base, base + cada extra e cada cidade extra combinada com a
    parada no caminho (stopover) mais barata."""
    saida = []
    limite = max(p.noites_destino - 2, 1)  # deixa ao menos 2 noites na base
    for chave, preco in passagens_brl.items():
        base = BASES[chave]
        saida.append(montar_cenario(base, [], preco, p, passeios))
        simples = []
        for x in base.extras:
            n = min((noites_extra or {}).get(x.chave, x.noites), limite)
            cen = montar_cenario(base, [(x, n)], preco, p, passeios)
            simples.append((x, n, cen))
            saida.append(cen)
        stops = sorted((t for t in simples if t[0].tipo == "stopover"), key=lambda t: t[2].total)
        cidades = sorted((t for t in simples if t[0].tipo == "cidade"), key=lambda t: t[2].total)
        if stops:
            s_x, s_n, _ = stops[0]
            for x, n, _ in cidades:
                if s_n + n <= limite and x.nome.split(" (")[0] != s_x.nome.split(" (")[0]:
                    saida.append(montar_cenario(base, [(s_x, s_n), (x, n)], preco, p, passeios))
    return saida


def tabela(cens: list[Cenario], p: Premissas, orcamento: float | None) -> pd.DataFrame:
    base_total = {c.base: c.total for c in cens if not c.paradas}
    linhas = []
    for i, c in enumerate(cens):
        a_mais = c.total - base_total.get(c.base, c.total)
        linhas.append({
            "id": i, "cenario": c.nome, "base": BASES[c.base].nome,
            "noites": (f"{c.noites_base} em {BASES[c.base].nome}"
                       + (f" + {c.noites_fora} fora" if c.paradas else "")),
            **{k: round(v) for k, v in c.custos.items()},
            "total": round(c.total), "por_pessoa": round(c.total / p.viajantes.total),
            "a_mais": round(a_mais),
            "novas_cidades": c.novas_cidades,
            "novos_paises": c.novos_paises,
            "custo_por_novidade": round(a_mais / c.novas_cidades) if c.novas_cidades else None,
            "cabe": (c.total <= orcamento) if orcamento else None,
        })
    df = pd.DataFrame(linhas)
    df.attrs["pessoas"] = p.viajantes.total
    return df


def recomendar(tab: pd.DataFrame, orcamento: float | None) -> tuple[int, str]:
    """Escolhe o cenário e explica o porquê (texto curto)."""
    pessoas = max(1, tab.attrs.get("pessoas", 1))

    def novidade(r) -> str:
        partes = []
        np_, nc = int(r["novos_paises"]), int(r["novas_cidades"])
        if np_:
            partes.append("1 país novo" if np_ == 1 else f"{np_} países novos")
        if nc:
            partes.append("1 cidade além da base" if nc == 1 else f"{nc} cidades além da base")
        return " e ".join(partes) or "só a base"

    if orcamento:
        cabem = tab[tab["total"] <= orcamento]
        if cabem.empty:
            m = tab.loc[tab["total"].idxmin()]
            return int(m["id"]), (
                f"Nenhum roteiro cabe em {_brl(orcamento)}. O mais barato é **{m['cenario']}** "
                f"({_brl(m['total'])}, faltam {_brl(m['total'] - orcamento)}). Reduza dias ou passeios, "
                f"ou procure outra data de passagem.")
        top = cabem.sort_values(["novos_paises", "novas_cidades", "custo_por_novidade", "total"],
                                ascending=[False, False, True, True], na_position="last").iloc[0]
        return int(top["id"]), (
            f"Dentro do orçamento, **{top['cenario']}** é o que mais acrescenta ({novidade(top)}): "
            f"{_brl(top['total'])} no total, {_brl(top['por_pessoa'])} por pessoa, "
            f"sobrando {_brl(orcamento - top['total'])}."
            + (f" São {_brl(top['a_mais'])} a mais que ficar só em {top['base']}." if top["a_mais"] else ""))
    extras = tab[tab["custo_por_novidade"].notna()]
    if extras.empty:
        m = tab.loc[tab["total"].idxmin()]
        return int(m["id"]), f"Roteiro mais barato: **{m['cenario']}** ({_brl(m['total'])})."
    # País novo conta como experiência a mais: R$ 6 mil por 1 cidade + 1 país rende o
    # mesmo que R$ 3 mil por uma cidade no mesmo país.
    peso = extras["a_mais"] / (extras["novas_cidades"] + extras["novos_paises"])
    pref = extras.assign(_peso=peso).sort_values(["_peso", "total"]).iloc[0]
    return int(pref["id"]), (
        f"Melhor custo-benefício: **{pref['cenario']}**. Por {_brl(pref['a_mais'])} a mais que ficar "
        f"só em {pref['base']} ({_brl(pref['a_mais'] / pessoas)} por pessoa), a família ganha "
        f"{novidade(pref)}. Total {_brl(pref['total'])}.")


def roteiro(c: Cenario, dias: int) -> list[tuple[str, str]]:
    """Esboço dia a dia: (dias, o que fazer)."""
    base = BASES[c.base].nome
    def faixa(ini: int, n: int) -> str:
        return f"Dias {ini}–{ini + n - 1}" if n > 1 else f"Dia {ini}"
    def lista(nomes: list[str]) -> str:
        nomes = [n for n in nomes if not n.startswith("Estacionamento")]
        return ", ".join(nomes) or "passeios livres"

    passos: list[tuple[str, str]] = [("Dia 1", "Voo do Brasil (noite a bordo)")]
    d = 2
    stop = next((x for x in c.paradas if x.cidade.tipo == "stopover"), None)
    outras = [x for x in c.paradas if x is not stop]
    if stop:
        passos.append((faixa(d, stop.noites), f"{stop.nome} (parada no caminho): {lista(stop.passeios)}"))
        d += stop.noites
        passos.append((f"Dia {d}", f"Voo {stop.nome} → {base}, no mesmo bilhete"))
    restante = dias - d  # noites na base + fora
    if outras:
        antes = max(min(4, (restante - sum(x.noites for x in outras)) // 2), 1)
        passos.append((faixa(d, antes), f"{base} (casa da família): chegada, descanso e primeiros passeios"))
        d += antes
        for x in outras:
            passos.append((f"Dia {d}", f"{x.modo.nome}: {base} → {x.nome}"))
            passos.append((faixa(d, x.noites), f"{x.nome} (hospedagem paga): {lista(x.passeios)}"))
            d += x.noites
            passos.append((f"Dia {d}", f"Volta para {base}"))
    passos.append((faixa(d, dias - d), f"{base} (casa da família): {lista(c.passeios)}"))
    passos.append((f"Dia {dias}", f"Voo de volta {base} → Brasil"))
    return passos
