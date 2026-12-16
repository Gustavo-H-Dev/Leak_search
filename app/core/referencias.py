"""Base de referência da criadora (card V1).

O texto da busca só reúne candidatos; a imagem é o que prova que o resultado é
dela. Este módulo monta a base de comparação com o que é DELA:

- imagens públicas dos perfis oficiais já cadastrados (amostra configurável);
- imagens e vídeos enviados pelo operador em nome da criadora ou por ela mesma.

Regras que valem aqui e não podem ser quebradas:

1. A foto e o vídeo originais nunca são guardados. A imagem é processada na
   memória; o vídeo usa um arquivo temporário apagado no fim, inclusive quando
   dá erro. Só hashes e contagens ficam no banco — com uma exceção: a foto lida
   do perfil público deixa uma prévia de 96 px, porque ela já é pública e é
   assim que a criadora reconhece a própria base na revisão. Upload nunca
   guarda pixel.
2. Nada roda sem o consentimento de imagem ativo (``consentimento`` é a única
   porta). Sem ele, a função levanta ``SemConsentimento`` e nada é gravado.
3. Cada imagem gera pHash, dHash e wHash em cinco variações (original,
   espelhada, recorte central e duas escalas), para resistir a espelhamento,
   recorte e redimensionamento.
4. Todo acesso ao banco filtra por ``criadora_id``.
5. O EXIF é descartado antes de calcular qualquer hash.

O vídeo é processado em segundo plano (``BackgroundTasks`` da rota): o upload
grava um temporário, cria um job e responde. O job é reservado no banco antes de
rodar, então dois processos não processam o mesmo vídeo.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import httpx
import imagehash
from PIL import Image, ImageOps, UnidentifiedImageError

from app import db
from app.core import consentimento

logger = logging.getLogger(__name__)

ORIGENS = {
    "perfil_publico": "Perfil público",
    "upload_operador": "Enviado pelo operador",
    "upload_criadora": "Enviado por você",
}
TIPOS = {"foto": "Foto", "quadro_video": "Quadro de vídeo"}
STATUS_JOB = {
    "pendente": "Na fila",
    "processando": "Processando",
    "concluido": "Concluído",
    "erro": "Não deu certo",
    "cancelado": "Cancelado",
}

# Assinaturas (magic bytes). Extensão e Content-Type não são confiáveis.
_ASSINATURAS_IMAGEM = {
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "webp": (b"RIFF",),
}
_MARCAS_VIDEO = {
    b"isom",
    b"iso2",
    b"iso5",
    b"iso6",
    b"mp41",
    b"mp42",
    b"avc1",
    b"dash",
    b"M4V ",
    b"M4VH",
    b"M4VP",
    b"mp4v",
    b"M4A ",
    b"f4v ",
    b"3gp4",
    b"3gp5",
    b"3g2a",
    b"qt  ",
}
_DURACAO = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


class ErroMidia(ValueError):
    """Arquivo recusado antes de qualquer gravação."""


class SemConsentimento(ErroMidia):
    """A criadora não tem consentimento de imagem ativo."""


# --- Configuração -----------------------------------------------------------


def _int_env(nome: str, padrao: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def limite_imagem_bytes() -> int:
    return _int_env("REFERENCIA_IMAGEM_MAX_BYTES", 10 * 1024 * 1024, 1024, 50 * 1024 * 1024)


def limite_video_bytes() -> int:
    return _int_env("REFERENCIA_VIDEO_MAX_BYTES", 60 * 1024 * 1024, 1024, 300 * 1024 * 1024)


def limite_pixels() -> int:
    return _int_env("REFERENCIA_MAX_PIXELES", 40_000_000, 10_000, 200_000_000)


def duracao_maxima() -> int:
    return _int_env("REFERENCIA_VIDEO_MAX_SEGUNDOS", 120, 1, 900)


def intervalo_quadros() -> int:
    return _int_env("REFERENCIA_VIDEO_INTERVALO_SEGUNDOS", 2, 1, 60)


def maximo_quadros() -> int:
    return _int_env("REFERENCIA_VIDEO_MAX_QUADROS", 60, 1, 300)


def amostra_perfil() -> int:
    return _int_env("REFERENCIA_AMOSTRA_PERFIL", 12, 1, 100)


def limite_por_criadora() -> int:
    return _int_env("REFERENCIA_MAXIMO_POR_CRIADORA", 2000, 1, 100_000)


def escalas() -> tuple[int, ...]:
    """Duas escalas menores que a base (configurável por env)."""
    bruto = os.getenv("REFERENCIA_ESCALAS", "384,256")
    valores = []
    for parte in bruto.split(","):
        try:
            numero = int(parte.strip())
        except ValueError:
            continue
        if 64 <= numero <= 1024:
            valores.append(numero)
    return tuple(valores[:2]) or (384, 256)


def pasta_temporarios() -> Path:
    return Path(os.getenv("REFERENCIA_TMP_DIR", "data/referencia_tmp"))


def configuracao() -> dict:
    return {
        "limite_imagem_bytes": limite_imagem_bytes(),
        "limite_video_bytes": limite_video_bytes(),
        "limite_pixels": limite_pixels(),
        "duracao_maxima": duracao_maxima(),
        "intervalo_quadros": intervalo_quadros(),
        "maximo_quadros": maximo_quadros(),
        "amostra_perfil": amostra_perfil(),
        "limite_por_criadora": limite_por_criadora(),
        "escalas": escalas(),
        "ffmpeg": bool(_binario("ffmpeg")),
    }


# --- Identificação do arquivo ----------------------------------------------


def detectar_tipo(conteudo: bytes) -> str:
    """Devolve ``imagem``, ``video`` ou string vazia (pelo conteúdo real)."""
    if not conteudo or len(conteudo) < 12:
        return ""
    if conteudo.startswith(b"\xff\xd8\xff"):
        return "imagem"
    if conteudo.startswith(b"\x89PNG\r\n\x1a\n"):
        return "imagem"
    if conteudo.startswith(b"RIFF") and conteudo[8:12] == b"WEBP":
        return "imagem"
    if conteudo[4:8] == b"ftyp" and conteudo[8:12] in _MARCAS_VIDEO:
        return "video"
    return ""


def validar_tamanho(conteudo: bytes) -> str:
    tipo = detectar_tipo(conteudo)
    if not tipo:
        raise ErroMidia(
            "Formato não aceito. Envie uma imagem JPG, PNG ou WEBP, ou um vídeo MP4/MOV."
        )
    limite = limite_imagem_bytes() if tipo == "imagem" else limite_video_bytes()
    if len(conteudo) > limite:
        rotulo = "imagem" if tipo == "imagem" else "vídeo"
        raise ErroMidia(f"O arquivo passa do limite de {limite // (1024 * 1024)} MB para {rotulo}.")
    return tipo


# --- Imagem -----------------------------------------------------------------


def _sem_metadados(imagem: Image.Image) -> Image.Image:
    """Copia só os pixels para uma imagem nova: EXIF e demais tags somem."""
    limpa = Image.new("RGB", imagem.size)
    limpa.paste(imagem.convert("RGB"))
    return limpa


def _abrir_imagem(conteudo: bytes) -> Image.Image:
    try:
        imagem = Image.open(io.BytesIO(conteudo))
        largura, altura = imagem.size
        if largura <= 0 or altura <= 0:
            raise ErroMidia("A imagem está vazia.")
        if largura * altura > limite_pixels():
            raise ErroMidia(
                "A imagem tem pixels demais para processar com segurança. "
                "Reduza o tamanho e envie de novo."
            )
        imagem = ImageOps.exif_transpose(imagem)
        imagem.load()
    except ErroMidia:
        raise
    except Image.DecompressionBombError as erro:
        raise ErroMidia(
            "A imagem tem pixels demais para processar com segurança."
        ) from erro
    except (UnidentifiedImageError, OSError, ValueError) as erro:
        raise ErroMidia("O arquivo não é uma imagem válida.") from erro
    return _sem_metadados(imagem)


LADO_MINIATURA = 96


def _miniatura(imagem: Image.Image) -> str:
    """Prévia pequena em JPEG (data URI) de uma foto que já é pública.

    A imagem chega aqui sem EXIF (``_abrir_imagem`` reconstrói só os pixels),
    então a prévia também não carrega metadado nenhum.
    """
    copia = imagem.copy()
    copia.thumbnail((LADO_MINIATURA, LADO_MINIATURA), Image.LANCZOS)
    saida = io.BytesIO()
    copia.convert("RGB").save(saida, format="JPEG", quality=70, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(saida.getvalue()).decode("ascii")


def remover_exif(conteudo: bytes) -> bytes:
    """Devolve a imagem sem EXIF, já reescrita em PNG (só para teste/uso interno)."""
    imagem = _abrir_imagem(conteudo)
    saida = io.BytesIO()
    imagem.save(saida, format="PNG")
    return saida.getvalue()


def _redimensionar(imagem: Image.Image, lado: int) -> Image.Image:
    copia = imagem.copy()
    copia.thumbnail((lado, lado), Image.LANCZOS)
    return copia.convert("RGB")


def variantes(imagem: Image.Image) -> list[tuple[str, Image.Image]]:
    """Original normalizada, espelhada, recorte central e duas escalas."""
    base = _redimensionar(imagem, 512)
    largura, altura = base.size
    margem_x, margem_y = int(largura * 0.06), int(altura * 0.06)
    recorte = base.crop((margem_x, margem_y, largura - margem_x, altura - margem_y))
    lista = [
        ("original", base),
        ("espelhada", ImageOps.mirror(base)),
        ("recorte", _redimensionar(recorte, 512)),
    ]
    for indice, lado in enumerate(escalas()):
        lista.append((f"escala_{indice + 1}", _redimensionar(imagem, lado)))
    return lista


def hashes_da_imagem(imagem: Image.Image) -> dict:
    """pHash, dHash e wHash de cada variação; listas na ordem das variações."""
    nomes: list[str] = []
    valores = {"phash": [], "dhash": [], "whash": []}
    for nome, variacao in variantes(imagem):
        nomes.append(nome)
        valores["phash"].append(str(imagehash.phash(variacao)))
        valores["dhash"].append(str(imagehash.dhash(variacao)))
        valores["whash"].append(str(imagehash.whash(variacao)))
    valores["variantes"] = nomes
    return valores


def hashes_de_bytes(conteudo: bytes) -> dict:
    """Hashes de uma imagem em memória (sem gravar nada)."""
    return hashes_da_imagem(_abrir_imagem(conteudo))


def _exigir_consentimento(criadora_id: int) -> dict:
    avaliacao = consentimento.avaliar(criadora_id, "imagem")
    if not avaliacao["ok"]:
        raise SemConsentimento(
            avaliacao["mensagem"]
            + " Dê o consentimento de imagem em Autorização para guardar referências."
        )
    return avaliacao["registro"] or {}


def _conferir_limite(criadora_id: int) -> None:
    total = db.contar_referencias_imagem(criadora_id)["total"]
    if total >= limite_por_criadora():
        raise ErroMidia(
            "A base de referência chegou ao limite desta conta. "
            "Apague o que não usa mais para adicionar outra."
        )


def adicionar_imagem(
    criadora_id: int,
    conteudo: bytes,
    *,
    origem: str = "upload_criadora",
    ator=None,
    em_nome_de: int = 0,
    midia_origem: str = "",
) -> dict:
    """Valida, descarta os metadados, calcula os hashes e grava só os números."""
    if origem not in ORIGENS:
        raise ErroMidia("Origem desconhecida.")
    tipo = validar_tamanho(conteudo)
    if tipo != "imagem":
        raise ErroMidia("Esse arquivo é um vídeo; envie pelo campo de vídeo.")
    registro_consentimento = _exigir_consentimento(criadora_id)
    _conferir_limite(criadora_id)

    imagem = _abrir_imagem(conteudo)
    hashes = hashes_da_imagem(imagem)
    # Só a foto do perfil público ganha prévia: ela já está na internet, então
    # mostrá-la não expõe nada novo. O que ela manda por upload continua sem
    # nenhum pixel guardado.
    miniatura = _miniatura(imagem) if origem == "perfil_publico" else ""
    referencia_id = db.criar_referencia_imagem(
        criadora_id,
        origem=origem,
        tipo="foto",
        midia_origem=(midia_origem or "")[:200],
        hashes=hashes,
        impressao=hashes["phash"][0],
        miniatura=miniatura,
        consentimento_id=registro_consentimento.get("id"),
    )
    if referencia_id is None:
        # Já estava na base: se for foto pública de uma base antiga, ganha a
        # prévia agora, sem duplicar a linha.
        db.atualizar_miniatura_referencia(
            criadora_id,
            tipo="foto",
            midia_origem=(midia_origem or "")[:200],
            impressao=hashes["phash"][0],
            miniatura=miniatura,
        )
        return {"ok": True, "duplicada": True, "id": None, "hashes": len(hashes["phash"])}
    _guardar_rosto_da_referencia(criadora_id, imagem)
    db.registrar_auditoria(
        "referencia_imagem_adicionada",
        actor=ator,
        alvo_tipo="referencia_imagem",
        alvo_id=referencia_id,
        detalhe=(
            f"Origem {origem}; {len(hashes['phash'])} variação(ões) de hash. "
            + (
                "Prévia pequena da foto pública guardada."
                if miniatura
                else "Nenhum pixel guardado."
            )
        ),
        em_nome_de=em_nome_de or criadora_id,
    )
    return {"ok": True, "duplicada": False, "id": referencia_id, "hashes": len(hashes["phash"])}


# --- Rosto (card V4) --------------------------------------------------------


def _guardar_rosto_da_referencia(criadora_id: int, imagem) -> None:
    """Se a criadora consentiu com biometria, guarda só o vetor criptografado.

    Falha aqui nunca quebra a base de hashes: o rosto é um reforço opcional.
    """
    try:
        from app.core import rosto

        if not consentimento.exige_consentimento(criadora_id, "biometria"):
            return
        rosto.adicionar_referencia(criadora_id, imagem)
    except Exception:
        logger.warning("Não foi possível guardar o rosto da referência", exc_info=True)


# --- Vídeo ------------------------------------------------------------------


def _binario(nome: str) -> str:
    caminho = shutil.which(nome)
    if caminho:
        return caminho
    if nome == "ffmpeg":
        try:
            import imageio_ffmpeg

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            logger.warning("FFmpeg não encontrado (instale ffmpeg ou imageio-ffmpeg)")
    return ""


def _duracao_do_video(caminho: Path) -> float:
    ffmpeg = _binario("ffmpeg")
    if not ffmpeg:
        raise ErroMidia("O processamento de vídeo não está disponível neste servidor.")
    try:
        saida = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(caminho)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as erro:
        raise ErroMidia("Não foi possível ler o vídeo enviado.") from erro
    achado = _DURACAO.search(saida.stderr or "")
    if not achado:
        raise ErroMidia("O arquivo não é um vídeo válido ou está corrompido.")
    horas, minutos, segundos = achado.groups()
    return int(horas) * 3600 + int(minutos) * 60 + float(segundos)


def _extrair_quadros(caminho: Path, pasta: Path) -> list[Path]:
    ffmpeg = _binario("ffmpeg")
    if not ffmpeg:
        raise ErroMidia("O processamento de vídeo não está disponível neste servidor.")
    limite = maximo_quadros()
    lado = 512
    comandos = [
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            str(caminho),
            "-vf",
            f"fps=1/{intervalo_quadros()},scale='min({lado},iw)':-2",
            "-frames:v",
            str(limite),
            str(pasta / "tempo_%04d.png"),
        ],
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            str(caminho),
            "-vf",
            f"select='gt(scene,0.4)',scale='min({lado},iw)':-2",
            "-vsync",
            "vfr",
            "-frames:v",
            str(limite),
            str(pasta / "cena_%04d.png"),
        ],
    ]
    for comando in comandos:
        try:
            subprocess.run(
                comando,
                capture_output=True,
                timeout=max(60, duracao_maxima() * 2),
            )
        except (OSError, subprocess.SubprocessError):
            logger.warning("Falha ao extrair quadros do vídeo", exc_info=True)
    quadros = sorted(pasta.glob("tempo_*.png")) + sorted(pasta.glob("cena_*.png"))
    return quadros[:limite]


def _processar_video(
    criadora_id: int,
    caminho: Path,
    *,
    origem: str,
    ator=None,
    em_nome_de: int = 0,
    token: str = "",
) -> dict:
    registro_consentimento = _exigir_consentimento(criadora_id)
    _conferir_limite(criadora_id)
    duracao = _duracao_do_video(caminho)
    if duracao > duracao_maxima():
        raise ErroMidia(
            f"O vídeo tem {int(duracao)}s e o limite é {duracao_maxima()}s. "
            "Corte um trecho menor e envie de novo."
        )
    pasta_temporarios().mkdir(parents=True, exist_ok=True)
    pasta = Path(tempfile.mkdtemp(prefix="ref_", dir=str(pasta_temporarios())))
    try:
        quadros = _extrair_quadros(caminho, pasta)
        if not quadros:
            raise ErroMidia("Não foi possível extrair quadros deste vídeo.")
        midia = (token or uuid.uuid4().hex)[:200]
        gravados = 0
        for quadro in quadros:
            # Revogar no meio do processamento precisa parar o que falta.
            _exigir_consentimento(criadora_id)
            try:
                imagem = _abrir_imagem(quadro.read_bytes())
            except ErroMidia:
                continue
            hashes = hashes_da_imagem(imagem)
            if (
                db.criar_referencia_imagem(
                    criadora_id,
                    origem=origem,
                    tipo="quadro_video",
                    midia_origem=midia,
                    hashes=hashes,
                    impressao=hashes["phash"][0],
                    consentimento_id=registro_consentimento.get("id"),
                )
                is not None
            ):
                gravados += 1
                _guardar_rosto_da_referencia(criadora_id, imagem)
        if not gravados:
            raise ErroMidia("Nenhum quadro novo deste vídeo entrou na base.")
        db.registrar_auditoria(
            "referencia_video_adicionada",
            actor=ator,
            alvo_tipo="referencia_video",
            alvo_id=midia,
            detalhe=(
                f"Origem {origem}; {duracao:.0f}s; {gravados} quadro(s) com hash. "
                "O vídeo original foi descartado."
            ),
            em_nome_de=em_nome_de or criadora_id,
        )
        return {"ok": True, "quadros": gravados, "duracao": int(duracao), "midia": midia}
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# --- Perfil público ---------------------------------------------------------


def _handle_instagram(criadora_id: int) -> str:
    for perfil in db.listar_perfis_monitorados(criadora_id):
        if (
            str(perfil["plataforma"]).lower() == "instagram"
            and str(perfil["status"]).lower() == "ativo"
        ):
            return str(perfil["arroba"] or "").strip().lstrip("@")
    return ""


def _baixar_miniatura(url: str) -> bytes:
    from app.core import instagram

    if not url.startswith("https://"):
        raise ErroMidia("Endereço de imagem inválido.")
    with httpx.Client(
        timeout=20, follow_redirects=True, headers={"User-Agent": instagram.USER_AGENT_IMAGEM}
    ) as cliente:
        resposta = cliente.get(url)
    if resposta.status_code != 200:
        raise ErroMidia(f"A imagem pública respondeu HTTP {resposta.status_code}.")
    tipo = (resposta.headers.get("content-type") or "").lower()
    if not tipo.startswith("image/"):
        raise ErroMidia("O perfil público não devolveu uma imagem.")
    return resposta.content


def importar_do_perfil(
    criadora_id: int,
    *,
    limite: int | None = None,
    ator=None,
    em_nome_de: int = 0,
) -> dict:
    """Imagens públicas do @ do Instagram já cadastrado (amostra configurável)."""
    from app.core import instagram

    _exigir_consentimento(criadora_id)
    handle = _handle_instagram(criadora_id)
    if not handle:
        raise ErroMidia(
            "Esta criadora ainda não tem um @ do Instagram ativo nos perfis monitorados."
        )
    limite = amostra_perfil() if limite is None else max(1, min(100, int(limite)))
    if os.getenv("SERPAPI_API_KEY", "").strip():
        try:
            db.registrar_consumo_api(
                criadora_id, "Importação de imagens do perfil", "serpapi", 1
            )
        except Exception:
            logger.warning(
                "Falha ao registrar o consumo da importação do perfil", exc_info=True
            )
    try:
        _, posts = instagram.buscar_postagens(handle)
    except instagram.BuscaInstagramIndisponivel as erro:
        raise ErroMidia(str(erro)) from erro

    adicionadas = 0
    duplicadas = 0
    falhas = 0
    for post in posts[:limite]:
        shortcode = str(post.get("shortcode") or "")[:200]
        if shortcode and db.referencia_por_midia(criadora_id, shortcode):
            duplicadas += 1
            continue
        try:
            conteudo = _baixar_miniatura(str(post.get("miniatura") or ""))
            resultado = adicionar_imagem(
                criadora_id,
                conteudo,
                origem="perfil_publico",
                ator=ator,
                em_nome_de=em_nome_de,
                midia_origem=shortcode,
            )
        except (ErroMidia, httpx.HTTPError):
            logger.warning("Miniatura %s não entrou na base", shortcode, exc_info=True)
            falhas += 1
            continue
        if resultado["duplicada"]:
            duplicadas += 1
        else:
            adicionadas += 1
    if not adicionadas and not duplicadas:
        raise ErroMidia(
            "Nenhuma imagem pública pôde ser adicionada. Tente de novo mais tarde."
        )
    return {
        "ok": True,
        "adicionadas": adicionadas,
        "duplicadas": duplicadas,
        "falhas": falhas,
        "perfil": handle,
    }


# --- Jobs -------------------------------------------------------------------


def caminho_temporario(token: str) -> Path:
    return pasta_temporarios() / f"{Path(token).name}.bin"


def enfileirar_video(
    criadora_id: int,
    conteudo: bytes,
    *,
    origem: str,
    ator=None,
    em_nome_de: int = 0,
) -> int:
    """Valida, grava o temporário e cria o job. A rota agenda o processamento."""
    if origem not in ORIGENS:
        raise ErroMidia("Origem desconhecida.")
    tipo = validar_tamanho(conteudo)
    if tipo != "video":
        raise ErroMidia("Esse arquivo é uma imagem; envie pelo campo de imagem.")
    _exigir_consentimento(criadora_id)
    _conferir_limite(criadora_id)
    pasta = pasta_temporarios()
    pasta.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    caminho = caminho_temporario(token)
    caminho.write_bytes(conteudo)
    try:
        return db.criar_referencia_job(
            criadora_id,
            tipo="video",
            token=token,
            origem=origem,
            mensagem=f"Vídeo de {len(conteudo) // 1024} KB recebido.",
        )
    except Exception:
        caminho.unlink(missing_ok=True)
        raise


def enfileirar_perfil(criadora_id: int, *, ator=None, em_nome_de: int = 0) -> int:
    _exigir_consentimento(criadora_id)
    if not _handle_instagram(criadora_id):
        raise ErroMidia(
            "Esta criadora ainda não tem um @ do Instagram ativo nos perfis monitorados."
        )
    if db.tem_referencia_job(criadora_id, "perfil", ("pendente", "processando")):
        # A tela também desabilita o botão, mas o pedido pode chegar duas vezes.
        raise ErroMidia(
            "Já existe uma leitura do perfil em andamento. Espere ela terminar."
        )
    return db.criar_referencia_job(
        criadora_id, tipo="perfil", mensagem="Lendo as imagens públicas do perfil."
    )


def importar_perfil_automatico(criadora_id: int) -> int | None:
    """Lê uma vez o @ confirmado no cadastro, sem a criadora pedir de novo.

    Só entra quando o consentimento de imagem já existe, há um Instagram ativo e
    a base ainda não tem nenhuma foto pública. Uma leitura já pedida (mesmo que
    tenha falhado) não se repete sozinha: a próxima é um pedido explícito na
    tela, para não gastar consultas a cada gravação do passo 1.
    """
    if not consentimento.avaliar(criadora_id, "imagem").get("ok"):
        return None
    if not _handle_instagram(criadora_id):
        return None
    if db.contar_referencias_por_origem(criadora_id, "perfil_publico"):
        return None
    if db.tem_referencia_job(criadora_id, "perfil"):
        return None
    try:
        return enfileirar_perfil(criadora_id, em_nome_de=criadora_id)
    except ErroMidia:
        return None


def processar_job(job_id: int, *, ator=None, em_nome_de: int = 0) -> dict:
    """Reserva o job no banco, processa e apaga o temporário, sempre."""
    job = db.reservar_referencia_job(job_id)
    if job is None:
        return {"ok": False, "motivo": "já processado"}
    criadora_id = int(job["criadora_id"])
    caminho = caminho_temporario(str(job["token"])) if job["tipo"] == "video" else None
    try:
        if job["tipo"] == "video":
            resultado = _processar_video(
                criadora_id,
                caminho,
                origem=str(job["origem"] or "upload_criadora"),
                ator=ator,
                em_nome_de=em_nome_de,
                token=str(job["token"]),
            )
            total = resultado["quadros"]
            mensagem = f"{total} quadro(s) de vídeo guardados como hash."
        elif job["tipo"] == "perfil":
            resultado = importar_do_perfil(criadora_id, ator=ator, em_nome_de=em_nome_de)
            total = resultado["adicionadas"]
            mensagem = (
                f"{resultado['adicionadas']} imagem(ns) do perfil @{resultado['perfil']} "
                f"adicionada(s); {resultado['duplicadas']} já existia(m)."
            )
        else:
            raise ErroMidia("Tipo de job desconhecido.")
    except SemConsentimento as erro:
        db.falhar_referencia_job(job_id, str(erro))
        return {"ok": False, "motivo": str(erro)}
    except ErroMidia as erro:
        db.falhar_referencia_job(job_id, str(erro))
        return {"ok": False, "motivo": str(erro)}
    except Exception as erro:
        logger.exception("Falha ao processar o job de referência %s", job_id)
        db.falhar_referencia_job(
            job_id, "Não foi possível processar o arquivo. Tente de novo."
        )
        return {"ok": False, "motivo": str(erro)}
    finally:
        if caminho is not None:
            caminho.unlink(missing_ok=True)
    db.concluir_referencia_job(job_id, total=total, mensagem=mensagem)
    return {"ok": True, "total": total, "mensagem": mensagem}


def limpar_temporarios(horas: int = 2) -> int:
    """Remove temporários órfãos (reinício no meio do job) e fecha jobs presos."""
    removidos = 0
    pasta = pasta_temporarios()
    if pasta.is_dir():
        limite = __import__("time").time() - horas * 3600
        for arquivo in pasta.glob("*.bin"):
            try:
                if arquivo.stat().st_mtime < limite:
                    arquivo.unlink(missing_ok=True)
                    removidos += 1
            except OSError:
                continue
    try:
        db.fechar_referencia_jobs_presos()
    except Exception:
        logger.warning("Não foi possível fechar jobs de referência presos")
    return removidos


# --- Leitura para as telas --------------------------------------------------

# A base que a comparação realmente usa, na ordem em que faz sentido ler na
# tela: o que ela mandou, o que a equipe mandou em nome dela e o que veio do
# perfil público.
GRUPOS_BASE = (
    ("upload_criadora", "Enviadas por você", "Fotos e vídeos que você mandou."),
    (
        "upload_operador",
        "Enviadas pela equipe",
        "Imagens que a equipe mandou em seu nome, com a sua autorização.",
    ),
    (
        "perfil_publico",
        "Do seu perfil público",
        "Fotos públicas lidas do @ do Instagram que você cadastrou; delas fica uma prévia pequena.",
    ),
)
LIMITE_BASE_TELA = 60


def _impressao(hashes) -> str:
    """Desenho de 64 pontos a partir do pHash guardado (8x8, valor bem baixo).

    Não é a foto: é a marca que sobrou dela. Serve para a criadora ver que cada
    imagem da base é uma linha diferente mesmo quando a foto original não fica
    guardada.
    """
    if isinstance(hashes, str):
        try:
            hashes = json.loads(hashes or "{}")
        except (TypeError, ValueError):
            return ""
    valores = (hashes or {}).get("phash") or []
    if not valores:
        return ""
    try:
        numero = int(str(valores[0]), 16)
    except (TypeError, ValueError):
        return ""
    partes = []
    for indice in range(64):
        if (numero >> (63 - indice)) & 1:
            partes.append(f"M{indice % 8} {indice // 8}h1v1h-1z")
    return "".join(partes)


def base_para_comparacao(criadora_id: int, limite: int = LIMITE_BASE_TELA) -> dict:
    """O que a criadora tem como imagem base, em linguagem de tela (card V1).

    Cada imagem aparece pela impressão digital (64 pontos) que a comparação usa
    e, quando é uma foto do perfil público, também pela prévia pequena guardada
    com ela. O painel responde o que antes ficava implícito: quantas imagens são
    a base, de onde vieram, quando e se ainda estão ativas.
    """
    avaliacao = consentimento.avaliar(criadora_id, "imagem")
    contagem = db.contar_referencias_imagem(criadora_id)
    limite = max(1, min(200, int(limite)))
    linhas = db.listar_referencias_imagem(criadora_id, limite=limite)
    miniaturas = db.listar_miniaturas_referencia(criadora_id, limite=limite)
    grupos = [
        {"chave": chave, "rotulo": rotulo, "ajuda": ajuda, "itens": []}
        for chave, rotulo, ajuda in GRUPOS_BASE
    ]
    por_chave = {grupo["chave"]: grupo for grupo in grupos}
    videos: dict[tuple[str, str], dict] = {}
    for linha in linhas:
        grupo = por_chave.get(str(linha.get("origem") or ""))
        if grupo is None:
            continue
        quando = str(linha.get("criado_em") or "")[:10]
        if linha.get("tipo") == "quadro_video":
            # Um vídeo é uma imagem base só, com N quadros: listar quadro por
            # quadro encheria a tela sem dizer nada de novo.
            chave = (str(linha.get("origem") or ""), str(linha.get("midia_origem") or ""))
            item = videos.get(chave)
            if item is None:
                item = {
                    "quando": quando,
                    "legenda": f"Vídeo · {quando}",
                    "caminho": _impressao(linha.get("hashes")),
                    "miniatura": miniaturas.get(int(linha.get("id") or 0), ""),
                    "quadros": 0,
                }
                videos[chave] = item
                grupo["itens"].append(item)
            item["quadros"] += 1
            continue
        grupo["itens"].append(
            {
                "quando": quando,
                "legenda": f"Foto · {quando}",
                "caminho": _impressao(linha.get("hashes")),
                "miniatura": miniaturas.get(int(linha.get("id") or 0), ""),
                "quadros": 1,
            }
        )
    for grupo in grupos:
        for item in grupo["itens"]:
            if item["quadros"] > 1:
                item["legenda"] = f"Vídeo · {item['quando']} · {item['quadros']} quadros"
    return {
        "total": contagem,
        "consentimento_ok": bool(avaliacao.get("ok")),
        "limite": limite_por_criadora(),
        "grupos": [grupo for grupo in grupos if grupo["itens"]],
        "mostrados": len(linhas),
        "cortado": int(contagem.get("ativos") or 0) > len(linhas),
    }


def resumo(criadora_id: int) -> dict:
    contagem = db.contar_referencias_imagem(criadora_id)
    avaliacao = consentimento.avaliar(criadora_id, "imagem")
    jobs = db.listar_referencia_jobs(criadora_id, limite=8)
    return {
        "contagem": contagem,
        "consentimento": avaliacao,
        "jobs": jobs,
        "status_job": STATUS_JOB,
        "origens": ORIGENS,
        "limite": limite_por_criadora(),
        "amostra": amostra_perfil(),
        "configuracao": configuracao(),
        # O @ que a leitura pública usa e se já há uma em andamento: a tela
        # mostra o botão com isso em vez de deixar a criadora clicar no escuro.
        "perfil_instagram": _handle_instagram(criadora_id),
        "perfil_em_andamento": db.tem_referencia_job(
            criadora_id, "perfil", ("pendente", "processando")
        ),
    }


def apagar_tudo(criadora_id: int, *, ator=None, em_nome_de: int = 0) -> int:
    """Remove todos os hashes e deixa o comprovante (sem conteúdo)."""
    return consentimento.apagar(
        criadora_id, "imagem", ator=ator, em_nome_de=em_nome_de
    )


def desativar(criadora_id: int, referencia_id: int, *, ator=None, em_nome_de: int = 0) -> bool:
    if not db.desativar_referencia_imagem(referencia_id, criadora_id):
        return False
    db.registrar_auditoria(
        "referencia_imagem_desativada",
        actor=ator,
        alvo_tipo="referencia_imagem",
        alvo_id=referencia_id,
        detalhe="Referência desativada; os hashes continuam guardados.",
        em_nome_de=em_nome_de or criadora_id,
    )
    return True


def apagar_referencia(criadora_id: int, referencia_id: int, *, ator=None, em_nome_de: int = 0) -> bool:
    if not db.apagar_referencia_imagem(referencia_id, criadora_id):
        return False
    db.registrar_auditoria(
        "referencia_imagem_apagada",
        actor=ator,
        alvo_tipo="referencia_imagem",
        alvo_id=referencia_id,
        detalhe="Hashes da referência apagados.",
        em_nome_de=em_nome_de or criadora_id,
    )
    return True
