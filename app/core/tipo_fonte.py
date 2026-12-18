"""Que tipo de fonte e um resultado de busca (card #33).

Nada aqui abre pagina, baixa midia ou faz requisicao: a decisao usa apenas a
URL, o titulo e o trecho que a busca ja trouxe, mais o tipo que o operador
cadastrou para o dominio.

Tipos:

- `site_vazamento`: pagina de site/agregador de vazamento;
- `hospedagem_arquivos`: servico de hospedagem de arquivos (mega, gofile...);
- `forum`: topico de forum, cujo conteudo costuma nao cair;
- `rede_social`: perfil, video ou post de rede social;
- `pagina_oficial`: pagina que a propria criadora cadastrou como dela;
- `outro`: dominio sem regra conhecida (a tela mostra como "Site").

Para rede social, o @ da URL e comparado com os perfis cadastrados e as
variacoes do nome da criadora:

- igual -> e dela, vira pagina oficial e sai da fila de vazamentos;
- parecido -> "perfil parecido", a criadora decide se e dela;
- sem relacao -> fica fora da fila de revisao.
"""

import os
import re
from urllib.parse import urlsplit

TIPOS_FONTE = (
    "site_vazamento",
    "hospedagem_arquivos",
    "forum",
    "rede_social",
    "pagina_oficial",
    "outro",
)
# O que a criadora revisa na lista "Para voce ver".
TIPOS_CONTEUDO = ("site_vazamento", "hospedagem_arquivos", "forum", "outro")

ROTULOS = {
    "site_vazamento": "Site",
    "hospedagem_arquivos": "Site de arquivos",
    "forum": "Fórum",
    "rede_social": "Rede social",
    "pagina_oficial": "Página sua",
    "outro": "Site",
}

PERGUNTAS = {
    "rede_social": "Este perfil é seu?",
    "forum": "Isto é seu conteúdo?",
    "site_vazamento": "Isto é seu conteúdo?",
    "hospedagem_arquivos": "Isto é seu conteúdo?",
    "outro": "Isto é seu conteúdo?",
}

# Dominios de rede social reconhecidos e o nome da plataforma.
REDES_SOCIAIS = {
    "tiktok.com": "tiktok",
    "instagram.com": "instagram",
    "x.com": "x",
    "twitter.com": "x",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "facebook.com": "facebook",
    "fb.com": "facebook",
    "reddit.com": "reddit",
    "threads.net": "threads",
    "threads.com": "threads",
    "snapchat.com": "snapchat",
    "twitch.tv": "twitch",
    "kick.com": "kick",
    "bsky.app": "bluesky",
    "linktr.ee": "linktree",
    "onlyfans.com": "onlyfans",
    "privacy.com.br": "privacy",
    "fansly.com": "fansly",
    "t.me": "telegram",
    "telegram.me": "telegram",
    "pinterest.com": "pinterest",
    "tumblr.com": "tumblr",
}
PLATAFORMAS = tuple(dict.fromkeys(REDES_SOCIAIS.values()))

# Tipo cadastrado em `dominio_suspeito` -> tipo da fonte.
TIPO_DOMINIO_PARA_FONTE = {
    "hospedagem_arquivos": "hospedagem_arquivos",
    "indice_albuns": "site_vazamento",
    "agregador_vazamento": "site_vazamento",
    "forum": "forum",
}

# Caminhos que caracterizam topico de forum.
PADROES_FORUM = (
    "/threads/",
    "/thread/",
    "/topic/",
    "/topics/",
    "/forum/",
    "/forums/",
    "viewtopic",
    "showthread",
    "/t/",
)

# Segmentos que nunca sao @ de perfil.
_SEGMENTOS_RESERVADOS = {
    "p",
    "reel",
    "reels",
    "explore",
    "explorar",
    "video",
    "videos",
    "watch",
    "shorts",
    "share",
    "stories",
    "story",
    "status",
    "home",
    "search",
    "buscar",
    "login",
    "signup",
    "about",
    "sobre",
    "help",
    "ajuda",
    "settings",
    "conta",
    "account",
    "user",
    "u",
    "c",
    "channel",
    "add",
    "profile",
    "perfil",
    "r",
    "wiki",
    "hashtag",
    "_",
}

