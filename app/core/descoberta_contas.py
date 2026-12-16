"""Descoberta das contas oficiais da criadora pelo TinyFish Fetch.

Antes, cada plataforma custava uma busca no SerpApi. Agora o @ informado vira
o endereço do perfil em cada site oficial (modelo configurado em
`plataformas_perfil`, editável pelo admin), os endereços são lidos em lote pelo
TinyFish Fetch (até 10 URLs por chamada) e a criadora confirma o que é dela.

O SerpApi só entra como reserva para os sites bloqueados ou inconclusivos, e só
quando ainda há cota. Cada site guarda qual provedor o resolveu.

O escrito aqui nunca derruba o cadastro: qualquer falha vira estado
inconclusivo com aviso, e a criadora segue para salvar o @ manualmente.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from app import db
from app.core import perfil_publico, perfis_monitorados, plataformas_perfil, serpapi, tinyfish

logger = logging.getLogger(__name__)

ETAPA_DESCOBERTA = "Descoberta de contas"
PROVEDOR_FETCH = "tinyfish_fetch"
PROVEDOR_SERPAPI = "serpapi"
PROVEDOR_BIO = "link_da_bio"
PROVEDOR_SALVO = "perfil_salvo"
PROVEDOR_NENHUM = "nenhum"

STATUS_ENCONTRADA = "encontrada"
STATUS_NAO_ENCONTRADA = "nao_encontrada"
STATUS_INCONCLUSIVA = "inconclusiva"
STATUS_CONFIRMADA = "confirmada"
STATUS_REJEITADA = "rejeitada"

# Erros por URL do Fetch que provam que o perfil não existe.
_CODIGOS_NAO_ENCONTRADO = {"page_not_found"}
_HTTP_NAO_ENCONTRADO = {404, 410}
_IMAGENS_AVATAR = ("avatar", "profile_pic", "profile-pic", "profilepic", "pfp")
# Páginas que listam só os links escolhidos pela criadora.
_PLATAFORMAS_BIO = {"linktree", "redlinks"}
MAX_SUGESTOES_BIO = 10

CHAVE_COTA_SERPAPI = "serpapi_cota_cache"
COTA_CACHE_MINUTOS = 10

TEXTOS = {
    "link_da_bio": "Link da bio do seu perfil",
    "fetch": "leitura da página pública",
    "serpapi": "busca do perfil",
    "aviso_indisponivel": (
        "Não conseguimos ler os perfis agora. Confira o @ ou o link antes de "
        "confirmar, ou salve sem buscar."
    ),
    "limite_fetch": (
        "O limite de leitura de páginas foi atingido agora. Tente de novo mais "
        "tarde ou salve o @ abaixo."
    ),
    "limite_dia": (
        "O limite diário de leitura de páginas foi atingido. Tente de novo "
        "amanhã ou salve o @ abaixo."
    ),
}


def _texto(seletor: str) -> str:
    return " ".join(str(seletor or "").split())


# --- Fase 1: sites oficiais --------------------------------------------------


def plataformas_ativas(alvos=None) -> list[str]:
    """Sites oficiais oferecidos e ligados no registro de plataformas."""
    registro = plataformas_perfil.registro()
    ordem = list(alvos or perfis_monitorados.PLATAFORMAS_OFERECIDAS)
    return [
        chave
        for chave in ordem
        if chave in registro and registro[chave].get("ativo", True)
    ]


def urls_candidatas(arroba: str, alvos=None) -> list[dict]:
    """Um endereço de perfil por site oficial ativo, montado pelo modelo."""
    arroba = perfis_monitorados.normalizar_arroba(arroba)
    candidatas = []
    for chave in plataformas_ativas(alvos):
        try:
            arroba_valido = plataformas_perfil.validar_arroba(chave, arroba)
            url = plataformas_perfil.url_do_perfil(chave, arroba_valido)
        except ValueError:
            # O @ não tem o formato aceito pelo site (ex.: X acima de 15).
            continue
        if not url:
            continue
        candidatas.append(
            {
                "plataforma": chave,
                "plataforma_nome": plataformas_perfil.obter(chave)["nome"],
                "arroba": arroba_valido,
                "url": url,
            }
        )
    return candidatas


def _marcador(plataforma: str, arroba: str) -> str:
    try:
        dados = plataformas_perfil.obter(plataforma)
    except ValueError:
        dados = {}
    return (str(dados.get("marcador") or "").strip() or arroba).lower()


def _texto_da_pagina(resultado: dict, incluir_url: bool = False) -> str:
    """Texto lido da página. O endereço montado só entra quando pedido.

    O endereço do perfil já tem o @ (ele foi montado com o @). Contar o
    endereço como prova fazia qualquer página aberta virar "conta encontrada",
    inclusive bloqueio ou login. Páginas de bio (Linktree, Redlinks) são
    listas de links e podem não mostrar o @ no texto, então nelas o endereço
    ainda vale.
    """
    partes = [
        str(resultado.get("title") or ""),
        str(resultado.get("description") or ""),
    ]
    if incluir_url:
        partes.extend(
            [
                str(resultado.get("url") or ""),
                str(resultado.get("final_url") or ""),
            ]
        )
    texto = resultado.get("text")
    if isinstance(texto, str):
        partes.append(texto[:30000])
    return " ".join(partes).lower()


def _avatar(resultado: dict) -> str:
    imagens = [
        url
        for url in (resultado.get("image_links") or [])
        if isinstance(url, str) and url.startswith(("http://", "https://"))
    ]
    for url in imagens:
        if any(marca in url.lower() for marca in _IMAGENS_AVATAR):
            return url
    return imagens[0] if imagens else ""


def _classificar(
    plataforma: str,
    arroba: str,
    url: str,
    resultado: dict | None = None,
    erro: dict | None = None,
) -> dict:
    """encontrada (página com o @), nao_encontrada (404) ou inconclusiva."""
    if erro is not None:
        codigo = str(erro.get("error") or "")
        try:
            http = int(erro.get("status") or 0)
        except (TypeError, ValueError):
            http = 0
        if codigo in _CODIGOS_NAO_ENCONTRADO or (
            codigo == "target_http_error" and http in _HTTP_NAO_ENCONTRADO
        ):
            return {"status": STATUS_NAO_ENCONTRADA, "motivo": codigo or "não encontrado"}
        return {"status": STATUS_INCONCLUSIVA, "motivo": codigo or "erro na leitura"}

    if not isinstance(resultado, dict):
        return {"status": STATUS_INCONCLUSIVA, "motivo": "sem resposta"}

    # Página de erro da plataforma ("Profile isn't available", "Couldn't find
    # this account") não é conta. O texto é conferido só no início: é onde a
    # mensagem de erro aparece.
    texto = resultado.get("text")
    inicio = texto[:1500] if isinstance(texto, str) else ""
    if (
        perfil_publico.sem_perfil(resultado.get("title"))
        or perfil_publico.sem_perfil(resultado.get("description"))
        or perfil_publico.sem_perfil(inicio, incluir_corpo=True)
    ):
        return {"status": STATUS_NAO_ENCONTRADA, "motivo": "página sem o perfil"}

    # Bloqueio, login ou página da marca não são conta: o @ pode estar só no
    # endereço montado (ex.: "Acesso Bloqueado — Privacy" no lugar do perfil).
    if (
        perfil_publico.pagina_bloqueada(resultado.get("title"))
        or perfil_publico.pagina_bloqueada(resultado.get("description"))
        or perfil_publico.pagina_bloqueada(inicio, incluir_corpo=True)
        or perfil_publico.titulo_generico(resultado.get("title"))
    ):
        return {"status": STATUS_INCONCLUSIVA, "motivo": "página bloqueada"}

    marcador = _marcador(plataforma, arroba)
    texto_pagina = _texto_da_pagina(
        resultado, incluir_url=plataforma in _PLATAFORMAS_BIO
    )
    if not marcador or marcador not in texto_pagina:
        # Página abriu, mas não mostra o perfil: login, marca ou bloqueio.
        return {"status": STATUS_INCONCLUSIVA, "motivo": "página sem o perfil"}
    return {
        "status": STATUS_ENCONTRADA,
        "motivo": "",
        "nome": _texto(resultado.get("title"))[:200],
        "link": str(resultado.get("final_url") or resultado.get("url") or url)[:500],
        "avatar": _avatar(resultado),
    }


def _links_da_bio(
    resultados: list[dict],
    candidatas: list[dict],
    existentes: set,
    arroba_informado: str = "",
) -> list[dict]:
    """Contas em outras plataformas citadas nos links da bio dos perfis achados.

    Página de perfil comum devolve todos os links do HTML (contas sugeridas,
    rodapé, navegação). Nesses casos só entra o mesmo @ informado. Links de
    páginas de bio (Linktree, Redlinks) são escolhidos pela criadora e podem
    apontar para outro @.
    """
    ja_vistas = {(item["plataforma"], item["arroba"]) for item in candidatas}
    oferecidas = set(perfis_monitorados.PLATAFORMAS_OFERECIDAS)
    alvo = perfis_monitorados.normalizar_arroba(arroba_informado)
    sugestoes: list[dict] = []
    for resultado in resultados:
        origem = plataformas_perfil.detectar(
            str(resultado.get("final_url") or resultado.get("url") or "")
        )
        plataforma_origem = origem.get("plataforma") if origem else ""
        for link in resultado.get("links") or []:
            if not isinstance(link, str):
                continue
            detectado = plataformas_perfil.detectar(link)
            if not detectado:
                continue
            plataforma_link = detectado["plataforma"]
            if plataforma_link not in oferecidas:
                continue
            if plataforma_origem not in _PLATAFORMAS_BIO and detectado["arroba"] != alvo:
                continue
            if plataforma_origem in _PLATAFORMAS_BIO and plataforma_link == plataforma_origem:
                continue
            chave = (plataforma_link, detectado["arroba"])
            if chave in ja_vistas or chave in existentes:
                continue
            ja_vistas.add(chave)
            sugestoes.append(
                {
                    "plataforma": detectado["plataforma"],
                    "plataforma_nome": detectado.get("plataforma_nome")
                    or plataformas_perfil.PLATAFORMAS_OFERECIDAS.get(
                        detectado["plataforma"], detectado["plataforma"]
                    ),
                    "arroba": detectado["arroba"],
                    "url": detectado.get("link") or link,
                    "link": detectado.get("link") or link,
                    "nome": "",
                    "avatar": "",
                    "provedor": PROVEDOR_BIO,
                }
            )
            if len(sugestoes) >= MAX_SUGESTOES_BIO:
                return sugestoes
    return sugestoes


# --- Fase 5: fallback com o SerpApi -----------------------------------------


def _serpapi_configurado() -> bool:
    return bool(os.getenv("SERPAPI_API_KEY", "").strip())


def _cota_em_cache() -> int | None:
    try:
        bruto = db.obter_configuracao(CHAVE_COTA_SERPAPI, "")
    except Exception:
        return None
    if not bruto:
        return None
    try:
        dados = json.loads(bruto)
        quando = datetime.fromisoformat(str(dados.get("em") or ""))
        if quando.tzinfo is None:
            quando = quando.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    if datetime.now(timezone.utc) - quando > timedelta(minutes=COTA_CACHE_MINUTOS):
        return None
    try:
        return int(dados.get("restantes") or 0)
    except (TypeError, ValueError):
        return None


def _guardar_cota(restantes: int) -> None:
    try:
        db.salvar_configuracao(
            CHAVE_COTA_SERPAPI,
            json.dumps(
                {
                    "em": datetime.now(timezone.utc).isoformat(),
                    "restantes": max(0, int(restantes)),
                }
            ),
        )
    except Exception:
        logger.warning("Não foi possível guardar a cota da SerpApi", exc_info=True)


def serpapi_tem_cota() -> bool:
    """True só quando há chave e a conta informa saldo de buscas."""
    if not _serpapi_configurado():
        return False
    em_cache = _cota_em_cache()
    if em_cache is not None:
        return em_cache > 0
    try:
        status = serpapi.obter_status_conta()
        restantes = int(status.get("total_searches_left") or 0)
    except Exception:
        # Sem confirmação de cota não gasta a reserva.
        return False
    _guardar_cota(restantes)
    return restantes > 0


def _descontar_cota() -> None:
    restantes = _cota_em_cache()
    if restantes is not None:
        _guardar_cota(max(0, restantes - 1))


def _fallback_serpapi(plataforma: str, arroba: str, criadora_id: int) -> dict | None:
    """Tenta só o site inconclusivo, com o provedor já configurado da plataforma."""
    try:
        dados = perfil_publico.consultar(plataforma, arroba, criadora_id=criadora_id)
    except perfil_publico.LimiteDeTentativas:
        raise
    except Exception:
        logger.info("Reserva sem resposta para %s @%s", plataforma, arroba)
        return None
    fonte = str(dados.get("fonte") or "")
    consumiu = "serpapi" in fonte.lower()
    if consumiu:
        _registrar_consumo(criadora_id, PROVEDOR_SERPAPI, 1)
        _descontar_cota()
    if dados.get("estado") != "encontrado":
        return {
            "status": STATUS_INCONCLUSIVA,
            "motivo": str(dados.get("aviso") or "reserva sem resultado")[:200],
            "consumiu": consumiu,
            "provedor": PROVEDOR_SERPAPI if consumiu else PROVEDOR_NENHUM,
        }
    return {
        "status": STATUS_ENCONTRADA,
        "motivo": "",
        "nome": str(dados.get("nome") or "")[:200],
        "link": str(dados.get("link") or "")[:500],
        "foto": str(dados.get("foto") or ""),
        "consumiu": consumiu,
        "provedor": PROVEDOR_SERPAPI if consumiu else (fonte or PROVEDOR_NENHUM),
    }


# --- Consumo -----------------------------------------------------------------


def _registrar_consumo(criadora_id: int, provedor: str, quantidade: int) -> None:
    try:
        db.registrar_consumo_api(criadora_id, ETAPA_DESCOBERTA, provedor, quantidade)
    except Exception:
        logger.warning("Não foi possível registrar o consumo da descoberta", exc_info=True)


def _persistir(criadora_id: int, arroba_informado: str, cand: dict) -> int | None:
    try:
        return db.registrar_perfil_descoberta(
            criadora_id,
            arroba_informado,
            cand.get("plataforma", ""),
            cand.get("arroba", ""),
            cand.get("url", ""),
            cand.get("status", ""),
            provedor=cand.get("provedor", ""),
            nome=cand.get("nome", ""),
            link=cand.get("link", ""),
            motivo=cand.get("motivo", ""),
            consumo=int(cand.get("consumo") or 0),
        )
    except Exception:
        logger.warning("Não foi possível guardar a descoberta do perfil", exc_info=True)
        return None


def _item_publico(cand: dict, existentes: set) -> dict:
    chave = (cand["plataforma"], cand["arroba"])
    foto = str(cand.get("foto") or "")
    if not foto and cand.get("avatar"):
        foto = perfil_publico.avatar_da_descoberta(
            cand["plataforma"], cand["arroba"], cand["avatar"]
        )
    return {
        "id": cand.get("id") or 0,
        "plataforma": cand["plataforma"],
        "plataforma_nome": cand["plataforma_nome"],
        "arroba": cand["arroba"],
        "nome": str(cand.get("nome") or ""),
        "foto": foto,
        "link": cand.get("link") or cand.get("url") or "",
        "ja_salvo": chave in existentes,
        "estado": "encontrado",
        "consulta": True,
        "provedor": str(cand.get("provedor") or ""),
        "fonte": cand.get("fonte") or "",
    }


# --- Fase 2/3/4: serviço de descoberta --------------------------------------


def descobrir(arroba: str, criadora_id: int, alvos=None) -> dict:
    """Monta as URLs, lê pelo TinyFish Fetch e devolve o que confirmar."""
    arroba_informado = perfis_monitorados.normalizar_arroba(arroba)
    candidatas = urls_candidatas(arroba_informado, alvos)

    existentes: dict[tuple[str, str], dict] = {}
    try:
        for perfil in db.listar_perfis_monitorados(criadora_id):
            existentes[(perfil["plataforma"], perfil["arroba"])] = dict(perfil)
    except Exception:
        existentes = {}
    chaves_salvas = set(existentes)

    consumido_fetch = 0
    consumido_serpapi = 0
    aviso = ""
    respostas: list[dict] = []

    # Perfil já salvo volta marcado, sem gastar leitura.
    para_ler: list[dict] = []
    for cand in candidatas:
        if (cand["plataforma"], cand["arroba"]) in chaves_salvas:
            perfil = existentes[(cand["plataforma"], cand["arroba"])]
            cand.update(
                {
                    "status": STATUS_CONFIRMADA,
                    "motivo": "",
                    "nome": str(perfil.get("nome") or ""),
                    "link": cand.get("url") or "",
                    "foto": "",
                    "provedor": PROVEDOR_SALVO,
                    "consumo": 0,
                }
            )
        else:
            para_ler.append(cand)

    if para_ler:
        if not tinyfish.configurada():
            aviso = TEXTOS["aviso_indisponivel"]
            for cand in para_ler:
                cand.update(
                    {
                        "status": STATUS_INCONCLUSIVA,
                        "motivo": "TinyFish não configurado",
                        "provedor": PROVEDOR_NENHUM,
                        "consumo": 0,
                    }
                )
        else:
            resposta = {"results": [], "errors": [], "urls_consultadas": 0}
            try:
                resposta = tinyfish.buscar_paginas(
                    [cand["url"] for cand in para_ler],
                    finalidade=(
                        "Conferir se o perfil público com o @ informado existe "
                        "no site oficial da criadora"
                    ),
                )
            except tinyfish.TinyFishLimiteDiario as erro:
                aviso = TEXTOS["limite_dia"]
                logger.info("Descoberta sem Fetch: %s", erro)
            except tinyfish.TinyFishSemCreditos as erro:
                aviso = TEXTOS["limite_fetch"]
                logger.warning("Descoberta sem Fetch: %s", erro)
            except tinyfish.TinyFishLimiteTaxa as erro:
                aviso = TEXTOS["limite_fetch"]
                logger.warning(
                    "Descoberta sem Fetch (429, espera %.0fs): %s",
                    erro.retry_after,
                    erro,
                )
            except Exception as erro:
                aviso = TEXTOS["aviso_indisponivel"]
                logger.warning("Descoberta sem Fetch: %s", erro)

            consumido_fetch = int(resposta.get("urls_consultadas") or 0)
            if consumido_fetch:
                _registrar_consumo(criadora_id, PROVEDOR_FETCH, consumido_fetch)

            # Casa cada resposta pela URL, nunca pela posição.
            por_url: dict[str, tuple[str, dict]] = {}
            for item in resposta.get("results") or []:
                if not isinstance(item, dict):
                    continue
                for chave_url in (item.get("url"), item.get("final_url")):
                    if chave_url:
                        por_url[str(chave_url)] = ("resultado", item)
            for item in resposta.get("errors") or []:
                if isinstance(item, dict) and item.get("url"):
                    por_url[str(item.get("url"))] = ("erro", item)

            for cand in para_ler:
                tipo, bruto = por_url.get(cand["url"], ("", None))
                classif = _classificar(
                    cand["plataforma"],
                    cand["arroba"],
                    cand["url"],
                    resultado=bruto if tipo == "resultado" else None,
                    erro=bruto if tipo == "erro" else None,
                )
                cand.update(
                    {
                        "status": classif["status"],
                        "motivo": classif.get("motivo", ""),
                        "nome": classif.get("nome", ""),
                        "link": classif.get("link", ""),
                        "avatar": classif.get("avatar", ""),
                        "foto": "",
                        "provedor": PROVEDOR_FETCH
                        if classif["status"] == STATUS_ENCONTRADA
                        else PROVEDOR_NENHUM,
                        "consumo": 1,
                    }
                )
                if classif["status"] == STATUS_ENCONTRADA:
                    respostas.append(bruto)

    # Fase 5: só os inconclusivos tentam o SerpApi, e só com cota.
    pendentes_serpapi = [
        cand for cand in candidatas if cand.get("status") == STATUS_INCONCLUSIVA
    ]
    if pendentes_serpapi and serpapi_tem_cota():
        for cand in pendentes_serpapi:
            try:
                reserva = _fallback_serpapi(
                    cand["plataforma"], cand["arroba"], criadora_id
                )
            except perfil_publico.LimiteDeTentativas:
                aviso = (
                    "Você já consultou vários perfis hoje. Confirme o @ ou salve "
                    "sem buscar."
                )
                break
            if not reserva:
                continue
            if reserva.get("consumiu"):
                consumido_serpapi += 1
            cand["provedor"] = reserva.get("provedor") or cand.get("provedor")
            cand["status"] = reserva["status"]
            if reserva["status"] == STATUS_ENCONTRADA:
                cand["nome"] = reserva.get("nome", "")
                cand["link"] = reserva.get("link") or cand.get("url", "")
                cand["foto"] = reserva.get("foto", "")
                cand["avatar"] = ""
                cand["motivo"] = ""
                cand["consumo"] = 1 if reserva.get("consumiu") else 0
            else:
                cand["motivo"] = reserva.get("motivo", cand.get("motivo", ""))

    # Sugestões a partir dos links da bio dos perfis encontrados.
    sugestoes = _links_da_bio(
        respostas, candidatas, chaves_salvas, arroba_informado
    )

    # Fase 4: guarda cada site checado (status, provedor, data e consumo).
    for cand in candidatas:
        cand["id"] = _persistir(criadora_id, arroba_informado, cand) or 0
    for sugestao in sugestoes:
        sugestao["status"] = STATUS_ENCONTRADA
        sugestao["provedor"] = PROVEDOR_BIO
        sugestao["consumo"] = 0
        sugestao["id"] = _persistir(criadora_id, arroba_informado, sugestao) or 0

    encontrados = [
        _item_publico(cand, chaves_salvas)
        for cand in candidatas
        if cand.get("status") in {STATUS_ENCONTRADA, STATUS_CONFIRMADA}
    ]
    sugestoes_publicas = [
        _item_publico(item, chaves_salvas) for item in sugestoes
    ]
    nao_encontradas = [
        cand["plataforma_nome"]
        for cand in candidatas
        if cand.get("status") == STATUS_NAO_ENCONTRADA
    ]
    inconclusivas = [
        cand["plataforma_nome"]
        for cand in candidatas
        if cand.get("status") == STATUS_INCONCLUSIVA
    ]
    if not aviso and not encontrados and not sugestoes_publicas:
        aviso = (
            TEXTOS["aviso_indisponivel"]
            if inconclusivas
            else "Não encontramos esse @ agora. Confira o @ ou cole o link do perfil."
        )
    return {
        "ok": True,
        "arroba": arroba_informado,
        "encontrados": encontrados,
        "sugestoes": sugestoes_publicas,
        "nao_encontradas": nao_encontradas,
        "inconclusivas": inconclusivas,
        "aviso": aviso,
        "consumo": {
            PROVEDOR_FETCH: consumido_fetch,
            PROVEDOR_SERPAPI: consumido_serpapi,
        },
    }


# --- Confirmação da criadora -------------------------------------------------


def confirmar_conta(descoberta_id: int, criadora_id: int) -> dict:
    """A criadora disse "sim, é minha": salva o perfil e marca confirmada."""
    registro = db.obter_perfil_descoberta(descoberta_id, criadora_id)
    if not registro:
        raise ValueError("Conta não encontrada.")
    if registro.get("status") == STATUS_REJEITADA:
        raise ValueError("Essa conta foi marcada como não sua.")
    plataforma = registro["plataforma"]
    arroba = registro["arroba"]
    perfis_monitorados.salvar_perfil(criadora_id, plataforma, arroba)
    perfil = next(
        (
            item
            for item in db.listar_perfis_monitorados(criadora_id)
            if item["plataforma"] == plataforma and item["arroba"] == arroba
        ),
        None,
    )
    resumo = {
        "nome": registro.get("nome") or "",
        "link": registro.get("link") or registro.get("url") or "",
        "fonte": registro.get("provedor") or "",
        "confirmado_em": datetime.now(timezone.utc).isoformat(),
    }
    if perfil:
        db.confirmar_perfil_monitorado(
            perfil["id"],
            criadora_id,
            "com_descoberta",
            json.dumps(resumo, ensure_ascii=False),
        )
    db.atualizar_status_perfil_descoberta(
        descoberta_id, criadora_id, STATUS_CONFIRMADA
    )
    return registro


def rejeitar_conta(descoberta_id: int, criadora_id: int) -> bool:
    registro = db.obter_perfil_descoberta(descoberta_id, criadora_id)
    if not registro:
        return False
    return db.atualizar_status_perfil_descoberta(
        descoberta_id, criadora_id, STATUS_REJEITADA
    )
