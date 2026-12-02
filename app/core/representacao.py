"""Fase R: a criadora autoriza, o operador age em nome dela.

A criadora continua dona da palavra final: so ela assina o contrato de
representacao, so ela decide "e meu / nao e / nao sei" e so ela revoga. O
operador executa o que a autorizacao cobre, sempre registrando quem agiu, em
nome de quem, sob qual autorizacao e versao do contrato.

O app continua sem enviar nada sozinho. Ele guarda o texto, confere a trava,
registra o envio que o operador fez por fora e mostra o que foi feito em nome
da criadora.

Regras da trava (todas precisam passar):

1. existe autorizacao com status `ativa` e dentro da vigencia;
2. o escopo da acao esta ligado na autorizacao;
3. existe ao menos um perfil ativo coberto (e o perfil da acao, quando houver,
   esta entre os cobertos);
4. a midia da acao esta marcada "e meu" (o link virou `leak_reports`).

Qualquer falha bloqueia com motivo e mensagem claros.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

# --- Escopos ----------------------------------------------------------------

ESCOPOS = (
    {
        "chave": "monitoramento",
        "rotulo": "Monitoramento e buscas",
        "impacto": "baixo",
        "descricao": "Rodar as buscas periódicas e apontar novos links.",
    },
    {
        "chave": "avisos_site",
        "rotulo": "Avisos ao site e à hospedagem",
        "impacto": "baixo",
        "descricao": "Enviar o aviso do degrau 0 ao site e à hospedagem.",
    },
    {
        "chave": "perfis_falsos",
        "rotulo": "Perfis falsos",
        "impacto": "baixo",
        "descricao": "Pedir a remoção de perfis que se passam pela criadora.",
    },
    {
        "chave": "desindexacao",
        "rotulo": "Desindexação no Google e no Bing",
        "impacto": "medio",
        "descricao": "Pedir a retirada dos links dos resultados de busca.",
    },
    {
        "chave": "denuncias",
        "rotulo": "Denúncias em redes sociais e Telegram",
        "impacto": "medio",
        "descricao": "Denunciar o conteúdo nas plataformas e no Telegram.",
    },
    {
        "chave": "dominio",
        "rotulo": "Ações de domínio (registrador, CDN)",
        "impacto": "alto",
        "descricao": "Avisar registrador, CDN e hospedagem de origem.",
    },
    {
        "chave": "empresa_operador",
        "rotulo": "Envio em nome da empresa do operador",
        "impacto": "alto",
        "descricao": "Assinar o aviso com a empresa que representa a criadora.",
    },
    {
        "chave": "terceiros",
        "rotulo": "Contato com advogado e terceiros",
        "impacto": "alto",
        "descricao": "Levar o caso a advogado, DMCA ou outro terceiro.",
    },
    {
        "chave": "comparar_imagens",
        "rotulo": "Comparar imagens",
        "impacto": "medio",
        "descricao": (
            "Comparar as suas imagens e quadros de vídeo com os resultados. "
            "Exige o consentimento próprio na seção de imagens."
        ),
    },
    {
        "chave": "reconhecimento_facial",
        "rotulo": "Reconhecimento facial",
        "impacto": "alto",
        "descricao": (
            "Usar um modelo numérico do seu rosto (dado biométrico) para "
            "confirmar resultados. Exige consentimento separado e destacado."
        ),
    },
)
ESCOPO_POR_CHAVE = {item["chave"]: item for item in ESCOPOS}
ESCOPOS_VALIDOS = tuple(ESCOPO_POR_CHAVE)

MODOS = {
    "automatico_no_escopo": "Automático dentro do escopo",
    "aprovar_lote": "Aprovar em lote",
    "aprovar_cada_item": "Aprovar cada item",
}
MODO_POR_IMPACTO = {
    "baixo": "automatico_no_escopo",
    "medio": "aprovar_lote",
    "alto": "aprovar_cada_item",
}

STATUS_AUTORIZACAO = {
    "pendente": "Pendente de assinatura",
    "ativa": "Ativa",
    "suspensa": "Suspensa",
    "revogada": "Revogada",
}

MOTIVOS_BLOQUEIO = {
    "sem_autorizacao": "Não há contrato de representação assinado.",
    "pendente": "O contrato ainda não foi assinado pela criadora.",
    "suspensa": "A autorização está suspensa pela criadora.",
    "revogada": "A autorização foi revogada pela criadora.",
    "vencida": "A autorização passou da data final.",
    "escopo": "O escopo desta ação não está ligado na autorização.",
    "perfil": "Nenhum perfil ativo da criadora está coberto pela autorização.",
    "midia": "A mídia deste link não está marcada como “é meu” pela criadora.",
    "aprovacao": "A ação de maior impacto aguarda aprovação da criadora.",
}

# Camada do degrau (Fase 5C) -> escopo que a autorizacao precisa cobrir.
ESCOPO_DA_CAMADA = {
    "site": "avisos_site",
    "hospedagem": "avisos_site",
    "google": "desindexacao",
    "bing": "desindexacao",
    "indice": "desindexacao",
    "telegram": "denuncias",
    "rede_social": "denuncias",
    "cdn": "dominio",
    "registrador": "dominio",
    "perfil": "perfis_falsos",
    "busca": "monitoramento",
    "outro": "terceiros",
}

AVISO_CIENCIA = (
    "Os avisos podem ser repassados ao operador do site e a terceiros. Eles "
    "levam o seu nome, mesmo quando quem envia é o operador. A partir daqui, "
    "tudo o que for feito em seu nome fica registrado na sua linha do tempo."
)
AVISO_ANONIMATO = (
    "Ao ligar o escopo “envio em nome da empresa do operador”, o aviso deixa "
    "de levar o seu nome e passa a ser assinado pela empresa, que responde por "
    "ele. O registro interno continua dizendo que a ação foi feita em seu nome."
)
AVISO_CONTRATO = (
    "O contrato é assinado por fora do app (PDF). Aqui ficam só a versão, a "
    "referência e o arquivo assinado, na pasta privada do servidor."
)

LEMBRETE_DIAS_PADRAO = 30
RETENCAO_MESES_PADRAO = 12
TAMANHO_MAXIMO_CONTRATO = 10 * 1024 * 1024


# --- Leitura tolerante de JSON ---------------------------------------------


def _lista(valor) -> list:
    if isinstance(valor, (list, tuple)):
        return list(valor)
    if isinstance(valor, str):
        try:
            dados = json.loads(valor or "[]")
        except (TypeError, ValueError):
            return []
        return list(dados) if isinstance(dados, list) else []
    return []


def _mapa(valor) -> dict:
    if isinstance(valor, dict):
        return dict(valor)
    if isinstance(valor, str):
        try:
            dados = json.loads(valor or "{}")
        except (TypeError, ValueError):
            return {}
        return dict(dados) if isinstance(dados, dict) else {}
    return {}


def normalizar_escopo(valor) -> list[str]:
    """Só escopos conhecidos, sem repetição e na ordem da tela."""
    ligados = {str(item).strip().lower() for item in _lista(valor)}
    return [chave for chave in ESCOPOS_VALIDOS if chave in ligados]


def normalizar_perfis(valor) -> list[int]:
    ids = []
    for item in _lista(valor):
        try:
            numero = int(item)
        except (TypeError, ValueError):
            continue
        if numero > 0 and numero not in ids:
            ids.append(numero)
    return ids


def perceber_escopo(autorizacao) -> list[str]:
    return normalizar_escopo((autorizacao or {}).get("escopo"))


def perceber_perfis(autorizacao) -> list[int]:
    return normalizar_perfis((autorizacao or {}).get("perfis"))


def modos_padrao() -> dict[str, str]:
    return {
        item["chave"]: MODO_POR_IMPACTO[item["impacto"]] for item in ESCOPOS
    }


def normalizar_modos(valor, escopo) -> dict[str, str]:
    """Um modo por escopo ligado; o padrão do impacto vale para os demais."""
    informado = _mapa(valor)
    modos = modos_padrao()
    for chave in normalizar_escopo(escopo):
        escolhido = str(informado.get(chave) or "").strip().lower()
        if escolhido in MODOS:
            modos[chave] = escolhido
    return modos


def perceber_modos(autorizacao) -> dict[str, str]:
    dados = autorizacao or {}
    return normalizar_modos(dados.get("modos"), dados.get("escopo"))


# --- Vigencia ---------------------------------------------------------------


def _data(valor) -> date | None:
    if isinstance(valor, datetime):
        return valor.astimezone(timezone.utc).date()
    if isinstance(valor, date):
        return valor
    texto = str(valor or "").strip()
    if not texto:
        return None
    try:
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(texto[:10])
        except ValueError:
            return None


def hoje(agora=None) -> date:
    if isinstance(agora, datetime):
        return agora.astimezone(timezone.utc).date()
    if isinstance(agora, date):
        return agora
    return datetime.now(timezone.utc).date()


def situacao(autorizacao, agora=None) -> str:
    """`sem_autorizacao`, `ativa` ou o motivo de estar fora do ar."""
    if not autorizacao:
        return "sem_autorizacao"
    status = str((autorizacao or {}).get("status") or "").strip().lower()
    if status in {"suspensa", "revogada"}:
        return status
    fim = _data((autorizacao or {}).get("fim"))
    if status == "ativa" and fim and fim < hoje(agora):
        return "vencida"
    if status == "ativa":
        return "ativa"
    return "pendente"


def ativa(autorizacao, agora=None) -> bool:
    return situacao(autorizacao, agora) == "ativa"


# --- Escopo e perfil --------------------------------------------------------


def escopo_da_camada(camada: str) -> str:
    return ESCOPO_DA_CAMADA.get((camada or "").strip().lower(), "terceiros")


def motivo_do_escopo(autorizacao, camada: str) -> str:
    escopo = escopo_da_camada(camada)
    if escopo not in perceber_escopo(autorizacao):
        return "escopo"
    return ""


def motivo_do_perfil(autorizacao, perfis_criadora, perfil_id=0) -> str:
    cobertos = perceber_perfis(autorizacao)
    ativos = {
        int(item["id"])
        for item in perfis_criadora or []
        if str(item.get("status") or "").strip().lower() == "ativo"
    }
    if not cobertos:
        return "perfil"
    if not (set(cobertos) & ativos):
        return "perfil"
    if perfil_id and int(perfil_id) not in cobertos:
        return "perfil"
    return ""


def modo_do_escopo(autorizacao, camada: str) -> str:
    escopo = escopo_da_camada(camada)
    return perceber_modos(autorizacao).get(escopo) or "aprovar_cada_item"


def exige_aprovacao(autorizacao, camada: str) -> bool:
    return modo_do_escopo(autorizacao, camada) != "automatico_no_escopo"


# --- Trava de envio ---------------------------------------------------------


def avaliar_envio(
    autorizacao,
    camada: str,
    perfis_criadora=(),
    perfil_id: int = 0,
    midias_confirmadas: bool = False,
    agora=None,
) -> dict:
    """A trava única do envio em nome da criadora.

    Devolve `ok`, `motivo` (código), `mensagem`, `escopo`, `modo` e
    `exige_aprovacao`. Não grava nada: quem chama decide o que fazer.
    """
    estado = situacao(autorizacao, agora)
    escopo = escopo_da_camada(camada)
    base = {
        "ok": False,
        "motivo": estado if estado != "ativa" else "",
        "escopo": escopo,
        "modo": "",
        "exige_aprovacao": False,
    }
    if estado != "ativa":
        return {**base, "mensagem": MOTIVOS_BLOQUEIO.get(estado, MOTIVOS_BLOQUEIO["sem_autorizacao"])}
    motivo = motivo_do_escopo(autorizacao, camada)
    if motivo:
        return {**base, "motivo": motivo, "mensagem": MOTIVOS_BLOQUEIO[motivo]}
    motivo = motivo_do_perfil(autorizacao, perfis_criadora, perfil_id)
    if motivo:
        return {**base, "motivo": motivo, "mensagem": MOTIVOS_BLOQUEIO[motivo]}
    if not midias_confirmadas:
        return {**base, "motivo": "midia", "mensagem": MOTIVOS_BLOQUEIO["midia"]}
    modo = modo_do_escopo(autorizacao, camada)
    return {
        "ok": True,
        "motivo": "",
        "mensagem": "",
        "escopo": escopo,
        "modo": modo,
        "exige_aprovacao": modo != "automatico_no_escopo",
    }


def mensagem_do_motivo(motivo: str) -> str:
    return MOTIVOS_BLOQUEIO.get(motivo or "", MOTIVOS_BLOQUEIO["sem_autorizacao"])


# --- Lembrete de perfis -----------------------------------------------------


def proximo_lembrete(dias: int = LEMBRETE_DIAS_PADRAO, agora=None) -> str:
    base = hoje(agora)
    return (base + timedelta(days=max(1, int(dias or LEMBRETE_DIAS_PADRAO)))).isoformat()


def lembrete_vencido(perfil, agora=None) -> bool:
    quando = _data((perfil or {}).get("proximo_lembrete_em"))
    if quando is None:
        return not (perfil or {}).get("confirmado_pela_criadora_em")
    return quando <= hoje(agora)


def perfis_para_confirmar(perfis, agora=None) -> list[dict]:
    return [
        dict(item)
        for item in perfis or []
        if str(item.get("status") or "").strip().lower() == "ativo"
        and lembrete_vencido(dict(item), agora)
    ]


def precisa_confirmar_perfis(perfis, agora=None) -> bool:
    return bool(perfis_para_confirmar(perfis, agora))


# --- Rotulos auxiliares -----------------------------------------------------


def rotulo_escopo(chave: str) -> str:
    return (ESCOPO_POR_CHAVE.get(chave) or {}).get("rotulo", chave)


def rotulo_impacto(chave: str) -> str:
    return {"baixo": "baixo impacto", "medio": "médio impacto", "alto": "maior impacto"}.get(
        chave, chave
    )


# --- Uso com o banco --------------------------------------------------------


def avaliacao_da_acao(criadora_id: int, camada: str, urls=(), perfil_id: int = 0,
                      agora=None) -> dict:
    """Lê a autorização vigente, os perfis e as mídias e aplica a trava."""
    from app import db

    autorizacao = db.autorizacao_vigente(criadora_id, agora)
    perfis = db.listar_perfis_monitorados(criadora_id, status="ativo")
    midias = db.midias_confirmadas(criadora_id, urls)
    avaliacao = avaliar_envio(
        autorizacao,
        camada,
        perfis_criadora=[dict(item) for item in perfis],
        perfil_id=perfil_id,
        midias_confirmadas=midias,
        agora=agora,
    )
    avaliacao["autorizacao"] = autorizacao
    avaliacao["midias_confirmadas"] = midias
    return avaliacao


def situacao_para_tela(criadora_id: int, agora=None) -> dict:
    """Resumo da autorização vigente, para o painel e a trava."""
    from app import db

    autorizacao = db.autorizacao_vigente(criadora_id, agora)
    estado = situacao(autorizacao, agora)
    return {
        "autorizacao": autorizacao,
        "estado": estado,
        "ativa": estado == "ativa",
        "mensagem": mensagem_do_motivo(estado),
        "escopos": perceber_escopo(autorizacao),
        "modos": perceber_modos(autorizacao),
        "perfis": perceber_perfis(autorizacao),
    }


def espelhar_aprovacao(acao: dict, avaliacao: dict) -> str:
    """Define o estado de aprovação inicial de um degrau recém-criado."""
    if not avaliacao.get("ok"):
        return "bloqueado"
    return "pendente" if avaliacao.get("exige_aprovacao") else "automatica"


def aplicar_aprovacao_inicial(acao_id: int, avaliacao: dict) -> None:
    from app import db

    autorizacao = avaliacao.get("autorizacao") or {}
    estado = espelhar_aprovacao({}, avaliacao)
    if estado == "pendente":
        db.marcar_aprovacao_pendente(
            acao_id,
            autorizacao.get("id"),
            autorizacao.get("contrato_versao") or "",
            avaliacao.get("modo") or "",
        )
    elif estado == "automatica":
        db.marcar_aprovacao_automatica(
            acao_id,
            autorizacao.get("id"),
            autorizacao.get("contrato_versao") or "",
            avaliacao.get("modo") or "",
        )


def pasta_contratos() -> str:
    import os
    from pathlib import Path

    caminho = Path(os.getenv("CONTRATOS_DIR", "media/contratos"))
    caminho.mkdir(parents=True, exist_ok=True)
    return str(caminho)


def meses_retencao_contrato() -> int:
    import os

    try:
        return max(1, int(os.getenv("RETENCAO_CONTRATO_MESES", str(RETENCAO_MESES_PADRAO))))
    except ValueError:
        return RETENCAO_MESES_PADRAO


def _corte_retencao(meses: int, agora=None) -> str:
    base = datetime.now(timezone.utc)
    if isinstance(agora, datetime):
        base = agora
    return (base - timedelta(days=30 * max(1, int(meses)))).isoformat()


def exportar_autorizacao(autorizacao: dict, eventos=()) -> str:
    """CSV só de metadados (sem conteúdo explícito), antes de excluir o PDF."""
    import csv
    from pathlib import Path

    pasta = Path(pasta_contratos()) / "exportacoes"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"autorizacao-{autorizacao['id']}.csv"
    with caminho.open("w", encoding="utf-8", newline="") as arquivo:
        escritor = csv.writer(arquivo)
        escritor.writerow(
            [
                "autorizacao_id",
                "criadora_id",
                "status",
                "contrato_versao",
                "contrato_referencia",
                "assinada_em",
                "revogada_em",
                "escopos",
                "perfis",
                "modos",
            ]
        )
        escritor.writerow(
            [
                autorizacao.get("id"),
                autorizacao.get("criadora_id"),
                autorizacao.get("status"),
                autorizacao.get("contrato_versao"),
                autorizacao.get("contrato_referencia"),
                autorizacao.get("assinada_em"),
                autorizacao.get("revogada_em"),
                ";".join(perceber_escopo(autorizacao)),
                ";".join(str(item) for item in perceber_perfis(autorizacao)),
                ";".join(f"{chave}={valor}" for chave, valor in perceber_modos(autorizacao).items()),
            ]
        )
        escritor.writerow([])
        escritor.writerow(["evento", "tipo", "detalhe", "criado_em"])
        for evento in eventos or ():
            escritor.writerow(
                [
                    evento.get("id"),
                    evento.get("tipo"),
                    evento.get("detalhe"),
                    evento.get("criado_em"),
                ]
            )
    return str(caminho)


def expirar_contratos_antigos(meses=None, agora=None) -> int:
    """Ativo + 12 meses: exporta os metadados e apaga só o PDF assinado."""
    import os
    from pathlib import Path

    from app import db

    meses = meses or meses_retencao_contrato()
    corte = _corte_retencao(meses, agora)
    removidos = 0
    for autorizacao in db.autorizacoes_para_expiracao(corte):
        eventos = db.listar_eventos_autorizacao(autorizacao["id"])
        try:
            exportacao = exportar_autorizacao(autorizacao, eventos)
        except OSError:
            continue
        arquivo = autorizacao.get("contrato_arquivo") or ""
        if arquivo:
            caminho = Path(pasta_contratos()) / Path(arquivo).name
            try:
                caminho.unlink(missing_ok=True)
            except OSError:
                continue
        db.registrar_exclusao_contrato(autorizacao["id"], os.path.basename(exportacao))
        removidos += 1
    return removidos


def rotina_diaria(agora=None) -> dict:
    """Lembrete de perfis (padrão 30 dias) e retenção do contrato."""
    from app import db

    dia = hoje(agora).isoformat()
    perfis = db.perfis_com_lembrete_vencido(agora)
    avisos = 0
    for perfil in perfis:
        criadora_id = perfil["criadora_id"]
        if not db.reservar_rotina_diaria(f"lembrete_perfis_{criadora_id}", dia):
            continue
        db.notificar_operadores_da_criadora(
            criadora_id,
            "lembrete_perfis",
            "A criadora ainda não confirmou os perfis monitorados"
            f" (lembrete de {db.dias_lembrete_perfis()} dias).",
        )
        avisos += 1
    expirados = 0
    try:
        expirados = expirar_contratos_antigos(agora=agora)
    except Exception:  # retencao nunca derruba o ciclo
        pass
    return {
        "executada": True,
        "perfis_pendentes": len(perfis),
        "avisos": avisos,
        "contratos_expirados": expirados,
    }
