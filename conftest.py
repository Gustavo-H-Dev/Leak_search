"""Configuracao somente da suite de testes.

A aplicacao em execucao normal exige PostgreSQL (DATABASE_URL). Os testes usam
um SQLite temporario por meio da flag APP_TESTES_SQLITE, para rodar sem banco
externo; nenhuma rota de producao liga essa flag.
"""

import os

os.environ["APP_TESTES_SQLITE"] = "1"
os.environ.pop("DATABASE_URL", None)

import pytest  # noqa: E402

from app import db  # noqa: E402


@pytest.fixture(autouse=True)
def banco_isolado(tmp_path, monkeypatch):
    """Cada teste usa o seu proprio SQLite, sem dados de testes anteriores."""
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "catalogo.db")
