"""Revisão com imagem (card V5): a criadora e o operador.

A criadora vê só o que precisa dela: a faixa "dúvida" e os casos "sem imagem",
do mais provável ao menos provável. O que a máquina já identificou aparece numa
área informativa, com "Contestar". Itens "improvável" não aparecem para ela.

O operador vê os números (notas, faixa, referência que mais pesou, tipo de
hash), a prévia legível e a amostra de auditoria. Toda decisão humana é gravada
com data e autor e entra nas métricas da calibração.

A prévia guardada é inteira e sem desfoque (até 800 px); o toque para abrir o
site original é sempre registrado.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app import db
from app.core import revisao, validacao_imagem

LIMITE_LOTE = 10
DECISOES = {
    "meu": "É meu",
    "outra_pessoa": "É outra pessoa com o mesmo nome",
    "nao_sei": "Não sei",
}
DECISOES_OPERADOR = {
    "confirmar": "Confirmar a máquina",
    "corrigir": "Corrigir a máquina",
}


def _ordenar(linhas) -> list[dict]:
    return sorted(
        linhas,
        key=lambda item: (
            -(item.get("nota_final") or 0),
            str(item.get("avaliado_em") or ""),
        ),
    )


def fila_criadora(
    criadora_id: int, *, inicio: int = 0, limite: int = LIMITE_LOTE
) -> dict:
    """Fila da criadora em lotes de 10, com progresso e área informativa."""
    linhas = db.listar_avaliacoes_criadora(criadora_id, limite=2000)
    pendentes = [item for item in linhas if item.get("status") == "pending"]
    fila = _ordenar(
        [item for item in pendentes if item.get("faixa") in {"duvida", "sem_imagem"}]
    )
    identificados = _ordenar(
        [item for item in linhas if item.get("faixa") == "validado"]
    )
    inicio = max(0, int(inicio))
    lote = fila[inicio : inicio + max(1, min(LIMITE_LOTE, int(limite)))]
    return {
        "fila": lote,
        "total_fila": len(fila),
        "inicio": inicio,
        "limite": max(1, min(LIMITE_LOTE, int(limite))),
        "fim": inicio + len(lote),
        "restantes": max(0, len(fila) - (inicio + len(lote))),
        "identificados": identificados,
        "total_identificados": len(identificados),
        "improaveis": len([item for item in linhas if item.get("faixa") == "improvavel"]),
        "explicacoes": validacao_imagem.FAIXAS_CRIADORA,
        "decididos": {
            "confirmados": len(
                [item for item in linhas if item.get("decisao_humana") == "confirmado"]
            ),
            "rejeitados": len(
                [item for item in linhas if item.get("decisao_humana") == "rejeitado"]
            ),
        },
    }


def _hashes_do_candidato(candidato_id: int, criadora_id: int) -> dict:
    imagem = db.obter_candidato_imagem(candidato_id)
    if not imagem:
        return {}
    hashes = imagem.get("hashes")
    if isinstance(hashes, str):
        import json

        try:
            hashes = json.loads(hashes or "{}")
        except (TypeError, ValueError):
            hashes = {}
    return hashes if isinstance(hashes, dict) else {}


def _arquivar_parecidos(
    criadora_id: int, rejeicoes: list[dict], exceto: set[int]
) -> dict:
    """Arquiva os próximos candidatos muito parecidos com a rejeição nova."""
    if not rejeicoes:
        return {}
    anteriores = {}
    linhas = db.listar_avaliacoes_criadora(criadora_id, limite=2000)
    for item in linhas:
        candidato_id = int(item["candidato_id"])
        if candidato_id in exceto:
            continue
        if item.get("faixa") not in {"duvida", "sem_imagem"}:
            continue
        hashes = _hashes_do_candidato(candidato_id, criadora_id)
        if not hashes:
            continue
        achado = validacao_imagem.rejeicao_correspondente(hashes, rejeicoes)
        if achado and db.atualizar_faixa_avaliacao(candidato_id, criadora_id, "improvavel"):
            anteriores[str(candidato_id)] = item.get("faixa") or "duvida"
    return anteriores


def decidir(
    criadora_id: int,
    ids,
    decisao: str,
    autor_id: int,
    *,
    observacao: str = "",
) -> dict:
    """Aplica "É meu", "É outra pessoa..." ou "Não sei" em até 10 itens."""
    if decisao not in DECISOES:
        raise ValueError("Decisão inválida.")
    ids = [int(item) for item in ids if str(item).strip().isdigit()]
    if not ids:
        raise ValueError("Nenhum item selecionado.")
    if len(ids) > LIMITE_LOTE:
        raise ValueError("Você pode decidir até 10 itens por vez.")
    avaliacoes = []
    for candidato_id in ids:
        avaliacao = db.obter_avaliacao_candidato(candidato_id, criadora_id)
        if avaliacao is None:
            raise LookupError("Item não encontrado na sua revisão.")
        avaliacoes.append(avaliacao)

    status = {"meu": "leaked", "outra_pessoa": "not_me", "nao_sei": "unsure"}[decisao]
    resultado = revisao.aplicar(
        criadora_id, ids, status, autor_id, observacao=observacao
    )
    rejeicoes: list[dict] = []
    rejeicoes_ids: list[int] = []
    for avaliacao in avaliacoes:
        candidato_id = int(avaliacao["candidato_id"])
        hashes = _hashes_do_candidato(candidato_id, criadora_id)
        decisao_humana = {
            "meu": "confirmado",
            "outra_pessoa": "rejeitado",
            "nao_sei": "incerto",
        }[decisao]
        db.definir_decisao_humana(
            candidato_id, criadora_id, decisao_humana, autor_id
        )
        if decisao == "outra_pessoa" and hashes:
            novos = db.adicionar_rejeicoes_hash(
                criadora_id, hashes, candidato_id=candidato_id, origem="revisao_imagem"
            )
            rejeicoes_ids.extend(novos)
            rejeicoes.extend(
                {
                    "id": item_id,
                    "tipo_hash": tipo,
                    "valor": valor,
                }
                for item_id, tipo, valor in _rejeicoes_novas(
                    criadora_id, novos
                )
            )
        elif decisao == "meu" and hashes:
            db.adicionar_hashes_vazados_confirmados(
                criadora_id, hashes, candidato_id=candidato_id
            )

    faixas_anteriores = {}
    if decisao == "outra_pessoa":
        faixas_anteriores = _arquivar_parecidos(
            criadora_id, rejeicoes, set(ids)
        )
    db.registrar_auditoria(
        "revisao_imagem_decidida",
        alvo_tipo="candidato",
        alvo_id=",".join(str(item) for item in ids)[:200],
        detalhe=(
            f"Decisão da criadora: {DECISOES[decisao]}; {len(ids)} item(ns); "
            f"{len(faixas_anteriores)} parecido(s) arquivado(s)."
        ),
        em_nome_de=criadora_id,
        resultado=decisao,
    )
    return {
        **resultado,
        "decisao": decisao,
        "rejeicoes": rejeicoes_ids,
        "faixas_anteriores": faixas_anteriores,
        "arquivados": len(faixas_anteriores),
    }


def _rejeicoes_novas(criadora_id: int, ids) -> list[tuple]:
    if not ids:
        return []
    atuais = {
        item["id"]: (item["id"], item["tipo_hash"], item["valor"])
        for item in db.listar_rejeicoes_hash(criadora_id, limite=1000)
    }
    return [atuais[item_id] for item_id in ids if item_id in atuais]


def desfazer(
    criadora_id: int,
    anteriores,
    *,
    rejeicoes=(),
    faixas_anteriores=None,
    leaks_criados=(),
    paginas_criadas=(),
) -> dict:
    """Desfaz a decisão, as rejeições criadas e os arquivamentos em cascata."""
    revertidos = revisao.desfazer(
        criadora_id, anteriores or {}, leaks_criados or (), paginas_criadas or ()
    )
    removidas = db.remover_rejeicoes_hash(rejeicoes, criadora_id)
    for chave in (anteriores or {}):
        try:
            db.remover_hashes_vazados_do_candidato(int(chave), criadora_id)
        except (TypeError, ValueError):
            continue
    restaurados = 0
    for chave, faixa in (faixas_anteriores or {}).items():
        try:
            candidato_id = int(chave)
        except (TypeError, ValueError):
            continue
        if db.atualizar_faixa_avaliacao(candidato_id, criadora_id, faixa):
            restaurados += 1
    return {"revertidos": revertidos, "rejeicoes_removidas": removidas, "restaurados": restaurados}


def contestar(criadora_id: int, candidato_id: int, autor_id: int) -> bool:
    """\"Contestar\" tira o item da área informativa e devolve para a revisão."""
    avaliacao = db.obter_avaliacao_candidato(int(candidato_id), criadora_id)
    if avaliacao is None:
        raise LookupError("Item não encontrado na sua revisão.")
    db.definir_decisao_humana(
        int(candidato_id), criadora_id, "contestado", autor_id, faixa="duvida"
    )
    db.atualizar_status_candidato(int(candidato_id), criadora_id, "pending")
    db.registrar_auditoria(
        "avaliacao_contestada",
        alvo_tipo="candidato",
        alvo_id=int(candidato_id),
        detalhe="A criadora contestou a identificação; o item voltou para a revisão.",
        em_nome_de=criadora_id,
        resultado="contestado",
    )
    return True


