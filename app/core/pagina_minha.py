"""Cadastro de uma pagina ou perfil da criadora durante a revisao (card #34).

A validacao e so de formato: nenhuma URL cadastrada e aberta e nenhuma midia e
baixada. A unica excecao ja existente no projeto e a consulta publica da bio do
Instagram ao salvar perfil, que continua em `instagram`/`main`.

Regra de seguranca: o escopo "todo o site" so aparece quando o dominio parece
proprio dela (nao e rede social, hospedagem de arquivos, dominio de vazamento
cadastrado nem dominio de uso misto). Assim um cadastro nunca esconde
vazamentos futuros num site compartilhado.
"""

import os
import re
from urllib.parse import urlsplit

from app import db
from app.core import (
    dominios_suspeitos,
    perfis_monitorados,
    pontuacao,
    tipo_fonte,
    variantes_nome,
)

LIMITE_PADRAO = 20
_ROTULOS_SOCIAIS = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "x": "X",
    "youtube": "YouTube",
    "facebook": "Facebook",
    "reddit": "Reddit",
    "threads": "Threads",
    "snapchat": "Snapchat",
    "twitch": "Twitch",
    "kick": "Kick",
    "bluesky": "Bluesky",
    "linktree": "Linktree",
    "onlyfans": "OnlyFans",
    "privacy": "Privacy",
    "fansly": "Fansly",
    "telegram": "Telegram",
    "pinterest": "Pinterest",
    "tumblr": "Tumblr",
}


def limite_paginas() -> int:
    try:
        return max(
            1, int(os.getenv("PAGINAS_OFICIAIS_LIMITE", str(LIMITE_PADRAO)).strip())
        )
    except (TypeError, ValueError):
        return LIMITE_PADRAO


def rotulo_plataforma(plataforma: str) -> str:
    return _ROTULOS_SOCIAIS.get((plataforma or "").lower(), (plataforma or "").title())


def validar(url: str) -> str:
    """URL http(s) normalizada; levanta ValueError com frase humana."""
    entrada = (url or "").strip()
    if not entrada:
        raise ValueError("Cole o endereço da página que é sua.")
    if len(entrada) > 500:
        raise ValueError("Este endereço é longo demais.")
    if any(caractere.isspace() for caractere in entrada):
        raise ValueError("Este endereço não parece um link de site. Confira e tente de novo.")
    if "://" in entrada:
        esquema = entrada.split("://", 1)[0].strip().lower()
        if esquema not in {"http", "https"}:
            raise ValueError("Use um endereço que comece com https://.")
    normalizada = pontuacao.normalizar_url(entrada)
    if not normalizada or not pontuacao.dominio_de(normalizada):
        raise ValueError("Este endereço não parece um link de site. Confira e tente de novo.")
    return normalizada


def detectar(url: str) -> dict:
    """Diz se o endereco e perfil de rede social ou pagina comum (so texto)."""
    normalizada = validar(url)
    tipo = tipo_fonte.classificar(normalizada)
    dominio = pontuacao.dominio_de(normalizada)
    if tipo["tipo_fonte"] == "rede_social" and tipo.get("perfil_arroba"):
        return {
            "tipo": "perfil",
            "url": normalizada,
            "dominio": dominio,
            "plataforma": tipo["plataforma"],
            "plataforma_rotulo": rotulo_plataforma(tipo["plataforma"]),
            "arroba": tipo["perfil_arroba"],
            "sugestao": "perfil",
            "explicacao": (
                f"Reconhecemos um perfil de {rotulo_plataforma(tipo['plataforma'])}."
            ),
        }
    return {
        "tipo": "pagina",
        "url": normalizada,
        "dominio": dominio,
        "plataforma": "",
        "plataforma_rotulo": "",
        "arroba": "",
        "sugestao": "pagina",
        "explicacao": "Este endereço não parece um perfil de rede social.",
    }


def _tipo_do_dominio(dominio: str) -> dict:
    try:
        cadastrado = db.obter_dominio_suspeito(dominio)
    except Exception:
        cadastrado = None
    if cadastrado:
        return {
            "tipo": cadastrado.get("tipo") or "",
            "uso_misto": bool(cadastrado.get("uso_misto")),
        }
    contexto = dominios_suspeitos.contexto_aprovado()
    return {
        "tipo": (contexto.get("tipos") or {}).get(dominio, ""),
        "uso_misto": False,
    }


