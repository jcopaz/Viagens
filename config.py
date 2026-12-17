"""Configuração compartilhada: leitura de segredos e certificados do sistema.

Ordem de leitura das chaves: st.secrets -> variáveis de ambiente / .env.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"

load_dotenv(BASE_DIR / ".env")

# Redes corporativas com inspeção SSL: usa o repositório de certificados do SO
# quando o pacote opcional `truststore` estiver instalado (não é necessário na nuvem).
try:
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass


def get_secret(nome: str) -> str | None:
    """Retorna o segredo de st.secrets ou do ambiente; None se ausente/vazio."""
    try:
        import streamlit as st

        valor = st.secrets.get(nome)
        if valor:
            return str(valor).strip()
    except Exception:
        # Sem secrets.toml (ou fora do Streamlit): segue para o ambiente.
        pass
    valor = os.getenv(nome, "").strip()
    return valor or None
