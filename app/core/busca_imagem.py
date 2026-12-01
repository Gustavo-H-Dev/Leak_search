"""Busca por imagem (Google Lens) a partir das fotos públicas do perfil.

O texto sozinho não prova que a página é dela: o título pode repetir o nome em
qualquer lugar. A imagem é o elo de prova que faltava — o Google Lens devolve
onde aquela foto já apareceu.

O app só usa miniaturas públicas das postagens do Instagram (as mesmas que a
busca do perfil já baixa para o banco). Um upload novo não é pedido: a criadora
não precisa enviar nada. Cada execução gasta no máximo `BUSCA_IMAGEM_LIMITE`
chamadas de Lens (padrão 2, 0 desliga) e uma falha da Lens nunca derruba a
busca por texto.
"""

import logging
import os

from app import db

logger = logging.getLogger(__name__)

MODELO = "L1"
LIMITE_PADRAO = 2


def limite_por_execucao() -> int:
    """Quantas chamadas de Lens uma execução pode gastar (0 desliga)."""
    try:
        return max(0, int(os.getenv("BUSCA_IMAGEM_LIMITE", str(LIMITE_PADRAO)).strip()))
    except (TypeError, ValueError):
        return LIMITE_PADRAO


def referencias(criadora_id: int, limite: int | None = None) -> list[str]:
    """Miniaturas públicas das postagens dela, mais recentes primeiro."""
    limite = limite_por_execucao() if limite is None else max(0, int(limite))
    if not limite:
        return []
    urls: list[str] = []
    for postagem in db.listar_postagens_instagram(criadora_id):
        miniatura = (postagem.get("miniatura") or "").strip()
        if miniatura.startswith("https://") and miniatura not in urls:
            urls.append(miniatura)
        if len(urls) >= limite:
            break
    return urls


def planos(criadora_id: int, limite: int | None = None) -> list[dict]:
    """Consultas de imagem no mesmo formato dos modelos de texto."""
    return [
        {
            "modelo": MODELO,
            "consulta": f"imagem: {url}",
            "parametros": {"engine": "google_lens"},
            "imagem_url": url,
        }
        for url in referencias(criadora_id, limite)
    ]
