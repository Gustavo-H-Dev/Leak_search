"""Dados publicos de um perfil, para a criadora confirmar que a conta e dela.

Cada plataforma tem uma fonte diferente:

- Instagram: SerpApi (a mesma consulta ja usada pelo app).
- TikTok: oEmbed publico do TikTok (sem chave).
- Bluesky: API publica do AT Protocol (sem chave).
- X, YouTube, Snapchat, Telegram, Linktree, Twitch e Kick: Open Graph da
  pagina publica do perfil.

Facebook, OnlyFans, Privacy, Fansly e Threads nao devolvem dados confiaveis
sem login/chave: a consulta devolve `consulta=False` e a tela mostra
plataforma, @ e link para a confirmacao manual. Falha de rede ou limite
tambem cai na confirmacao manual, para nao travar o cadastro.
"""

import html
import re
from urllib.parse import unquote, urlsplit

import httpx

from app.core import perfis_monitorados, serpapi

TIMEOUT = 12
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Titulos que a plataforma devolve quando nao entregou o perfil (login, marca).
_TITULOS_GENERICOS = {
    "",
    "facebook",
    "fansly",
    "fansly.com",
    "onlyfans",
    "privacy",
    "privacy.com.br",
    "threads",
    "x",
    "twitch",
}

# Plataformas cuja pagina publica do perfil traz Open Graph util.
_OPEN_GRAPH = {
    "x": "X",
    "youtube": "YouTube",
    "snapchat": "Snapchat",
    "telegram": "Telegram",
    "linktree": "Linktree",
    "twitch": "Twitch",
    "kick": "Kick",
}


# Links de outras contas que costumam aparecer na bio do perfil.
_LINKS_NA_BIO = {
    "instagram": re.compile(r"instagram\.com/([A-Za-z0-9._]+)", re.IGNORECASE),
    "tiktok": re.compile(r"tiktok\.com/@?([A-Za-z0-9._]+)", re.IGNORECASE),
    "x": re.compile(r"(?:twitter|x)\.com/([A-Za-z0-9_]+)", re.IGNORECASE),
    "privacy": re.compile(r"privacy\.com\.br/@?([A-Za-z0-9._-]+)", re.IGNORECASE),
    "fatalfans": re.compile(r"fatalfans\.com/(?:u/)?([A-Za-z0-9._-]+)", re.IGNORECASE),
    "onlyfans": re.compile(r"onlyfans\.com/([A-Za-z0-9._-]+)", re.IGNORECASE),
    "fansly": re.compile(r"fansly\.com/([A-Za-z0-9._-]+)", re.IGNORECASE),
    "linktree": re.compile(r"linktr\.ee/([A-Za-z0-9._-]+)", re.IGNORECASE),
}
_ARROBA_SOLTA = re.compile(r"@([A-Za-z0-9._]{2,30})")
_URL_NA_BIO = re.compile(
    r"https?://\S+|(?:www\.)?[a-z0-9-]+\.[a-z]{2,6}/\S*", re.IGNORECASE
)
_CAMINHOS_GENERICOS = {"p", "reel", "reels", "stories", "explore", "share", "i", "u"}


class PerfilNaoEncontrado(Exception):
    """A plataforma respondeu que o @ nao existe."""


class ConsultaIndisponivel(Exception):
    """Nao deu para consultar agora (rede, limite, chave ausente)."""


def _limpo(valor) -> str:
    return " ".join(html.unescape(str(valor or "")).split())


def _numero(valor) -> str:
    try:
        return f"{int(valor):,}".replace(",", ".")
    except (TypeError, ValueError):
        return _limpo(valor)


def _requisitar(url: str, parametros: dict | None = None) -> httpx.Response:
    """GET publico com prazo curto. Separado para os testes poderem simular."""
    try:
        return httpx.get(
            url,
            params=parametros,
            timeout=TIMEOUT,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "pt-BR,pt;q=0.9",
            },
        )
    except httpx.HTTPError as erro:
        raise ConsultaIndisponivel(
            "Não foi possível consultar o perfil agora."
        ) from erro


