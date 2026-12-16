"""Dados públicos de um perfil, para a criadora confirmar que a conta é dela.

A consulta segue a ordem configurada por plataforma em
`app.core.plataformas_perfil`:

- serpapi_instagram: a mesma consulta já usada para o Instagram;
- oembed: oEmbed público do TikTok;
- api_bluesky: API pública do Bluesky;
- coletor: leitura da página pública do perfil pelo coletor seguro (K0),
  sem contornar login, paywall ou captcha;
- serpapi_site: busca do perfil no Google e leitura de título, trecho e link.

O resultado é um estado: encontrado | varios_candidatos | nao_encontrado |
bloqueado | erro. A criadora só vê o que importa; o motivo técnico fica no
registro para o operador. O avatar é sempre servido pelo próprio site, nunca
incorporado direto do site de terceiros.
"""

import base64
import binascii
import html
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

import httpx

from app import db
from app.core import coletor, plataformas_perfil, serpapi

logger = logging.getLogger(__name__)

TIMEOUT = 12
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CHAVE_CACHE = "perfil_publico_cache"
CACHE_HORAS_PADRAO = 24
# Versão do que vai guardado no cache. A 2 é a primeira que já nasce com a
# prévia da página (avatar), então entrada antiga sem foto é descartada.
CACHE_VERSAO = 2
TENTATIVAS_DIA_PADRAO = 20

TEXTOS = {
    "nao_encontrado": "Não encontramos esse perfil no {plataforma}. Confira a grafia do @.",
    "bloqueado": (
        "{plataforma} pediu verificação ou login, então não conseguimos mostrar "
        "o perfil. Confira o link antes de confirmar."
    ),
    "erro": (
        "Não conseguimos mostrar o perfil agora. Confira o @ e o link antes "
        "de confirmar."
    ),
    "varios": (
        "Encontramos mais de uma conta parecida. Escolha a que é sua "
        "ou confira o @."
    ),
    "manual": (
        "{plataforma} não permite conferir o perfil automaticamente. "
        "Confira o @ e o link antes de confirmar."
    ),
    "limite": (
        "Você já consultou vários perfis hoje. Tente de novo mais tarde "
        "ou confirme o perfil conferindo o link."
    ),
}

# Títulos que a plataforma devolve quando não entregou o perfil (login, marca).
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
    "tiktok",
    "instagram",
}

# Títulos de página de erro no lugar do perfil (conta que não existe ou
# página fora do ar). Sem isso, "Profile isn't available • Instagram" virava
# uma conta encontrada no passo 1.
_TITULOS_SEM_PERFIL = (
    "isn't available",
    "is not available",
    "no longer available",
    "not found",
    "página não encontrada",
    "página não existe",
    "página indisponível",
    "perfil não encontrado",
    "conta não encontrada",
    "conteúdo não disponível",
    "não está disponível",
    "doesn't exist",
    "does not exist",
    "account suspended",
    "couldn't find",
)

# Marcas fortes de página de erro no corpo da página (não só no título).
_MARCAS_ERRO_DA_PAGINA = (
    "couldn't find this account",
    "couldn't find this user",
    "profile isn't available",
    "this page isn't available",
    "page not found",
    "account suspended",
)

# Títulos e trechos de página de bloqueio (WAF, acesso negado). A Privacy
# devolve "Acesso Bloqueado — Privacy" no lugar do perfil quando o @ não existe
# ou quando o site barra a leitura; isso não prova que a conta é da criadora.
_TITULOS_BLOQUEADOS = (
    "acesso bloqueado",
    "acesso negado",
    "acesso restrito",
    "access denied",
    "access blocked",
)
_MARCAS_BLOQUEIO_DA_PAGINA = (
    "sua solicitação foi bloqueada",
    "comportamento incomum",
    "you have been blocked",
    "acesso bloqueado",
)


class PerfilNaoEncontrado(Exception):
    """A plataforma respondeu que o @ não existe."""


class ConsultaIndisponivel(Exception):
    """Não deu para consultar agora (rede, limite, chave ausente)."""


class Bloqueado(Exception):
    """A plataforma pediu login, paywall ou verificação anti-robô."""


class LimiteDeTentativas(Exception):
    """A criadora passou do número de consultas de perfil do dia."""


def _limpo(valor) -> str:
    return " ".join(html.unescape(str(valor or "")).split())


