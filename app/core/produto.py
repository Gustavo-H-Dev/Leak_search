"""Nome do produto: um valor de configuracao, nunca escrito no codigo.

O nome aparece no <title>, no cabecalho, nos avisos de saida e nas telas. Quem
instala o produto troca `APP_NOME` sem tocar em template; sem a variavel, vale
o rotulo neutro abaixo.
"""

from __future__ import annotations

import os

VARIAVEL = "APP_NOME"
PADRAO = "Monitoramento"


def nome() -> str:
    return os.getenv(VARIAVEL, "").strip() or PADRAO