def _meta(texto: str, propriedade: str) -> str:
    """Conteudo de uma meta tag (property/name), com ou sem aspas."""
    for padrao in (
        rf'<meta[^>]*?(?:property|name)=["\']?{re.escape(propriedade)}["\']?'
        rf'[^>]*?content=["\']?([^"\'>]+)',
        rf'<meta[^>]*?content=["\']?([^"\'>]+)["\']?[^>]*?'
        rf'(?:property|name)=["\']?{re.escape(propriedade)}["\']?',
    ):
        achado = re.search(padrao, texto, re.IGNORECASE)
        if achado:
            return _limpo(achado.group(1))
    return ""


def _instagram(arroba: str, link: str) -> tuple[dict, str]:
    try:
        dados = serpapi.pesquisar("instagram_profile", profile_id=arroba)
    except serpapi.SemResultados as erro:
        raise PerfilNaoEncontrado(
            f"O Instagram não encontrou o perfil @{arroba}. Confira a grafia do arroba."
        ) from erro
    except serpapi.ErroSerpApi as erro:
        raise ConsultaIndisponivel(
            "O Instagram não pôde ser consultado agora."
        ) from erro
    perfil, _ = serpapi.normalizar_perfil_instagram(dados)
    if not perfil.get("username"):
        raise PerfilNaoEncontrado(
            f"O Instagram não encontrou o perfil @{arroba}. Confira a grafia do arroba."
        )
    return (
        {
            "nome": _limpo(perfil.get("nome")),
            "bio": _limpo(perfil.get("biografia")),
            "foto": str(perfil.get("foto_perfil") or ""),
            "seguidores": _numero(perfil.get("seguidores")),
            "seguindo": _numero(perfil.get("seguindo")),
            "verificado": bool(perfil.get("verificado")),
            "link": str(perfil.get("link") or link),
        },
        "SerpApi",
    )


def _tiktok(arroba: str, link: str) -> tuple[dict, str]:
    resposta = _requisitar("https://www.tiktok.com/oembed", {"url": link})
    if resposta.status_code in (400, 404):
        raise PerfilNaoEncontrado(
            f"O TikTok não encontrou o perfil @{arroba}. Confira a grafia do arroba."
        )
    if resposta.status_code != 200:
        raise ConsultaIndisponivel("O TikTok não pôde ser consultado agora.")
    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ConsultaIndisponivel("O TikTok respondeu em um formato inesperado.") from erro
    return (
        {
            "nome": _limpo(dados.get("author_name")),
            "foto": str(dados.get("thumbnail_url") or ""),
            "link": str(dados.get("author_url") or link),
        },
        "TikTok",
    )


def _bluesky(arroba: str, link: str) -> tuple[dict, str]:
    resposta = _requisitar(
        "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile",
        {"actor": arroba},
    )
    if resposta.status_code in (400, 404):
        raise PerfilNaoEncontrado(
            f"O Bluesky não encontrou o perfil @{arroba}. Confira a grafia do arroba."
        )
    if resposta.status_code != 200:
        raise ConsultaIndisponivel("O Bluesky não pôde ser consultado agora.")
    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ConsultaIndisponivel("O Bluesky respondeu em um formato inesperado.") from erro
    handle = _limpo(dados.get("handle"))
    return (
        {
            "nome": _limpo(dados.get("displayName")),
            "bio": _limpo(dados.get("description")),
            "foto": str(dados.get("avatar") or ""),
            "seguidores": _numero(dados.get("followersCount")),
            "link": f"https://bsky.app/profile/{handle}" if handle else link,
        },
        "Bluesky",
    )


