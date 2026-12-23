"""Versao do esquema do banco e migracoes novas.

O esquema continua nascendo no boot (``app/db.py``) com comandos idempotentes.
Esta camada registra a versao aplicada na tabela ``schema_versao`` e roda, em
ordem, as mudancas novas. Para mudar o esquema depois desta versao, acrescente
uma entrada em ``MIGRACOES`` com a proxima versao; nunca renumere uma versao
que ja foi publicada.
"""

from __future__ import annotations

import logging

from app import db

logger = logging.getLogger(__name__)

# Versao 1 = esquema que ja existia (criado/atualizado de forma idempotente
# no boot). As proximas mudancas entram aqui como (versao, descricao, funcao).
VERSAO_BASE = 1
MIGRACOES: list[tuple[int, str, object]] = []


def _garantir_tabela(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_versao (
            versao INTEGER PRIMARY KEY,
            descricao TEXT NOT NULL DEFAULT '',
            aplicada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def versao_atual() -> int:
    """Maior versao registrada; 0 quando o banco ainda nao tem a tabela."""
    try:
        with db.conexao() as conn:
            linha = conn.execute(
                "SELECT MAX(versao) AS versao FROM schema_versao"
            ).fetchone()
    except Exception:
        return 0
    return int((linha["versao"] if linha else 0) or 0)


def _registrar(versao: int, descricao: str) -> None:
    with db.conexao() as conn:
        _garantir_tabela(conn)
        existe = conn.execute(
            "SELECT 1 FROM schema_versao WHERE versao = ?", (int(versao),)
        ).fetchone()
        if existe is None:
            conn.execute(
                "INSERT INTO schema_versao (versao, descricao) VALUES (?, ?)",
                (int(versao), descricao),
            )


def aplicar() -> int:
    """Registra a versao base e aplica as migracoes pendentes, em ordem."""
    atual = versao_atual()
    if atual < VERSAO_BASE:
        _registrar(VERSAO_BASE, "esquema inicial")
        atual = VERSAO_BASE
    for versao, descricao, funcao in sorted(MIGRACOES, key=lambda item: item[0]):
        if versao <= atual:
            continue
        if versao != atual + 1:
            raise RuntimeError(
                f"Versao de esquema fora de ordem: {versao} (atual {atual})."
            )
        logger.info("Aplicando migracao de esquema %s: %s", versao, descricao)
        funcao()
        _registrar(versao, descricao)
        atual = versao
    return atual
