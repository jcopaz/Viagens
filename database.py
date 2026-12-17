"""Persistência híbrida do histórico de tarifas.

- Com SUPABASE_URL e SUPABASE_KEY configuradas: grava e lê do Supabase.
- Sem elas (ou se o cliente falhar ao iniciar): SQLite local em data/voos.db.

Cada busca é gravada como um lote com o mesmo `created_at`, o que permite
comparar a busca atual com a anterior (variação percentual).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from functools import lru_cache

import pandas as pd

from config import DATA_DIR, get_secret

TABELA = "historico_voos"
SQLITE_PATH = DATA_DIR / "voos.db"

COLUNAS = [
    "created_at", "origem", "destino", "data_ida", "data_volta", "adultos",
    "criancas", "companhia", "paradas", "duracao", "preco_brl", "url_referencia",
]

_SQLITE_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABELA} (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    origem         TEXT NOT NULL,
    destino        TEXT NOT NULL,
    data_ida       TEXT NOT NULL,
    data_volta     TEXT,
    adultos        INTEGER NOT NULL DEFAULT 1,
    criancas       INTEGER NOT NULL DEFAULT 0,
    companhia      TEXT,
    paradas        INTEGER,
    duracao        TEXT,
    preco_brl      REAL NOT NULL,
    url_referencia TEXT
);
CREATE INDEX IF NOT EXISTS idx_historico_rota_data
    ON {TABELA} (origem, destino, created_at);
"""


# ---------------------------------------------------------------- backend
@lru_cache(maxsize=1)
def _supabase_client():
    url, key = get_secret("SUPABASE_URL"), get_secret("SUPABASE_KEY")
    if not (url and key):
        return None
    try:
        from supabase import create_client

        return create_client(url, key)
    except Exception:
        return None


def backend_ativo() -> str:
    """'supabase' ou 'sqlite'."""
    return "supabase" if _supabase_client() is not None else "sqlite"


def _sqlite_conn() -> sqlite3.Connection:
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(SQLITE_PATH)
    conn.executescript(_SQLITE_DDL)
    return conn


# ---------------------------------------------------------------- escrita
def salvar_lote(voos: pd.DataFrame, *, origem: str, destino: str, data_ida: str,
                data_volta: str | None, adultos: int, criancas: int) -> int:
    """Grava os voos de uma busca como um lote. Retorna o nº de linhas gravadas.

    Se o DataFrame tiver as colunas data_ida/data_volta (varredura de datas),
    o valor de cada linha prevalece sobre o argumento.
    """
    if voos is None or voos.empty:
        return 0

    def _texto(valor, padrao):
        return padrao if valor is None or pd.isna(valor) or valor == "" else str(valor)

    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    registros = [
        {
            "created_at": agora,
            "origem": origem,
            "destino": destino,
            "data_ida": _texto(v.get("data_ida"), data_ida),
            "data_volta": _texto(v.get("data_volta"), data_volta),
            "adultos": int(adultos),
            "criancas": int(criancas),
            "companhia": str(v.get("companhia") or ""),
            "paradas": int(v["paradas"]) if pd.notna(v.get("paradas")) else None,
            "duracao": str(v.get("duracao") or ""),
            "preco_brl": round(float(v["preco_brl"]), 2),
            "url_referencia": str(v.get("url_referencia") or ""),
        }
        for v in voos.to_dict("records")
        if pd.notna(v.get("preco_brl")) and float(v["preco_brl"]) > 0
    ]
    if not registros:
        return 0

    cliente = _supabase_client()
    if cliente is not None:
        cliente.table(TABELA).insert(registros).execute()
    else:
        with _sqlite_conn() as conn:
            conn.executemany(
                f"INSERT INTO {TABELA} ({', '.join(COLUNAS)}) "
                f"VALUES ({', '.join(':' + c for c in COLUNAS)})",
                registros,
            )
    return len(registros)


# ---------------------------------------------------------------- leitura
def historico_rota(origem: str, destino: str, limite: int = 5000) -> pd.DataFrame:
    """Todas as tarifas gravadas da rota, em ordem cronológica."""
    cliente = _supabase_client()
    if cliente is not None:
        resp = (
            cliente.table(TABELA).select("*")
            .eq("origem", origem).eq("destino", destino)
            .order("created_at", desc=True).limit(limite).execute()
        )
        df = pd.DataFrame(resp.data or [])
    else:
        with _sqlite_conn() as conn:
            df = pd.read_sql_query(
                f"SELECT * FROM {TABELA} WHERE origem = ? AND destino = ? "
                f"ORDER BY created_at DESC LIMIT ?",
                conn, params=(origem, destino, limite),
            )

    if df.empty:
        return pd.DataFrame(columns=["id", *COLUNAS])
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True, format="ISO8601")
    df["preco_brl"] = pd.to_numeric(df["preco_brl"], errors="coerce")
    return df.sort_values("created_at").reset_index(drop=True)


def resumo_por_busca(hist: pd.DataFrame) -> pd.DataFrame:
    """Menor e média de preço por busca (lote), em ordem cronológica."""
    if hist.empty:
        return pd.DataFrame(columns=["created_at", "menor_preco", "preco_medio", "ofertas"])
    return (
        hist.groupby("created_at", as_index=False)
        .agg(menor_preco=("preco_brl", "min"), preco_medio=("preco_brl", "mean"),
             ofertas=("preco_brl", "size"))
        .sort_values("created_at")
        .reset_index(drop=True)
    )


def menor_preco_historico(hist: pd.DataFrame) -> float | None:
    return float(hist["preco_brl"].min()) if not hist.empty else None


def media_rota(hist: pd.DataFrame) -> float | None:
    """Média dos menores preços de cada busca (não pondera buscas com mais ofertas)."""
    buscas = resumo_por_busca(hist)
    return float(buscas["menor_preco"].mean()) if not buscas.empty else None


def variacao_ultima_busca(hist: pd.DataFrame) -> float | None:
    """Variação % do menor preço da busca mais recente vs. a busca anterior."""
    buscas = resumo_por_busca(hist)
    if len(buscas) < 2:
        return None
    atual, anterior = buscas["menor_preco"].iloc[-1], buscas["menor_preco"].iloc[-2]
    return float((atual - anterior) / anterior * 100) if anterior else None
