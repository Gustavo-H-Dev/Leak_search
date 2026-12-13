"""Logo do site de origem de cada resultado.

O card da revisão mostra o logo de quem publicou o resultado, para o olho
separar um site do outro sem ler o domínio. O ícone vem do serviço público de
ícones do Google, buscado pelo servidor: o navegador de quem revisa não fala
com o Google nem com o site vazado, e nenhum conteúdo do site é acessado.

O que fica guardado é só o ícone pequeno, em memória, por domínio. Nada vai
para o disco e nada é gravado no banco.
"""

from __future__ import annotations

import re
import threading
import time

import httpx

_URL = "https://www.google.com/s2/favicons"
_PADRAO_DOMINIO = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_TIPOS = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/x-icon",
    "image/vnd.microsoft.icon",
}
_TAMANHO_MAX = 96 * 1024
_VALIDADE = 24 * 60 * 60
_VALIDADE_VAZIO = 6 * 60 * 60
_MAXIMO_ENTRADAS = 500

_cache: dict[str, tuple[float, tuple[bytes, str] | None]] = {}
_trava = threading.Lock()


def normalizar(dominio: str) -> str:
    """Devolve o domínio em minúsculas, sem esquema, caminho ou ``www.``."""
    nome = str(dominio or "").strip().lower()
    if "://" in nome:
        nome = nome.split("://", 1)[1]
    nome = nome.split("/", 1)[0].split("?", 1)[0].split("@", 1)[-1]
    nome = nome.split(":", 1)[0].rstrip(".")
    if nome.startswith("www."):
        nome = nome[4:]
    if not nome or len(nome) > 253 or not _PADRAO_DOMINIO.match(nome):
        return ""
    return nome


def _tipo_por_conteudo(conteudo: bytes) -> str:
    if conteudo.startswith(b"\x89PNG"):
        return "image/png"
    if conteudo.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if conteudo.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if conteudo.startswith(b"RIFF") and conteudo[8:12] == b"WEBP":
        return "image/webp"
    if conteudo.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    return ""


def _baixar(dominio: str) -> tuple[bytes, str] | None:
    """Busca o ícone do domínio. Só aceita imagem de verdade e tamanho pequeno."""
    try:
        with httpx.Client(timeout=4.0, follow_redirects=True) as cliente:
            resposta = cliente.get(_URL, params={"domain": dominio, "sz": "64"})
    except httpx.HTTPError:
        return None
    if resposta.status_code != 200:
        return None
    conteudo = resposta.content
    if not conteudo or len(conteudo) > _TAMANHO_MAX:
        return None
    tipo = _tipo_por_conteudo(conteudo)
    if not tipo:
        return None
    declarado = (
        (resposta.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    )
    return conteudo, declarado if declarado in _TIPOS else tipo


def obter(dominio: str) -> tuple[bytes, str] | None:
    """Devolve ``(conteudo, tipo)`` do logo, ou ``None`` quando não há logo."""
    nome = normalizar(dominio)
    if not nome:
        return None
    agora = time.time()
    with _trava:
        item = _cache.get(nome)
        if item and item[0] > agora:
            return item[1]
    logo = _baixar(nome)
    with _trava:
        if len(_cache) >= _MAXIMO_ENTRADAS:
            _cache.clear()
        _cache[nome] = (agora + (_VALIDADE if logo else _VALIDADE_VAZIO), logo)
    return logo


def limpar_cache() -> None:
    with _trava:
        _cache.clear()