def escopo_permitido(dominio: str) -> tuple[bool, str]:
    """Pode cadastrar "todo o site"? Devolve (permitido, frase simples)."""
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return False, "Não conseguimos identificar o site deste endereço."
    if tipo_fonte.plataforma_de(dominio)[0]:
        return (
            False,
            "Este endereço é uma rede social, por isso cadastramos só esta página.",
        )
    cadastrado = _tipo_do_dominio(dominio)
    if cadastrado["uso_misto"] or cadastrado["tipo"] == "hospedagem_arquivos":
        return (
            False,
            "Este endereço é um site compartilhado, por isso cadastramos só esta página.",
        )
    if cadastrado["tipo"] in {"agregador_vazamento", "indice_albuns"}:
        return (
            False,
            "Este endereço é um site de vazamento, por isso cadastramos só esta página.",
        )
    return True, ""


def _contar_paginas(criadora_id: int) -> int:
    try:
        return len(db.listar_paginas_oficiais(criadora_id))
    except Exception:
        return 0


def _marcar_candidatos(
    criadora_id: int,
    url: str,
    candidato_id: int | None,
    *,
    perfil: tuple[str, str] | None = None,
    dominio_site: str = "",
) -> dict:
    """Marca o cartao e os iguais como oficiais; guarda o que desfazer.

    O mesmo perfil pode aparecer em outra URL (``x.com`` e ``twitter.com``) e
    o mesmo site pode ter varias paginas. Sem isso o cartao marcado como seu
    voltava na proxima consulta da fila.
    """
    anteriores: dict[str, str] = {}
    ids: list[int] = []
    normalizada = pontuacao.normalizar_url(url)
    chave_perfil = ""
    if perfil and perfil[0] and perfil[1]:
        chave_perfil = (perfil[0].strip().lower(), perfil[1].strip().lower().lstrip("@"))
    dominio_alvo = (dominio_site or "").strip().lower().removeprefix("www.")
    candidatos = []
    if candidato_id:
        linha = db.obter_candidato(int(candidato_id), criadora_id)
        if linha:
            candidatos.append(dict(linha))
    try:
        todos = db.listar_candidatos(criadora_id)
    except Exception:
        todos = []
    chaves = {c.get("chave_grupo") for c in candidatos if c.get("chave_grupo")}
    for linha in todos:
        item = dict(linha)
        mesma_url = normalizada and pontuacao.normalizar_url(item.get("url") or "") == normalizada
        mesma_chave = item.get("chave_grupo") and item.get("chave_grupo") in chaves
        mesmo_perfil = False
        if chave_perfil:
            fonte = tipo_fonte.classificar(item.get("url") or "")
            mesmo_perfil = (
                (fonte.get("plataforma") or "").strip().lower(),
                (fonte.get("perfil_arroba") or "").strip().lower().lstrip("@"),
            ) == chave_perfil
        mesmo_dominio = bool(dominio_alvo) and (
            (item.get("dominio") or "").strip().lower().removeprefix("www.")
            == dominio_alvo
        )
        if mesma_url or mesma_chave or mesmo_perfil or mesmo_dominio:
            candidatos.append(item)
    vistos = set()
    for item in candidatos:
        if item["id"] in vistos:
            continue
        vistos.add(item["id"])
        anteriores[str(item["id"])] = item.get("status") or "pending"
        db.atualizar_status_candidato(item["id"], criadora_id, "official")
        ids.append(item["id"])
    return {"anteriores": anteriores, "ids": ids}


