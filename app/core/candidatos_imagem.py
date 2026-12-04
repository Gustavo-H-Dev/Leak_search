"""Imagens dos candidatos (card V2): coleta em memória e hashes.

O texto da busca só reúne candidatos; é a imagem que separa a criadora do
homônimo. Para cada candidato este módulo:

1. pega a imagem na miniatura que o provedor já devolveu, na prévia da página
   (og:image/poster) ou, se o dono ligar a opção, num trecho do vídeo de prévia;
2. valida o conteúdo por magic bytes, tamanho e pixels (bomba de descompressão);
3. calcula pHash, dHash e wHash nas mesmas variações da base de referência;
4. gera uma prévia legível, inteira e sem corte para a revisão;
5. grava só hashes, números e essa prévia, e descarta o original.

O acesso HTTP passa pelo coletor (K0): SSRF, limite por domínio, disjuntor,
teto por execução e auditoria sem conteúdo. Nada é gravado em disco, exceto o
temporário do trecho de vídeo, apagado no ``finally`` mesmo em erro.

Sem consentimento de imagem ativo nada roda. Sinal de conteúdo envolvendo
menores interrompe aquele candidato, não guarda nada e avisa o operador.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps, UnidentifiedImageError

from app import db
from app.core import coletor, consentimento, referencias

logger = logging.getLogger(__name__)

ORIGENS = {
    "miniatura": "Miniatura da busca",
    "previa_pagina": "Prévia da página",
    "amostra_video": "Quadro do vídeo de prévia",
}
ESTADOS = {
    "ok": "Com imagem",
    "sem_imagem": "Sem imagem",
    "bloqueada": "Bloqueada",
    "erro": "Erro",
    "ignorada_por_seguranca": "Ignorada por segurança",
}
_EXTENSOES_VIDEO = (".mp4", ".webm", ".mov", ".m4v")


# --- Configuração -----------------------------------------------------------


def _int_env(nome: str, padrao: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def _flag_env(nome: str, padrao: str = "0") -> bool:
    return os.getenv(nome, padrao).strip().lower() in {"1", "true", "sim", "s", "on"}


def max_por_execucao() -> int:
    return _int_env("CANDIDATO_IMAGEM_MAX_POR_EXECUCAO", 12, 1, 200)


def previa_max_bytes() -> int:
    return _int_env("CANDIDATO_IMAGEM_PREVIA_BYTES", 300_000, 10_000, 3_000_000)


def amostra_video() -> bool:
    """Opção avançada, desligada por padrão (só liga com o dono confirmando)."""
    return _flag_env("CANDIDATO_VIDEO_AMOSTRA")


def video_max_bytes() -> int:
    return _int_env("CANDIDATO_VIDEO_MAX_MB", 3, 1, 50) * 1024 * 1024


def video_max_segundos() -> int:
    return _int_env("CANDIDATO_VIDEO_MAX_SEGUNDOS", 8, 1, 60)


def configuracao() -> dict:
    return {
        "max_por_execucao": max_por_execucao(),
        "previa_max_bytes": previa_max_bytes(),
        "amostra_video": amostra_video(),
        "video_max_bytes": video_max_bytes(),
        "video_max_segundos": video_max_segundos(),
        "limite_bytes": coletor._imagem_max_bytes(),
        "limite_pixels": coletor._imagem_max_pixels(),
    }


# --- Imagem -----------------------------------------------------------------


def _abrir(conteudo: bytes) -> Image.Image:
    try:
        imagem = Image.open(io.BytesIO(conteudo))
        imagem = ImageOps.exif_transpose(imagem)
        imagem.load()
    except (UnidentifiedImageError, OSError, ValueError) as erro:
        raise ValueError("A imagem não pôde ser aberta.") from erro
    return imagem.convert("RGB")


def previa_legivel(imagem: Image.Image) -> bytes:
    """Prévia inteira e sem desfoque, com o tamanho limitado pelo teto.

    A imagem mantém a proporção original (nada de corte) e cabe em 800 px no
    maior lado; se ainda passar do teto em bytes, cai a qualidade e depois o
    tamanho, sem nunca voltar a borrar.
    """
    copia = imagem.copy()
    copia.thumbnail((800, 800), Image.LANCZOS)
    ultimo = b""
    while True:
        for qualidade in (82, 70, 55, 40, 30):
            saida = io.BytesIO()
            copia.save(saida, format="JPEG", quality=qualidade, optimize=True)
            ultimo = saida.getvalue()
            if len(ultimo) <= previa_max_bytes():
                return ultimo
        if max(copia.size) <= 160:
            return ultimo
        copia = copia.resize(
            (max(1, copia.width // 2), max(1, copia.height // 2)), Image.LANCZOS
        )


# --- Vídeo (opcional) -------------------------------------------------------


def _ffmpeg() -> str:
    caminho = shutil.which("ffmpeg")
    if caminho:
        return caminho
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""


def _quadro_do_video(url: str) -> bytes:
    """Baixa um trecho do vídeo de prévia e extrai um quadro, em memória/temp."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise ValueError("O processamento de vídeo não está disponível.")
    parcial = coletor.buscar_video_parcial(
        url, max_bytes=video_max_bytes(), segundos=video_max_segundos()
    )
    if parcial.estado != "ok" or not parcial.conteudo:
        raise ValueError(parcial.motivo or "Trecho de vídeo indisponível.")
    pasta = Path(tempfile.mkdtemp(prefix="cand_video_"))
    entrada = pasta / "trecho.bin"
    saida = pasta / "quadro.png"
    try:
        entrada.write_bytes(parcial.conteudo)
        subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                "-i",
                str(entrada),
                "-frames:v",
                "1",
                str(saida),
            ],
            capture_output=True,
            timeout=max(15, video_max_segundos() * 2),
        )
        if not saida.exists():
            raise ValueError("Não foi possível extrair um quadro do vídeo.")
        return saida.read_bytes()
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# --- Coleta -----------------------------------------------------------------


