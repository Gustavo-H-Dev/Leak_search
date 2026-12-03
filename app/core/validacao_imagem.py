"""Validação por imagem e pontuação final (card V3).

O texto reúne os candidatos; a imagem decide se o resultado é da criadora. Para
cada candidato com hashes (V2), este módulo:

1. compara pHash, dHash e wHash com todas as variações da base de referência
   (V1), exigindo concordância de pelo menos dois tipos de hash;
2. aplica a lista de rejeição por hash (resultados confirmados como de outra
   pessoa com o mesmo nome) antes de qualquer pontuação;
3. combina a nota do texto, a nota da imagem e a nota do rosto (V4) com pesos
   configuráveis, sabendo que **texto sozinho nunca valida**;
4. coloca o candidato numa faixa: validado, dúvida, improvável ou sem imagem;
5. guarda a decisão da máquina e a decisão humana, com data, para calibração.

Modo sombra: por padrão o sistema só calcula e mostra as faixas; não age. A
decisão do dono (card V3, opção B) é que a criadora confirme "É meu" antes de
qualquer aviso, mesmo quando o modo sombra for desligado.

A trava do rosto vale sempre: rosto sozinho nunca autoriza aviso de remoção.
Nada aqui baixa mídia, guarda imagem ou envia aviso.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

from app import db

FAIXAS = {
    "validado": "Validado",
    "duvida": "Dúvida",
    "improvavel": "Improvável",
    "sem_imagem": "Sem imagem",
}
FAIXAS_CRIADORA = {
    "validado": "Muito parecida com uma das suas fotos",
    "duvida": "Pode ser outra pessoa",
    "improvavel": "Parece ser outra pessoa",
    "sem_imagem": "Não encontramos imagem para comparar",
}
TIPOS_HASH = ("phash", "dhash", "whash")
DECISOES_HUMANAS = {
    "confirmado": "Confirmado pela pessoa",
    "rejeitado": "Outra pessoa com o mesmo nome",
    "incerto": "Não sei",
    "contestado": "Contestado pela criadora",
    "corrigido": "Corrigido na amostra de auditoria",
}


# --- Configuração -----------------------------------------------------------


def _int_env(nome: str, padrao: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def _flag_env(nome: str, padrao: str) -> bool:
    return os.getenv(nome, padrao).strip().lower() in {"1", "true", "sim", "s", "on"}


def modo_sombra() -> bool:
    """Ligado por padrão; só desliga com confirmação do dono."""
    return _flag_env("VALIDACAO_MODO_SOMBRA", "1")


def limite_validado() -> int:
    return _int_env("VALIDACAO_LIMITE_VALIDADO", 82, 1, 100)


def limite_improvavel() -> int:
    return _int_env("VALIDACAO_LIMITE_IMPROVAVEL", 45, 0, 99)


def limite_concordancia_bits() -> int:
    """Distância máxima de Hamming para um tipo de hash concordar."""
    return _int_env("VALIDACAO_HASH_BITS", 12, 1, 32)


def minimo_concordancia() -> int:
    return _int_env("VALIDACAO_HASH_MINIMO", 2, 1, 3)


def limite_rejeicao_bits() -> int:
    return _int_env("VALIDACAO_REJEICAO_BITS", 10, 1, 32)


def limite_rosto_validado() -> int:
    return _int_env("VALIDACAO_ROSTO_VALIDADO", 78, 1, 100)


def limite_rosto_improvavel() -> int:
    return _int_env("VALIDACAO_ROSTO_IMPROVAVEL", 38, 0, 99)


def limite_texto_forte() -> int:
    """Nota de texto que, junto do rosto, ainda pode validar (nunca sozinha)."""
    return _int_env("VALIDACAO_TEXTO_FORTE", 60, 1, 100)


def pesos() -> dict:
    texto = _int_env("VALIDACAO_PESO_TEXTO", 20, 0, 100)
    imagem = _int_env("VALIDACAO_PESO_IMAGEM", 55, 0, 100)
    rosto = _int_env("VALIDACAO_PESO_ROSTO", 25, 0, 100)
    total = texto + imagem + rosto
    if total <= 0:
        texto, imagem, rosto, total = 20, 55, 25, 100
    return {
        "texto": texto / total,
        "imagem": imagem / total,
        "rosto": rosto / total,
    }


def amostra_auditoria_percentual() -> int:
    return _int_env("VALIDACAO_AMOSTRA_PERCENTUAL", 5, 0, 100)


def configuracao() -> dict:
    return {
        "modo_sombra": modo_sombra(),
        "limite_validado": limite_validado(),
        "limite_improvavel": limite_improvavel(),
        "concordancia_bits": limite_concordancia_bits(),
        "minimo_concordancia": minimo_concordancia(),
        "rejeicao_bits": limite_rejeicao_bits(),
        "rosto_validado": limite_rosto_validado(),
        "rosto_improvavel": limite_rosto_improvavel(),
        "texto_forte": limite_texto_forte(),
        "pesos": pesos(),
        "amostra_percentual": amostra_auditoria_percentual(),
    }


# --- Hashes -----------------------------------------------------------------


def _como_json(valor) -> dict:
    if isinstance(valor, dict):
        return valor
    if isinstance(valor, str):
        try:
            dados = json.loads(valor or "{}")
        except (TypeError, ValueError):
            return {}
        return dados if isinstance(dados, dict) else {}
    return {}


def _lista(valor) -> list[str]:
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, (list, tuple)):
        return [str(item) for item in valor if str(item).strip()]
    return []


def distancia_hamming(hash_a: str, hash_b: str) -> int:
    """Bits diferentes entre dois hashes hexadecimais de mesmo tamanho."""
    try:
        a = int(str(hash_a), 16)
        b = int(str(hash_b), 16)
    except (TypeError, ValueError):
        return 64
    if len(str(hash_a)) != len(str(hash_b)):
        return 64
    return (a ^ b).bit_count()


def _melhor_distancia(lista_a, lista_b) -> int | None:
    melhor = None
    for valor_a in lista_a:
        for valor_b in lista_b:
            distancia = distancia_hamming(valor_a, valor_b)
            if melhor is None or distancia < melhor:
                melhor = distancia
    return melhor


def comparar_hashes(hashes_candidato, referencias) -> dict:
    """Melhor referência e a concordância entre os três tipos de hash.

    Devolve ``nota`` (0-100), ``concordancia`` (quantos tipos passaram do
    limiar), ``referencia_id``, ``hash_tipo`` (o que mais pesou), as distâncias
    por tipo e se a imagem confirma a referência.
    """
    candidato = _como_json(hashes_candidato)
    minimo = minimo_concordancia()
    limiar_bits = limite_concordancia_bits()
    melhor: dict | None = None
    for referencia in referencias or []:
        referencia_hashes = _como_json(referencia.get("hashes"))
        distancias = {}
        for tipo in TIPOS_HASH:
            valores_ref = _lista(referencia_hashes.get(tipo))
            valores_cand = _lista(candidato.get(tipo))
            if not valores_ref or not valores_cand:
                continue
            distancia = _melhor_distancia(valores_ref, valores_cand)
            if distancia is not None:
                distancias[tipo] = distancia
        if not distancias:
            continue
        concordantes = {
            tipo: distancia
            for tipo, distancia in distancias.items()
            if distancia <= limiar_bits
        }
        confirmada = len(concordantes) >= minimo
        if confirmada:
            # A nota usa o pior tipo concordante: os três precisam estar perto.
            base = max(concordantes.values())
            nota = max(0, min(100, round(100 * (1 - base / 64))))
            tipo_forte = min(concordantes, key=concordantes.get)
        else:
            base = min(distancias.values())
            nota = max(0, min(100, round(100 * (1 - base / 64))))
            # Sem concordância suficiente, a nota não passa da faixa de dúvida.
            nota = min(nota, max(0, limite_validado() - 1))
            tipo_forte = min(distancias, key=distancias.get)
        item = {
            "referencia_id": referencia.get("id"),
            "nota": nota,
            "concordancia": len(concordantes),
            "confirmada": confirmada,
            "hash_tipo": tipo_forte,
            "distancias": distancias,
            "tipo_referencia": referencia.get("tipo") or "foto",
        }
        chave = (item["confirmada"], item["concordancia"], item["nota"])
        if melhor is None or chave > (
            melhor["confirmada"],
            melhor["concordancia"],
            melhor["nota"],
        ):
            melhor = item
    if melhor is None:
        return {
            "nota": None,
            "concordancia": 0,
            "confirmada": False,
            "referencia_id": None,
            "hash_tipo": "",
            "distancias": {},
        }
    return melhor


def rejeicao_correspondente(hashes_candidato, rejeicoes) -> dict | None:
    """Acha a rejeição mais parecida (resultado de outra pessoa já confirmada)."""
    candidato = _como_json(hashes_candidato)
    melhor = None
    for rejeicao in rejeicoes or []:
        tipo = str(rejeicao.get("tipo_hash") or "")
        if tipo not in TIPOS_HASH:
            continue
        valores = _lista(candidato.get(tipo))
        if not valores:
            continue
        distancia = _melhor_distancia([rejeicao.get("valor")], valores)
        if distancia is None or distancia > limite_rejeicao_bits():
            continue
        if melhor is None or distancia < melhor["distancia"]:
            melhor = {
                "id": rejeicao.get("id"),
                "tipo_hash": tipo,
                "distancia": distancia,
            }
    return melhor


# --- Faixas -----------------------------------------------------------------


def _sorteada(candidato_id: int, momento: datetime) -> bool:
    percentual = amostra_auditoria_percentual()
    if percentual <= 0:
        return False
    semana = momento.strftime("%G-W%V")
    digest = hashlib.sha256(f"{candidato_id}:{semana}".encode()).hexdigest()
    return int(digest[:8], 16) % 100 < percentual


def _explicacao(faixa: str, motivos) -> str:
    if faixa == "validado":
        if any("rosto" in motivo for motivo in motivos):
            return "A imagem e o rosto batem com as suas fotos."
        return "A imagem é muito parecida com uma das suas fotos."
    if faixa == "duvida":
        if any("rosto" in motivo for motivo in motivos):
            return "O rosto se parece, mas ainda não é certeza. Vamos conferir juntos."
        return "Pode ser outra pessoa. Queremos a sua confirmação."
    if faixa == "improvavel":
        return "Parece ser outra pessoa."
    return "Não encontramos imagem para comparar."


def _faixa(
    *,
    sem_imagem: bool,
    rejeitada: bool,
    imagem_confirmada: bool,
    nota_imagem: int | None,
    nota_texto: int,
    nota_rosto: int | None,
) -> tuple[str, list[str]]:
    motivos: list[str] = []
    if sem_imagem:
        return "sem_imagem", ["não foi possível obter imagem do resultado"]
    if rejeitada:
        return "improvavel", ["os hashes batem com outra pessoa já confirmada"]

    rosto_forte = nota_rosto is not None and nota_rosto >= limite_rosto_validado()
    rosto_fraco = nota_rosto is not None and nota_rosto <= limite_rosto_improvavel()
    texto_forte = nota_texto >= limite_texto_forte()

    if imagem_confirmada and nota_imagem is not None and nota_imagem >= limite_validado():
        motivos.append(f"imagem confirma a referência (nota {nota_imagem})")
        if rosto_forte:
            motivos.append("rosto também confirma a referência")
        return "validado", motivos

    if rosto_forte and (imagem_confirmada or texto_forte):
        motivos.append("rosto confirma a criadora")
        if imagem_confirmada:
            motivos.append("imagem também confirma a referência")
        if texto_forte:
            motivos.append("texto tem sinal forte da criadora")
        return "validado", motivos

    if rosto_forte:
        # Trava do card: rosto sozinho nunca valida nem autoriza aviso.
        motivos.append("rosto sozinho não basta: vai para a revisão humana")
        return "duvida", motivos

    if nota_imagem is not None and not imagem_confirmada and nota_imagem <= limite_improvavel():
        motivos.append("imagem claramente diferente das referências")
        return "improvavel", motivos

    if rosto_fraco and not imagem_confirmada:
        motivos.append("rosto parece de outra pessoa")
        if nota_imagem is not None:
            motivos.append("imagem também não confirma")
        return "improvavel", motivos

    if nota_imagem is not None and nota_imagem >= limite_validado():
        motivos.append("imagem parecida, mas os hashes não concordam o bastante")
    elif nota_imagem is not None:
        motivos.append("imagem na faixa intermediária")
    if nota_rosto is not None:
        motivos.append("rosto na faixa intermediária")
    if texto_forte:
        motivos.append("texto forte, mas texto sozinho não valida")
    return "duvida", motivos


def _nota_final(
    faixa: str,
    nota_texto: int,
    nota_imagem: int | None,
    nota_rosto: int | None,
) -> int:
    mapa = pesos()
    soma = mapa["texto"] * max(0, min(100, nota_texto))
    total = mapa["texto"]
    if nota_imagem is not None:
        soma += mapa["imagem"] * nota_imagem
        total += mapa["imagem"]
    if nota_rosto is not None:
        soma += mapa["rosto"] * nota_rosto
        total += mapa["rosto"]
    nota = round(soma / total) if total else 0
    # A imagem valida: texto (ou rosto sozinho) não chega à faixa validada.
    if faixa != "validado":
        nota = min(nota, max(0, limite_validado() - 1))
    if faixa == "sem_imagem":
        nota = min(nota, limite_improvavel())
    return max(0, min(100, int(nota)))


# --- Avaliação --------------------------------------------------------------


def avaliar_candidato(
    candidato_id: int, *, criadora_id: int | None = None, agora=None
) -> dict:
    """Calcula e grava a faixa de um candidato. Devolve o registro final."""
    candidato = db.obter_candidato_por_id(int(candidato_id))
    if not candidato:
        return {"ok": False, "motivo": "Candidato não encontrado."}
    dono = int(candidato.get("user_id") or 0)
    if criadora_id is not None and dono != int(criadora_id):
        return {"ok": False, "motivo": "Candidato de outra criadora."}
    if str(candidato.get("status") or "") == "official":
        return {"ok": False, "motivo": "Página oficial não entra na validação."}

    momento = agora if isinstance(agora, datetime) else datetime.now(timezone.utc)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    nota_texto = max(0, min(100, int(candidato.get("nota") or 0)))
    imagem = db.obter_candidato_imagem(int(candidato_id))
    existente = db.obter_avaliacao_candidato(int(candidato_id), dono) or {}
    nota_rosto = existente.get("nota_rosto")
    n_rostos = int(existente.get("n_rostos") or 0)

    if not imagem or str(imagem.get("estado") or "") != "ok":
        faixa = "sem_imagem"
        motivos = [
            "não foi possível obter imagem do resultado"
            if imagem
            else "a imagem do resultado ainda não foi coletada"
        ]
        nota_imagem = None
        concordancia = 0
        referencia_id = None
        hash_tipo = ""
    else:
        hashes = imagem.get("hashes")
        rejeicoes = db.listar_rejeicoes_hash(dono)
        rejeitada = rejeicao_correspondente(hashes, rejeicoes)
        comparacao = comparar_hashes(
            hashes, db.listar_referencias_imagem(dono, limite=2000)
        )
        nota_imagem = comparacao["nota"]
        concordancia = comparacao["concordancia"]
        referencia_id = comparacao["referencia_id"]
        hash_tipo = comparacao["hash_tipo"]
        if nota_imagem is None:
            faixa = "sem_imagem"
            motivos = ["a base de referência da criadora ainda está vazia"]
        else:
            faixa, motivos = _faixa(
            sem_imagem=False,
            rejeitada=bool(rejeitada),
            imagem_confirmada=bool(comparacao["confirmada"]),
            nota_imagem=nota_imagem,
            nota_texto=nota_texto,
                nota_rosto=nota_rosto,
            )
            if rejeitada:
                motivos.append(
                    f"parecido com outra pessoa ({rejeitada['tipo_hash']})"
                )

    nota_final = _nota_final(faixa, nota_texto, nota_imagem, nota_rosto)
    amostra = _sorteada(int(candidato_id), momento) and faixa in {
        "improvavel",
        "validado",
    }
    explicacao = _explicacao(faixa, motivos)
    db.salvar_avaliacao_candidato(
        int(candidato_id),
        dono,
        nota_texto=nota_texto,
        nota_imagem=nota_imagem,
        nota_rosto=nota_rosto,
        n_rostos=n_rostos,
        nota_final=nota_final,
        faixa=faixa,
        concordancia=concordancia,
        referencia_id=referencia_id,
        hash_tipo=hash_tipo,
        motivos=motivos,
        explicacao=explicacao,
        modo_sombra=modo_sombra(),
        amostra_auditoria=amostra,
        decisao_maquina=faixa,
    )
    registro = db.obter_avaliacao_candidato(int(candidato_id), dono)
    return {"ok": True, **(registro or {})}


def reavaliar_candidato(candidato_id: int, criadora_id: int | None = None) -> dict:
    return avaliar_candidato(candidato_id, criadora_id=criadora_id)


def avaliar_pendentes(criadora_id: int, limite: int = 200) -> dict:
    """Avalia os candidatos da criadora que ainda não têm faixa calculada."""
    linhas = db.listar_candidatos_revisao_filtrada(
        criadora_id, status="pending", limite=limite
    )
    avaliados = 0
    for linha in linhas:
        candidato_id = int(linha["id"])
        if db.obter_avaliacao_candidato(candidato_id, criadora_id):
            continue
        resultado = avaliar_candidato(candidato_id, criadora_id=criadora_id)
        if resultado.get("ok"):
            avaliados += 1
    return {"avaliados": avaliados}


def pode_enviar_aviso(avaliacao: dict, confirmacao_humana: bool = False) -> bool:
    """Trava do card: rosto sozinho nunca basta; humano sempre pode confirmar."""
    if not avaliacao:
        return False
    if confirmacao_humana:
        return True
    if avaliacao.get("modo_sombra"):
        return False
    if avaliacao.get("faixa") != "validado":
        return False
    if avaliacao.get("decisao_humana") != "confirmado":
        return False
    if avaliacao.get("nota_rosto") is None:
        # Sem rosto, a imagem confirmada e o texto forte já bastam.
        return (avaliacao.get("nota_imagem") or 0) >= limite_validado() and (
            avaliacao.get("nota_texto") or 0
        ) >= limite_texto_forte()
    return (
        (avaliacao.get("nota_rosto") or 0) >= limite_rosto_validado()
        and ((avaliacao.get("nota_imagem") or 0) >= limite_validado()
             or (avaliacao.get("nota_texto") or 0) >= limite_texto_forte())
    )


def acao_automatica(avaliacao: dict) -> str:
    """No modo sombra, nenhuma. Fora dele, só pede confirmação à criadora (B)."""
    if not avaliacao or avaliacao.get("modo_sombra"):
        return ""
    if avaliacao.get("faixa") != "validado":
        return ""
    if avaliacao.get("decisao_humana"):
        return ""
    return "pedir_confirmacao_criadora"


# --- Calibração -------------------------------------------------------------


def _semana(iso: str) -> str:
    try:
        momento = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "sem data"
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.strftime("%G-W%V")


def calibracao(criadora_id: int, limite: int = 500) -> dict:
    """Distribuição, precisão, cobertura, matriz e simulação de limites."""
    linhas = db.listar_avaliacoes_criadora(criadora_id, limite=limite)
    distribuicao = {f"{inicio}-{inicio + 9}": 0 for inicio in range(0, 100, 10)}
    matriz = {faixa: {} for faixa in FAIXAS}
    semanas: dict[str, dict] = {}
    confirmados = rejeitados = incertos = 0
    for item in linhas:
        nota = int(item.get("nota_final") or 0)
        faixa_nota = f"{min(90, (nota // 10) * 10)}-{min(99, (nota // 10) * 10 + 9)}"
        distribuicao[faixa_nota] = distribuicao.get(faixa_nota, 0) + 1
        decisao = str(item.get("decisao_humana") or "pendente")
        matriz.setdefault(str(item.get("faixa") or "sem_imagem"), {})
        matriz[str(item.get("faixa") or "sem_imagem")][decisao] = (
            matriz[str(item.get("faixa") or "sem_imagem")].get(decisao, 0) + 1
        )
        if decisao == "confirmado":
            confirmados += 1
        elif decisao == "rejeitado":
            rejeitados += 1
        elif decisao in {"incerto", "contestado"}:
            incertos += 1
        semana = _semana(item.get("decidido_em") or item.get("avaliado_em"))
        balde = semanas.setdefault(
            semana, {"semana": semana, "confirmados": 0, "rejeitados": 0, "incertos": 0}
        )
        if decisao == "confirmado":
            balde["confirmados"] += 1
        elif decisao == "rejeitado":
            balde["rejeitados"] += 1
        elif decisao:
            balde["incertos"] += 1

    decididos = confirmados + rejeitados
    precisao = round(100 * confirmados / decididos) if decididos else None
    cobertura = (
        round(100 * (decididos + incertos) / len(linhas)) if linhas else None
    )
    simulacao = []
    atual = limite_validado()
    for candidato_limite in sorted({max(1, atual - 10), atual, min(100, atual + 10)}):
        validados = sum(
            1
            for item in linhas
            if item.get("nota_imagem") is not None
            and int(item.get("concordancia") or 0) >= minimo_concordancia()
            and int(item.get("nota_imagem") or 0) >= candidato_limite
        )
        simulacao.append(
            {
                "limite": candidato_limite,
                "validados": validados,
                "mudanca": validados
                - sum(1 for item in linhas if item.get("faixa") == "validado"),
            }
        )
    return {
        "total": len(linhas),
        "distribuicao": distribuicao,
        "matriz": matriz,
        "precisao": precisao,
        "cobertura": cobertura,
        "confirmados": confirmados,
        "rejeitados": rejeitados,
        "incertos": incertos,
        "semanas": sorted(semanas.values(), key=lambda item: item["semana"]),
        "simulacao": simulacao,
        "configuracao": configuracao(),
        "faixas": FAIXAS,
        "decisoes": DECISOES_HUMANAS,
    }


def resumo(criadora_id: int) -> dict:
    contagem = db.contar_avaliacoes_criadora(criadora_id)
    total = sum(contagem.values())
    return {
        "contagem": contagem,
        "total": total,
        "modo_sombra": modo_sombra(),
        "configuracao": configuracao(),
        "explicacoes": FAIXAS_CRIADORA,
        "amostra": len(db.listar_amostra_auditoria(criadora_id, limite=500)),
    }
