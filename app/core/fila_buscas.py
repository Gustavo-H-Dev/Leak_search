"""Fila RQ das buscas. Sem Redis o job roda no proprio processo do site.

Com Redis configurado e respondendo, quem executa e o worker (RQ). Sem Redis
(ou com ele fora do ar), a busca roda numa thread do proprio site, pelo mesmo
caminho do worker: e o modo que funciona no Render, que so tem o servico web.
"""

import logging
import os
import threading

logger = logging.getLogger(__name__)

NOME_FILA = "buscas"
TEMPO_MAXIMO_JOB = 3600


def redis_url() -> str:
    return os.getenv("REDIS_URL", "").strip()


def configurada() -> bool:
    return bool(redis_url())


def obter_fila():
    """Queue do RQ ligada ao Redis configurado (import tardio de proposito)."""
    from redis import Redis
    from rq import Queue

    url = redis_url()
    if not url:
        raise RuntimeError("REDIS_URL nao configurada")
    conexao = Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
    return Queue(NOME_FILA, connection=conexao, default_timeout=TEMPO_MAXIMO_JOB)


def enfileirar(criadora_id: int, execucao_id: int, provedor: str) -> dict:
    if not configurada():
        return {
            "ok": False,
            "mensagem": (
                "A fila não está configurada: defina REDIS_URL no servidor "
                "para rodar buscas em segundo plano."
            ),
        }
    try:
        obter_fila().enqueue(
            "app.worker.executar_busca_agendada",
            criadora_id,
            execucao_id,
            provedor,
            job_timeout=TEMPO_MAXIMO_JOB,
            failure_ttl=7 * 24 * 3600,
        )
    except Exception:
        logger.exception("Falha ao enfileirar a busca da criadora %s", criadora_id)
        return {
            "ok": False,
            "mensagem": (
                "Não foi possível falar com a fila (Redis). "
                "A busca não foi iniciada; tente de novo em instantes."
            ),
        }
    return {"ok": True, "mensagem": "Busca na fila."}


def executar_local(criadora_id: int, execucao_id: int, provedor: str) -> None:
    """Sem fila disponivel: roda a busca em segundo plano no processo do site.

    A reserva atomica de `reservar_execucao` continua valendo, entao rodar de
    novo a mesma execucao nao duplica a busca.
    """
    from app import worker

    def _rodar():
        try:
            worker.executar_busca_agendada(criadora_id, execucao_id, provedor)
        except Exception:
            logger.exception(
                "Falha na busca %s rodando no processo do site", execucao_id
            )

    thread = threading.Thread(
        target=_rodar, name=f"busca-{execucao_id}", daemon=True
    )
    thread.start()


def enfileirar_vigilancia(vigilancia_id: int) -> bool:
    """Enfileira a vigilancia de reupload na mesma fila das buscas."""
    if not configurada():
        return False
    try:
        obter_fila().enqueue(
            "app.worker.executar_vigilancia_agendada",
            vigilancia_id,
            job_timeout=TEMPO_MAXIMO_JOB,
            failure_ttl=7 * 24 * 3600,
        )
    except Exception:
        logger.exception("Falha ao enfileirar a vigilância %s", vigilancia_id)
        return False
    return True
