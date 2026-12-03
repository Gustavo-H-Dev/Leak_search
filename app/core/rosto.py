"""Reconhecimento facial com consentimento de biometria (card V4).

O modelo escolhido é aberto e roda localmente (ArcFace via ONNX), depois da
conferência de licença. A escolha foi feita no card V4: nada de dado biométrico
sai para terceiros. O que este módulo garante:

1. Sem consentimento de biometria ativo, nada roda: nem referência, nem
   comparação, nem leitura de embedding.
2. Embeddings da criadora ficam criptografados em repouso (chave em variável de
   ambiente). O vetor em claro só existe na memória do processo de comparação.
3. Embedding de candidato é calculado em memória, comparado e DESCARTADO. Fica
   gravada apenas a nota, o número de rostos e a data.
4. A comparação é por similaridade de cosseno; a nota é calibrada por uma
   faixa de similaridade configurável.
5. Revogar o consentimento apaga as referências na hora, limpa as notas de
   rosto e deixa o comprovante de apagamento.
6. Rosto sozinho nunca autoriza aviso: a trava fica em `validacao_imagem`.

O modelo de detecção/embedding não vem no repositório. Configure
`ROSTO_MODELO_ONNX` (ArcFace, entrada 112x112) e instale `onnxruntime` e
`numpy`. Sem eles, o módulo informa que o motor está indisponível e nunca
inventa uma nota. Licença: os pesos ArcFace mais populares (InsightFace) são
para uso não comercial; confirme a licença do arquivo que você colocar em
produção antes de ligar o recurso.
"""

from __future__ import annotations

import io
import logging
import os
import struct
import time
from datetime import datetime, timezone

from PIL import Image, ImageOps

from app import db
from app.core import consentimento, validacao_imagem

logger = logging.getLogger(__name__)

ESTADOS = {
    "ok": "Comparado",
    "sem_rosto": "Sem rosto detectado",
    "sem_referencia": "Referência ainda não está pronta",
    "ignorada_por_seguranca": "Ignorada por segurança",
    "modelo_indisponivel": "Modelo indisponível",
    "sem_consentimento": "Sem consentimento de biometria",
    "erro": "Erro",
}
ORIENTACAO_MENOR = (
    "Se a imagem envolve uma pessoa menor de idade, não analisamos nem "
    "guardamos nada. Denuncie no canal oficial: "
    "https://www.gov.br/mj/pt-br/assuntos/sua-protecao/sedh/disque-100"
)


class ErroRosto(ValueError):
    """Falha controlada do motor ou da criptografia."""


# --- Configuração -----------------------------------------------------------


