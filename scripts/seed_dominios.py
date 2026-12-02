"""Aplica a lista inicial de dominios de vazamento (card K2).

Idempotente: se o dominio ja existe, NADA e alterado (status, tipo, foco,
uso_misto, observacao). No fim mostra o relatorio de criados, mantidos e dos
que ja existiam com outro status.

Uso:
    python scripts/seed_dominios.py

Nao acessa nenhum dominio. A verificacao opcional (K0) fica para depois.
"""

import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from app import db  # noqa: E402
from app.core import dominios_suspeitos  # noqa: E402


def executar() -> dict:
    db.iniciar_banco()
    return dominios_suspeitos.garantir_seed()


def imprimir(relatorio: dict) -> None:
    print("Seed de dominios concluido (nada foi acessado).")
    print(f"  criados:  {len(relatorio.get('criados') or [])}")
    for dominio in relatorio.get("criados") or []:
        print(f"    + {dominio}")
    print(f"  mantidos: {len(relatorio.get('mantidos') or [])}")
    conflitos = relatorio.get("conflitos") or []
    print(f"  já existiam com outro status: {len(conflitos)}")
    for item in conflitos:
        print(
            f"    = {item['dominio']}: no banco '{item['status_no_banco']}', "
            f"pedido '{item['status_pedido']}' (mantido como está)"
        )
    invalidos = relatorio.get("invalidos") or []
    if invalidos:
        print(f"  inválidos: {len(invalidos)}")


def main() -> int:
    imprimir(executar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