def _suspeita(candidato: dict) -> bool:
    texto = " ".join(
        str(candidato.get(campo) or "")
        for campo in ("title", "snippet", "source", "url")
    )
    return coletor.contem_sinal_menores(texto)


def _consentimento(criadora_id: int) -> dict:
    return consentimento.avaliar(criadora_id, "imagem")


def _imagem_da_url(url: str, origem: str):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    return coletor.buscar_imagem(url, gatilho=f"candidato_{origem}"[:40])


def _tentar_fontes(candidato: dict) -> tuple[dict | None, str, str]:
    """Devolve (imagem, origem, motivo), preferindo a maior imagem pública.

    A prévia da página costuma ser maior que a miniatura da busca, então vem
    primeiro; a miniatura do provedor fica como reserva.
    """
    tentativas: list[tuple[str, str]] = []
    pagina = coletor.buscar_pagina(
        str(candidato.get("url") or ""), gatilho="candidato_previa"
    )
    if pagina.estado == "ok" and pagina.previa_imagem:
        tentativas.append(("previa_pagina", pagina.previa_imagem))

    miniatura = str(candidato.get("thumbnail") or "").strip()
    if miniatura:
        tentativas.append(("miniatura", miniatura))
    if amostra_video() and pagina.estado == "ok" and pagina.previa_imagem:
        caminho = urlsplit(pagina.previa_imagem).path.lower()
        if caminho.endswith(_EXTENSOES_VIDEO):
            tentativas.append(("amostra_video", pagina.previa_imagem))

    ultimo_motivo = "Não há imagem pública para este resultado."
    bloqueadas = 0
    for origem, url in tentativas:
        if origem == "amostra_video":
            try:
                conteudo = _quadro_do_video(url)
            except ValueError as erro:
                ultimo_motivo = str(erro)
                continue
            return (
                {"conteudo": conteudo, "origem": origem, "largura": 0, "altura": 0},
                origem,
                "",
            )
        resultado = _imagem_da_url(url, origem)
        if resultado is None:
            continue
        if resultado.estado == "ok":
            return (
                {
                    "conteudo": resultado.conteudo,
                    "origem": origem,
                    "largura": resultado.largura,
                    "altura": resultado.altura,
                },
                origem,
                "",
            )
        if resultado.estado == "bloqueada":
            bloqueadas += 1
        ultimo_motivo = resultado.motivo or ultimo_motivo
    if bloqueadas:
        return None, "", ultimo_motivo
    return None, "", ultimo_motivo