_DISTANCIA_PADRAO = 2
_SO_ALFANUMERICO = re.compile(r"[^a-z0-9]+")


def _env_int(nome: str, padrao: int) -> int:
    try:
        return int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        return padrao


def distancia_maxima() -> int:
    """Limite de edicao para considerar um @ "parecido" (configuravel)."""
    return max(0, _env_int("TIPO_FONTE_DISTANCIA_MAXIMA", _DISTANCIA_PADRAO))


def normalizar_arroba(valor: str) -> str:
    return (valor or "").strip().lstrip("@").strip().lower()


def compacto(valor: str) -> str:
    """So letras e numeros, minusculo: compara @ sem pontos e sublinhados."""
    return _SO_ALFANUMERICO.sub("", (valor or "").lower())


def plataforma_de(host: str) -> tuple[str, str]:
    """(plataforma, dominio) da rede social, ou ("", "") se nao for uma."""
    host = (host or "").lower().removeprefix("www.")
    if not host:
        return "", ""
    for dominio, plataforma in REDES_SOCIAIS.items():
        if host == dominio or host.endswith("." + dominio):
            return plataforma, dominio
    return "", ""


def _segmentos(path: str) -> list[str]:
    return [parte for parte in (path or "").split("/") if parte]


def arroba_da_url(url: str, plataforma: str = "") -> str:
    """Extrai o @ de um perfil so pelo texto da URL (nada de requisicao)."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return ""
    host = (partes.hostname or "").lower().removeprefix("www.")
    plataforma = plataforma or plataforma_de(host)[0]
    segmentos = _segmentos(partes.path)

    def limpar(valor: str) -> str:
        valor = normalizar_arroba(valor)
        if not valor or valor in _SEGMENTOS_RESERVADOS:
            return ""
        return valor if re.fullmatch(r"[\w.-]+", valor) else ""

    if plataforma == "telegram":
        return limpar(segmentos[0]) if segmentos else ""
    if plataforma == "bluesky":
        if len(segmentos) >= 2 and segmentos[0] == "profile":
            return limpar(segmentos[1])
        return ""
    if plataforma == "snapchat":
        if len(segmentos) >= 2 and segmentos[0] in {"add", "t"}:
            return limpar(segmentos[1])
        return limpar(segmentos[0]) if segmentos else ""
    if plataforma == "youtube":
        if segmentos and segmentos[0].startswith("@"):
            return limpar(segmentos[0])
        if len(segmentos) >= 2 and segmentos[0] in {"c", "user", "channel"}:
            return limpar(segmentos[1])
        return ""
    if plataforma == "tiktok":
        if segmentos and segmentos[0].startswith("@"):
            return limpar(segmentos[0])
        return ""
    if plataforma in {"instagram", "threads"}:
        if segmentos:
            alvo = segmentos[0]
            if alvo.startswith("@"):
                alvo = alvo[1:]
            if alvo in _SEGMENTOS_RESERVADOS:
                return ""
            return limpar(alvo) if len(segmentos) == 1 else ""
        return ""
    if plataforma == "reddit":
        if len(segmentos) >= 2 and segmentos[0] in {"user", "u"}:
            return limpar(segmentos[1])
        return ""
    if plataforma == "facebook":
        if len(segmentos) == 1:
            return limpar(segmentos[0])
        if len(segmentos) >= 2 and segmentos[0] == "profile.php":
            return ""
        return ""
    if plataforma in {"x", "twitch", "kick", "onlyfans", "fansly", "linktree",
                      "pinterest", "tumblr"}:
        return limpar(segmentos[0]) if segmentos else ""
    return ""


def post_telegram(url: str) -> tuple[str, int]:
    """(canal, numero do post) de um link t.me/canal/123; vazio se nao for."""
    try:
        partes = urlsplit((url or "").strip())
    except ValueError:
        return "", 0
    host = (partes.hostname or "").lower().removeprefix("www.")
    if host not in {"t.me", "telegram.me", "telegram.dog"}:
        return "", 0
    segmentos = [parte for parte in (partes.path or "").split("/") if parte]
    if segmentos and segmentos[0].lower() == "s":
        segmentos = segmentos[1:]
    if not segmentos:
        return "", 0
    canal = segmentos[0].lstrip("@").lower()
    if canal in {"c", "joinchat", "+", "addstickers", "share"}:
        return "", 0
    if len(segmentos) >= 2 and segmentos[1].isdigit():
        return canal, int(segmentos[1])
    return "", 0


def tipo_pagina_da_url(url: str, plataforma: str = "") -> str:
    """`perfil`, `video` ou `outro`, so pelo caminho da URL."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return "outro"
    host = (partes.hostname or "").lower()
    plataforma = plataforma or plataforma_de(host)[0]
    segmentos = _segmentos(partes.path)
    if plataforma == "tiktok" and len(segmentos) >= 2 and segmentos[1] == "video":
        return "video"
    if plataforma == "youtube" and (
        "/watch" in partes.path or "/shorts/" in partes.path or host == "youtu.be"
    ):
        return "video"
    if plataforma == "instagram" and segmentos and segmentos[0] in {
        "p",
        "reel",
        "reels",
        "tv",
    }:
        return "video"
    if plataforma == "x" and "status" in segmentos:
        return "video"
    if plataforma == "facebook" and (
        "videos" in segmentos or "reel" in segmentos or "watch" in segmentos
    ):
        return "video"
    if plataforma == "reddit" and len(segmentos) >= 2 and segmentos[0] == "r":
        return "outro"
    if arroba_da_url(url, plataforma):
        return "perfil"
    return "outro"


