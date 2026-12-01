"""Confere o contraste dos pares de cores usados nos dois temas.

Le os tokens de app/static/css/tema.css e calcula a razao de contraste (WCAG)
para os pares que aparecem de fato na interface: texto sobre fundo e sobre
superficie, botoes, badges de status, links e foco.

Uso:
    python -m scripts.contraste            # os dois temas
    python -m scripts.contraste --tema claro

Sai com codigo 1 quando algum par fica abaixo do minimo.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO = RAIZ / "app/static/css/tema.css"

# (token de texto, token de fundo, minimo, descricao)
PARES = (
    ("text", "bg", 4.5, "texto sobre o fundo da pagina"),
    ("text", "surface", 4.5, "texto sobre cartao"),
    ("text", "surface-2", 4.5, "texto sobre destaque"),
    ("text", "surface-inset", 4.5, "texto sobre painel interno"),
    ("text-body", "surface", 4.5, "corpo de texto em tabela"),
    ("text-muted", "surface", 4.5, "texto secundario sobre cartao"),
    ("text-muted", "bg", 4.5, "texto secundario sobre o fundo"),
    ("text-muted-legado", "surface", 4.5, "texto secundario das telas antigas"),
    ("text-muted-legado", "bg", 4.5, "texto secundario antigo sobre o fundo"),
    ("primary-contrast", "primary", 4.5, "rotulo de botao primario"),
    ("primary-soft", "surface", 4.5, "link e destaque sobre cartao"),
    ("primary-soft", "bg", 4.5, "link e destaque sobre o fundo"),
    ("primary", "surface", 3.0, "indicador da marca sobre cartao"),
    ("success-text", "success-bg", 4.5, "texto de sucesso sobre o fundo de sucesso"),
    ("warning-text", "warning-bg", 4.5, "texto de aviso sobre o fundo de aviso"),
    ("danger-text", "danger-bg", 4.5, "texto de perigo sobre o fundo de perigo"),
    ("success", "surface", 4.5, "badge de sucesso"),
    ("warning", "surface", 4.5, "badge de aviso"),
    ("danger", "surface", 4.5, "badge de perigo"),
    ("focus-ring", "bg", 3.0, "contorno de foco sobre o fundo"),
    ("focus-ring", "surface", 3.0, "contorno de foco sobre cartao"),
    ("text-icon", "surface", 3.0, "icone sobre cartao"),
    ("text-icon", "bg", 3.0, "icone sobre o fundo"),
)

BLOCO = re.compile(r"([^{}]+)\{([^{}]*)\}", re.S)
TOKEN = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", re.I)
HEX = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$", re.I)
RGB = re.compile(r"^rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)")


def _hex_para_rgb(valor: str) -> tuple[int, int, int] | None:
    achado = HEX.match(valor.strip())
    if not achado:
        return None
    bruto = achado.group(1)
    if len(bruto) == 3:
        bruto = "".join(c * 2 for c in bruto)
    return tuple(int(bruto[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def paletas() -> dict[str, dict[str, str]]:
    texto = ARQUIVO.read_text(encoding="utf-8")
    texto = re.sub(r"/\*.*?\*/", "", texto, flags=re.S)
    temas: dict[str, dict[str, str]] = {}
    for seletor, corpo in BLOCO.findall(texto):
        seletor = " ".join(seletor.split())
        if seletor == ":root":
            nome = "claro"
        elif '[data-tema="escuro"]' in seletor:
            nome = "escuro"
        else:
            continue
        tema = {}
        for chave, valor in TOKEN.findall(corpo):
            tema[chave.lstrip("-")] = valor.strip()
        temas[nome] = tema
    return temas


def _resolver(tema: dict[str, str], nome: str, profundidade=0) -> tuple[int, int, int] | None:
    if profundidade > 5 or nome not in tema:
        return None
    valor = tema[nome].strip()
    referencia = re.match(r"^var\(--([a-z0-9-]+)\)$", valor, re.I)
    if referencia:
        return _resolver(tema, referencia.group(1), profundidade + 1)
    cor = _hex_para_rgb(valor)
    if cor:
        return cor
    achado = RGB.match(valor)
    if achado:
        return tuple(int(achado.group(i)) for i in (1, 2, 3))  # type: ignore[return-value]
    return None


def luminancia(cor: tuple[int, int, int]) -> float:
    canais = []
    for valor in cor:
        proporcao = valor / 255
        canais.append(
            proporcao / 12.92 if proporcao <= 0.03928 else ((proporcao + 0.055) / 1.055) ** 2.4
        )
    r, g, b = canais
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = luminancia(a), luminancia(b)
    claro, escuro = max(la, lb), min(la, lb)
    return (claro + 0.05) / (escuro + 0.05)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tema", choices=("claro", "escuro"), default=None)
    args = parser.parse_args(argv)

    temas = paletas()
    falhas = 0
    for nome in ("claro", "escuro"):
        if args.tema and args.tema != nome:
            continue
        tema = temas.get(nome, {})
        print(f"\n== Tema {nome} ==")
        for token_texto, token_fundo, minimo, descricao in PARES:
            cor_texto = _resolver(tema, token_texto)
            cor_fundo = _resolver(tema, token_fundo)
            if cor_texto is None or cor_fundo is None:
                print(f"  !! {token_texto} / {token_fundo}: token nao encontrado")
                falhas += 1
                continue
            razao = contraste(cor_texto, cor_fundo)
            ok = razao >= minimo
            if not ok:
                falhas += 1
            marca = "ok  " if ok else "FALHA"
            print(
                f"  {marca} {razao:5.2f}:1 (min {minimo})  {token_texto} sobre "
                f"{token_fundo} — {descricao}"
            )

    print()
    if falhas:
        print(f"{falhas} par(es) abaixo do minimo.")
        return 1
    print("Todos os pares passam no minimo configurado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
