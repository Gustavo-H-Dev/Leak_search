"""Normalizacao de URL e pontuacao por regras dos candidatos de busca.

Nada aqui baixa midia: a decisao usa apenas URL, titulo, trecho e as listas de
arrobas/dominios oficiais ou de vazamento configuradas.
"""

import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.core import hosts_busca

PARAMETROS_RASTREIO = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "gclid",
    "gclsrc",
    "dclid",
    "fbclid",
    "msclkid",
    "igshid",
    "igsh",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "ref_url",
    "source",
    "src",
    "_ga",
    "_gl",
}

# Perfis cujo caminho e exatamente o @ da criadora sao dela: nao precisam de
# cadastro manual de "site oficial" para serem reconhecidos.
PLATAFORMAS_OFICIAIS = {
    "instagram.com": "instagram",
    "tiktok.com": "tiktok",
    "x.com": "x",
    "twitter.com": "x",
    "youtube.com": "youtube",
    "facebook.com": "facebook",
    "threads.net": "threads",
    "bsky.app": "bluesky",
    "onlyfans.com": "onlyfans",
    "privacy.com.br": "privacy",
    "fansly.com": "fansly",
    "t.me": "telegram",
    "telegram.me": "telegram",
    "linktr.ee": "linktree",
    "beacons.ai": "beacons",
    "linkin.bio": "linkinbio",
    "twitch.tv": "twitch",
    "kick.com": "kick",
    "snapchat.com": "snapchat",
}

PALAVRAS_SUSPEITAS = (
    "vazado",
    "vazada",
    "vazou",
    "leaked",
    "leak",
    "nude",
    "nudes",
    "naked",
    "onlyfans",
    "privacy",
    "pack",
    "conteudo completo",
    "conteúdo completo",
    "download",
    "xvideos",
)

# Ajuste fino dos termos da criadora (card 04). Valores fixos nesta fase.
PENALIDADE_EXCLUSAO = 15
BONUS_CONTEXTO = 8

_ROTAS_BUSCA = {
    "search",
    "busca",
    "buscar",
    "pesquisa",
    "pesquisar",
    "tag",
    "tags",
    "hashtag",
    "explore",
    "discover",
    "results",
    "resultados",
    "forum",
    "forums",
}
_DOMINIOS_BUSCA = {
    "google.com",
    "bing.com",
    "duckduckgo.com",
    "search.yahoo.com",
    "yandex.com",
}


def _env_int(nome: str, padrao: int) -> int:
    try:
        return int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        return padrao


def limiar_vazamento() -> int:
    return _env_int("PONTUACAO_LIMIAR_VAZAMENTO", 60)


def limiar_revisao() -> int:
    return _env_int("PONTUACAO_LIMIAR_REVISAO", 30)


def normalizar_url(valor: str) -> str:
    """URL https, host minusculo e sem parametros de rastreio."""
    entrada = (valor or "").strip()
    if not entrada:
        return ""
    if "://" not in entrada:
        entrada = f"https://{entrada}"
    try:
        partes = urlsplit(entrada)
        if partes.scheme.lower() not in {"http", "https"} or not partes.hostname:
            return ""
        if partes.username or partes.password:
            return ""
        host = partes.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        host = host.removeprefix("www.")
        porta = partes.port
    except (UnicodeError, ValueError):
        return ""
    if not host:
        return ""
    autoridade = host if porta in (None, 80, 443) else f"{host}:{porta}"
    consulta = [
        (chave, valor_parametro)
        for chave, valor_parametro in parse_qsl(partes.query, keep_blank_values=True)
        if chave.lower() not in PARAMETROS_RASTREIO
    ]
    consulta.sort()
    caminho = partes.path.rstrip("/") or "/"
    return urlunsplit(("https", autoridade, caminho, urlencode(consulta), ""))