def normalizar_titulo(valor) -> str:
    """Minúsculas, espaço simples e apóstrofo reto para comparar títulos."""
    texto = str(valor or "").lower()
    for aspa in ("\u2019", "\u2018", "\u00b4", "`"):
        texto = texto.replace(aspa, "'")
    return " ".join(texto.split())


def sem_perfil(valor, incluir_corpo: bool = False) -> bool:
    """True quando o texto é página de erro da plataforma, não de perfil."""
    normalizado = normalizar_titulo(valor)
    if any(marca in normalizado for marca in _TITULOS_SEM_PERFIL):
        return True
    return incluir_corpo and any(
        marca in normalizado for marca in _MARCAS_ERRO_DA_PAGINA
    )


def titulo_generico(valor) -> bool:
    """True quando o título é só a marca ou o nome da plataforma."""
    return normalizar_titulo(valor).strip(" .|-") in _TITULOS_GENERICOS


def pagina_bloqueada(valor, incluir_corpo: bool = False) -> bool:
    """True quando a página é aviso de bloqueio (WAF, acesso negado)."""
    normalizado = normalizar_titulo(valor)
    if any(marca in normalizado for marca in _TITULOS_BLOQUEADOS):
        return True
    return incluir_corpo and any(
        marca in normalizado for marca in _MARCAS_BLOQUEIO_DA_PAGINA
    )


def _numero(valor) -> str:
    try:
        return f"{int(valor):,}".replace(",", ".")
    except (TypeError, ValueError):
        return _limpo(valor)


def _requisitar(url: str, parametros: dict | None = None) -> httpx.Response:
    """GET público com prazo curto. Separado para os testes poderem simular."""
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


def _cache_horas() -> int:
    try:
        valor = int(db.obter_configuracao("perfil_publico_cache_horas", CACHE_HORAS_PADRAO))
    except Exception:
        valor = CACHE_HORAS_PADRAO
    return max(0, min(24 * 30, valor))


def _tentativas_por_dia() -> int:
    try:
        valor = int(
            db.obter_configuracao("perfil_publico_tentativas_dia", TENTATIVAS_DIA_PADRAO)
        )
    except Exception:
        valor = TENTATIVAS_DIA_PADRAO
    return max(1, min(200, valor))


def _chave_cache(plataforma: str, arroba: str) -> str:
    return f"{CHAVE_CACHE}:{plataforma}:{arroba}"


def _cache_lido(plataforma: str, arroba: str) -> tuple[dict, bool] | None:
    """Perfil guardado dentro da validade e se ele nasceu sem avatar.

    O segundo item é True quando a entrada vale, mas foi gravada antes de a
    prévia da página entrar na consulta: serve para mostrar a conta sem foto
    se a conferência nova não puder ser feita agora.
    """
    horas = _cache_horas()
    if not horas:
        return None
    try:
        bruto = db.obter_configuracao(_chave_cache(plataforma, arroba), "")
    except Exception:
        return None
    if not bruto:
        return None
    try:
        dados = json.loads(bruto)
    except (TypeError, ValueError):
        return None
    if not isinstance(dados, dict):
        return None
    try:
        quando = datetime.fromisoformat(str(dados.get("em") or ""))
    except ValueError:
        return None
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - quando > timedelta(hours=horas):
        return None
    perfil = dados.get("perfil")
    if not isinstance(perfil, dict):
        return None
    # Entrada antiga de página de erro ("Profile isn't available") não vale.
    if sem_perfil(perfil.get("nome")):
        return None
    sem_avatar = not perfil.get("foto_remota") and dados.get("versao") != CACHE_VERSAO
    return perfil, sem_avatar


def _cache_obter(plataforma: str, arroba: str) -> dict | None:
    lido = _cache_lido(plataforma, arroba)
    if not lido or lido[1]:
        # Guardado antes de a prévia da página entrar na consulta: ficou sem
        # avatar e não dá para saber se a página não tinha foto ou se a foto
        # só não era lida. Consulta de novo uma vez; a entrada nova já nasce
        # com a versão atual e, a partir daí, o cache volta a valer.
        return None
    return lido[0]


