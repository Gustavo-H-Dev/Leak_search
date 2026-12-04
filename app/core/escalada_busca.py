"""Escalada automática da busca (card 11).

Uma regra simples, sempre no formato "se condição então ação". Nada aqui roda
por conta própria: a regra é avaliada no fim de uma busca contínua e, quando
dispara, deixa a próxima execução marcada (`escalada_pendente` da conta). A
execução escalada acontece uma vez e a conta volta ao normal — escalada nunca
encadeia escalada.

As proteções de cota ficam na contagem por semana e por mês, guardada em
`escalada_busca_log`.
"""

import logging

from app import db

logger = logging.getLogger(__name__)


def _config(config) -> dict:
    from app.core import estrategias_busca

    return estrategias_busca.normalizar_config(config)["escalada"]


def decidir(
    criadora_id: int,
    resumo: dict,
    config,
    *,
    modo: str = "",
    escalada: bool = False,
) -> dict | None:
    """Devolve a ação a tomar, ou None.

    `escalada` evita encadear: uma execução escalada nunca avalia de novo.
    """
    regra = _config(config)
    if not regra["ativo"] or escalada:
        return None
    if str(modo or "").startswith("inicial"):
        # A escalada só olha o monitoramento contínuo.
        return None
    if db.contar_escaladas(criadora_id, dias=7) >= regra["maximo_semana"]:
        return None
    if db.contar_escaladas(criadora_id, dias=30) >= regra["maximo_mes"]:
        return None

    novos = int((resumo or {}).get("novos") or 0)
    if regra["condicao"] == "candidatos_abaixo":
        dispara = novos < int(regra["minimo_candidatos"])
        motivo = (
            f"{novos} candidato(s) novo(s), abaixo do mínimo de "
            f"{regra['minimo_candidatos']}."
        )
    else:
        seguidas = db.contar_buscas_sem_novos(
            criadora_id, limite=int(regra["buscas_seguidas"])
        )
        dispara = seguidas >= int(regra["buscas_seguidas"])
        motivo = (
            f"{seguidas} busca(s) contínua(s) seguidas sem candidato novo "
            f"(mínimo {regra['buscas_seguidas']})."
        )
    if not dispara:
        return None

    acao = regra["acao"]
    if acao == "outra_estrategia" and not regra["estrategia_id"]:
        logger.warning(
            "Escalada da conta %s pede outra estratégia, mas nenhuma foi escolhida",
            criadora_id,
        )
        return None
    return {
        "acao": acao,
        "motivo": motivo,
        "estrategia_id": int(regra["estrategia_id"] or 0),
    }


def registrar(criadora_id: int, execucao_id: int | None, decisao: dict) -> None:
    db.registrar_escalada(
        criadora_id,
        execucao_id,
        decisao.get("acao", ""),
        decisao.get("motivo", ""),
        estrategia_id=decisao.get("estrategia_id") or 0,
    )
    db.agendar_escalada(criadora_id, decisao)


def avaliar_e_agendar(
    criadora_id: int,
    resumo: dict,
    config,
    *,
    execucao_id: int | None = None,
    modo: str = "",
    escalada: bool = False,
) -> dict | None:
    """Decide, registra e deixa a próxima execução escalada. Nunca levanta."""
    try:
        decisao = decidir(
            criadora_id, resumo, config, modo=modo, escalada=escalada
        )
        if not decisao:
            return None
        registrar(criadora_id, execucao_id, decisao)
        return decisao
    except Exception:
        logger.exception("Falha ao avaliar a escalada da conta %s", criadora_id)
        return None
