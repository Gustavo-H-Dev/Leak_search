"""Fila de derrubada: o admin vê os vazados confirmados e o que pode fazer.

O item é o `leak_reports` (link confirmado pela criadora); não há tabela nova de
vazados. As regras de limite (plano, autorização e cota) ficam nesta única
função de serviço, `avaliar`, e são conferidas de novo em toda ação.
"""

from __future__ import annotations

import math
from urllib.parse import urlsplit

from app import db
from app.core import remocao, representacao, tipo_fonte

STATUS = {
    "pendente": "Pendente",
    "em_andamento": "Em andamento",
    "removido": "Removido",
    "recusado": "Recusado",
    "reapareceu": "Reapareceu",
}
STATUS_ORDEM = tuple(STATUS)

TRANSICOES = {
    "pendente": ("em_andamento", "removido", "recusado"),
    "em_andamento": ("removido", "recusado", "reapareceu"),
    "removido": ("reapareceu",),
    "recusado": ("em_andamento",),
    "reapareceu": ("em_andamento", "removido"),
}

CANAIS = {
    "email": "E-mail",
    "formulario": "Formulário",
    "app": "App / plataforma",
    "outro": "Outro",
}

TIPOS = {
    "tube": "Tube",
    "forum": "Fórum",
    "hospedagem": "Hospedagem",
    "telegram": "Telegram",
    "rede_social": "Rede social",
    "google": "Google",
}
TIPOS_ORDEM = tuple(TIPOS)

# Tipo da tela -> camada da escada, usada para achar o escopo da autorização.
CAMADA_POR_TIPO = {
    "tube": "site",
    "forum": "site",
    "hospedagem": "hospedagem",
    "telegram": "telegram",
    "rede_social": "rede_social",
    "google": "google",
}

MOTIVOS = {
    "plano": "Plano sem remoção",
    "cota": "Cota do plano estourada",
    "sem_autorizacao": "Sem autorização",
    "pendente": "Autorização pendente",
    "suspensa": "Autorização suspensa",
    "revogada": "Autorização revogada",
    "vencida": "Autorização vencida",
    "escopo": "Autorização não cobre este tipo de ação",
    "perfil": "Autorização não cobre a conta",
    "midia": "Conteúdo não confirmado",
}

ESTADO_AUTORIZACAO = {
    "sem_autorizacao": "Sem autorização",
    "pendente": "Pendente de assinatura",
    "ativa": "Ativa",
    "suspensa": "Suspensa",
    "revogada": "Revogada",
    "vencida": "Vencida",
}

DOMINIOS_TUBE = {
    "xvideos.com",
    "xnxx.com",
    "pornhub.com",
    "xhamster.com",
    "redtube.com",
    "youporn.com",
    "tube8.com",
    "spankbang.com",
    "eporner.com",
    "motherless.com",
    "erome.com",
    "tnaflix.com",
    "hqporner.com",
    "beeg.com",
    "porn.com",
}
DOMINIOS_GOOGLE = {
    "google.com",
    "google.com.br",
    "google.pt",
    "google.co",
    "googleusercontent.com",
}
DOMINIOS_TELEGRAM = {"t.me", "telegram.me", "telegram.dog"}

POR_PAGINA = 25