def _perfil_da_reserva(
    plataforma: str, arroba: str, perfil: dict, reserva: dict
) -> dict:
    """Conta já guardada, mostrada sem foto quando a conferência não deu certo.

    A entrada antiga sem avatar só é descartada para tentar de novo. Enquanto
    a tentativa nova não acontece (limite do dia, bloqueio ou erro), a conta
    continua na lista em vez de sumir da busca do passo 1.
    """
    perfil.update(reserva)
    perfil["link"] = perfil["link"] or plataformas_perfil.url_do_perfil(
        plataforma, arroba
    )
    perfil["estado"] = "encontrado"
    perfil["consulta"] = True
    perfil["foto"] = foto_do_perfil(plataforma, arroba)
    return perfil


def _cache_salvar(plataforma: str, arroba: str, perfil: dict) -> None:
    if _cache_horas() <= 0:
        return
    try:
        db.salvar_configuracao(
            _chave_cache(plataforma, arroba),
            json.dumps(
                {
                    "em": datetime.now(timezone.utc).isoformat(),
                    "versao": CACHE_VERSAO,
                    "perfil": perfil,
                },
                ensure_ascii=False,
            ),
        )
    except Exception:
        logger.warning("Não foi possível guardar o perfil em cache", exc_info=True)


def foto_do_perfil(plataforma: str, arroba: str, remota: str = "") -> str:
    """Endereço do próprio site que serve o avatar pelo coletor.

    Vazio quando não há avatar conhecido ou o coletor está desligado: melhor
    não mostrar foto nenhuma do que uma imagem quebrada no modal.
    """
    if not coletor.ativo():
        return ""
    if not (remota or foto_remota(plataforma, arroba)):
        return ""
    return f"/perfil-foto/{plataforma}/{arroba}"


CHAVE_AVATAR = "perfil_avatar_remoto"


def _chave_avatar(plataforma: str, arroba: str) -> str:
    return (
        f"{CHAVE_AVATAR}:{(plataforma or '').strip().lower()}"
        f":{(arroba or '').strip().lower()}"
    )


def _guardar_remota(plataforma: str, arroba: str, remota: str) -> None:
    """Guarda o endereço do avatar lido na descoberta para as próximas telas."""
    if not remota or not (plataforma or "").strip() or not (arroba or "").strip():
        return
    try:
        db.salvar_configuracao(
            _chave_avatar(plataforma, arroba),
            json.dumps(
                {
                    "em": datetime.now(timezone.utc).isoformat(),
                    "url": remota,
                },
                ensure_ascii=False,
            ),
        )
    except Exception:
        logger.warning("Não foi possível guardar o endereço do avatar", exc_info=True)


def _remota_guardada(plataforma: str, arroba: str) -> str:
    if not (plataforma or "").strip() or not (arroba or "").strip():
        return ""
    try:
        bruto = db.obter_configuracao(_chave_avatar(plataforma, arroba), "")
    except Exception:
        return ""
    if not bruto:
        return ""
    try:
        dados = json.loads(bruto)
    except (TypeError, ValueError):
        return ""
    if not isinstance(dados, dict):
        return ""
    try:
        quando = datetime.fromisoformat(str(dados.get("em") or ""))
    except ValueError:
        return ""
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - quando > timedelta(days=30):
        return ""
    url = str(dados.get("url") or "")
    return url if url.startswith(("http://", "https://")) else ""


def avatar_da_descoberta(plataforma: str, arroba: str, remota: str = "") -> str:
    """Endereço local do avatar lido na descoberta (sem gravar imagem)."""
    remota = (remota or "").strip()
    if not remota.startswith(("http://", "https://")):
        return ""
    _lembrar_remota(plataforma, arroba, remota)
    _guardar_remota(plataforma, arroba, remota)
    return foto_do_perfil(plataforma, arroba, remota=remota)


# Endereço do avatar resolvido nesta execução. Fica na memória além do cache
# do banco porque o pedido da imagem pode chegar depois de o cache expirar (ou
# em outro processo): aí o avatar existia, mas o `/perfil-foto/...` respondia
# 404 e a conta aparecia só com as iniciais.
_REMOTAS: dict[tuple[str, str], tuple[float, str]] = {}
REMOTA_SEGUNDOS = 24 * 3600


