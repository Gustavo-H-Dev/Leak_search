"""Consentimentos de imagem e de biometria (card V0).

A criadora liga, separadamente, dois usos que ainda não existem no produto
final: comparar imagens (hash de imagens e de quadros de vídeo) e
reconhecimento facial (dado biométrico). Nada de V1 a V5 roda sem o
consentimento ativo correspondente; este módulo é a única porta.

Regras que valem aqui:

1. O consentimento de biometria é separado e destacado do de imagem.
2. Só se guarda número: hash, contagem e vetor. Nunca a foto, o quadro ou o
   rosto de terceiros.
3. Revogar para o uso na hora, cancela a fila e apaga os dados derivados,
   deixando um comprovante do apagamento (quantidade e data, sem conteúdo).
4. O prazo de apagamento é configurável; o padrão é imediato.
5. Todo registro, suspensão, revogação e apagamento é auditado.

PROVISÓRIO: os textos legais abaixo serão substituídos pelo texto do advogado
na seção legal do site. Enquanto isso, servem só para desenvolvimento.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

VERSAO_TEXTO = "2026-12-provisorio"
PRAZO_APAGAMENTO_HORAS_PADRAO = 0

TIPOS = {
    "imagem": {
        "chave": "imagem",
        "rotulo": "Comparar imagens",
        "rotulo_curto": "Imagens",
        "finalidade": (
            "Encontrar cópias das suas fotos e dos quadros dos seus vídeos nos "
            "resultados da busca."
        ),
        "guardamos": (
            "Só números: uma impressão digital de cada imagem sua (um código). "
            "As fotos não ficam guardadas."
        ),
        "tempo": (
            "Enquanto você mantiver este consentimento. Ao revogar, apagamos "
            "esses números."
        ),
        "texto": (
            "PROVISÓRIO: revisar com advogado. Eu autorizo o uso de uma "
            "impressão digital das minhas imagens e dos quadros dos meus "
            "vídeos para comparar com o que for encontrado nas buscas. Entendo "
            "que só números são guardados e que posso revogar quando quiser."
        ),
    },
    "biometria": {
        "chave": "biometria",
        "rotulo": "Reconhecimento facial",
        "rotulo_curto": "Rosto",
        "finalidade": (
            "Usar um modelo numérico do seu rosto para confirmar se uma "
            "imagem é realmente sua."
        ),
        "guardamos": (
            "Só números (vetores) que representam o seu rosto, calculados a "
            "partir das imagens que você enviar. As fotos não ficam guardadas."
        ),
        "tempo": (
            "Enquanto você mantiver este consentimento. Ao revogar, apagamos "
            "esses números."
        ),
        "texto": (
            "PROVISÓRIO: revisar com advogado. Eu autorizo o tratamento de "
            "dados biométricos do meu rosto (um modelo numérico) para "
            "confirmar se uma imagem é minha. Entendo que este consentimento é "
            "separado do contrato, que só números são guardados, que posso "
            "suspender ou revogar quando quiser e que a revogação apaga esses "
            "dados."
        ),
    },
}
TIPOS_VALIDOS = tuple(TIPOS)

STATUS = {
    "ativo": "Ativo",
    "suspenso": "Suspenso",
    "revogado": "Revogado",
}

METODOS = {
    "propria_criadora": "A própria criadora",
    "operador_a_pedido": "Operador, a pedido da criadora",
    "documento_assinado": "Documento assinado",
}

MOTIVOS = {
    "sem_consentimento": "Você ainda não deu este consentimento.",
    "suspenso": "Este consentimento está suspenso.",
    "revogado": "Este consentimento foi revogado.",
    "sem_titularidade": "Falta a confirmação de que as imagens são suas.",
}

AVISO_TERCEIROS = (
    "As imagens dos resultados são analisadas na memória e descartadas. Se "
    "aparecer o rosto de outra pessoa nelas, os dados dela não são guardados."
)
AVISO_TEXTO_PROVISORIO = (
    "PROVISÓRIO: revisar com advogado antes de publicar. O texto completo "
    "entra pela seção legal do site."
)


# --- Leitura -----------------------------------------------------------------


def normalizar_tipo(tipo) -> str:
    chave = str(tipo or "").strip().lower()
    return chave if chave in TIPOS else ""


def rotulo(tipo: str) -> str:
    return (TIPOS.get(normalizar_tipo(tipo)) or {}).get("rotulo", "")


def consensoes_dos_tipos() -> list[dict]:
    """Os dois tipos com os textos, na ordem da tela."""
    return [
        {
            **item,
            "versao_texto": VERSAO_TEXTO,
            "status_rotulos": STATUS,
            "metodos": METODOS,
        }
        for item in TIPOS.values()
    ]


def prazo_apagamento_horas() -> int:
    try:
        return max(
            0,
            int(
                os.getenv(
                    "CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS",
                    str(PRAZO_APAGAMENTO_HORAS_PADRAO),
                )
            ),
        )
    except ValueError:
        return PRAZO_APAGAMENTO_HORAS_PADRAO


def _agora(agora=None) -> datetime:
    if isinstance(agora, datetime):
        return agora.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _iso(momento: datetime) -> str:
    return momento.astimezone(timezone.utc).isoformat()


def _ator_id(ator):
    """Aceita dict ou sqlite3.Row, como o resto do app faz."""
    if not ator:
        return None
    if isinstance(ator, dict):
        return ator.get("id")
    try:
        return ator["id"]
    except (KeyError, IndexError, TypeError):
        return None


def situacao(criadora_id: int, agora=None) -> dict:
    """Status, data, contagens e histórico de cada tipo, para a tela."""
    from app import db

    eventos = db.listar_eventos_consentimento(criadora_id)
    apagamentos = db.listar_apagamentos_consentimento(criadora_id)
    dados = {}
    for chave, definicao in TIPOS.items():
        registro = db.consentimento_mais_recente(criadora_id, chave)
        status = "sem_consentimento"
        if registro and registro.get("status") in STATUS:
            status = registro["status"]
        dados[chave] = {
            **definicao,
            "status": status,
            "status_rotulo": STATUS.get(status, "Sem consentimento"),
            "ativo": status == "ativo",
            "registro": registro,
            "referencias": db.contar_dados_derivados(criadora_id, chave),
            "eventos": [item for item in eventos if item.get("tipo") == chave],
            "apagamentos": [item for item in apagamentos if item.get("tipo") == chave],
        }
    return {
        "tipos": dados,
        "prazo_horas": prazo_apagamento_horas(),
        "versao_texto": VERSAO_TEXTO,
        "aviso_terceiros": AVISO_TERCEIROS,
        "aviso_texto_provisorio": AVISO_TEXTO_PROVISORIO,
    }


def avaliar(criadora_id: int, tipo: str, agora=None) -> dict:
    """Pode usar este tipo de dado? Devolve `ok`, `motivo` e `mensagem`."""
    from app import db

    chave = normalizar_tipo(tipo)
    if not chave:
        return {
            "ok": False,
            "motivo": "sem_consentimento",
            "mensagem": MOTIVOS["sem_consentimento"],
            "registro": None,
        }
    registro = db.consentimento_ativo(criadora_id, chave)
    if registro is None:
        recente = db.consentimento_mais_recente(criadora_id, chave)
        status = (recente or {}).get("status") or "sem_consentimento"
        motivo = status if status in {"suspenso", "revogado"} else "sem_consentimento"
        return {
            "ok": False,
            "motivo": motivo,
            "mensagem": MOTIVOS.get(motivo, MOTIVOS["sem_consentimento"]),
            "registro": recente,
        }
    if not int(registro.get("titularidade") or 0):
        return {
            "ok": False,
            "motivo": "sem_titularidade",
            "mensagem": MOTIVOS["sem_titularidade"],
            "registro": registro,
        }
    return {"ok": True, "motivo": "", "mensagem": "", "registro": registro}


def exige_consentimento(criadora_id: int, tipo: str, agora=None) -> bool:
    """A trava usada por TODAS as rotas e jobs de V1 a V5."""
    return bool(avaliar(criadora_id, tipo, agora)["ok"])


def exigir_para_job(criadora_id: int, tipo: str, referencia: str = "") -> bool:
    """Trava com registro: sem consentimento, o job não roda e fica o motivo."""
    from app import db

    chave = normalizar_tipo(tipo) or str(tipo or "")
    avaliacao = avaliar(criadora_id, chave)
    if avaliacao["ok"]:
        return True
    db.registrar_evento_consentimento(
        0,
        criadora_id,
        chave,
        "job_bloqueado",
        "sem consentimento: " + avaliacao["motivo"]
        + (f" ({referencia})" if referencia else ""),
    )
    db.registrar_auditoria(
        "job_imagem_bloqueado",
        alvo_tipo="consentimento",
        alvo_id=f"{criadora_id}:{chave}",
        detalhe="sem consentimento: " + avaliacao["motivo"],
        em_nome_de=criadora_id,
        resultado="bloqueado",
    )
    return False


def enfileirar_job(criadora_id: int, tipo: str, referencia: str = ""):
    """Coloca um job na fila só com consentimento ativo. Sem ele, devolve None."""
    from app import db

    if not exigir_para_job(criadora_id, tipo, referencia):
        return None
    return db.enfileirar_job_imagem(criadora_id, tipo, referencia[:200])


# --- Escrita -----------------------------------------------------------------


def registrar(
    criadora_id: int,
    tipo: str,
    *,
    ator=None,
    em_nome_de: int = 0,
    metodo: str = "propria_criadora",
    referencia: str = "",
    titularidade: bool = False,
) -> int:
    """Registra um consentimento novo e ativo. Exige a confirmação de titularidade."""
    from app import db

    chave = normalizar_tipo(tipo)
    if not chave:
        raise ValueError("Tipo de consentimento desconhecido.")
    if not titularidade:
        raise ValueError(
            "Confirme que você envia apenas imagens suas ou de pessoas que "
            "autorizaram aparecer."
        )
    metodo = metodo if metodo in METODOS else "propria_criadora"
    registro_id = db.criar_consentimento(
        criadora_id,
        chave,
        VERSAO_TEXTO,
        metodo,
        (referencia or "").strip()[:200],
        _ator_id(ator),
        em_nome_de=em_nome_de or 0,
    )
    db.registrar_evento_consentimento(
        registro_id,
        criadora_id,
        chave,
        "registrado",
        f"Texto {VERSAO_TEXTO}; método {METODOS[metodo]}."
        + (f" Referência: {referencia.strip()[:120]}." if referencia.strip() else ""),
        ator_user_id=_ator_id(ator),
        em_nome_de=em_nome_de or None,
    )
    db.registrar_auditoria(
        "consentimento_registrado",
        actor=ator,
        alvo_tipo="consentimento",
        alvo_id=registro_id,
        detalhe=f"Tipo {chave}; texto {VERSAO_TEXTO}; método {metodo}."
        + (f" Referência do documento: {referencia.strip()[:120]}." if referencia.strip() else ""),
        em_nome_de=em_nome_de or criadora_id,
        resultado="ativo",
    )
    return registro_id


def _mudar_status(
    criadora_id: int,
    tipo: str,
    novo_status: str,
    *,
    ator=None,
    motivo: str = "",
    em_nome_de: int = 0,
):
    from app import db

    chave = normalizar_tipo(tipo)
    registro = db.consentimento_ativo(criadora_id, chave)
    if registro is None:
        return None
    db.atualizar_status_consentimento(registro["id"], novo_status)
    db.registrar_evento_consentimento(
        registro["id"],
        criadora_id,
        chave,
        novo_status,
        (motivo or "").strip()[:500] or "sem motivo informado",
        ator_user_id=_ator_id(ator),
        em_nome_de=em_nome_de or None,
    )
    db.registrar_auditoria(
        f"consentimento_{novo_status}",
        actor=ator,
        alvo_tipo="consentimento",
        alvo_id=registro["id"],
        detalhe=f"Tipo {chave}. Motivo: {(motivo or '').strip()[:300] or 'não informado'}.",
        em_nome_de=em_nome_de or criadora_id,
        resultado=novo_status,
    )
    return registro


def suspender(criadora_id: int, tipo: str, *, ator=None, motivo: str = "", em_nome_de: int = 0):
    registro = _mudar_status(
        criadora_id, tipo, "suspenso", ator=ator, motivo=motivo, em_nome_de=em_nome_de
    )
    if registro is None:
        return False
    from app import db

    db.notificar_operadores_da_criadora(
        criadora_id,
        "consentimento_suspenso",
        f"A criadora suspendeu o consentimento de {rotulo(tipo).lower()}.",
    )
    return True


def reativar(criadora_id: int, tipo: str, *, ator=None, motivo: str = "", em_nome_de: int = 0):
    from app import db

    chave = normalizar_tipo(tipo)
    registro = db.consentimento_mais_recente(criadora_id, chave)
    if registro is None or registro.get("status") != "suspenso":
        return False
    db.atualizar_status_consentimento(registro["id"], "ativo")
    db.registrar_evento_consentimento(
        registro["id"],
        criadora_id,
        chave,
        "ativo",
        (motivo or "").strip()[:500] or "consentimento reativado",
        ator_user_id=_ator_id(ator),
        em_nome_de=em_nome_de or None,
    )
    db.registrar_auditoria(
        "consentimento_reativado",
        actor=ator,
        alvo_tipo="consentimento",
        alvo_id=registro["id"],
        detalhe=f"Tipo {chave} voltou a ficar ativo.",
        em_nome_de=em_nome_de or criadora_id,
        resultado="ativo",
    )
    return True


def revogar(criadora_id: int, tipo: str, *, ator=None, motivo: str = "", em_nome_de: int = 0):
    """Para o uso na hora, cancela a fila e apaga (ou agenda o apagamento)."""
    from app import db

    chave = normalizar_tipo(tipo)
    registro = db.consentimento_ativo(criadora_id, chave)
    if registro is None:
        return None
    canceladas = db.cancelar_jobs_imagem(criadora_id, chave)
    if chave == "imagem":
        # A base de referência do V1 e as imagens dos candidatos (V2) têm
        # fila própria; revogar interrompe o que ainda não rodou.
        canceladas += db.cancelar_referencia_jobs(criadora_id)
        canceladas += db.cancelar_candidato_imagem_jobs(criadora_id)
    if chave == "biometria":
        # Reconhecimento facial (V4): nada de embedding sobrevive à revogação.
        canceladas += db.cancelar_rosto_jobs(criadora_id)
    db.atualizar_status_consentimento(registro["id"], "revogado")
    db.registrar_evento_consentimento(
        registro["id"],
        criadora_id,
        chave,
        "revogado",
        f"{canceladas} job(s) cancelado(s). "
        + ((motivo or "").strip()[:400] or "sem motivo informado"),
        ator_user_id=_ator_id(ator),
        em_nome_de=em_nome_de or None,
    )
    db.registrar_auditoria(
        "consentimento_revogado",
        actor=ator,
        alvo_tipo="consentimento",
        alvo_id=registro["id"],
        detalhe=f"Tipo {chave}; {canceladas} job(s) cancelado(s)."
        f" Motivo: {(motivo or '').strip()[:300] or 'não informado'}.",
        em_nome_de=em_nome_de or criadora_id,
        resultado="revogado",
    )
    horas = prazo_apagamento_horas()
    if horas <= 0:
        apagado = apagar(criadora_id, chave, ator=ator, em_nome_de=em_nome_de)
        return {"canceladas": canceladas, "apagado": apagado, "agendado": 0}
    quando = _iso(_agora() + timedelta(hours=horas))
    db.agendar_apagamento_consentimento(registro["id"], quando)
    db.notificar_operadores_da_criadora(
        criadora_id,
        "consentimento_revogado",
        f"A criadora revogou o consentimento de {rotulo(chave).lower()}. "
        f"Apagamento agendado para {quando[:16].replace('T', ' ')}.",
    )
    return {"canceladas": canceladas, "apagado": 0, "agendado": horas}


def apagar(criadora_id: int, tipo: str, *, ator=None, em_nome_de: int = 0) -> int:
    """Apaga os dados derivados e deixa o comprovante (sem o conteúdo)."""
    from app import db

    chave = normalizar_tipo(tipo)
    if not chave:
        raise ValueError("Tipo de consentimento desconhecido.")
    quantidade = db.apagar_dados_derivados(criadora_id, chave)
    db.registrar_apagamento_consentimento(
        criadora_id,
        chave,
        quantidade,
        _ator_id(ator),
        em_nome_de=em_nome_de or 0,
        detalhe="Apagamento imediato a pedido.",
    )
    registro = db.consentimento_mais_recente(criadora_id, chave)
    if registro:
        db.marcar_consentimento_apagado(registro["id"], quantidade)
    db.registrar_auditoria(
        "consentimento_dados_apagados",
        actor=ator,
        alvo_tipo="consentimento",
        alvo_id=f"{criadora_id}:{chave}",
        detalhe=f"{quantidade} referência(s) de {chave} apagada(s). Nenhum conteúdo guardado.",
        em_nome_de=em_nome_de or criadora_id,
        resultado="apagado",
    )
    db.notificar_operadores_da_criadora(
        criadora_id,
        "consentimento_dados_apagados",
        f"A base de {rotulo(chave).lower()} foi apagada ({quantidade} referência(s)).",
    )
    return quantidade


def rotina_diaria(agora=None) -> dict:
    """Cumpre os apagamentos agendados (prazo configurável)."""
    from app import db

    momento = _agora(agora)
    apagados = 0
    for registro in db.consentimentos_para_apagar(_iso(momento)):
        quantidade = db.apagar_dados_derivados(registro["criadora_id"], registro["tipo"])
        db.registrar_apagamento_consentimento(
            registro["criadora_id"],
            registro["tipo"],
            quantidade,
            None,
            detalhe="Apagamento no prazo configurado.",
        )
        db.marcar_consentimento_apagado(registro["id"], quantidade)
        db.registrar_auditoria(
            "consentimento_dados_apagados",
            alvo_tipo="consentimento",
            alvo_id=registro["id"],
            detalhe=(
                f"{quantidade} referência(s) de {registro['tipo']} apagada(s) "
                "no prazo configurado."
            ),
            em_nome_de=registro["criadora_id"],
            resultado="apagado",
        )
        apagados += 1
    return {"executada": True, "apagamentos": apagados}