def _avaliar_imagem(candidato_id: int, criadora_id: int, imagem) -> None:
    """V3 e V4: calcula a faixa e, se houver consentimento, o rosto.

    O rosto roda aqui, com a imagem já na memória, para não baixar de novo.
    Qualquer falha é registrada e nunca desfaz a coleta de hashes.
    """
    try:
        from app.core import validacao_imagem

        validacao_imagem.avaliar_candidato(candidato_id, criadora_id=criadora_id)
    except Exception:
        logger.warning("Não foi possível avaliar o candidato %s", candidato_id, exc_info=True)
    if imagem is None:
        return
    try:
        from app.core import rosto

        if rosto.ativo():
            db.criar_rosto_job(candidato_id, criadora_id)
            rosto.analisar_candidato(candidato_id, criadora_id, imagem)
    except Exception:
        logger.warning(
            "Não foi possível comparar o rosto do candidato %s", candidato_id, exc_info=True
        )


def _avisar_seguranca(criadora_id: int, candidato: dict) -> None:
    try:
        db.notificar_operadores_da_criadora(
            criadora_id,
            "candidato_imagem_seguranca",
            "Um resultado com possível conteúdo envolvendo menores foi ignorado; "
            f"nada da imagem foi guardado. {coletor.ORIENTACAO_DENUNCIA}",
        )
    except Exception:
        logger.warning("Não foi possível avisar os operadores", exc_info=True)


def coletar_candidato(candidato_id: int, *, criadora_id: int | None = None) -> dict:
    """Coleta a imagem do candidato e guarda só hashes e a prévia legível."""
    candidato = db.obter_candidato_por_id(candidato_id)
    if not candidato:
        return {"estado": "erro", "motivo": "Candidato não encontrado."}
    dono = int(candidato.get("user_id") or 0)
    if criadora_id is not None and dono != int(criadora_id):
        return {"estado": "erro", "motivo": "Candidato de outra criadora."}
    if not _consentimento(dono)["ok"]:
        return {"estado": "sem_consentimento", "motivo": "Consentimento de imagem inativo."}

    if _suspeita(candidato):
        db.salvar_candidato_imagem(
            candidato_id,
            dono,
            origem="miniatura",
            hashes={},
            largura=0,
            altura=0,
            estado="ignorada_por_seguranca",
            motivo="Possível conteúdo envolvendo menores; nada foi guardado.",
            miniatura=b"",
            provedor=str(candidato.get("engine") or ""),
        )
        _avisar_seguranca(dono, candidato)
        _avaliar_imagem(candidato_id, dono, None)
        return {"estado": "ignorada_por_seguranca", "motivo": "Conteúdo suspeito."}

    inicio = __import__("time").perf_counter()
    imagem, origem, motivo = _tentar_fontes(candidato)
    duracao = int((__import__("time").perf_counter() - inicio) * 1000)
    provedor = str(candidato.get("engine") or "")
    if imagem is None:
        estado = "sem_imagem" if "Não há imagem" in motivo else (
            "bloqueada" if "recusou" in motivo or "bloquead" in motivo else "erro"
        )
        db.salvar_candidato_imagem(
            candidato_id,
            dono,
            origem="",
            hashes={},
            largura=0,
            altura=0,
            estado=estado,
            motivo=motivo[:400],
            miniatura=b"",
            provedor=provedor,
            duracao_ms=duracao,
        )
        _avaliar_imagem(candidato_id, dono, None)
        return {"estado": estado, "motivo": motivo}

    try:
        aberta = _abrir(imagem["conteudo"])
        hashes = referencias.hashes_da_imagem(aberta)
        previa = previa_legivel(aberta)
    except (ValueError, OSError) as erro:
        db.salvar_candidato_imagem(
            candidato_id,
            dono,
            origem=origem,
            hashes={},
            largura=0,
            altura=0,
            estado="erro",
            motivo=str(erro)[:400],
            miniatura=b"",
            provedor=provedor,
            duracao_ms=duracao,
        )
        return {"estado": "erro", "motivo": str(erro)}

    largura, altura = aberta.size
    db.salvar_candidato_imagem(
        candidato_id,
        dono,
        origem=origem,
        hashes=hashes,
        largura=largura,
        altura=altura,
        estado="ok",
        motivo="",
        miniatura=previa,
        provedor=provedor,
        duracao_ms=duracao,
    )
    _avaliar_imagem(candidato_id, dono, aberta)
    db.registrar_auditoria(
        "candidato_imagem_coletada",
        alvo_tipo="candidato_imagem",
        alvo_id=candidato_id,
        detalhe=(
            f"Origem {origem}; {largura}x{altura}; hashes em memória. "
            "Guardada só a prévia legível para a revisão."
        ),
        em_nome_de=dono,
    )
    return {"estado": "ok", "origem": origem, "hashes": len(hashes["phash"])}