def _lembrar_remota(plataforma: str, arroba: str, remota: str) -> None:
    chave = ((plataforma or "").strip().lower(), (arroba or "").strip().lower())
    if not remota or not chave[0] or not chave[1]:
        return
    if len(_REMOTAS) > 500:
        _REMOTAS.clear()
    _REMOTAS[chave] = (time.time(), remota)


def _remota_lembrada(plataforma: str, arroba: str) -> str:
    chave = ((plataforma or "").strip().lower(), (arroba or "").strip().lower())
    guardado = _REMOTAS.get(chave)
    if not guardado:
        return ""
    if time.time() - guardado[0] > REMOTA_SEGUNDOS:
        _REMOTAS.pop(chave, None)
        return ""
    return guardado[1]


def foto_remota(plataforma: str, arroba: str) -> str:
    """URL pública do avatar do perfil já consultado (vazio se não houver)."""
    lembrada = _remota_lembrada(plataforma, arroba)
    if lembrada:
        return lembrada
    guardada = _remota_guardada(plataforma, arroba)
    if guardada:
        _lembrar_remota(plataforma, arroba, guardada)
        return guardada
    dados = _cache_obter(plataforma, arroba)
    if not dados:
        return ""
    return str(dados.get("foto_remota") or "")


_FOTOS: dict[tuple[str, str], tuple[float, bytes, str]] = {}
FOTO_CACHE_SEGUNDOS = 1800
AVATAR_MAX_BYTES = 1024 * 1024
_TIPOS_AVATAR = {"image/jpeg", "image/png", "image/webp"}


def _avatar_embutido(remota: str) -> tuple[bytes, str]:
    """Miniatura que a busca devolve embutida (data URI), sem baixar nada.

    O Google devolve a foto do perfil assim em parte dos resultados. Sem tratar
    esse formato o endereço existia, mas o `/perfil-foto/...` respondia 404.
    """
    cabecalho, _, corpo = remota.partition(",")
    if not corpo or ";base64" not in cabecalho:
        return b"", ""
    tipo = cabecalho[len("data:") :].split(";")[0].strip().lower()
    if tipo not in _TIPOS_AVATAR:
        return b"", ""
    try:
        conteudo = base64.b64decode(corpo, validate=False)
    except (ValueError, binascii.Error):
        return b"", ""
    if not conteudo or len(conteudo) > AVATAR_MAX_BYTES:
        return b"", ""
    return conteudo, tipo


def foto_publica(plataforma: str, arroba: str) -> tuple[bytes, str]:
    """Bytes do avatar, baixados pelo coletor e guardados só na memória.

    Devolve (conteúdo, tipo). Vazio quando não há avatar conhecido ou o
    coletor não consegue ler. Nada é gravado em disco.
    """
    chave = ((plataforma or "").strip().lower(), (arroba or "").strip().lower())
    agora = time.time()
    guardado = _FOTOS.get(chave)
    if guardado and agora - guardado[0] < FOTO_CACHE_SEGUNDOS:
        return guardado[1], guardado[2]
    remota = foto_remota(*chave)
    if not remota or not coletor.ativo():
        return b"", ""
    if remota.startswith("data:"):
        conteudo, tipo = _avatar_embutido(remota)
        if conteudo:
            _FOTOS[chave] = (agora, conteudo, tipo)
        return conteudo, tipo
    resultado = coletor.buscar_imagem(remota, gatilho="perfil_avatar")
    if resultado.estado != "ok" or not resultado.conteudo:
        # Sem isso o log só mostrava o 404 do endereço, sem dizer se o site de
        # origem recusou a imagem ou se o avatar nunca existiu. Vai como aviso
        # porque o app não configura logging e o nível info não chega ao log.
        logger.warning(
            "Avatar de %s @%s não veio (%s): %s",
            chave[0],
            chave[1],
            resultado.motivo_codigo or resultado.estado,
            remota[:120],
        )
        return b"", ""
    tipo = resultado.tipo or "image/jpeg"
    _FOTOS[chave] = (agora, resultado.conteudo, tipo)
    return resultado.conteudo, tipo


def resumo_confirmacao(plataforma: str, arroba: str) -> dict:
    """Resumo dos campos mostrados na confirmação (só o que veio da prévia)."""
    dados = _cache_obter(plataforma, arroba) or {}
    return {
        "nome": _limpo(dados.get("nome"))[:200],
        "bio": _limpo(dados.get("bio"))[:400],
        "link": str(dados.get("link") or "")[:500],
        "fonte": str(dados.get("fonte") or "")[:80],
        "confirmado_em": datetime.now(timezone.utc).isoformat(),
    }