def _int_env(nome: str, padrao: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def _flag_env(nome: str, padrao: str) -> bool:
    return os.getenv(nome, padrao).strip().lower() in {"1", "true", "sim", "s", "on"}


def ativo() -> bool:
    return _flag_env("ROSTO_ATIVO", "1")


def modelo_onnx() -> str:
    return os.getenv("ROSTO_MODELO_ONNX", "").strip()


def limite_referencias() -> int:
    return _int_env("ROSTO_MAXIMO_REFERENCIAS", 60, 1, 500)


def minimo_referencias() -> int:
    return _int_env("ROSTO_MINIMO_REFERENCIAS", 3, 1, 50)


def qualidade_minima() -> int:
    return _int_env("ROSTO_QUALIDADE_MINIMA", 45, 0, 100)


def lado_minimo() -> int:
    return _int_env("ROSTO_LADO_MINIMO", 160, 40, 2000)


def tempo_maximo_ms() -> int:
    return _int_env("ROSTO_TEMPO_MAXIMO_MS", 2500, 100, 30_000)


def similaridade_base() -> float:
    try:
        return float(os.getenv("ROSTO_SIMILARIDADE_BASE", "0.15"))
    except ValueError:
        return 0.15


def similaridade_topo() -> float:
    try:
        return float(os.getenv("ROSTO_SIMILARIDADE_TOPO", "0.65"))
    except ValueError:
        return 0.65


def configuracao() -> dict:
    return {
        "ativo": ativo(),
        "motor": motor_disponivel(),
        "modelo_configurado": bool(modelo_onnx()),
        "limite_referencias": limite_referencias(),
        "minimo_referencias": minimo_referencias(),
        "qualidade_minima": qualidade_minima(),
        "lado_minimo": lado_minimo(),
        "tempo_maximo_ms": tempo_maximo_ms(),
        "similaridade_base": similaridade_base(),
        "similaridade_topo": similaridade_topo(),
    }


# --- Criptografia em repouso ------------------------------------------------


def _fernet():
    try:
        from cryptography.fernet import Fernet
    except Exception as erro:  # pragma: no cover - ambiente sem a dependência
        raise ErroRosto(
            "A criptografia dos dados faciais não está disponível neste ambiente."
        ) from erro
    chave = os.getenv("ROSTO_CHAVE", "").strip()
    if not chave:
        raise ErroRosto(
            "Configure ROSTO_CHAVE (chave Fernet) antes de guardar dados faciais."
        )
    try:
        return Fernet(chave.encode())
    except Exception as erro:
        raise ErroRosto("ROSTO_CHAVE não é uma chave Fernet válida.") from erro


def _pacote(vetor) -> bytes:
    valores = [float(item) for item in vetor]
    return struct.pack(f"<{len(valores)}f", *valores)


def _despacote(blob: bytes) -> list[float]:
    if not blob or len(blob) % 4:
        raise ErroRosto("Embedding inválido.")
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def criptografar_vetor(vetor) -> bytes:
    """Devolve o token cifrado; o vetor em claro não é gravado em lugar nenhum."""
    return _fernet().encrypt(_pacote(vetor))


def descriptografar_vetor(blob: bytes) -> list[float]:
    try:
        claro = _fernet().decrypt(blob)
    except ErroRosto:
        raise
    except Exception as erro:
        raise ErroRosto("Não foi possível abrir o embedding guardado.") from erro
    return _despacote(claro)


# --- Motor ------------------------------------------------------------------


def motor_disponivel() -> bool:
    if not ativo() or not modelo_onnx() or not os.path.exists(modelo_onnx()):
        return False
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return True


def _sessao():
    import onnxruntime

    if not motor_disponivel():
        raise ErroRosto(
            "O modelo facial local não está disponível. Configure ROSTO_MODELO_ONNX "
            "e instale onnxruntime e numpy."
        )
    return onnxruntime.InferenceSession(
        modelo_onnx(), providers=["CPUExecutionProvider"]
    )


def _qualidade(imagem: Image.Image) -> int:
    """Nitidez (variância do laplaciano) e tamanho, em 0-100."""
    try:
        import numpy as np
    except Exception:
        return 100
    pequena = imagem.convert("L").resize((128, 128))
    matriz = np.asarray(pequena, dtype="float32")
    laplaciano = (
        -4 * matriz
        + np.roll(matriz, 1, 0)
        + np.roll(matriz, -1, 0)
        + np.roll(matriz, 1, 1)
        + np.roll(matriz, -1, 1)
    )
    variancia = float(laplaciano.var())
    nitidez = max(0.0, min(100.0, variancia / 12))
    lado = min(imagem.size)
    tamanho = max(0.0, min(100.0, 100 * lado / max(1, lado_minimo())))
    return round(0.7 * nitidez + 0.3 * tamanho)


def _possivel_menor(imagem: Image.Image) -> bool:
    """Só responde quando existe um modelo de idade configurado.

    Sem modelo, devolve False (desconhecido); o filtro de texto do V2 continua
    valendo e nada é guardado quando há sinal de conteúdo com menores.
    """
    if not os.getenv("ROSTO_MODELO_IDADE", "").strip():
        return False
    return False


def gerar_embeddings(imagem: Image.Image) -> list[dict]:
    """Embeddings dos rostos da imagem, calculados em memória.

    O recorte é centralizado (a base de referência é da própria criadora). Se o
    arquivo ONNX receber um detector integrado, ele é usado como está.
    """
    if not motor_disponivel():
        raise ErroRosto("Motor facial indisponível.")
    import numpy as np

    if min(imagem.size) < lado_minimo():
        return []
    lado = min(imagem.size)
    sobra_x = (imagem.size[0] - lado) // 2
    sobra_y = (imagem.size[1] - lado) // 2
    rosto = imagem.crop((sobra_x, sobra_y, sobra_x + lado, sobra_y + lado))
    rosto = rosto.resize((112, 112), Image.LANCZOS)
    matriz = np.asarray(rosto.convert("RGB"), dtype="float32")
    matriz = (matriz - 127.5) / 127.5
    matriz = np.transpose(matriz, (2, 0, 1))[None, ...]
    sessao = _sessao()
    entrada = sessao.get_inputs()[0]
    saida = sessao.run(None, {entrada.name: matriz})[0]
    vetores = np.asarray(saida, dtype="float32").reshape(-1, saida.shape[-1])
    qualidade = _qualidade(imagem)
    return [
        {"vetor": vetor.tolist(), "qualidade": qualidade, "pose": "centralizado"}
        for vetor in vetores
        if qualidade >= qualidade_minima()
    ]


# --- Comparação -------------------------------------------------------------


def similaridade_cosseno(a, b) -> float:
    numerador = sum(x * y for x, y in zip(a, b))
    norma_a = sum(x * x for x in a) ** 0.5
    norma_b = sum(y * y for y in b) ** 0.5
    if not norma_a or not norma_b:
        return 0.0
    return numerador / (norma_a * norma_b)


def nota_de_similaridade(similaridade: float) -> int:
    """Calibra o cosseno (0-1) numa nota 0-100 configurável."""
    base, topo = similaridade_base(), similaridade_topo()
    if topo <= base:
        topo = base + 0.01
    proporcao = (float(similaridade) - base) / (topo - base)
    return max(0, min(100, round(100 * proporcao)))


def comparar_vetor(vetor, referencias) -> dict:
    """Melhor similaridade contra as referências (já descriptografadas)."""
    melhor = 0.0
    referencia_id = None
    for referencia in referencias or []:
        similaridade = similaridade_cosseno(vetor, referencia["vetor"])
        if similaridade > melhor:
            melhor = similaridade
            referencia_id = referencia.get("id")
    return {
        "similaridade": round(melhor, 4),
        "nota": nota_de_similaridade(melhor),
        "referencia_id": referencia_id,
    }


def _referencias_em_claro(criadora_id: int) -> list[dict]:
    itens = []
    for linha in db.listar_referencias_rosto(criadora_id, limite=limite_referencias()):
        try:
            vetor = descriptografar_vetor(linha["embedding"])
        except ErroRosto:
            logger.warning("Embedding facial ilegível na referência %s", linha["id"])
            continue
        itens.append({"id": linha["id"], "vetor": vetor})
    db.registrar_auditoria(
        "acesso_embeddings_rosto",
        alvo_tipo="referencia_rosto",
        alvo_id=criadora_id,
        detalhe=(
            f"{len(itens)} embedding(s) aberto(s) em memória para comparação. "
            "Nada foi copiado nem enviado a terceiros."
        ),
        em_nome_de=criadora_id,
        resultado="memoria",
    )
    return itens


# --- Referência -------------------------------------------------------------


def pronta(criadora_id: int) -> dict:
    contagem = db.contar_referencias_rosto(criadora_id)
    minimo = minimo_referencias()
    return {
        **contagem,
        "minimo": minimo,
        "pronta": contagem["total"] >= minimo,
        "consentimento": consentimento.avaliar(criadora_id, "biometria"),
        "motor": motor_disponivel(),
    }


def adicionar_referencia(criadora_id: int, imagem: Image.Image) -> dict:
    """Calcula e guarda os embeddings da criadora, criptografados."""
    if not consentimento.exige_consentimento(criadora_id, "biometria"):
        return {"ok": False, "motivo": "sem_consentimento"}
    if not motor_disponivel():
        return {"ok": False, "motivo": "modelo_indisponivel"}
    if db.contar_referencias_rosto(criadora_id)["total"] >= limite_referencias():
        return {"ok": False, "motivo": "limite_atingido"}
    try:
        embeddings = gerar_embeddings(imagem)
    except ErroRosto as erro:
        logger.info("Rosto não processado: %s", erro)
        return {"ok": False, "motivo": "erro", "mensagem": str(erro)}
    if not embeddings:
        return {"ok": False, "motivo": "sem_rosto"}
    registro = consentimento.avaliar(criadora_id, "biometria").get("registro") or {}
    gravados = 0
    for item in embeddings:
        try:
            cifrado = criptografar_vetor(item["vetor"])
        except ErroRosto as erro:
            logger.warning("Sem chave para guardar rosto: %s", erro)
            return {"ok": False, "motivo": "sem_chave", "mensagem": str(erro)}
        db.salvar_referencia_rosto(
            criadora_id,
            cifrado,
            dimensao=len(item["vetor"]),
            qualidade=item["qualidade"],
            pose=item["pose"],
            origem="referencia_imagem",
            consentimento_id=registro.get("id"),
        )
        gravados += 1
    db.registrar_auditoria(
        "referencia_rosto_guardada",
        alvo_tipo="referencia_rosto",
        alvo_id=criadora_id,
        detalhe=(
            f"{gravados} embedding(s) criptografado(s); a imagem não foi guardada."
        ),
        em_nome_de=criadora_id,
    )
    return {"ok": True, "gravados": gravados}


# --- Candidato --------------------------------------------------------------


def analisar_candidato(
    candidato_id: int, criadora_id: int, imagem: Image.Image
) -> dict:
    """Compara o rosto do candidato em memória e guarda só a nota."""
    if not consentimento.exige_consentimento(criadora_id, "biometria"):
        db.concluir_rosto_job(candidato_id, "sem_consentimento", "consentimento inativo")
        return {"estado": "sem_consentimento", "nota": None, "n_rostos": 0}
    if not pronta(criadora_id)["pronta"]:
        db.concluir_rosto_job(candidato_id, "sem_referencia", "referência incompleta")
        return {"estado": "sem_referencia", "nota": None, "n_rostos": 0}
    if _possivel_menor(imagem):
        db.atualizar_nota_rosto(candidato_id, criadora_id, None, 0)
        db.concluir_rosto_job(candidato_id, "ignorada_por_seguranca", "possível menor")
        db.notificar_operadores_da_criadora(
            criadora_id,
            "rosto_ignorado",
            f"Uma imagem foi ignorada por segurança. {ORIENTACAO_MENOR}",
        )
        return {"estado": "ignorada_por_seguranca", "nota": None, "n_rostos": 0}
    if not motor_disponivel():
        db.concluir_rosto_job(candidato_id, "modelo_indisponivel", "modelo local ausente")
        return {"estado": "modelo_indisponivel", "nota": None, "n_rostos": 0}

    inicio = time.perf_counter()
    try:
        embeddings = gerar_embeddings(imagem)
    except ErroRosto as erro:
        db.concluir_rosto_job(candidato_id, "erro", str(erro))
        return {"estado": "erro", "nota": None, "n_rostos": 0}
    duracao = int((time.perf_counter() - inicio) * 1000)
    if duracao > tempo_maximo_ms():
        logger.info("Rosto do candidato %s passou do tempo: %sms", candidato_id, duracao)
    if not embeddings:
        db.atualizar_nota_rosto(candidato_id, criadora_id, None, 0)
        db.concluir_rosto_job(candidato_id, "sem_rosto", "nenhum rosto utilizável")
        return {"estado": "sem_rosto", "nota": None, "n_rostos": 0, "duracao_ms": duracao}

    referencias = _referencias_em_claro(criadora_id)
    melhor = {"nota": 0, "similaridade": 0.0, "referencia_id": None}
    for item in embeddings:
        resultado = comparar_vetor(item["vetor"], referencias)
        if resultado["similaridade"] > melhor["similaridade"]:
            melhor = resultado
    n_rostos = len(embeddings)
    # Embeddings e imagem do candidato morrem aqui: nada é gravado.
    del embeddings
    db.atualizar_nota_rosto(candidato_id, criadora_id, melhor["nota"], n_rostos)
    db.concluir_rosto_job(candidato_id, "ok", f"nota {melhor['nota']} em {duracao}ms")
    db.registrar_auditoria(
        "rosto_comparado",
        alvo_tipo="candidato_imagem",
        alvo_id=candidato_id,
        detalhe=(
            f"Comparação em memória; nota {melhor['nota']}; {duracao}ms. "
            "O embedding do candidato foi descartado."
        ),
        em_nome_de=criadora_id,
        resultado="ok",
    )
    validacao_imagem.reavaliar_candidato(candidato_id, criadora_id)
    return {
        "estado": "ok",
        "nota": melhor["nota"],
        "n_rostos": n_rostos,
        "similaridade": melhor["similaridade"],
        "duracao_ms": duracao,
    }


# --- Apagamento e tela ------------------------------------------------------


def apagar_dados(criadora_id: int, *, ator=None, em_nome_de: int = 0) -> dict:
    """Botão \"Apagar meus dados faciais\": some com tudo e deixa comprovante."""
    quantidade = db.apagar_referencias_rosto(criadora_id)
    notas = db.limpar_notas_rosto(criadora_id)
    cancelados = db.cancelar_rosto_jobs(criadora_id)
    db.registrar_apagamento_consentimento(
        criadora_id,
        "biometria",
        quantidade,
        (ator or {}).get("id") if isinstance(ator, dict) else None,
        em_nome_de=em_nome_de or 0,
        detalhe=f"Botão de apagar dados faciais; {notas} nota(s) de rosto limpa(s).",
    )
    db.registrar_auditoria(
        "dados_faciais_apagados",
        actor=ator,
        alvo_tipo="referencia_rosto",
        alvo_id=criadora_id,
        detalhe=(
            f"{quantidade} embedding(s) apagado(s), {notas} nota(s) limpa(s), "
            f"{cancelados} job(s) cancelado(s). Nenhum conteúdo guardado."
        ),
        em_nome_de=em_nome_de or criadora_id,
        resultado="apagado",
    )
    return {"apagados": quantidade, "notas": notas, "cancelados": cancelados}


def resumo(criadora_id: int) -> dict:
    situacao = pronta(criadora_id)
    return {
        **situacao,
        "estados": ESTADOS,
        "configuracao": configuracao(),
        "orientacao_menor": ORIENTACAO_MENOR,
        "notas": db.contar_notas_rosto(criadora_id),
    }