def _open_graph(nome: str, arroba: str, link: str) -> tuple[dict, str]:
    resposta = _requisitar(link)
    if resposta.status_code in (404, 410):
        raise PerfilNaoEncontrado(
            f"{nome} não encontrou o perfil @{arroba}. Confira a grafia do arroba."
        )
    if resposta.status_code != 200:
        raise ConsultaIndisponivel(f"{nome} não pôde ser consultado agora.")

    titulo = _meta(resposta.text, "og:title")
    titulo_normalizado = titulo.strip(" .|-").lower()
    final = str(getattr(resposta, "url", "") or link)
    caminho = unquote(urlsplit(final).path).lower()
    if (
        not titulo
        or titulo_normalizado in _TITULOS_GENERICOS
        or titulo_normalizado == nome.lower()
        or arroba.lower() not in caminho
    ):
        # Login, marca ou pagina sem o perfil: confirma sem dados automaticos.
        raise ConsultaIndisponivel(
            f"{nome} não devolveu os dados públicos do @{arroba}."
        )

    return (
        {
            "nome": titulo,
            "bio": _meta(resposta.text, "og:description"),
            "foto": _meta(resposta.text, "og:image"),
            "link": final or link,
        },
        nome,
    )


def _sugestoes_da_bio(bio: str, plataforma: str, arroba: str) -> list[dict]:
    """Outras contas citadas na bio, para a criadora dizer sim ou não.

    Só entram plataformas que o cadastro conhece. A própria conta consultada
    fica de fora.
    """
    texto = _limpo(bio)
    if not texto:
        return []
    ja_tem = {(plataforma, arroba)}
    sugestoes: list[dict] = []

    def adicionar(chave: str, candidato: str) -> None:
        if chave not in perfis_monitorados.PLATAFORMAS:
            return
        try:
            limpo = perfis_monitorados.validar_arroba(chave, candidato)
        except ValueError:
            return
        if limpo in _CAMINHOS_GENERICOS or (chave, limpo) in ja_tem:
            return
        ja_tem.add((chave, limpo))
        sugestoes.append(
            {
                "plataforma": chave,
                "plataforma_nome": perfis_monitorados.PLATAFORMAS[chave],
                "arroba": limpo,
                "link": perfis_monitorados.url_do_perfil(chave, limpo),
            }
        )

    for chave, padrao in _LINKS_NA_BIO.items():
        for achado in padrao.findall(texto):
            adicionar(chave, achado)

    # @ sem link explícito: a praxe é ser o Instagram da pessoa.
    for achado in _ARROBA_SOLTA.findall(_URL_NA_BIO.sub(" ", texto)):
        adicionar("instagram", achado)
    return sugestoes[:6]


def consultar(plataforma: str, arroba: str) -> dict:
    """Perfil publico para a tela confirmar, ou os dados digitados em `manual`."""
    plataforma = (plataforma or "").strip().lower()
    arroba = perfis_monitorados.validar_arroba(plataforma, arroba)
    nome = perfis_monitorados.PLATAFORMAS[plataforma]
    link = perfis_monitorados.url_do_perfil(plataforma, arroba)
    perfil = {
        "plataforma": plataforma,
        "plataforma_nome": nome,
        "arroba": arroba,
        "link": link,
        "nome": "",
        "bio": "",
        "foto": "",
        "seguidores": "",
        "seguindo": "",
        "verificado": False,
        "consulta": False,
        "fonte": "",
        "aviso": "",
        "sugestoes": [],
    }

    try:
        if plataforma == "instagram":
            dados, fonte = _instagram(arroba, link)
        elif plataforma == "tiktok":
            dados, fonte = _tiktok(arroba, link)
        elif plataforma == "bluesky":
            dados, fonte = _bluesky(arroba, link)
        elif plataforma in _OPEN_GRAPH:
            dados, fonte = _open_graph(nome, arroba, link)
        else:
            perfil["aviso"] = (
                f"{nome} não oferece consulta pública automática. "
                "Confira o @ e o link antes de confirmar."
            )
            return perfil
    except ConsultaIndisponivel as erro:
        perfil["aviso"] = f"{erro} Confira o @ e o link antes de confirmar."
        return perfil

    for chave, valor in dados.items():
        if valor not in ("", None, False):
            perfil[chave] = valor
    perfil["consulta"] = True
    perfil["fonte"] = fonte
    if not perfil["link"]:
        perfil["link"] = link
    perfil["sugestoes"] = _sugestoes_da_bio(perfil.get("bio") or "", plataforma, arroba)
    return perfil
