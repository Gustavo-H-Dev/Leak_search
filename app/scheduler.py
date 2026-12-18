"""Scheduler: enfileira as buscas vencidas e roda as rotinas dos canais.

Roda de duas formas, com a mesma logica:

- dentro do site (padrao), numa thread daemon iniciada no startup do
  FastAPI quando `AGENDADOR_NO_SITE` nao esta desligado. E o modo que funciona
  no Render, que so tem o servico web.
- como processo proprio (servico `scheduler` no compose), com
  `AGENDADOR_NO_SITE=0` para nao duplicar. A reserva do horario acontece no
  banco antes do enqueue, entao repetir o ciclo nao dispara duas vezes.

O Telegram usa a mesma thread: le os canais monitorados (opcao A e, se
configurada, a conta dedicada B) e reconfere as denuncias uma vez por dia.
"""

import logging
import os
import threading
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
    telegram,
)

logger = logging.getLogger(__name__)
INTERVALO = int(os.getenv("AGENDAMENTO_INTERVALO_SEGUNDOS", "30"))
ABANDONADA_MINUTOS = int(os.getenv("EXECUCAO_ABANDONADA_MINUTOS", "30"))
_agendador_iniciado = False
_agendador_trava = threading.Lock()


def agendador_no_site_ativo() -> bool:
    """Se este processo deve rodar o ciclo do agendador.

    Desligado nos testes (SQLite) e quando `AGENDADOR_NO_SITE=0`.
    """
    if str(os.getenv("APP_TESTES_SQLITE", "")).strip() == "1":
        return False
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    valor = os.getenv("AGENDADOR_NO_SITE", "1").strip().lower()
    return valor in {"1", "true", "sim", "yes", "on"}


def iniciar_agendador_no_site() -> bool:
    """Sobe a thread daemon do agendador uma vez por processo."""
    global _agendador_iniciado
    if not agendador_no_site_ativo():
        return False
    with _agendador_trava:
        if _agendador_iniciado:
            return False
        _agendador_iniciado = True
    thread = threading.Thread(
        target=_laco_do_agendador,
        name="agendador-no-site",
        daemon=True,
    )
    thread.start()
    logger.info("Agendador do site iniciado em segundo plano (intervalo de %ss)", INTERVALO)
    return True


def _laco_do_agendador() -> None:
    try:
        db.iniciar_banco()
    except Exception:
        logger.exception("Falha ao preparar o banco do agendador do site")
    while True:
        try:
            executar_ciclo()
        except Exception:
            logger.exception("Falha no ciclo do agendador do site")
        time.sleep(max(5, INTERVALO))



def executar_ciclo() -> list[dict]:
    """Um ciclo completo: fecha execucoes presas e dispara as vencidas."""
    fechadas = db.marcar_execucoes_abandonadas(minutos=ABANDONADA_MINUTOS)
    if fechadas:
        logger.warning("Fechadas %s execucao(oes) interrompida(s)", fechadas)
    try:
        resultados = agendamento.processar_vencidos()
    except Exception:
        logger.exception("Falha ao disparar as buscas agendadas")
        resultados = []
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
    try:
        canais = telegram.processar_canais()
        if canais.get("executado") and (
            canais.get("canais") or canais.get("candidatos") or canais.get("erros")
        ):
            logger.info(
                "Telegram: %s canal(is) lido(s), %s post(s) novo(s), %s candidato(s), %s erro(s)",
                canais.get("lidos", 0),
                canais.get("posts_novos", 0),
                canais.get("candidatos", 0),
                len(canais.get("erros") or []),
            )
    except Exception:
        logger.exception("Falha na leitura dos canais do Telegram")
    try:
        telegram_dia = telegram.rotina_diaria()
        if telegram_dia.get("executada") and telegram_dia.get("checadas"):
            logger.info(
                "Telegram: %s denúncia(s) reconferida(s)",
                telegram_dia.get("checadas", 0),
            )
    except Exception:
        logger.exception("Falha na rotina diária do Telegram")
    return resultados


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    os.environ.setdefault("AGENDADOR_NO_SITE", "0")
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