def dominio_de(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _segmentos(url: str) -> list[str]:
    try:
        return [parte for parte in urlsplit(url).path.split("/") if parte]
    except ValueError:
        return []


def _pagina_inicial(url: str) -> bool:
    """Raiz do site, sem caminho nem consulta: e o site, nao um conteudo."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return False
    return not _segmentos(url) and not partes.query


def _arroba_em_texto(texto: str, arroba: str) -> bool:
    if not texto or not arroba:
        return False
    padrao = rf"(?<![\w.])@?{re.escape(arroba)}(?![\w.])"
    return re.search(padrao, texto, re.IGNORECASE) is not None


def _nome_em_texto(texto: str, nome: str) -> bool:
    """Nome publico como palavra inteira; ignora nomes curtos demais."""
    nome = " ".join((nome or "").split())
    if len(nome) < 4 or not texto:
        return False
    padrao = rf"(?<!\w){re.escape(nome)}(?!\w)"
    return re.search(padrao, texto, re.IGNORECASE) is not None


def pagina_de_busca(url: str) -> bool:
    """Paginas que listam varios autores e nao provam publicacao."""
    host = dominio_de(url)
    segmentos = _segmentos(url)
    if host in _DOMINIOS_BUSCA and (
        any(segmento.lower() in _ROTAS_BUSCA for segmento in segmentos)
        or "q=" in (urlsplit(url).query or "")
    ):
        return True
    if segmentos and segmentos[0].lower() in _ROTAS_BUSCA:
        return True
    if segmentos and segmentos[0].lower() in {"@"}:
        return False
    consulta = urlsplit(url).query.lower()
    return bool(re.search(r"(^|&)(q|query|search_query)=", consulta)) and host in _DOMINIOS_BUSCA


def _plataforma_oficial(host: str) -> str:
    for dominio, plataforma in PLATAFORMAS_OFICIAIS.items():
        if host == dominio or host.endswith(f".{dominio}"):
            return plataforma
    return ""


def _perfil_da_plataforma(url: str, arroba: str) -> bool:
    plataforma = _plataforma_oficial(dominio_de(url))
    if not plataforma or not arroba:
        return False
    segmentos = _segmentos(url)
    if not segmentos:
        return False
    # No Telegram, t.me/canal/123 e post de canal, nao o perfil @canal.
    if plataforma == "telegram" and (len(segmentos) >= 2 or segmentos[0].lower() == "s"):
        return False
    primeiro = segmentos[0].lstrip("@").lower()
    return primeiro == arroba.lower()


def _espelho_de_perfil(url: str, arroba: str) -> bool:
    segmentos = _segmentos(url)
    if not segmentos or not arroba:
        return False
    ultimo = segmentos[-1].lstrip("@").lower()
    if ultimo != arroba.lower():
        return False
    host = dominio_de(url)
    return not _plataforma_oficial(host)


def _pagina_oficial(url: str, paginas_oficiais) -> bool:
    for pagina in paginas_oficiais or ():
        oficial = pagina if isinstance(pagina, str) else pagina.get("url", "")
        oficial = normalizar_url(oficial)
        if not oficial or oficial == "/":
            continue
        if url == oficial or url.startswith(oficial.rstrip("/") + "/"):
            return True
    return False


def chave_grupo(url: str) -> str:
    """Chave para agrupar o mesmo album publicado em sites diferentes.

    O ID sai do caminho, com regras por dominio do arquivo de hosts aprovados
    (`/a/<id>` no bunkr, `/albums/<id>` no indice). Assim `bunkr.cr/a/<id>` e
    `bunkrsearch.com/albums/<id>` viram a mesma `album:<id>`.
    """
    host = dominio_de(url)
    if not host:
        return ""
    try:
        caminho = urlsplit(url).path
    except ValueError:
        return ""
    for entrada in hosts_busca.hosts():
        if not (host == entrada["host"] or host.endswith("." + entrada["host"])):
            continue
        for padrao in entrada.get("padroes") or ():
            achado = padrao.search(caminho)
            if achado:
                return f"album:{achado.group(1)}"
    return ""


def _contexto_aprovado() -> dict:
    """Dominios/hosts aprovados na revisao humana (tabela dominio_suspeito).

    Sem banco disponivel devolve contexto vazio: a pontuacao segue apenas com
    os sites que a propria criadora configurou.
    """
    from app.core import dominios_suspeitos

    return dominios_suspeitos.contexto_aprovado()


def _dominios_de_vazamento(dominios, aprovados=()) -> set[str]:
    """So contam os dominios aprovados na revisao, mais os da criadora."""
    configurados = {
        d.strip().lower().removeprefix("www.")
        for d in dominios or ()
        if d and d.strip()
    }
    aprovados = {
        d.strip().lower().removeprefix("www.")
        for d in aprovados or ()
        if d and d.strip()
    }
    return configurados | aprovados


def _tipo_aprovado(host: str, tipos: dict) -> str:
    if not host or not tipos:
        return ""
    if host in tipos:
        return tipos[host]
    for dominio, tipo in tipos.items():
        if host.endswith(f".{dominio}"):
            return tipo
    return ""

def _em_dominio(host: str, dominios: set[str]) -> str:
    if not host:
        return ""
    if host in dominios:
        return host
    for dominio in dominios:
        if host.endswith(f".{dominio}"):
            return dominio
    return ""


def avaliar(
    url: str,
    titulo: str = "",
    trecho: str = "",
    arrobas=(),
    dominios_vazamento=(),
    paginas_oficiais=(),
    nome: str = "",
    variantes=(),
    nome_base: str = "",
    dominios_aprovados=None,
    tipos_aprovados=None,
    origem_imagem: bool = False,
    tipo_fonte: str = "",
    uso_misto: bool = False,
    termos_exclusao=(),
    termos_contexto=(),
    limiar_revisao: int | None = None,
    limiar_vazamento: int | None = None,
) -> dict:
    """Nota 0-100, motivos e classificacao de um candidato.

    Nao depende de cadastro manual: perfis das proprias plataformas com o @ da
    criadora sao oficiais, os dominios conhecidos de vazamento ja pontuam e o
    nome publico tambem conta. Paginas oficiais declaradas (perfil ou bio do
    Instagram) continuam valendo como reforco.

    "Provavel vazamento" exige um sinal de identidade (o @, o nome, uma
    variante ou a imagem da propria criadora). Dominio sozinho mais palavra
    suspeita nao basta: vira "indefinido", por mais alta que seja a nota.
    """
    normalizada = normalizar_url(url)
    if not normalizada:
        return {
            "nota": 0,
            "motivos": ["URL inválida ou sem domínio"],
            "classificacao": "falso_positivo",
            "sinal_identidade": False,
        }

    host = dominio_de(normalizada)
    arrobas = [a.strip().lstrip("@").lower() for a in arrobas if a and a.strip()]
    if dominios_aprovados is None or tipos_aprovados is None:
        contexto = _contexto_aprovado()
        if dominios_aprovados is None:
            dominios_aprovados = contexto.get("vazamento") or ()
        if tipos_aprovados is None:
            tipos_aprovados = contexto.get("tipos") or {}
    dominios_vazamento = _dominios_de_vazamento(
        dominios_vazamento, dominios_aprovados
    )
    motivos = []

    if _pagina_oficial(normalizada, paginas_oficiais):
        return {
            "nota": 0,
            "motivos": ["página oficial da própria criadora"],
            "classificacao": "oficial",
            "sinal_identidade": False,
        }

    for arroba in arrobas:
        if _perfil_da_plataforma(normalizada, arroba):
            return {
                "nota": 0,
                "motivos": [f"perfil oficial da própria criadora (@{arroba})"],
                "classificacao": "oficial",
                "sinal_identidade": False,
            }

    if _pagina_inicial(normalizada):
        # A home do site e o proprio site, nao um conteudo da criadora, mesmo
        # que o titulo traga o nome dela (ex.: indice de albuns).
        return {
            "nota": 0,
            "motivos": ["página inicial do site: não é conteúdo da criadora"],
            "classificacao": "falso_positivo",
            "sinal_identidade": False,
        }

    if pagina_de_busca(normalizada):
        return {
            "nota": 0,
            "motivos": ["página de busca/lista com vários autores"],
            "classificacao": "falso_positivo",
            "sinal_identidade": False,
        }

    dominio_vazamento = _em_dominio(host, dominios_vazamento)
    # Em dominio de vazamento uma pagina com o @ no caminho e o vazamento, nao
    # um espelho do perfil: por isso o teste de espelho so vale fora deles.
    if not dominio_vazamento:
        for arroba in arrobas:
            if _espelho_de_perfil(normalizada, arroba):
                return {
                    "nota": 0,
                    "motivos": [f"espelho do perfil de @{arroba}"],
                    "classificacao": "falso_positivo",
                    "sinal_identidade": False,
                }

    nota = 0
    sinal_identidade = bool(origem_imagem)
    texto = f"{titulo or ''} {trecho or ''}".lower()
    for arroba in arrobas:
        if _arroba_em_texto(f"{titulo or ''} {normalizada}", arroba):
            nota += 30
            sinal_identidade = True
            motivos.append(f"@{arroba} aparece no título ou na URL")
            break

    if nome and _nome_em_texto(texto, nome):
        nota += 20
        sinal_identidade = True
        motivos.append(f"nome público \"{nome.strip()}\" aparece no resultado")

    # Variantes do arroba: o titulo do album costuma usar so o nome-base
    # ("morph1ne - Videos"), sem o @ completo.
    variantes = [
        str(v).strip().lower() for v in variantes or () if str(v).strip()
    ]
    base = " ".join((nome_base or "").split()).lower()
    tipo_host = hosts_busca.tipo_do_host(host) or _tipo_aprovado(host, tipos_aprovados)
    if base and tipo_host in hosts_busca.TIPOS_SINAL_FORTE and _nome_em_texto(
        titulo or "", base
    ):
        nota += 45
        sinal_identidade = True
        motivos.append(
            f'nome-base \"{base}\" no título de {tipo_host} ({host}) — sinal mais forte'
        )
    elif variantes:
        achada = next(
            (
                variante
                for variante in variantes
                if _nome_em_texto(texto, variante)
                or _nome_em_texto(normalizada.lower(), variante)
            ),
            "",
        )
        if achada:
            nota += 25
            sinal_identidade = True
            motivos.append(
                f'variante do nome \"{achada}\" aparece no título, na URL ou no trecho'
            )

    if origem_imagem:
        # A foto igual achada pelo Lens já conta como sinal de identidade, mas
        # não soma nota: o texto vale por si e a imagem decide na validação.
        motivos.append("apareceu na busca pela imagem das suas fotos")

    if dominio_vazamento and tipo_fonte == "rede_social":
        # Rede social nunca recebe o peso de "dominio de vazamento" (card #33).
        motivos.append(
            f"domínio de vazamento conhecido ({dominio_vazamento}) — sem peso em rede social"
        )
    elif dominio_vazamento:
        # Uso misto conta menos no nivel do dominio: o sinal vem do caminho e
        # do nome (card K1).
        nota += 15 if uso_misto else 40
        if uso_misto:
            motivos.append(
                f"domínio de uso misto ({dominio_vazamento}): peso menor no domínio"
            )
        else:
            motivos.append(f"domínio de vazamento conhecido ({dominio_vazamento})")

    encontradas = [palavra for palavra in PALAVRAS_SUSPEITAS if palavra in texto]
    if encontradas:
        nota += min(30, 10 * len(encontradas))
        motivos.append("termos suspeitos: " + ", ".join(encontradas[:4]))

    # Termos de exclusão e de contexto da criadora (card 04). A penalização é
    # fixa e simples: ajustar o número aqui muda toda a pontuação.
    exclusoes = [
        " ".join(str(item).split()).lower()
        for item in termos_exclusao or ()
        if str(item).strip()
    ]
    achadas_exclusao = [termo for termo in exclusoes if _nome_em_texto(texto, termo)]
    if achadas_exclusao:
        nota -= min(PENALIDADE_EXCLUSAO * 2, PENALIDADE_EXCLUSAO * len(achadas_exclusao))
        motivos.append(
            "termo de exclusão no resultado: " + ", ".join(achadas_exclusao[:3])
        )
    contexto = [
        " ".join(str(item).split()).lower()
        for item in termos_contexto or ()
        if str(item).strip()
    ]
    achados_contexto = [termo for termo in contexto if _nome_em_texto(texto, termo)]
    if achados_contexto:
        nota += min(BONUS_CONTEXTO * 2, BONUS_CONTEXTO * len(achados_contexto))
        motivos.append(
            "termo de contexto no resultado: " + ", ".join(achados_contexto[:3])
        )

    nota = max(0, min(100, nota))
    # O parâmetro tem o mesmo nome da função de ambiente: quando ele vem
    # nulo, o valor sai do ambiente direto.
    revisao = (
        _env_int("PONTUACAO_LIMIAR_REVISAO", 30)
        if limiar_revisao is None
        else int(limiar_revisao)
    )
    vazamento = (
        _env_int("PONTUACAO_LIMIAR_VAZAMENTO", 60)
        if limiar_vazamento is None
        else int(limiar_vazamento)
    )
    if nota >= vazamento and not sinal_identidade:
        # Nota alta sem nome, @ ou imagem nao prova que o conteudo e dela.
        classificacao = "indefinido"
        motivos.append(
            "sem nome, @ ou imagem da criadora no resultado: fica como indefinido"
        )
    elif nota >= vazamento and tipo_fonte == "rede_social":
        # Post ou video de rede social mostra o @ ou o nome de quem postou: isso
        # nao prova que o conteudo e da criadora. Fica para a revisao humana.
        classificacao = "indefinido"
        motivos.append(
            "rede social: não prova vazamento sozinha, vai para revisão humana"
        )
    elif nota >= vazamento:
        classificacao = "provavel_vazamento"
    elif nota >= revisao:
        classificacao = "indefinido"
    else:
        classificacao = "falso_positivo"

    if not motivos:
        motivos.append("sem sinais de vazamento nas regras atuais")
    return {
        "nota": nota,
        "motivos": motivos,
        "classificacao": classificacao,
        "sinal_identidade": sinal_identidade,
    }
