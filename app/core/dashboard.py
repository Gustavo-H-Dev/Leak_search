"""Resumo do dashboard da criadora.

A regra de prioridade mora só aqui: a tela recebe o resultado pronto e não
decide nada. Todos os textos são em linguagem simples, sem jargão.

Ordem da situação:
1. Precisa de você  (há tarefa que só ela pode fazer)
2. Tem novidades    (achados novos ou conteúdo que voltou)
3. Estamos cuidando (há remoção em andamento)
4. Procurando pela primeira vez (nenhuma busca concluída)
5. Tudo sob controle
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import db
from app.core import agendamento, representacao

FUSO = ZoneInfo("America/Sao_Paulo")
CACHE_SEGUNDOS = 15

SITUACOES = {
    "precisa": {
        "titulo": "Precisa de você",
        "texto": "Tem uma decisão que só você pode tomar. Leva poucos minutos.",
        "tom": "alerta",
    },
    "novidades": {
        "titulo": "Tem novidades",
        "texto": "A busca encontrou algo novo para você olhar.",
        "tom": "info",
    },
    "cuidando": {
        "titulo": "Estamos cuidando",
        "texto": "Sua remoção está em andamento. Você acompanha por aqui.",
        "tom": "info",
    },
    "primeira": {
        "titulo": "Procurando pela primeira vez",
        "texto": "A primeira busca está a caminho. Assim que terminar, aparece aqui.",
        "tom": "neutro",
    },
    "calmo": {
        "titulo": "Tudo sob controle",
        "texto": "Nada precisa de você agora. Nós cuidamos do resto.",
        "tom": "sucesso",
    },
}

_cache: dict[tuple[str, int], tuple[float, dict]] = {}


def _chave_cache(criadora_id: int) -> tuple[str, int]:
    # Inclui o banco para não misturar resumos entre ambientes de teste.
    return (str(getattr(db, "CAMINHO_DB", "")), int(criadora_id))


def limpar_cache(criadora_id: int | None = None) -> None:
    if criadora_id is None:
        _cache.clear()
    else:
        _cache.pop(_chave_cache(criadora_id), None)


def situacao_de(tarefas, contadores, busca) -> dict:
    """Aplica a prioridade. Função pura, testada com todas as combinações."""
    chave = "calmo"
    if tarefas:
        chave = "precisa"
    elif contadores.get("para_ver") or contadores.get("voltaram"):
        chave = "novidades"
    elif contadores.get("em_andamento"):
        chave = "cuidando"
    elif not busca.get("ultima"):
        chave = "primeira"
    return {"chave": chave, **SITUACOES[chave]}


def montar_tarefas(
    *,
    novos: int,
    perfis_para_confirmar: int,
    mensagens_operador: int,
    aprovacoes: int,
    autorizacao_ativa: bool,
) -> list[dict]:
    """Até três tarefas, na ordem de impacto para a criadora."""
    tarefas = []
    if novos:
        tarefas.append(
            {
                "chave": "revisar",
                "titulo": "Decidir o que é seu",
                "texto": f"{novos} achado(s) esperando a sua palavra.",
                "acao": "Comece por 10",
                "href": "/revisao",
            }
        )
    if perfis_para_confirmar:
        tarefas.append(
            {
                "chave": "perfis",
                "titulo": "Confirmar seus perfis",
                "texto": "A conferência venceu; leva um toque.",
                "acao": "Confirmar",
                "href": "/conta?secao=perfis#conferencia-perfis",
            }
        )
    if mensagens_operador:
        tarefas.append(
            {
                "chave": "operador",
                "titulo": "Responder a equipe",
                "texto": "Há uma pergunta esperando você.",
                "acao": "Responder",
                "href": "/precisa-de-voce#responder-operador",
            }
        )
    if aprovacoes:
        tarefas.append(
            {
                "chave": "aprovacoes",
                "titulo": "Aprovar uma ação de maior impacto",
                "texto": "A equipe só segue depois do seu sim.",
                "acao": "Revisar",
                "href": "/precisa-de-voce#aprovar-acoes",
            }
        )
    if not autorizacao_ativa:
        tarefas.append(
            {
                "chave": "autorizacao",
                "titulo": "Confirmar a autorização",
                "texto": "Sem ela, a equipe não registra envios em seu nome.",
                "acao": "Ver autorização",
                "href": "/conta?secao=autorizacao",
            }
        )
    return tarefas[:3]


def _formatar_quando(iso: str | None, agora: datetime) -> str:
    if not iso:
        return ""
    try:
        momento = datetime.fromisoformat(str(iso)).astimezone(FUSO)
    except (TypeError, ValueError):
        return ""
    hoje = agora.astimezone(FUSO).date()
    dia = momento.date()
    hora = momento.strftime("%H:%M")
    if dia == hoje:
        return f"hoje às {hora}"
    if dia == hoje - timedelta(days=1):
        return f"ontem às {hora}"
    return momento.strftime("%d/%m às %H:%M")


def _busca_para_tela(
    estado: dict, agora: datetime, autorizacao_ativa: bool = True
) -> dict:
    ultima = estado.get("ultima") or {}
    proxima = estado.get("proxima")
    ativo = bool(estado.get("ativo"))
    erro_visivel = False
    if ultima.get("erro") and ultima.get("criada_em"):
        try:
            quando = datetime.fromisoformat(str(ultima["criada_em"]))
            erro_visivel = agora - quando > timedelta(hours=24)
        except (TypeError, ValueError):
            erro_visivel = False
    if ativo and proxima:
        proxima_texto = _formatar_quando(proxima, agora)
    elif ativo:
        proxima_texto = "a confirmar"
    else:
        proxima_texto = ""
    aviso = ""
    if not ativo:
        aviso = (
            "Aguardando ativação"
            if not autorizacao_ativa
            else "Sem busca marcada"
        )
    return {
        "configurado": bool(estado.get("configurado")),
        "ativo": ativo,
        "aviso": aviso,
        "ultima": _formatar_quando(ultima.get("criada_em"), agora),
        "ultima_erro": bool(ultima.get("erro")),
        "erro_visivel": erro_visivel,
        "proxima": proxima_texto,
        "em_andamento": bool(estado.get("em_andamento")),
        "resumo": estado.get("resumo") or "",
    }


def eventos_recentes(
    linhas: list[dict], agora: datetime | None = None, limite: int = 5
) -> list[dict]:
    """Marcos recentes, em linguagem simples, a partir da linha do tempo."""
    agora = agora or datetime.now(timezone.utc)
    eventos = []
    for linha in linhas:
        titulo = (linha.get("titulo") or linha.get("dominio") or "um site").strip()
        if linha.get("removido_em"):
            eventos.append(
                (
                    linha["removido_em"],
                    "Removido",
                    f"O conteúdo saiu de {linha.get('dominio') or 'um site'}.",
                )
            )
        elif linha.get("enviado_em"):
            eventos.append(
                (
                    linha["enviado_em"],
                    "Pedido enviado",
                    f"Pedimos a retirada em {linha.get('dominio') or 'um site'}.",
                )
            )
        elif linha.get("revisado_em"):
            eventos.append(
                (
                    linha["revisado_em"],
                    "Você decidiu",
                    f"Sua decisão sobre “{titulo[:60]}” foi registrada.",
                )
            )
        elif linha.get("detectado_em"):
            eventos.append(
                (
                    linha["detectado_em"],
                    "Encontrado",
                    f"Achamos “{titulo[:60]}” em {linha.get('dominio') or 'um site'}.",
                )
            )
    eventos.sort(key=lambda item: item[0], reverse=True)
    return [
        {"quando": _formatar_quando(quando, agora), "titulo": titulo, "texto": texto}
        for quando, titulo, texto in eventos[:limite]
    ]


def resumo_dashboard(criadora_id: int, agora: datetime | None = None) -> dict:
    """Monta o resumo com cache curto; a tela só renderiza."""
    momento = agora or datetime.now(timezone.utc)
    chave = _chave_cache(criadora_id)
    guardado = _cache.get(chave)
    if guardado and time.monotonic() - guardado[0] < CACHE_SEGUNDOS:
        return guardado[1]

    from app.core import pontuacao

    limiar = pontuacao.limiar_revisao()
    criadora_id = int(criadora_id)
    contadores_revisao = db.contar_painel_revisao(criadora_id, limiar)
    voltaram = db.contar_possiveis_reuploads(criadora_id)
    estado_busca = agendamento.estado(criadora_id)
    perfis = [dict(perfil) for perfil in db.listar_perfis_monitorados(criadora_id)]
    pendencias = db.contar_pendencias_criadora(criadora_id)
    situacao_autorizacao = representacao.situacao_para_tela(criadora_id, momento)
    busca = _busca_para_tela(
        estado_busca, momento, bool(situacao_autorizacao["ativa"])
    )

    contadores = {
        "encontrados": (
            contadores_revisao["pendentes"]
            + contadores_revisao["no_ar"]
            + contadores_revisao["em_remocao"]
            + contadores_revisao["removidos"]
        ),
        "para_ver": contadores_revisao["novos"],
        "em_andamento": contadores_revisao["em_remocao"],
        "removidos": contadores_revisao["removidos"],
        "voltaram": voltaram,
        "decididos": contadores_revisao["nao_sei"] + contadores_revisao["nao_e"],
    }
    tarefas = montar_tarefas(
        novos=contadores_revisao["novos"],
        perfis_para_confirmar=len(
            representacao.perfis_para_confirmar(perfis)
        ),
        mensagens_operador=pendencias["mensagens_operador"],
        aprovacoes=pendencias["aprovacoes"],
        autorizacao_ativa=bool(situacao_autorizacao["ativa"]),
    )
    situacao = situacao_de(tarefas, contadores, busca)

    decididos = contadores["decididos"]
    total = decididos + contadores_revisao["pendentes"]
    lote = {
        "tamanho": min(10, contadores_revisao["novos"]),
        "decididos": decididos,
        "total": total,
        "percentual": round(100 * decididos / total) if total else 0,
    }

    resultado = {
        "situacao": situacao,
        "tarefas": tarefas,
        "contadores": contadores,
        "busca": busca,
        "lote": lote,
        "eventos": eventos_recentes(db.dados_linha_do_tempo(criadora_id), momento),
        "autorizacao": {
            "ativa": bool(situacao_autorizacao["ativa"]),
            "mensagem": situacao_autorizacao["mensagem"],
        },
    }
    _cache[chave] = (time.monotonic(), resultado)
    return resultado