# --- Estratégias ------------------------------------------------------------


def _instagram(plataforma: str, arroba: str, link: str) -> dict:
    try:
        dados = serpapi.pesquisar("instagram_profile", profile_id=arroba)
    except serpapi.SemResultados as erro:
        raise PerfilNaoEncontrado(str(erro)) from erro
    except serpapi.ErroSerpApi as erro:
        raise ConsultaIndisponivel(str(erro)) from erro
    perfil, _ = serpapi.normalizar_perfil_instagram(dados)
    if not perfil.get("username"):
        raise PerfilNaoEncontrado(str(dados.get("error") or "perfil vazio"))
    return {
        "nome": _limpo(perfil.get("nome")),
        "bio": _limpo(perfil.get("biografia")),
        "foto_remota": str(perfil.get("foto_perfil") or ""),
        "seguidores": _numero(perfil.get("seguidores")),
        "seguindo": _numero(perfil.get("seguindo")),
        "verificado": bool(perfil.get("verificado")),
        "link": str(perfil.get("link") or link),
        "estado": "encontrado",
        "fonte": "SerpApi",
    }


def _tiktok(plataforma: str, arroba: str, link: str) -> dict:
    resposta = _requisitar("https://www.tiktok.com/oembed", {"url": link})
    if resposta.status_code in (400, 404):
        raise PerfilNaoEncontrado(f"HTTP {resposta.status_code}")
    if resposta.status_code != 200:
        raise ConsultaIndisponivel(f"HTTP {resposta.status_code}")
    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ConsultaIndisponivel("resposta em formato inesperado") from erro
    return {
        "nome": _limpo(dados.get("author_name")),
        "foto_remota": str(dados.get("thumbnail_url") or ""),
        "link": str(dados.get("author_url") or link),
        "estado": "encontrado",
        "fonte": "TikTok",
    }


def _bluesky(plataforma: str, arroba: str, link: str) -> dict:
    resposta = _requisitar(
        "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile",
        {"actor": arroba},
    )
    if resposta.status_code in (400, 404):
        raise PerfilNaoEncontrado(f"HTTP {resposta.status_code}")
    if resposta.status_code != 200:
        raise ConsultaIndisponivel(f"HTTP {resposta.status_code}")
    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ConsultaIndisponivel("resposta em formato inesperado") from erro
    handle = _limpo(dados.get("handle"))
    return {
        "nome": _limpo(dados.get("displayName")),
        "bio": _limpo(dados.get("description")),
        "foto_remota": str(dados.get("avatar") or ""),
        "seguidores": _numero(dados.get("followersCount")),
        "link": f"https://bsky.app/profile/{handle}" if handle else link,
        "estado": "encontrado",
        "fonte": "Bluesky",
    }


def _coletor(plataforma: str, arroba: str, link: str) -> dict:
    """Lê a página pública pelo coletor: só título, descrição e prévia."""
    if not coletor.ativo():
        raise ConsultaIndisponivel("coletor desligado")
    pagina = coletor.ler_pagina(link)
    estado = pagina.get("estado") or ""
    if estado == "ok":
        titulo = _limpo(pagina.get("titulo"))
        texto = pagina.get("texto") or ""
        if pagina_bloqueada(titulo) or pagina_bloqueada(texto, incluir_corpo=True):
            raise Bloqueado(f"página bloqueada: {titulo[:120]}")
        if (
            not titulo
            or titulo_generico(titulo)
            or sem_perfil(titulo)
            or sem_perfil(texto, incluir_corpo=True)
        ):
            raise PerfilNaoEncontrado(
                f"a página não tem o perfil: {titulo[:120]}"
            )
        if arroba.lower() not in f"{titulo} {texto}".lower():
            raise ConsultaIndisponivel("a página não devolveu o perfil")
        return {
            "nome": titulo,
            "bio": _limpo(pagina.get("descricao")),
            "foto_remota": str(pagina.get("previa_imagem") or ""),
            "link": str(pagina.get("final_url") or link),
            "estado": "encontrado",
            "fonte": "Página pública",
        }
    motivo = str(pagina.get("motivo_codigo") or "")
    if estado == "bloqueado_seguranca" or motivo in {
        "login",
        "captcha",
        "paywall",
        "robots",
        "bloqueado",
    }:
        raise Bloqueado(motivo or estado)
    if estado == "bloqueada":
        raise Bloqueado(motivo or estado)
    raise ConsultaIndisponivel(motivo or estado or "falha na leitura")


