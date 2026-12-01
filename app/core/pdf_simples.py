"""PDF simples, sem dependencia externa, para exportar metadados.

Gera um A4 com Helvetica, quebra de linha por largura aproximada e varias
paginas. So texto: nada de imagem, link ou HTML.

Papel e sempre claro: texto escuro sobre branco, com os tons do tema claro
lidos de `app.core.paleta` (a fonte unica de cor).
"""

from datetime import datetime, timezone

from app.core import paleta

LARGURA_PAGINA = 595  # A4 em pontos
ALTURA_PAGINA = 842
MARGEM = 48
LINHA = 14
MAX_CARACTERES = 92

# Cor de cada tipo de linha no tema claro (papel branco).
COR_DA_LINHA = {"titulo": "primary-soft", "subtitulo": "text-muted", "texto": "text"}
TAMANHO_DA_LINHA = {"titulo": 16, "subtitulo": 10, "texto": 10}


def _escapar(texto) -> str:
    return (
        str(texto or "")
        .replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _quebrar(texto):
    texto = " ".join(str(texto or "").split())
    if not texto:
        return [""]
    linhas = []
    atual = ""
    for palavra in texto.split(" "):
        candidato = f"{atual} {palavra}".strip()
        if len(candidato) <= MAX_CARACTERES:
            atual = candidato
        else:
            if atual:
                linhas.append(atual)
            atual = palavra[:MAX_CARACTERES]
    if atual:
        linhas.append(atual)
    return linhas


def _paginas(titulo, subtitulo, blocos):
    """Cada bloco vira uma lista de linhas; o titulo so aparece na primeira."""
    paginas = []
    conteudo = [
        ("titulo", titulo),
        ("subtitulo", subtitulo),
        ("subtitulo", ""),
    ]
    for bloco in blocos:
        for linha in _quebrar(bloco):
            conteudo.append(("texto", linha))
    limite = (ALTURA_PAGINA - 2 * MARGEM - 24) // LINHA
    for inicio in range(0, len(conteudo), limite):
        paginas.append(conteudo[inicio : inicio + limite])
    return paginas or [[]]


def _rg(token: str) -> str:
    """Cor de preenchimento do PDF, em 0..1 como o operador `rg` pede."""
    vermelho, verde, azul = paleta.rgb("claro", token)
    return f"{vermelho / 255:.3f} {verde / 255:.3f} {azul / 255:.3f} rg"


def _stream(pagina):
    partes = []
    altura = ALTURA_PAGINA - MARGEM
    for tipo, texto in pagina:
        partes.append(_rg(COR_DA_LINHA.get(tipo, "text")))
        partes.append("BT")
        partes.append(f"/F1 {TAMANHO_DA_LINHA.get(tipo, 10)} Tf")
        partes.append(f"{MARGEM} {altura} Td")
        partes.append(f"({_escapar(texto)}) Tj")
        partes.append("ET")
        altura -= LINHA
    return "\n".join(partes)


def gerar_pdf(titulo: str, subtitulo: str, blocos) -> bytes:
    paginas = _paginas(titulo, subtitulo, blocos)
    objetos = []
    total = len(paginas)
    # 1 catalogo, 2 pages, 3 fonte, depois pagina/conteudo por pagina.
    ids_paginas = []
    for indice in range(total):
        ids_paginas.append(4 + indice * 2)
    objetos.append("<< /Type /Catalog /Pages 2 0 R >>")
    objetos.append(
        "<< /Type /Pages /Kids [{}] /Count {} >>".format(
            " ".join(f"{ident} 0 R" for ident in ids_paginas), total
        )
    )
    objetos.append(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    for indice, pagina in enumerate(paginas):
        stream = _stream(pagina)
        objetos.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {} {}] "
            "/Resources << /Font << /F1 3 0 R >> >> /Contents {} 0 R >>".format(
                LARGURA_PAGINA, ALTURA_PAGINA, 5 + indice * 2
            )
        )
        objetos.append(
            f"<< /Length {len(stream.encode('cp1252', 'replace'))} >>\nstream\n{stream}\nendstream"
        )

    saida = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for numero, objeto in enumerate(objetos, start=1):
        offsets.append(len(saida))
        saida += f"{numero} 0 obj\n{objeto}\nendobj\n".encode("cp1252", "replace")
    inicio_xref = len(saida)
    saida += f"xref\n0 {len(objetos) + 1}\n".encode("ascii")
    saida += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        saida += f"{offset:010d} 00000 n \n".encode("ascii")
    saida += (
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{inicio_xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(saida)


def subtitulo_padrao() -> str:
    return (
        "Metadados exportados em "
        + datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        + ". Sem trechos, imagens ou links."
    )