def distancia_edicao(a: str, b: str) -> int:
    """Levenshtein classica, sobre o texto compacto."""
    a = compacto(a)
    b = compacto(b)
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    anterior = list(range(len(b) + 1))
    for i, caractere_a in enumerate(a, start=1):
        atual = [i]
        for j, caractere_b in enumerate(b, start=1):
            custo = 0 if caractere_a == caractere_b else 1
            atual.append(
                min(
                    anterior[j] + 1,
                    atual[j - 1] + 1,
                    anterior[j - 1] + custo,
                )
            )
        anterior = atual
    return anterior[-1]


def _arrobas_conhecidas(perfis=(), arrobas=()) -> set[str]:
    conhecidas = set()
    for arroba in arrobas or ():
        valor = compacto(normalizar_arroba(arroba))
        if valor:
            conhecidas.add(valor)
    for perfil in perfis or ():
        valor = perfil.get("arroba") if isinstance(perfil, dict) else perfil
        valor = compacto(normalizar_arroba(valor))
        if valor:
            conhecidas.add(valor)
    return conhecidas


def comparar_perfil(
    arroba: str,
    *,
    perfis=(),
    arrobas=(),
    variantes=(),
    nome_base: str = "",
) -> str:
    """`igual`, `parecido` ou `sem_relacao` entre o @ da URL e a criadora."""
    alvo = compacto(normalizar_arroba(arroba))
    if not alvo:
        return "sem_relacao"
    if alvo in _arrobas_conhecidas(perfis, arrobas):
        return "igual"

    base = compacto(nome_base)
    if base and len(base) >= 4 and base in alvo:
        return "parecido"

    limite = distancia_maxima()
    candidatos = {
        compacto(normalizar_arroba(valor)) for valor in arrobas or () if valor
    }
    for perfil in perfis or ():
        valor = perfil.get("arroba") if isinstance(perfil, dict) else perfil
        valor = compacto(normalizar_arroba(valor))
        if valor:
            candidatos.add(valor)
    for variante in variantes or ():
        valor = compacto(variante)
        if len(valor) >= 4:
            candidatos.add(valor)
    for candidato in candidatos:
        if candidato and distancia_edicao(alvo, candidato) <= limite:
            return "parecido"
    return "sem_relacao"


def pertence_ao_conteudo(tipo: str) -> bool:
    return (tipo or "") in TIPOS_CONTEUDO


def eh_rede_social(tipo: str) -> bool:
    return (tipo or "") == "rede_social"


def rotulo(tipo: str, relacao: str = "") -> str:
    """Etiqueta humana do cartao, sem jargao tecnico."""
    tipo = tipo or "outro"
    if tipo == "rede_social" and relacao == "parecido":
        return "Rede social · parece o seu perfil"
    if tipo == "rede_social" and relacao == "igual":
        return "Rede social · é o seu perfil"
    return ROTULOS.get(tipo, "Site")


def pergunta(tipo: str) -> str:
    return PERGUNTAS.get(tipo or "outro", "Isto é seu conteúdo?")