# --- Operador ---------------------------------------------------------------


def fila_operador(criadora_id: int, filtro: str = "") -> dict:
    linhas = db.listar_avaliacoes_criadora(criadora_id, limite=2000)
    todas = _ordenar(linhas)
    if filtro in validacao_imagem.FAIXAS:
        todas = [item for item in todas if item.get("faixa") == filtro]
    return {
        "itens": todas,
        "contagem": db.contar_avaliacoes_criadora(criadora_id),
        "amostra": db.listar_amostra_auditoria(criadora_id),
        "filtro": filtro,
        "faixas": validacao_imagem.FAIXAS,
        "decisoes": validacao_imagem.DECISOES_HUMANAS,
        "configuracao": validacao_imagem.configuracao(),
    }


def reclassificar(
    criadora_id: int, candidato_id: int, faixa: str, autor_id: int
) -> bool:
    if faixa not in validacao_imagem.FAIXAS:
        raise ValueError("Faixa inválida.")
    if db.obter_avaliacao_candidato(int(candidato_id), criadora_id) is None:
        raise LookupError("Item não encontrado.")
    db.atualizar_faixa_avaliacao(int(candidato_id), criadora_id, faixa)
    db.definir_decisao_humana(
        int(candidato_id), criadora_id, "corrigido", autor_id, faixa=faixa
    )
    db.registrar_auditoria(
        "avaliacao_reclassificada",
        alvo_tipo="candidato",
        alvo_id=int(candidato_id),
        detalhe=f"Faixa alterada pelo operador para {faixa}.",
        em_nome_de=criadora_id,
        resultado=faixa,
    )
    return True