# --- Fila -------------------------------------------------------------------


def enfileirar_da_execucao(criadora_id: int, execucao_id: int) -> int:
    """Cria jobs para os candidatos da execução (prioridade média)."""
    try:
        candidatos = db.listar_candidatos_completos_da_execucao(execucao_id)
    except Exception:
        logger.exception("Não foi possível listar candidatos da execução %s", execucao_id)
        return 0
    criados = 0
    for candidato in candidatos:
        if int(candidato.get("user_id") or 0) != int(criadora_id):
            continue
        if str(candidato.get("status") or "") == "official":
            continue
        criados += db.criar_candidato_imagem_job(
            int(candidato["id"]),
            int(criadora_id),
            provedor=str(candidato.get("engine") or ""),
        )
    return criados


def processar_pendentes(
    criadora_id: int | None = None, *, limite: int | None = None
) -> dict:
    """Processa a fila de imagens enquanto o coletor estiver ligado."""
    if not coletor.ativo():
        return {"processados": 0, "motivo": "coletor desligado"}
    limite = max_por_execucao() if limite is None else max(1, int(limite))
    processados = 0
    while processados < limite:
        job = db.reservar_candidato_imagem_job(criadora_id)
        if job is None:
            break
        try:
            resultado = coletar_candidato(
                int(job["candidato_id"]), criadora_id=int(job["criadora_id"])
            )
            estado = str(resultado.get("estado") or "erro")
            db.concluir_candidato_imagem_job(
                int(job["id"]),
                estado="concluido",
                mensagem=(estado + ": " + str(resultado.get("motivo") or ""))[:400],
            )
        except Exception as erro:
            logger.exception("Falha ao coletar imagem do candidato %s", job["candidato_id"])
            db.falhar_candidato_imagem_job(
                int(job["id"]), "Não foi possível coletar a imagem. Tente de novo."
            )
            resultado = {"estado": "erro", "motivo": str(erro)}
        processados += 1
    return {"processados": processados, "limite": limite}


# --- Telas ------------------------------------------------------------------


def resumo(criadora_id: int) -> dict:
    contagem = db.contar_candidato_imagens(criadora_id)
    jobs = db.contar_candidato_imagem_jobs(criadora_id)
    avaliacao = _consentimento(criadora_id)
    return {
        "contagem": contagem,
        "jobs": jobs,
        "consentimento": avaliacao,
        "origens": ORIGENS,
        "estados": ESTADOS,
        "configuracao": configuracao(),
        "coletor_ativo": coletor.ativo(),
        "sem_imagem_candidatos": db.contar_candidatos_sem_imagem(criadora_id),
    }