def classificar(
    url: str,
    *,
    tipos_dominio=None,
    uso_misto=(),
    perfis=(),
    arrobas=(),
    variantes=(),
    nome_base: str = "",
) -> dict:
    """Classifica um resultado usando apenas texto e o cadastro do operador.

    Precedencia (na ordem): tipo cadastrado do dominio, rede social conhecida,
    padrao de URL de forum. Dominio desconhecido fica em `outro`.
    """
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        host = ""
    tipos_dominio = tipos_dominio or {}
    tipo_cadastrado = ""
    if host:
        tipo_cadastrado = tipos_dominio.get(host, "")
        if not tipo_cadastrado:
            for dominio, tipo in tipos_dominio.items():
                if host.endswith("." + dominio):
                    tipo_cadastrado = tipo
                    break

    plataforma, _dominio = plataforma_de(host)
    arroba = ""
    tipo_pagina = "outro"
    relacao = ""
    tipo = TIPO_DOMINIO_PARA_FONTE.get(tipo_cadastrado, "")
    if tipo == "forum":
        return {
            "tipo_fonte": "forum",
            "plataforma": "",
            "perfil_arroba": "",
            "tipo_pagina": "topico",
            "relacao_perfil": "",
            "rotulo": rotulo("forum"),
            "pergunta": pergunta("forum"),
            "persistente_provavel": True,
        }
    if tipo == "hospedagem_arquivos":
        return {
            "tipo_fonte": "hospedagem_arquivos",
            "plataforma": "",
            "perfil_arroba": "",
            "tipo_pagina": "arquivo",
            "relacao_perfil": "",
            "rotulo": rotulo("hospedagem_arquivos"),
            "pergunta": pergunta("hospedagem_arquivos"),
            "persistente_provavel": False,
        }
    if tipo == "site_vazamento":
        return {
            "tipo_fonte": "site_vazamento",
            "plataforma": "",
            "perfil_arroba": "",
            "tipo_pagina": "pagina",
            "relacao_perfil": "",
            "rotulo": rotulo("site_vazamento"),
            "pergunta": pergunta("site_vazamento"),
            "persistente_provavel": False,
        }

    if plataforma == "telegram" and post_telegram(url)[0]:
        # Post de canal do Telegram e conteudo (nao perfil): vai para a mesma
        # fila de revisao dos outros sites, com prova de link, data e canal.
        return {
            "tipo_fonte": "site_vazamento",
            "plataforma": "telegram",
            "perfil_arroba": "",
            "tipo_pagina": "post",
            "relacao_perfil": "",
            "rotulo": "Telegram",
            "pergunta": "Isto é seu conteúdo?",
            "persistente_provavel": True,
        }
    if plataforma:
        arroba = arroba_da_url(url, plataforma)
        tipo_pagina = tipo_pagina_da_url(url, plataforma)
        if arroba:
            relacao = comparar_perfil(
                arroba,
                perfis=perfis,
                arrobas=arrobas,
                variantes=variantes,
                nome_base=nome_base,
            )
        else:
            relacao = "sem_relacao"
        return {
            "tipo_fonte": "rede_social",
            "plataforma": plataforma,
            "perfil_arroba": arroba,
            "tipo_pagina": tipo_pagina,
            "relacao_perfil": relacao,
            "rotulo": rotulo("rede_social", relacao),
            "pergunta": pergunta("rede_social"),
            "persistente_provavel": False,
        }

    caminho = ""
    try:
        caminho = (urlsplit(url).path or "").lower()
    except ValueError:
        caminho = ""
    if any(padrao in caminho for padrao in PADROES_FORUM):
        return {
            "tipo_fonte": "forum",
            "plataforma": "",
            "perfil_arroba": "",
            "tipo_pagina": "topico",
            "relacao_perfil": "",
            "rotulo": rotulo("forum"),
            "pergunta": pergunta("forum"),
            "persistente_provavel": True,
        }

    return {
        "tipo_fonte": "outro",
        "plataforma": "",
        "perfil_arroba": "",
        "tipo_pagina": "pagina",
        "relacao_perfil": "",
        "rotulo": rotulo("outro"),
        "pergunta": pergunta("outro"),
        "persistente_provavel": False,
    }
