"""Cor literal a partir da fonte unica de cor.

`var()` so existe no CSS do produto. E-mail e PDF precisam de valor literal, e
repetir hex nesses arquivos seria uma segunda fonte de cor: este modulo le
`app/static/css/tema.css` e resolve os tokens em RGB.

    paleta.cor("claro", "text")          -> "#1e2a47"
    paleta.rgb("claro", "text")          -> (30, 42, 71)
    paleta.rgba("claro", "primary", 0.1) -> "rgba(194, 37, 92, 0.1)"

E-mail e PDF saem sempre no tema claro (papel branco, tinta escura); o tema
escuro serve para a marca em arquivo, gerada por `scripts/gerar_marca.py`.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent.parent / "static" / "css" / "tema.css"
TEMAS = ("claro", "escuro")

_BLOCO = re.compile(r"([^{}]+)\{([^{}]*)\}", re.S)
_TOKEN = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", re.I)
_HEX = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$", re.I)
_TRIPLA = re.compile(r"^(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})$")
_VAR = re.compile(r"^var\(--([a-z0-9-]+)\)$", re.I)
_RGB_VAR = re.compile(r"^rgba?\(\s*var\(--([a-z0-9-]+)\)", re.I)


def normalizar(tema) -> str:
    nome = str(tema or "").strip().lower()
    if nome not in TEMAS:
        raise ValueError(f"tema desconhecido: {tema!r} (use {', '.join(TEMAS)})")
    return nome


@lru_cache(maxsize=1)
def _paletas() -> dict[str, dict[str, str]]:
    """Tokens por tema, na ordem do arquivo (o primeiro bloco de cada tema vence)."""
    texto = re.sub(r"/\*.*?\*/", "", ARQUIVO.read_text(encoding="utf-8"), flags=re.S)
    paletas: dict[str, dict[str, str]] = {}
    for seletor, corpo in _BLOCO.findall(texto):
        seletor = " ".join(seletor.split())
        if seletor == ":root":
            nome = "claro"
        elif '[data-tema="escuro"]' in seletor:
            nome = "escuro"
        else:
            continue
        if nome in paletas:  # o bloco de impressao tambem usa :root
            continue
        paletas[nome] = {
            chave.lstrip("-"): valor.strip() for chave, valor in _TOKEN.findall(corpo)
        }
    faltando = [tema for tema in TEMAS if tema not in paletas]
    if faltando:
        raise RuntimeError(f"tema.css sem os temas: {', '.join(faltando)}")
    return paletas


def tokens(tema: str) -> dict[str, str]:
    return dict(_paletas()[normalizar(tema)])


def bruto(tema: str, nome: str) -> str:
    """Valor do token exatamente como esta em tema.css."""
    chave = nome.lstrip("-")
    try:
        return _paletas()[normalizar(tema)][chave]
    except KeyError:
        raise KeyError(f"token --{chave} ausente no tema {tema}") from None


def rgb(tema: str, nome: str, profundidade: int = 0) -> tuple[int, int, int]:
    """Token em (r, g, b), seguindo `var()` e a tripla de um `--x-rgb`."""
    valor = bruto(tema, nome).strip()
    achado = _HEX.match(valor)
    if achado:
        bruto_hex = achado.group(1)
        if len(bruto_hex) == 3:
            bruto_hex = "".join(canal * 2 for canal in bruto_hex)
        return tuple(int(bruto_hex[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    achado = _TRIPLA.match(valor)
    if achado:
        return tuple(int(achado.group(i)) for i in (1, 2, 3))  # type: ignore[return-value]
    if profundidade < 5:
        achado = _VAR.match(valor)
        if achado:
            return rgb(tema, achado.group(1), profundidade + 1)
        achado = _RGB_VAR.match(valor)
        if achado:
            return rgb(tema, f"{achado.group(1)}-rgb", profundidade + 1)
    raise ValueError(f"token --{nome} do tema {tema} nao resolve em cor: {valor!r}")


def cor(tema: str, nome: str) -> str:
    """Token em `#rrggbb`, para onde CSS nao chega (e-mail, PDF, SVG)."""
    return "#{:02x}{:02x}{:02x}".format(*rgb(tema, nome))


def rgba(tema: str, nome: str, alfa: float) -> str:
    """Token com transparencia, para e-mail e SVG."""
    return "rgba({}, {}, {}, {:g})".format(*rgb(tema, nome), alfa)