class Bloqueado(Exception):
    """Ação barrada por plano, autorização ou cota."""

    def __init__(self, mensagem, avaliacao=None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.avaliacao = avaliacao or {}


def _host(valor) -> str:
    try:
        host = (urlsplit((valor or "").strip()).hostname or "").lower()
    except ValueError:
        host = ""
    return host.removeprefix("www.")


def classificar_tipo(url, tipos_dominio=None) -> str:
    """Um dos tipos da tela, usando só a URL e o cadastro de domínios."""
    host = _host(url)
    if not host:
        return "hospedagem"
    if host in DOMINIOS_GOOGLE or host.startswith("google.") or ".google." in host:
        return "google"
    if host in DOMINIOS_TELEGRAM or host.endswith(".t.me"):
        return "telegram"
    if (
        host in DOMINIOS_TUBE
        or "tube" in host
        or any(nome in host for nome in ("xvideos", "xnxx", "pornhub", "xhamster"))
    ):
        return "tube"
    try:
        dados = tipo_fonte.classificar(url, tipos_dominio=tipos_dominio or {})
    except Exception:
        dados = {}
    fonte = dados.get("tipo_fonte")
    if fonte == "forum":
        return "forum"
    if fonte == "hospedagem_arquivos":
        return "hospedagem"
    if fonte == "rede_social":
        if dados.get("plataforma") == "telegram":
            return "telegram"
        return "rede_social"
    return "hospedagem"


def pode_transicionar(atual, novo) -> bool:
    return (novo or "") in TRANSICOES.get((atual or "pendente").strip(), ())


def proximos_status(atual):
    return [
        {"chave": chave, "rotulo": STATUS[chave]}
        for chave in TRANSICOES.get((atual or "pendente").strip(), ())
    ]


def _tipos_dominio() -> dict:
    try:
        return {
            linha["dominio"]: linha["tipo"]
            for linha in db.listar_dominios_suspeitos()
        }
    except Exception:
        return {}


# --- Regra única de limite ---------------------------------------------------


def contexto_criadora(criadora_id, agora=None) -> dict:
    """Plano, autorização mais recente, perfis ativos e cota de uma criadora."""
    codigo = db.plano_do_usuario(criadora_id) or "gratis"
    plano = db.obter_plano(codigo) or db.obter_plano("gratis") or {}
    autorizacoes = db.listar_autorizacoes(criadora_id)
    autorizacao = autorizacoes[0] if autorizacoes else None
    estado = representacao.situacao(autorizacao, agora)
    perfis = [
        dict(item)
        for item in db.listar_perfis_monitorados(criadora_id, status="ativo")
    ]
    usadas = db.contar_derrubadas_em_uso(criadora_id)
    limite = max(0, int(plano.get("limite_remocao") or 0))
    cota_texto = f"{usadas}/{limite}" if limite else f"{usadas}/sem limite"
    return {
        "criadora_id": criadora_id,
        "plano_codigo": plano.get("plano") or codigo,
        "plano_nome": plano.get("nome") or codigo,
        "permite_remocao": bool(int(plano.get("permite_remocao") or 0)),
        "autorizacao": autorizacao,
        "autorizacao_estado": estado,
        "autorizacao_estado_rotulo": ESTADO_AUTORIZACAO.get(estado, estado),
        "autorizacao_mensagem": (
            "" if estado == "ativa" else representacao.mensagem_do_motivo(estado)
        ),
        "perfis": perfis,
        "limite": limite,
        "usadas": usadas,
        "cota_texto": cota_texto,
    }


def avaliar(criadora_id, tipo, *, status_atual="", agora=None, contexto=None) -> dict:
    """Pode agir neste item? Plano, autorização e cota, nesta ordem.

    É a única função que decide o limite; a tela e todas as ações chamam esta
    função. Devolve `liberado`, `motivo` (código), `motivo_texto`, `detalhe`,
    `bloqueio_tipo` (`plano`, `autorizacao`, `cota` ou vazio) e o contexto.
    """
    ctx = contexto or contexto_criadora(criadora_id, agora)
    tipo = tipo if tipo in TIPOS else "hospedagem"
    base = {
        "liberado": False,
        "motivo": "",
        "motivo_texto": "Liberado",
        "detalhe": "",
        "bloqueio_tipo": "",
        "tipo": tipo,
        "contexto": ctx,
    }
    if not ctx["permite_remocao"]:
        return {
            **base,
            "motivo": "plano",
            "motivo_texto": MOTIVOS["plano"],
            "detalhe": f"O plano {ctx['plano_nome']} é de busca pessoal e não inclui remoção.",
            "bloqueio_tipo": "plano",
        }
    avaliacao = representacao.avaliar_envio(
        ctx["autorizacao"],
        CAMADA_POR_TIPO[tipo],
        perfis_criadora=ctx["perfis"],
        midias_confirmadas=True,
        agora=agora,
    )
    if not avaliacao.get("ok"):
        codigo = avaliacao.get("motivo") or "sem_autorizacao"
        return {
            **base,
            "motivo": codigo,
            "motivo_texto": MOTIVOS.get(codigo, "Autorização inválida"),
            "detalhe": avaliacao.get("mensagem")
            or representacao.mensagem_do_motivo(codigo),
            "bloqueio_tipo": "autorizacao",
        }
    limite = ctx["limite"]
    if (
        limite > 0
        and (status_atual or "pendente") not in ("em_andamento", "removido")
        and ctx["usadas"] >= limite
    ):
        return {
            **base,
            "motivo": "cota",
            "motivo_texto": MOTIVOS["cota"],
            "detalhe": (
                f"Cota usada: {ctx['usadas']}/{limite}. "
                "Conclua ou encerre um item em andamento antes de iniciar outro."
            ),
            "bloqueio_tipo": "cota",
        }
    return {**base, "liberado": True}


# --- Leitura da fila ---------------------------------------------------------


def _texto_email(item) -> str:
    nome = item.get("public_name") or item.get("username") or ""
    try:
        return remocao.gerar_texto(
            "pt",
            nome=nome,
            arroba=item.get("public_handle") or "",
            urls=[item.get("url") or ""],
        )
    except Exception:
        return ""


def _contato(item):
    host = item.get("host") or ""
    if not host:
        return None
    try:
        contato = db.obter_contato_abuso(host)
    except Exception:
        return None
    return dict(contato) if contato else None


def _enriquecer(item, tipos_dominio, contextos, agora):
    status = item.get("derrubada_status") or "pendente"
    if status not in STATUS:
        status = "pendente"
    host = _host(item.get("url"))
    tipo = classificar_tipo(item.get("url"), tipos_dominio)
    criadora_id = item["user_id"]
    if criadora_id not in contextos:
        contextos[criadora_id] = contexto_criadora(criadora_id, agora)
    ctx = contextos[criadora_id]
    avaliacao = avaliar(
        criadora_id,
        tipo,
        status_atual=status,
        agora=agora,
        contexto=ctx,
    )
    item = {
        **item,
        "status": status,
        "status_rotulo": STATUS[status],
        "host": host,
        "tipo": tipo,
        "tipo_rotulo": TIPOS[tipo],
        "criadora_nome": item.get("public_name") or item.get("username") or "",
        "criadora_handle": item.get("public_handle") or item.get("username") or "",
        "avaliacao": avaliacao,
        "liberado": avaliacao["liberado"],
        "pode_lote": avaliacao["liberado"] and pode_transicionar(status, "em_andamento"),
        "proximos_status": proximos_status(status),
    }
    item["pode_agir"] = bool(item["liberado"] and item["proximos_status"])
    item["email_texto"] = _texto_email(item)
    item["contato"] = _contato(item)
    return item


def _grupos(itens, contextos) -> list[dict]:
    grupos: dict[int, dict] = {}
    for item in itens:
        criadora_id = item["user_id"]
        grupo = grupos.get(criadora_id)
        if grupo is None:
            ctx = contextos.get(criadora_id) or contexto_criadora(criadora_id)
            grupo = {
                "criadora_id": criadora_id,
                "nome": item["criadora_nome"],
                "handle": item["criadora_handle"],
                "plano_nome": ctx["plano_nome"],
                "plano_codigo": ctx["plano_codigo"],
                "cota_texto": ctx["cota_texto"],
                "autorizacao_estado_rotulo": ctx["autorizacao_estado_rotulo"],
                "autorizacao_estado": ctx["autorizacao_estado"],
                "autorizacao_mensagem": ctx["autorizacao_mensagem"],
                "itens": [],
            }
            grupos[criadora_id] = grupo
        grupo["itens"].append(item)
    return sorted(grupos.values(), key=lambda grupo: grupo["nome"].lower())


def listar_fila(filtros=None, pagina=1, agora=None, por_pagina=POR_PAGINA) -> dict:
    """Lista, avalia, filtra, resume e pagina os itens da fila de derrubada."""
    filtros = filtros or {}
    tipos_dominio = _tipos_dominio()
    contextos: dict[int, dict] = {}
    itens = [
        _enriquecer(dict(linha), tipos_dominio, contextos, agora)
        for linha in db.listar_itens_derrubada()
    ]

    resumo = {
        "pendentes": sum(1 for item in itens if item["status"] == "pendente"),
        "bloqueados_plano": sum(
            1
            for item in itens
            if not item["liberado"] and item["avaliacao"]["bloqueio_tipo"] == "plano"
        ),
        "bloqueados_autorizacao": sum(
            1
            for item in itens
            if not item["liberado"]
            and item["avaliacao"]["bloqueio_tipo"] == "autorizacao"
        ),
        "bloqueados_cota": sum(
            1
            for item in itens
            if not item["liberado"] and item["avaliacao"]["bloqueio_tipo"] == "cota"
        ),
        "em_andamento": sum(1 for item in itens if item["status"] == "em_andamento"),
        "removidos": sum(1 for item in itens if item["status"] == "removido"),
    }

    criadora = filtros.get("criadora")
    status = (filtros.get("status") or "").strip()
    host = (filtros.get("host") or "").strip().lower()
    situacao = (filtros.get("situacao") or "").strip().lower()
    tipo = (filtros.get("tipo") or "").strip()

    filtrados = []
    for item in itens:
        if criadora and item["user_id"] != int(criadora):
            continue
        if status and status in STATUS and item["status"] != status:
            continue
        if host and host not in item["host"]:
            continue
        if situacao == "liberado" and not item["liberado"]:
            continue
        if situacao == "bloqueado" and item["liberado"]:
            continue
        if tipo and tipo in TIPOS and item["tipo"] != tipo:
            continue
        filtrados.append(item)

    total = len(filtrados)
    total_paginas = max(1, int(math.ceil(total / max(1, por_pagina))))
    try:
        pagina_atual = max(1, int(pagina or 1))
    except (TypeError, ValueError):
        pagina_atual = 1
    pagina_atual = min(pagina_atual, total_paginas)
    inicio = (pagina_atual - 1) * por_pagina
    pagina_itens = filtrados[inicio : inicio + por_pagina]
    for item in pagina_itens:
        try:
            item["eventos"] = db.listar_eventos_derrubada(item["id"])
        except Exception:
            item["eventos"] = []

    criadoras = sorted(
        {
            (item["user_id"], item["criadora_nome"])
            for item in itens
        },
        key=lambda par: par[1].lower(),
    )
    return {
        "itens": pagina_itens,
        "total": total,
        "pagina": pagina_atual,
        "total_paginas": total_paginas,
        "resumo": resumo,
        "grupos": _grupos(pagina_itens, contextos),
        "criadoras": [
            {"id": criadora_id, "nome": nome} for criadora_id, nome in criadoras
        ],
        "status_nomes": STATUS,
        "tipos": TIPOS,
        "canais": CANAIS,
        "motivos": MOTIVOS,
    }


# --- Ações -------------------------------------------------------------------


def executar_status(item_id, novo_status, *, ator=None, canal="", nota="", agora=None):
    """Muda o status de um item, revalidando plano, autorização e cota."""
    if novo_status not in STATUS:
        raise ValueError("Status inválido.")
    item = db.obter_item_derrubada(item_id)
    if item is None:
        raise LookupError("Item não encontrado.")
    atual = item.get("derrubada_status") or "pendente"
    if not pode_transicionar(atual, novo_status):
        raise ValueError(
            "Transição inválida: {} → {}.".format(
                STATUS.get(atual, atual), STATUS.get(novo_status, novo_status)
            )
        )
    tipo = classificar_tipo(item.get("url"), _tipos_dominio())
    avaliacao = avaliar(
        item["user_id"], tipo, status_atual=atual, agora=agora
    )
    if not avaliacao["liberado"]:
        mensagem = avaliacao["motivo_texto"]
        if avaliacao.get("detalhe"):
            mensagem += f". {avaliacao['detalhe']}"
        try:
            db.registrar_auditoria(
                "derrubada_bloqueada",
                actor=ator,
                alvo_tipo="derrubada",
                alvo_id=item_id,
                detalhe=f"{mensagem} Ação pedida: {STATUS[novo_status]}.",
                canal=canal,
                em_nome_de=item["user_id"],
                resultado="bloqueado",
            )
        except Exception:
            pass
        raise Bloqueado(mensagem, avaliacao)
    db.atualizar_derrubada(
        item_id, novo_status, canal=canal, nota=nota, ator=ator
    )
    db.registrar_auditoria(
        "derrubada_status",
        actor=ator,
        alvo_tipo="derrubada",
        alvo_id=item_id,
        detalhe=f"{STATUS.get(atual, atual)} → {STATUS[novo_status]}.",
        canal=canal,
        em_nome_de=item["user_id"],
        resultado=novo_status,
    )
    return {
        "item_id": item_id,
        "status": novo_status,
        "status_rotulo": STATUS[novo_status],
        "avaliacao": avaliacao,
    }


def adicionar_nota(item_id, nota, *, ator=None, canal="") -> bool:
    """Nota no histórico do item. É registro, não muda o status."""
    texto = (nota or "").strip()
    if not texto:
        raise ValueError("Escreva a nota antes de salvar.")
    item = db.obter_item_derrubada(item_id)
    if item is None:
        raise LookupError("Item não encontrado.")
    db.registrar_nota_derrubada(item_id, texto, ator=ator, canal=canal)
    db.registrar_auditoria(
        "derrubada_nota",
        actor=ator,
        alvo_tipo="derrubada",
        alvo_id=item_id,
        detalhe=texto[:300],
        canal=canal,
        em_nome_de=item["user_id"],
        resultado="nota",
    )
    return True


def executar_lote(item_ids, *, ator=None, canal="", nota="", agora=None) -> int:
    """Marca vários itens como em andamento. Só entre itens liberados."""
    ids = []
    for valor in item_ids or []:
        try:
            numero = int(valor)
        except (TypeError, ValueError):
            continue
        if numero > 0 and numero not in ids:
            ids.append(numero)
    if not ids:
        raise ValueError("Escolha pelo menos um item liberado.")
    tipos_dominio = _tipos_dominio()
    contextos: dict[int, dict] = {}
    validados = []
    # Valida todos antes de gravar qualquer um: lote bloqueado não muda nada.
    for item_id in ids:
        item = db.obter_item_derrubada(item_id)
        if item is None:
            raise LookupError(f"Item #{item_id} não encontrado.")
        atual = item.get("derrubada_status") or "pendente"
        tipo = classificar_tipo(item.get("url"), tipos_dominio)
        if item["user_id"] not in contextos:
            contextos[item["user_id"]] = contexto_criadora(item["user_id"], agora)
        avaliacao = avaliar(
            item["user_id"],
            tipo,
            status_atual=atual,
            agora=agora,
            contexto=contextos[item["user_id"]],
        )
        if not avaliacao["liberado"]:
            raise Bloqueado(
                f"Item #{item_id}: {avaliacao['motivo_texto']}.",
                avaliacao,
            )
        if not pode_transicionar(atual, "em_andamento"):
            raise ValueError(
                f"Item #{item_id} não pode ir para Em andamento"
                f" (status atual: {STATUS.get(atual, atual)})."
            )
        validados.append((item, atual))
    for item, atual in validados:
        db.atualizar_derrubada(
            item["id"], "em_andamento", canal=canal, nota=nota, ator=ator
        )
        db.registrar_auditoria(
            "derrubada_lote",
            actor=ator,
            alvo_tipo="derrubada",
            alvo_id=item["id"],
            detalhe=f"{STATUS.get(atual, atual)} → Em andamento (lote).",
            canal=canal,
            em_nome_de=item["user_id"],
            resultado="em_andamento",
        )
    return len(validados)