def _arroba_da_pagina(plataforma: str, link: str) -> str:
    """@ do link só quando ele é a página do perfil.

    Post, mídia e busca têm caminho mais fundo que o modelo do perfil
    (`x.com/fulana/status/123`) e não mostram a conta, só o conteúdo dela.
    """
    modelo = str(plataformas_perfil.obter(plataforma).get("modelo") or "")
    caminho_modelo = [
        trecho
        for trecho in urlsplit(modelo.replace("{}", "arroba")).path.split("/")
        if trecho
    ]
    prefixo = [trecho.lower() for trecho in caminho_modelo[:-1]]
    caminho = [
        trecho for trecho in unquote(urlsplit(link or "").path).split("/") if trecho
    ]
    if len(caminho) != len(prefixo) + 1:
        return ""
    if [trecho.lower() for trecho in caminho[: len(prefixo)]] != prefixo:
        return ""
    try:
        return plataformas_perfil.validar_arroba(plataforma, caminho[-1])
    except ValueError:
        return ""


def _autor_do_post(plataforma: str, link: str) -> str:
    """@ dono de um post da conta (x.com/<arroba>/status/123).

    Usado só quando nenhuma página de perfil apareceu: o post prova que a
    conta existe, mas não substitui a página do perfil na confirmação.
    """
    modelo = str(plataformas_perfil.obter(plataforma).get("modelo") or "")
    prefixo = [
        trecho
        for trecho in urlsplit(modelo.replace("{}", "arroba")).path.split("/")
        if trecho
    ][:-1]
    caminho = [
        trecho for trecho in unquote(urlsplit(link or "").path).split("/") if trecho
    ]
    if len(caminho) < len(prefixo) + 2:
        return ""
    if [trecho.lower() for trecho in caminho[: len(prefixo)]] != prefixo:
        return ""
    try:
        return plataformas_perfil.validar_arroba(plataforma, caminho[len(prefixo)])
    except ValueError:
        return ""


def _dominio_da_plataforma(dados_plataforma: dict, link: str) -> bool:
    host = (urlsplit(link or "").hostname or "").lower().removeprefix("www.")
    if not host:
        return False
    return any(
        host == dominio or host.endswith(f".{dominio}")
        for dominio in dados_plataforma["dominios"]
    )


def _serpapi_site(plataforma: str, arroba: str, link: str) -> dict:
    """Busca o perfil no Google e usa título, trecho, link e miniatura."""
    dados_plataforma = plataformas_perfil.obter(plataforma)
    dominios = dados_plataforma["dominios"]
    try:
        resposta = serpapi.pesquisar(
            "google", q=f"site:{dominios[0]} {arroba}", num="5", hl="pt-br"
        )
    except serpapi.SemResultados as erro:
        raise PerfilNaoEncontrado(str(erro)) from erro
    except serpapi.ErroSerpApi as erro:
        raise ConsultaIndisponivel(str(erro)) from erro

    resultados = [
        item
        for item in serpapi.normalizar_resultados(resposta, "google")
        if _dominio_da_plataforma(dados_plataforma, item.get("link") or "")
        and not sem_perfil(item.get("titulo"))
        and not sem_perfil(item.get("resumo"))
    ]

    candidatos = []
    vistos = set()
    for item in resultados:
        # Primeiro só a página do perfil: os posts aparecem muito na busca e
        # viravam "mais de uma conta parecida" na confirmação.
        dono = _arroba_da_pagina(plataforma, item.get("link") or "")
        if not dono or arroba.lower() not in dono or dono in vistos:
            continue
        vistos.add(dono)
        candidatos.append((item, dono))

    if not candidatos:
        # A página do perfil não apareceu no resultado, mas um post da conta
        # apareceu: a conta existe (era o caso de @morph1ne no X). O link
        # mostrado continua sendo o do perfil.
        for item in resultados:
            dono = _autor_do_post(plataforma, item.get("link") or "")
            if dono != arroba.lower() or dono in vistos:
                continue
            vistos.add(dono)
            candidatos.append((item, dono))

    if not candidatos:
        raise PerfilNaoEncontrado("nenhum resultado do perfil")
    # Conta com o mesmo @ só vale como "encontrada". Um resultado parecido
    # (@marianax2 para @marianax) vira candidato para escolher, nunca a conta
    # pedida: mostrar o link de outra conta como se fosse a criadora engana.
    exatos = [(item, dono) for item, dono in candidatos if dono == arroba.lower()]
    if not exatos or len(candidatos) > 1:
        itens = []
        for item, dono in candidatos[:5]:
            itens.append(
                {
                    "nome": _limpo(item.get("titulo")),
                    "bio": _limpo(item.get("resumo")),
                    "link": plataformas_perfil.url_do_perfil(plataforma, dono)
                    or (item.get("link") or link),
                    "arroba": dono,
                }
            )
        return {
            "estado": "varios_candidatos",
            "fonte": "Google (SerpApi)",
            "candidatos": itens,
        }
    item, dono = exatos[0]
    return {
        "nome": _limpo(item.get("titulo")),
        "bio": _limpo(item.get("resumo")),
        "foto_remota": str(item.get("miniatura") or ""),
        "link": plataformas_perfil.url_do_perfil(plataforma, dono)
        or (item.get("link") or link),
        "estado": "encontrado",
        "fonte": "Google (SerpApi)",
    }