def reclassificar_grupo(
    criadora_id: int, chave_grupo: str, faixa: str, autor_id: int
) -> int:
    """Aplica a mesma faixa a todos os itens do mesmo grupo (chave_grupo)."""
    if faixa not in validacao_imagem.FAIXAS:
        raise ValueError("Faixa inválida.")
    if not (chave_grupo or "").strip():
        raise ValueError("Este item não faz parte de um grupo.")
    atualizados = db.atualizar_faixa_por_grupo(criadora_id, chave_grupo, faixa)
    db.registrar_auditoria(
        "avaliacao_grupo_reclassificada",
        alvo_tipo="grupo",
        alvo_id=chave_grupo[:120],
        detalhe=(
            f"Operador aplicou a faixa {faixa} a {atualizados} item(ns) do grupo."
        ),
        em_nome_de=criadora_id,
        resultado=faixa,
    )
    return atualizados


def corrigir_amostra(
    criadora_id: int, candidato_id: int, correto: bool, autor_id: int
) -> bool:
    """Na amostra de auditoria o operador confirma ou corrige a máquina."""
    avaliacao = db.obter_avaliacao_candidato(int(candidato_id), criadora_id)
    if avaliacao is None:
        raise LookupError("Item não encontrado.")
    if correto:
        db.definir_decisao_humana(
            int(candidato_id), criadora_id, "confirmado", autor_id
        )
        resultado = "confirmado"
    else:
        db.definir_decisao_humana(
            int(candidato_id), criadora_id, "corrigido", autor_id, faixa="duvida"
        )
        resultado = "corrigido"
    db.registrar_auditoria(
        "amostra_auditoria_conferida",
        alvo_tipo="candidato",
        alvo_id=int(candidato_id),
        detalhe=(
            f"Amostra de auditoria: máquina {avaliacao.get('faixa')} -> {resultado}."
        ),
        em_nome_de=criadora_id,
        resultado=resultado,
    )
    return True


def metricas(criadora_id: int) -> dict:
    """\"Máquina x humano\" por semana e a calibração do V3."""
    return validacao_imagem.calibracao(criadora_id)
