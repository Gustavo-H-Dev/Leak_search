"""Worker RQ: executa as buscas enfileiradas, uma criadora por job.

O job e idempotente. Antes de buscar, ele tenta `reservar_execucao`, que troca
'na_fila' por 'rodando' de forma atomica. Se outro worker (ou uma reentrega do
RQ depois de um reinicio) chegar com a mesma execucao, a reserva falha e o job
nao roda duas vezes.
"""

import logging
import os
import time

from app import db
from app.core import agendamento, avisos, estrategias_busca, fluxo_busca

logger = logging.getLogger(__name__)


def classificar_falha(resumo: dict, erro: str = "") -> str:
    """Motivo curto da falha: 402, 429, Instagram bloqueado ou outro."""
    partes = [erro or "", (resumo or {}).get("erro", "")]
    partes.extend((resumo or {}).get("erros", []) or [])
    partes.append((resumo or {}).get("erro_instagram", "") or "")
    texto = " ".join(str(parte) for parte in partes).lower()
    if "402" in texto or "sem saldo" in texto or "sem crédito" in texto:
        return "sem_creditos"
    if "429" in texto or "limite de requisi" in texto:
        return "limite_provedor"
    if "instagram" in texto or "bloque" in texto:
        return "instagram_bloqueado"
    if "configur" in texto:
        return "configuracao"
    return "erro"


def classificar_status(resumo: dict) -> str:
    if (resumo or {}).get("erro"):
        return "erro"
    if (resumo or {}).get("erros") or (resumo or {}).get("erro_instagram"):
        return "avisos"
    return "concluida"


def executar_busca_agendada(criadora_id: int, execucao_id: int, provedor: str = ""):
    inicio = time.monotonic()
    if not db.reservar_execucao(execucao_id):
        logger.info("Execucao %s ja foi pega por outro worker", execucao_id)
        return {"execucao_id": execucao_id, "ignorada": True}

    alvo = db.obter_usuario_por_id(criadora_id)
    if not alvo:
        db.finalizar_busca_execucao(
            execucao_id,
            status="erro",
            motivo_falha="configuracao",
            erro="Conta da criadora não existe mais.",
        )
        return {"execucao_id": execucao_id, "erro": "conta ausente"}

    # A estratégia da conta manda na busca agendada, como na busca da web.
    estrategia = db.resolver_estrategia_busca(criadora_id)
    config = estrategia["config"]
    conta = db.dados_estrategia_do_usuario(criadora_id)
    pendente = conta.get("escalada_pendente") or {}
    modo = (
        "inicial"
        if pendente.get("acao") == "varredura_inicial"
        else db.modo_busca_da_conta(criadora_id)
    )
    efetiva = estrategias_busca.config_efetiva(config, modo)
    provedor = provedor or config["provedor"] or agendamento.provedor_padrao()
    try:
        resumo = fluxo_busca.executar(
            alvo,
            provedor,
            termos=efetiva["termos"],
            sites=efetiva["sites"],
            limite=efetiva["maximo_consultas"],
            engine=config["mecanismo"],
            parametros=estrategias_busca.parametros_busca(config, modo),
            estrategia={
                **config,
                "id": estrategia.get("id"),
                "nome": estrategia.get("nome", ""),
            },
            modo=modo,
            execucao_id=execucao_id,
        )
    except Exception as erro:
        logger.exception("Falha na busca agendada da criadora %s", criadora_id)
        db.finalizar_busca_execucao(
            execucao_id,
            status="erro",
            motivo_falha=classificar_falha({}, str(erro)),
            erro=str(erro)[:2000],
        )
        db.registrar_duracao_execucao(execucao_id, (time.monotonic() - inicio) * 1000)
        raise

    status = classificar_status(resumo)
    motivo = ""
    erro = resumo.get("erro", "")
    if status == "erro":
        motivo = classificar_falha(resumo, erro)
    elif status == "avisos":
        motivo = classificar_falha(resumo, erro)
    db.finalizar_busca_execucao(
        execucao_id,
        status=status,
        resumo=resumo,
        erro=erro or "; ".join(resumo.get("erros", []))[:2000],
        motivo_falha=motivo,
        erro_instagram=resumo.get("erro_instagram", ""),
    )
    db.registrar_duracao_execucao(execucao_id, (time.monotonic() - inicio) * 1000)
    try:
        avisos.notificar_novos(criadora_id, execucao_id)
    except Exception:
        logger.exception("Falha ao avisar sobre a execucao %s", execucao_id)
    return {
        "execucao_id": execucao_id,
        "status": status,
        "novos": resumo.get("novos", 0),
        "motivo": motivo,
    }


def executar_vigilancia_agendada(vigilancia_id: int):
    """Job da Fase 5D: consulta a origem de uma acao removida."""
    from app.core import reupload

    logger.info("Vigilância de reupload %s", vigilancia_id)
    return reupload.executar_vigilancia(vigilancia_id)


def main() -> None:
    from rq import Worker

    from app.core import fila_buscas

    logging.basicConfig(level=logging.INFO)
    db.iniciar_banco()
    fila = fila_buscas.obter_fila()
    logger.info("Worker de buscas ouvindo a fila %s", fila_buscas.NOME_FILA)
    Worker([fila], connection=fila.connection).work()


if __name__ == "__main__":
    main()
