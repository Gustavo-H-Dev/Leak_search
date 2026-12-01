"""Verifica que nenhuma cor foi escrita direto fora do arquivo de tokens.

Varre templates, CSS e JS atras de hex, rgb()/rgba()/hsl() e nomes de cor CSS.
Os unicos valores permitidos vivem em app/static/css/tema.css.

Excecoes justificadas (documentadas em EXCECOES):
- app/static/css/app.css: CSS gerado pelo Tailwind; so pode conter `#0000`
  (o `transparent` do proprio Tailwind).
- base.html: `<meta name="theme-color">` precisa de um valor literal porque meta
  tags nao aceitam var(); a fase do tema claro troca esse valor por tema.

Os SVGs da marca sao gerados por `scripts/gerar_marca.py`, que le os tokens:
eles sao artefatos e ficam em ARQUIVOS_GERADOS, conferidos pelo proprio script.

Uso: python -m scripts.verificar_cores [--listar]
Sai com codigo 1 quando encontra cor fora dos tokens.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
TOKENS = "app/static/css/tema.css"

PASTAS = ("app/templates", "app/static/css", "app/static/js", "app/static/img")
EXTENSOES = {".html", ".css", ".js", ".svg"}

# Gerados a partir de tema.css: a cor literal aqui e o resultado do token.
ARQUIVOS_GERADOS = {
    "app/static/img/escudo-claro.svg": "gerado por scripts/gerar_marca.py",
    "app/static/img/escudo-escuro.svg": "gerado por scripts/gerar_marca.py",
    "app/static/img/favicon.svg": "gerado por scripts/gerar_marca.py",
}

# Cor numerica: hex, rgb()/rgba()/hsl() com numeros (nao `rgb(var(--x) / 10%)`).
COR_SIMBOLICA = re.compile(
    r"#[0-9a-fA-F]{3,8}\b"
    r"|\b(?:rgb|rgba|hsl|hsla)\(\s*(?:[0-9.]+%?\s*[, ]\s*){2,}[^)]*\)"
)

# Nomes de cor CSS, so onde sao de fato valor (declaracao ou style inline).
DECLARACAO = re.compile(r"[-\w]+\s*:\s*[^;{}]+")
NOME_DE_COR = re.compile(
    r"\b(white|black|red|green|blue|gray|grey|pink|orange|yellow|purple|silver|"
    r"maroon|navy|teal|olive|lime|aqua|fuchsia|beige|ivory|khaki|coral|salmon|"
    r"gold|brown|tan|violet|indigo|cyan|magenta)\b",
    re.IGNORECASE,
)

EXCECOES = {
    # arquivo: (trecho permitido, motivo)
    "app/templates/base.html": (
        'content="#111014"',
        "meta theme-color nao aceita var(); trocado por tema na proxima parte",
    ),
    "app/static/css/app.css": (
        "#0000",
        "artefato gerado pelo Tailwind para `transparent`",
    ),
}


def _arquivos() -> list[Path]:
    achados: list[Path] = []
    for pasta in PASTAS:
        for arquivo in (RAIZ / pasta).rglob("*"):
            if arquivo.is_file() and arquivo.suffix in EXTENSOES:
                achados.append(arquivo)
    return sorted(achados)


def _violacoes(arquivo: Path) -> list[str]:
    relativo = arquivo.relative_to(RAIZ).as_posix()
    if relativo == TOKENS or relativo in ARQUIVOS_GERADOS:
        return []
    permitido, _ = EXCECOES.get(relativo, ("", ""))
    problemas: list[str] = []
    for numero, linha in enumerate(arquivo.read_text(encoding="utf-8").splitlines(), 1):
        if permitido:
            linha = linha.replace(permitido, "")
        for achado in COR_SIMBOLICA.findall(linha):
            problemas.append(f"{relativo}:{numero} cor literal {achado}")
        if arquivo.suffix == ".css" and relativo not in EXCECOES:
            # So o valor interessa: `white-space: pre-line` nao e cor.
            for trecho in DECLARACAO.findall(linha):
                valor = trecho.split(":", 1)[1] if ":" in trecho else ""
                if "url(" in valor or "content:" in trecho:
                    continue
                for nome in NOME_DE_COR.findall(valor):
                    problemas.append(f"{relativo}:{numero} nome de cor `{nome}`")
        elif 'style="' in linha:
            for trecho in re.findall(r'style="([^"]*)"', linha):
                for nome in NOME_DE_COR.findall(trecho):
                    problemas.append(f"{relativo}:{numero} nome de cor `{nome}`")
    return problemas


def main(argv: list[str] | None = None) -> int:
    argumentos = argv or sys.argv[1:]
    listar = "--listar" in argumentos
    problemas: list[str] = []
    for arquivo in _arquivos():
        problemas.extend(_violacoes(arquivo))
    if problemas:
        print(f"{len(problemas)} cor(es) fora do arquivo de tokens:")
        for problema in problemas:
            print(" -", problema)
        return 1
    total = len(_arquivos())
    print(f"OK: {total} arquivo(s) sem cor fora de {TOKENS}.")
    if listar:
        print("Excecoes permitidas:")
        for arquivo, (trecho, motivo) in EXCECOES.items():
            print(f" - {arquivo}: `{trecho}` — {motivo}")
        print("Arquivos gerados a partir dos tokens:")
        for arquivo, motivo in ARQUIVOS_GERADOS.items():
            print(f" - {arquivo}: {motivo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