_ESTRATEGIAS = {
    "serpapi_instagram": _instagram,
    "oembed": _tiktok,
    "api_bluesky": _bluesky,
    "coletor": _coletor,
    "serpapi_site": _serpapi_site,
}


def _base(plataforma: str, arroba: str, link: str) -> dict:
    return {
        "plataforma": plataforma,
        "plataforma_nome": plataformas_perfil.PADRAO[plataforma]["nome"],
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
        "estado": "erro",
        "aviso": "",
        "candidatos": [],
    }


def _registrar(
    criadora_id: int,
    plataforma: str,
    arroba: str,
    estrategia: str,
    estado: str,
    duracao_ms: int,
    motivo: str = "",
) -> None:
    try:
        db.registrar_resolucao_perfil(
            criadora_id,
            plataforma,
            arroba,
            estrategia,
            estado,
            duracao_ms=duracao_ms,
            motivo=motivo,
        )
    except Exception:
        logger.warning("Não foi possível registrar a consulta do perfil", exc_info=True)


def consultar(
    plataforma: str,
    arroba: str = "",
    *,
    url: str = "",
    criadora_id: int = 0,
    forcar: bool = False,
) -> dict:
    """Perfil público para a criadora confirmar, com o estado da consulta."""
    if (url or "").strip():
        detectado = plataformas_perfil.detectar(url)
        if not detectado:
            raise ValueError("Informe o seu @ ou o link do seu perfil.")
        plataforma, arroba = detectado["plataforma"], detectado["arroba"]

    plataforma = (plataforma or "").strip().lower()
    if plataforma not in plataformas_perfil.PADRAO:
        raise ValueError("Plataforma desconhecida.")
    arroba = plataformas_perfil.validar_arroba(plataforma, arroba)

    nome_plataforma = plataformas_perfil.PADRAO[plataforma]["nome"]
    link = plataformas_perfil.url_do_perfil(plataforma, arroba)
    perfil = _base(plataforma, arroba, link)
    perfil["plataforma_nome"] = nome_plataforma

    reserva: dict | None = None
    if not forcar:
        em_cache = _cache_obter(plataforma, arroba)
        if em_cache:
            perfil.update(em_cache)
            perfil["estado"] = "encontrado"
            perfil["consulta"] = True
            _lembrar_remota(plataforma, arroba, str(em_cache.get("foto_remota") or ""))
            perfil["foto"] = foto_do_perfil(plataforma, arroba)
            return perfil
        lido = _cache_lido(plataforma, arroba)
        if lido:
            reserva = lido[0]

    if criadora_id:
        limite = _tentativas_por_dia()
        try:
            tentativas = db.contar_resolucoes_perfil_dia(criadora_id)
        except Exception:
            tentativas = 0
        if tentativas >= limite:
            _registrar(
                criadora_id, plataforma, arroba, "limite", "erro", 0, "limite diário"
            )
            if reserva:
                return _perfil_da_reserva(plataforma, arroba, perfil, reserva)
            raise LimiteDeTentativas(TEXTOS["limite"])

    estrategias = plataformas_perfil.estrategias(plataforma)
    if not estrategias:
        perfil["estado"] = "erro"
        perfil["aviso"] = TEXTOS["manual"].format(plataforma=nome_plataforma)
        return perfil

    bloqueado = False
    motivos = []
    for estrategia in estrategias:
        funcao = _ESTRATEGIAS.get(estrategia)
        if not funcao:
            continue
        inicio = time.perf_counter()
        try:
            dados = funcao(plataforma, arroba, link)
        except PerfilNaoEncontrado as erro:
            duracao = int((time.perf_counter() - inicio) * 1000)
            motivos.append(f"{estrategia}: {erro}")
            _registrar(
                criadora_id, plataforma, arroba, estrategia, "nao_encontrado",
                duracao, str(erro),
            )
            continue
        except Bloqueado as erro:
            duracao = int((time.perf_counter() - inicio) * 1000)
            bloqueado = True
            motivos.append(f"{estrategia}: {erro}")
            _registrar(
                criadora_id, plataforma, arroba, estrategia, "bloqueado",
                duracao, str(erro),
            )
            continue
        except ConsultaIndisponivel as erro:
            duracao = int((time.perf_counter() - inicio) * 1000)
            motivos.append(f"{estrategia}: {erro}")
            _registrar(
                criadora_id, plataforma, arroba, estrategia, "erro", duracao, str(erro)
            )
            continue
        except Exception as erro:  # nunca derruba o cadastro
            duracao = int((time.perf_counter() - inicio) * 1000)
            motivos.append(f"{estrategia}: falha inesperada")
            logger.exception("Falha inesperada ao consultar %s @%s", plataforma, arroba)
            _registrar(
                criadora_id, plataforma, arroba, estrategia, "erro", duracao, str(erro)
            )
            continue

        duracao = int((time.perf_counter() - inicio) * 1000)
        estado = dados.get("estado") or "encontrado"
        _registrar(criadora_id, plataforma, arroba, estrategia, estado, duracao)
        if estado == "varios_candidatos":
            perfil["estado"] = "varios_candidatos"
            perfil["consulta"] = False
            perfil["fonte"] = str(dados.get("fonte") or "")
            perfil["candidatos"] = dados.get("candidatos") or []
            perfil["aviso"] = TEXTOS["varios"]
            return perfil

        for chave, valor in dados.items():
            if chave in {"estado", "fonte", "foto_remota"}:
                continue
            if valor not in ("", None, False, []):
                perfil[chave] = valor
        perfil["estado"] = "encontrado"
        perfil["consulta"] = True
        perfil["fonte"] = str(dados.get("fonte") or "")
        perfil["fonte"] = perfil["fonte"] or estrategia
        perfil["link"] = perfil["link"] or link
        _cache_salvar(
            plataforma,
            arroba,
            {
                "nome": perfil["nome"],
                "bio": perfil["bio"],
                "seguidores": perfil["seguidores"],
                "seguindo": perfil["seguindo"],
                "verificado": perfil["verificado"],
                "link": perfil["link"],
                "fonte": perfil["fonte"],
                "foto_remota": str(dados.get("foto_remota") or ""),
            },
        )
        remota = str(dados.get("foto_remota") or "")
        _lembrar_remota(plataforma, arroba, remota)
        perfil["foto"] = foto_do_perfil(plataforma, arroba, remota=remota)
        return perfil

    if reserva:
        # A conferência de hoje não achou a conta (ou a plataforma recusou):
        # vale o que já estava guardado, sem foto, em vez de sumir da lista.
        return _perfil_da_reserva(plataforma, arroba, perfil, reserva)

    if bloqueado:
        perfil["estado"] = "bloqueado"
        perfil["aviso"] = TEXTOS["bloqueado"].format(plataforma=nome_plataforma)
    else:
        perfil["estado"] = "nao_encontrado"
        perfil["aviso"] = TEXTOS["nao_encontrado"].format(plataforma=nome_plataforma)
    if motivos:
        logger.info(
            "Consulta de perfil sem prévia (%s @%s): %s",
            plataforma,
            arroba,
            "; ".join(motivos)[:400],
        )
    return perfil
