"""Gera o favicon e as duas versoes do escudo a partir dos tokens.

Os SVGs de `app/static/img` sao artefatos: o desenho mora aqui e a cor mora em
`app/static/css/tema.css`, lida por `app.core.paleta`. Depois de mudar um tom,
rode:

    python -m scripts.gerar_marca

- `escudo-claro.svg` — a marca no tema claro;
- `escudo-escuro.svg` — a marca no tema escuro;
- `favicon.svg` — um so arquivo, que troca de cor com `prefers-color-scheme`
  (usado quando o tema e automatico).
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.core import paleta

DESTINO = Path(__file__).resolve().parent.parent / "app" / "static" / "img"
NOME = "Escudo do produto"

# Mesmo desenho do icone "escudo" do produto: forma em viewBox 24x24.
ESCUDO = "M12 3l7 3v5.5c0 4.3-2.9 7.8-7 9.5-4.1-1.7-7-5.2-7-9.5V6z"
CONFIRMA = "M9.5 12l1.8 1.8 3.4-3.6"


def _svg(tema: str) -> str:
    fundo = paleta.cor(tema, "primary")
    marca = paleta.cor(tema, "primary-contrast")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        'width="24" height="24" role="img">\n'
        f"  <title>{NOME}</title>\n"
        f'  <path d="{ESCUDO}" fill="{fundo}"/>\n'
        f'  <path d="{CONFIRMA}" fill="none" stroke="{marca}" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round"/>\n'
        "</svg>\n"
    )


def _favicon() -> str:
    claro, escuro = paleta.cor("claro", "primary"), paleta.cor("escuro", "primary")
    marca_claro = paleta.cor("claro", "primary-contrast")
    marca_escuro = paleta.cor("escuro", "primary-contrast")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        'width="24" height="24" role="img">\n'
        f"  <title>{NOME}</title>\n"
        "  <style>\n"
        f"    .escudo {{ fill: {claro}; }}\n"
        f"    .confirma {{ stroke: {marca_claro}; }}\n"
        "    @media (prefers-color-scheme: dark) {\n"
        f"      .escudo {{ fill: {escuro}; }}\n"
        f"      .confirma {{ stroke: {marca_escuro}; }}\n"
        "    }\n"
        "  </style>\n"
        f'  <path class="escudo" d="{ESCUDO}"/>\n'
        f'  <path class="confirma" d="{CONFIRMA}" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round"/>\n'
        "</svg>\n"
    )


def main(argv: list[str] | None = None) -> int:
    DESTINO.mkdir(parents=True, exist_ok=True)
    arquivos = {
        "escudo-claro.svg": _svg("claro"),
        "escudo-escuro.svg": _svg("escuro"),
        "favicon.svg": _favicon(),
    }
    for nome, conteudo in arquivos.items():
        caminho = DESTINO / nome
        caminho.write_text(conteudo, encoding="utf-8")
        print(f"gerado {caminho.relative_to(DESTINO.parent.parent.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
