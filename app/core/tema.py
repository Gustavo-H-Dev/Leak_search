"""Escolha de tema: claro, escuro ou automatico.

O tema resolvido vira o atributo `data-tema` no <html>, escrito pelo servidor
antes da primeira pintura — sem piscada e sem depender de JavaScript.

Ordem de precedencia:
1. preferencia salva na conta (banco);
2. cookie, para valer tambem em login e cadastro antes de autenticar;
3. claro, o padrao de quem nunca escolheu.

O CSS dos dois temas mora em app/static/css/tema.css.
"""

from __future__ import annotations

TEMAS = ("claro", "escuro", "auto")
PADRAO = "claro"
COOKIE = "tema"
COOKIE_MAX_AGE = 365 * 24 * 60 * 60

# Cor da barra do navegador por tema (o meta theme-color nao aceita var()).
COR_DO_TEMA = {"claro": "#fbf8f5", "escuro": "#111014"}
COR_DO_TEMA_AUTO = (
    ("(prefers-color-scheme: light)", "#fbf8f5"),
    ("(prefers-color-scheme: dark)", "#111014"),
)

ROTULOS = {
    "claro": "Claro",
    "escuro": "Escuro",
    "auto": "Automático",
}

# Icone da aba por tema, em arquivo: cada tema aponta para a sua versao do
# escudo (geradas por scripts/gerar_marca.py). No automatico vale um arquivo
# so, que troca de cor pela preferencia do sistema.
ARQUIVO_FAVICON = {
    "claro": "/static/img/escudo-claro.svg",
    "escuro": "/static/img/escudo-escuro.svg",
    "auto": "/static/img/favicon.svg",
}


def normalizar(valor) -> str | None:
    """Devolve um tema valido ou None quando o valor nao serve."""
    tema = str(valor or "").strip().lower()
    return tema if tema in TEMAS else None


def do_usuario(usuario) -> str | None:
    if not usuario:
        return None
    dados = dict(usuario)
    return normalizar(dados.get("tema"))


def do_cookie(request) -> str | None:
    try:
        return normalizar(request.cookies.get(COOKIE))
    except AttributeError:  # request sem cookies (uso em teste)
        return None


def resolver(usuario, request=None) -> str:
    """Tema efetivo da pagina: conta > cookie > padrao."""
    return do_usuario(usuario) or do_cookie(request) or PADRAO


def cor_do_tema(tema: str) -> str:
    return COR_DO_TEMA.get(normalizar(tema) or PADRAO, COR_DO_TEMA[PADRAO])


def arquivo_favicon(tema: str) -> str:
    return ARQUIVO_FAVICON.get(normalizar(tema) or PADRAO, ARQUIVO_FAVICON[PADRAO])


def aplicar_cookie(resposta, tema: str, secure: bool = False) -> None:
    """Grava a escolha no cookie para valer antes do login."""
    valor = normalizar(tema) or PADRAO
    resposta.set_cookie(
        COOKIE,
        valor,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