def cadastrar(
    criadora_id: int,
    url: str,
    *,
    modo: str = "",
    candidato_id: int | None = None,
    ator: dict | None = None,
    em_nome_de: int | None = None,
    ip: str = "",
) -> dict:
    """Cadastra a pagina/perfil e tira os cartoes relacionados da fila.

    `modo` aceita `perfil`, `pagina` ou `site`. Vazio decide pelo formato:
    perfil quando for rede social conhecida, pagina nos demais casos.
    """
    dados = detectar(url)
    if modo not in {"perfil", "pagina", "site"}:
        modo = "perfil" if dados["tipo"] == "perfil" else "pagina"
    if modo == "perfil" and dados["tipo"] != "perfil":
        raise ValueError("Este endereço não é um perfil de rede social.")
    if modo == "site":
        permitido, frase = escopo_permitido(dados["dominio"])
        if not permitido:
            raise ValueError(frase)
        alvo = f"https://{dados['dominio']}"
    else:
        alvo = dados["url"]

    ja_cadastrada = any(
        pontuacao.normalizar_url(pagina["url"]) == pontuacao.normalizar_url(alvo)
        for pagina in db.listar_paginas_oficiais(criadora_id)
    )
    if _contar_paginas(criadora_id) >= limite_paginas() and not ja_cadastrada:
        raise ValueError(
            f"Você chegou ao limite de {limite_paginas()} páginas cadastradas. "
            "Remova uma página antiga para adicionar outra."
        )

    criado_perfil = False
    criado_pagina = False
    if modo == "perfil":
        try:
            criado_perfil = perfis_monitorados.salvar_perfil(
                criadora_id, dados["plataforma"], dados["arroba"]
            )
        except ValueError:
            # Perfil ja cadastrado: segue marcando o cartao como dela.
            criado_perfil = False
        variantes = (
            variantes_nome.variantes_dos_arrobas([dados["arroba"]])
            if criado_perfil
            else []
        )
        if variantes:
            perfis_monitorados.salvar_variantes(criadora_id, variantes)
        ja_cadastrada = any(
            pontuacao.normalizar_url(pagina["url"])
            == pontuacao.normalizar_url(dados["url"])
            for pagina in db.listar_paginas_oficiais(criadora_id)
        )
    if not ja_cadastrada:
        db.adicionar_pagina_oficial(
            criadora_id,
            alvo,
            dados["dominio"],
            origem="revisao_pagina",
        )
        criado_pagina = True

    marcados = _marcar_candidatos(
        criadora_id,
        alvo,
        candidato_id,
        perfil=(
            (dados["plataforma"], dados["arroba"])
            if dados["tipo"] == "perfil"
            else None
        ),
        dominio_site=dados["dominio"] if modo == "site" else "",
    )
    detalhe = (
        f"modo {modo} · url {alvo}"
        + (f" · candidato {candidato_id}" if candidato_id else "")
        + (f" · em nome de {em_nome_de}" if em_nome_de else "")
    )
    try:
        db.registrar_auditoria(
            "pagina_minha",
            actor=ator,
            alvo_tipo="criadora",
            alvo_id=str(criadora_id),
            detalhe=detalhe,
            ip=ip,
            em_nome_de=em_nome_de,
        )
    except Exception:
        pass
    return {
        "mensagem": (
            "Esta página já está cadastrada. Marcamos o item como seu."
            if ja_cadastrada
            else "Pronto! Cadastramos e tiramos da sua lista."
        ),
        "ja_cadastrada": ja_cadastrada,
        "modo": modo,
        "url": alvo,
        "dominio": dados["dominio"],
        "criado_perfil": criado_perfil,
        "criado_pagina": criado_pagina,
        "anteriores": marcados["anteriores"],
        "ids": marcados["ids"],
    }


def desfazer(criadora_id: int, dados: dict) -> int:
    """Reverte o cadastro e volta os cartoes ao status anterior."""
    revertidos = 0
    for chave, anterior in (dados.get("anteriores") or {}).items():
        try:
            candidato_id = int(chave)
        except (TypeError, ValueError):
            continue
        if anterior not in db.STATUS_CANDIDATO:
            continue
        db.atualizar_status_candidato(candidato_id, criadora_id, anterior)
        revertidos += 1
    if dados.get("criado_pagina") and dados.get("url"):
        try:
            db.remover_pagina_oficial(criadora_id, dados["url"])
        except Exception:
            pass
    return revertidos


def reabrir_itens(criadora_id: int, alvo: str) -> int:
    """Ao remover um cadastro, devolve a fila os itens que tinham saido."""
    normalizado = pontuacao.normalizar_url(alvo)
    if not normalizado:
        return 0
    reabertos = 0
    for linha in db.listar_candidatos(criadora_id, status="official"):
        item = dict(linha)
        url = pontuacao.normalizar_url(item.get("url") or "")
        if url == normalizado or url.startswith(normalizado.rstrip("/") + "/"):
            db.atualizar_status_candidato(item["id"], criadora_id, "pending")
            reabertos += 1
    return reabertos
