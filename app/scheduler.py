"""Scheduler: enfileira as buscas vencidas a cada ciclo.

Roda como processo proprio (servico `scheduler` no compose), nunca dentro do
uvicorn: reiniciar o site nao perde o relogio, e reiniciar o scheduler nao
duplica nada porque a reserva do horario acontece no banco antes do enqueue.
"""

import logging
import os
import time

from app import db
from app.core import (
    agendamento,
    atividade,
    consentimento,
    avisos,
    escada,
    representacao,
    reupload,
)

logger = logging.getLogger(__name__)
INTERVALO = int(os.getenv("AGENDAMENTO_INTERVALO_SEGUNDOS", "30"))
ABANDONADA_MINUTOS = int(os.getenv("EXECUCAO_ABANDONADA_MINUTOS", "30"))


def executar_ciclo() -> list[dict]:
    """Um ciclo completo: fecha execucoes presas e dispara as vencidas."""
    fechadas = db.marcar_execucoes_abandonadas(minutos=ABANDONADA_MINUTOS)
    if fechadas:
        logger.warning("Fechadas %s execucao(oes) interrompida(s)", fechadas)
    resultados = agendamento.processar_vencidos()
    try:
        escada_dia = escada.rotina_diaria()
        if escada_dia["executada"]:
            logger.info(
                "Escada: %s consulta(s) e %s degrau(s) criado(s)",
                escada_dia["consultas"],
                len(escada_dia["criadas"]),
            )
    except Exception:
        logger.exception("Falha na rotina da escada")
    try:
        reupload_dia = reupload.rotina_diaria()
        if reupload_dia["executada"]:
            logger.info(
                "Reupload: %s vigilância(s) aberta(s) e %s consultada(s)",
                reupload_dia["abertas"],
                reupload_dia["consultas"],
            )
    except Exception:
        logger.exception("Falha na rotina de reupload")
    try:
        fase_r = representacao.rotina_diaria()
        if fase_r["perfis_pendentes"]:
            logger.info(
                "Representação: %s perfil(is) sem confirmação e %s contrato(s) expirado(s)",
                fase_r["perfis_pendentes"],
                fase_r["contratos_expirados"],
            )
    except Exception:
        logger.exception("Falha na rotina da representação")
    try:
        atividade_dia = atividade.rotina_diaria()
        if atividade_dia["lidos"] or atividade_dia["alertas"]:
            logger.info(
                "Atividade: %s link(s) lido(s), %s alerta(s)",
                atividade_dia["lidos"],
                atividade_dia["alertas"],
            )
    except Exception:
        logger.exception("Falha na rotina de atividade em fóruns")
    try:
        consentimento_dia = consentimento.rotina_diaria()
        if consentimento_dia["apagamentos"]:
            logger.info(
                "Consentimentos: %s apagamento(s) no prazo cumprido(s)",
                consentimento_dia["apagamentos"],
            )
    except Exception:
        logger.exception("Falha na rotina de consentimentos")
    try:
        avisos.processar_resumos()
        avisos.enviar_pendentes()
    except Exception:
        logger.exception("Falha no ciclo de avisos")
    return resultados


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    db.iniciar_banco()
    logger.info("Scheduler de buscas iniciado (intervalo de %ss)", INTERVALO)
    while True:
        try:
            for item in executar_ciclo():
                logger.info(
                    "Criadora %s: execucao %s (%s)",
                    item["criadora_id"],
                    item["execucao_id"],
                    item["mensagem"],
                )
        except Exception:
            logger.exception("Falha no ciclo do scheduler")
        time.sleep(INTERVALO)


if __name__ == "__main__":
    main()
