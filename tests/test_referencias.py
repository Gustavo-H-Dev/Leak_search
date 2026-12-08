"""Card V1: base de referência da criadora (hashes de imagem e de vídeo).

Sem rede e sem mídia real: as imagens são desenhadas no teste e o vídeo é
gerado pelo FFmpeg do imageio-ffmpeg. O que se verifica é o contrato do card:
nada de pixels guardados no upload (a foto pública guarda só uma prévia
pequena), original descartado mesmo com erro, hashes que resistem a
espelhar/recortar/redimensionar, limites, EXIF, dedup, consentimento e filtro
por criadora_id.
"""

import base64
import io
import os
import re
import shutil
import subprocess
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app import db
from app.core import autenticacao, consentimento, imagens, referencias
from app.main import app

SENHA = "senha-teste-referencia"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _entrar(cliente: TestClient, usuario: str, pagina: str = "/") -> str:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": usuario, "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    return _csrf(cliente.get(pagina).text)


@pytest.fixture()
def ambiente(tmp_path):
    temporarios = tmp_path / "referencia_tmp"
    with patch.object(db, "CAMINHO_DB", tmp_path / "referencia.db"), patch.dict(
        os.environ,
        {
            "CONTRATOS_DIR": str(tmp_path / "contratos"),
            "CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS": "0",
            "REFERENCIA_TMP_DIR": str(temporarios),
        },
    ):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_v1",
            "criadora_v1@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        outra = db.criar_usuario(
            "outra_v1",
            "outra_v1@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        operador = db.criar_usuario(
            "operador_v1",
            "operador_v1@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Caio",
            public_handle="caio",
        )
        db.atualizar_perfil_usuario(operador, "operador")
        db.atribuir_operador(operador, criadora)
        for usuario in (criadora, outra, operador):
            db.confirmar_email(usuario)
        db.adicionar_perfil_monitorado(criadora, "instagram", "anaanax")
        yield {
            "criadora": criadora,
            "outra": outra,
            "operador": operador,
            "temporarios": temporarios,
        }


def _consentir(ambiente, tipo="imagem"):
    return consentimento.registrar(
        ambiente["criadora"],
        tipo,
        ator={"id": ambiente["criadora"], "username": "criadora_v1"},
        titularidade=True,
    )


def _imagem_bytes(
    tamanho=(640, 480),
    *,
    formato="PNG",
    deslocamento=0,
    exif=False,
) -> bytes:
    """Imagem sintética com blocos e linhas (pHash precisa de contraste)."""
    imagem = Image.new("RGB", tamanho, (245, 240, 230))
    desenho = ImageDraw.Draw(imagem)
    largura, altura = tamanho
    desenho.rectangle(
        (largura // 8 + deslocamento, altura // 8, largura // 2, altura // 2),
        fill=(200, 30, 90),
    )
    desenho.ellipse(
        (largura // 3, altura // 3, largura - 20, altura - 20),
        fill=(20, 60, 200),
    )
    for indice in range(6):
        y = 20 + indice * (altura // 8)
        desenho.line((10, y, largura - 10, y + 30), fill=(0, 0, 0), width=3)
    imagem = imagem.convert("RGB")
    if formato == "PNG":
        saida = io.BytesIO()
        imagem.save(saida, format="PNG")
        return saida.getvalue()
    exif_dados = Image.Exif()
    exif_dados[0x010F] = "Camera de teste"  # Make
    exif_dados[0x0112] = 1
    saida = io.BytesIO()
    imagem.save(saida, format="JPEG", exif=exif_dados if exif else b"")
    return saida.getvalue()


def _adicionar(ambiente, conteudo=None, **kwargs):
    return referencias.adicionar_imagem(
        ambiente["criadora"],
        conteudo if conteudo is not None else _imagem_bytes(),
        ator={"id": ambiente["criadora"]},
        em_nome_de=ambiente["criadora"],
        **kwargs,
    )


def _ffmpeg() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or ""


def _video_sintetico(tmp_path, segundos=4) -> bytes:
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg indisponível para gerar o vídeo sintético")
    destino = tmp_path / "teste.mp4"
    resultado = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x240:rate=10:duration={segundos}",
            "-pix_fmt",
            "yuv420p",
            str(destino),
        ],
        capture_output=True,
        timeout=60,
    )
    if resultado.returncode != 0 or not destino.is_file():
        pytest.skip("FFmpeg não gerou o vídeo sintético neste ambiente")
    return destino.read_bytes()


def test_original_nao_e_guardado_e_o_temporario_some(ambiente):
    _consentir(ambiente)
    assert _adicionar(ambiente)["ok"] is True

    # Upload não deixa pixel: a tabela guarda hashes e, no máximo, a prévia da
    # foto pública (vazia aqui).
    with db.conexao() as conn:
        colunas = [
            linha[1]
            for linha in conn.execute("PRAGMA table_info(referencia_imagem)").fetchall()
        ]
        linha = conn.execute(
            "SELECT miniatura FROM referencia_imagem WHERE criadora_id = ?",
            (ambiente["criadora"],),
        ).fetchone()
    assert "hashes" in colunas
    assert not {"pixels", "conteudo", "arquivo", "bytes"} & set(colunas)
    assert linha["miniatura"] == ""
    assert ambiente["temporarios"].exists() is False or not any(
        ambiente["temporarios"].iterdir()
    )


def test_hash_resiste_a_redimensionar_espelhar_e_recortar(ambiente):
    _consentir(ambiente)
    original = _imagem_bytes()
    hashes = referencias.hashes_de_bytes(original)
    assert set(hashes["variantes"]) == {
        "original",
        "espelhada",
        "recorte",
        "escala_1",
        "escala_2",
    }
    assert len(hashes["phash"]) == len(hashes["dhash"]) == len(hashes["whash"]) == 5

    imagem = Image.open(io.BytesIO(original)).convert("RGB")

    redimensionada = io.BytesIO()
    imagem.resize((320, 240), Image.LANCZOS).save(redimensionada, format="PNG")
    espelhada = io.BytesIO()
    imagem.transpose(Image.FLIP_LEFT_RIGHT).save(espelhada, format="PNG")
    largura, altura = imagem.size
    recortada = io.BytesIO()
    imagem.crop(
        (int(largura * 0.06), int(altura * 0.06), int(largura * 0.94), int(altura * 0.94))
    ).save(recortada, format="PNG")

    for conteudo, indice in (
        (redimensionada.getvalue(), 0),
        (espelhada.getvalue(), 1),
        (recortada.getvalue(), 2),
    ):
        outro = referencias.hashes_de_bytes(conteudo)
        dist = imagens.distancia(hashes["phash"][indice], outro["phash"][0])
        assert dist <= imagens.LIMITE_POSSIVEL, (indice, dist)


def test_limite_de_tamanho_e_de_pixels(ambiente):
    _consentir(ambiente)
    with patch.dict(os.environ, {"REFERENCIA_IMAGEM_MAX_BYTES": "1024"}):
        with pytest.raises(referencias.ErroMidia, match="limite"):
            _adicionar(ambiente)
    with patch.dict(os.environ, {"REFERENCIA_MAX_PIXELES": "1000"}):
        with pytest.raises(referencias.ErroMidia, match="pixels"):
            _adicionar(ambiente)
    assert db.contar_referencias_imagem(ambiente["criadora"])["total"] == 0


def test_exif_e_removido_antes_do_hash(ambiente):
    original = _imagem_bytes(formato="JPEG", exif=True)
    assert b"Exif" in original
    limpo = referencias.remover_exif(original)
    assert b"Exif" not in limpo
    assert not Image.open(io.BytesIO(limpo)).getexif()

    _consentir(ambiente)
    _adicionar(ambiente, original)
    with db.conexao() as conn:
        linha = conn.execute(
            "SELECT hashes FROM referencia_imagem WHERE criadora_id = ?",
            (ambiente["criadora"],),
        ).fetchone()
    assert "Exif" not in str(linha["hashes"])


def test_deduplicacao_por_hash(ambiente):
    _consentir(ambiente)
    conteudo = _imagem_bytes()
    primeiro = _adicionar(ambiente, conteudo)
    segundo = _adicionar(ambiente, conteudo)
    assert primeiro["duplicada"] is False
    assert segundo["duplicada"] is True
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1


def test_sem_consentimento_nao_cria_nada(ambiente):
    with pytest.raises(referencias.SemConsentimento):
        _adicionar(ambiente)
    assert db.contar_referencias_imagem(ambiente["criadora"])["total"] == 0
    assert db.listar_referencias_imagem(ambiente["criadora"]) == []
    assert db.listar_referencia_jobs(ambiente["criadora"]) == []


def test_apagar_tudo_remove_hashes_e_deixa_comprovante(ambiente):
    _consentir(ambiente)
    _adicionar(ambiente, _imagem_bytes())
    _adicionar(ambiente, _imagem_bytes(deslocamento=25))
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 2

    quantidade = referencias.apagar_tudo(
        ambiente["criadora"], ator={"id": ambiente["criadora"]}
    )
    assert quantidade == 2
    assert db.contar_referencias_imagem(ambiente["criadora"])["total"] == 0
    comprovantes = db.listar_apagamentos_consentimento(ambiente["criadora"])
    assert comprovantes and comprovantes[0]["quantidade"] == 2
    assert db.listar_auditoria(acao="consentimento_dados_apagados")


def test_filtro_por_criadora_id(ambiente):
    _consentir(ambiente)
    referencia = _adicionar(ambiente)
    assert db.contar_referencias_imagem(ambiente["outra"])["total"] == 0
    assert db.listar_referencias_imagem(ambiente["outra"]) == []
    # A outra criadora não apaga nem desativa a referência da Ana.
    assert db.apagar_referencia_imagem(referencia["id"], ambiente["outra"]) is False
    assert db.desativar_referencia_imagem(referencia["id"], ambiente["outra"]) is False
    assert db.contar_referencias_imagem(ambiente["criadora"])["total"] == 1


def test_video_gera_quadros_e_apaga_o_original(ambiente, tmp_path):
    _consentir(ambiente)
    conteudo = _video_sintetico(tmp_path)
    job_id = referencias.enfileirar_video(
        ambiente["criadora"], conteudo, origem="upload_criadora"
    )
    job = db.listar_referencia_jobs(ambiente["criadora"])[0]
    caminho = referencias.caminho_temporario(job["token"])
    assert caminho.is_file()

    resultado = referencias.processar_job(job_id)
    assert resultado["ok"] is True, resultado
    assert not caminho.exists()
    contagem = db.contar_referencias_imagem(ambiente["criadora"])
    assert contagem["videos"] == 1
    assert contagem["quadros"] >= 1
    assert db.listar_referencia_jobs(ambiente["criadora"])[0]["status"] == "concluido"


def test_video_com_erro_tambem_apaga_o_temporario(ambiente):
    _consentir(ambiente)
    invalido = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 120
    job_id = referencias.enfileirar_video(
        ambiente["criadora"], invalido, origem="upload_criadora"
    )
    job = db.listar_referencia_jobs(ambiente["criadora"])[0]
    caminho = referencias.caminho_temporario(job["token"])
    assert caminho.is_file()

    resultado = referencias.processar_job(job_id)
    assert resultado["ok"] is False
    assert not caminho.exists()
    assert db.listar_referencia_jobs(ambiente["criadora"])[0]["status"] == "erro"


def test_rotas_da_criadora(ambiente):
    _consentir(ambiente)
    cliente = TestClient(app)
    token = _entrar(cliente, "criadora_v1")

    pagina = cliente.get("/conta?secao=imagens")
    assert pagina.status_code == 200
    assert "Suas imagens de referência: 0" in pagina.text
    assert "Adicionar" in pagina.text

    resposta = cliente.post(
        "/conta/imagens",
        data={"csrf_token": token},
        files={"arquivo": ("foto.png", _imagem_bytes(), "image/png")},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1

    pagina = cliente.get("/conta?secao=imagens")
    assert "Suas imagens de referência: 1" in pagina.text

    resposta = cliente.post(
        "/conta/imagens/apagar",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.contar_referencias_imagem(ambiente["criadora"])["total"] == 0


def test_operador_ve_e_alimenta_a_base_da_criadora(ambiente):
    _consentir(ambiente)
    cliente = TestClient(app)
    token = _entrar(cliente, "operador_v1", "/operador")

    pagina = cliente.get(f"/operador?criadora_id={ambiente['criadora']}")
    assert pagina.status_code == 200
    assert "Base de referência" in pagina.text

    resposta = cliente.post(
        "/operador/referencias",
        data={
            "csrf_token": token,
            "criadora_id": ambiente["criadora"],
        },
        files={"arquivo": ("foto.png", _imagem_bytes(), "image/png")},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1

    # A criadora não atribuída ao operador fica fora de alcance.
    resposta = cliente.post(
        "/operador/referencias",
        data={
            "csrf_token": token,
            "criadora_id": ambiente["outra"],
        },
        files={"arquivo": ("foto.png", _imagem_bytes(), "image/png")},
        follow_redirects=False,
    )
    assert resposta.status_code == 403
    assert db.contar_referencias_imagem(ambiente["outra"])["total"] == 0


def test_base_de_comparacao_lista_so_o_que_a_comparacao_usa(ambiente):
    _consentir(ambiente)
    _adicionar(ambiente, _imagem_bytes())
    _adicionar(ambiente, _imagem_bytes(deslocamento=25))

    base = referencias.base_para_comparacao(ambiente["criadora"])
    assert base["consentimento_ok"] is True
    assert base["total"]["fotos"] == 2
    grupos = {grupo["chave"]: grupo for grupo in base["grupos"]}
    assert list(grupos) == ["upload_criadora"]
    itens = grupos["upload_criadora"]["itens"]
    assert len(itens) == 2
    # Cada imagem aparece pela impressão digital de 64 pontos, nunca pela foto.
    for item in itens:
        assert item["legenda"].startswith("Foto · ")
        assert item["caminho"].count("M") >= 1
        assert item["caminho"].startswith("M")

    # Outra criadora não vê nada da base da Ana.
    outra = referencias.base_para_comparacao(ambiente["outra"])
    assert outra["grupos"] == []
    assert outra["total"]["total"] == 0


def test_foto_publica_guarda_so_uma_previa_pequena(ambiente):
    _consentir(ambiente)
    resultado = _adicionar(ambiente, origem="perfil_publico", midia_origem="abc123")
    assert resultado["ok"] is True

    base = referencias.base_para_comparacao(ambiente["criadora"])
    item = base["grupos"][0]["itens"][0]
    assert item["miniatura"].startswith("data:image/jpeg;base64,")
    dados = base64.b64decode(item["miniatura"].split(",", 1)[1])
    assert len(dados) < 30_000
    previa = Image.open(io.BytesIO(dados))
    assert max(previa.size) <= referencias.LADO_MINIATURA
    assert not previa.getexif()

    # A listagem geral continua sem imagem; só a consulta de prévias a traz.
    assert not db.listar_referencias_imagem(ambiente["criadora"])[0].get("miniatura")
    assert db.listar_miniaturas_referencia(ambiente["criadora"])


def test_reler_o_perfil_preenche_a_previa_de_uma_base_antiga(ambiente):
    _consentir(ambiente)
    conteudo = _imagem_bytes()
    # Base antiga: a linha existe sem prévia (antes do D136).
    _adicionar(ambiente, conteudo, origem="perfil_publico", midia_origem="post-antigo")
    with db.conexao() as conn:
        conn.execute("UPDATE referencia_imagem SET miniatura = ''")
    assert db.listar_miniaturas_referencia(ambiente["criadora"]) == {}

    # Reler o perfil não duplica a foto, mas completa a prévia.
    resultado = _adicionar(ambiente, conteudo, origem="perfil_publico", midia_origem="post-antigo")
    assert resultado["duplicada"] is True
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1
    assert db.listar_miniaturas_referencia(ambiente["criadora"])


def test_upload_nao_ganha_previa_e_a_tela_mostra_a_foto_publica(ambiente):
    _consentir(ambiente)
    _adicionar(ambiente)
    base = referencias.base_para_comparacao(ambiente["criadora"])
    assert base["grupos"][0]["itens"][0]["miniatura"] == ""
    assert db.listar_miniaturas_referencia(ambiente["criadora"]) == {}

    _adicionar(
        ambiente,
        _imagem_bytes(deslocamento=25),
        origem="perfil_publico",
        midia_origem="post-1",
    )
    cliente = TestClient(app)
    _entrar(cliente, "criadora_v1")
    pagina = cliente.get("/revisao")
    assert pagina.status_code == 200
    assert "Do seu perfil público" in pagina.text
    assert "data:image/jpeg;base64," in pagina.text


def test_base_de_comparacao_sem_consentimento_e_vazia(ambiente):
    base = referencias.base_para_comparacao(ambiente["criadora"])
    assert base["consentimento_ok"] is False
    assert base["grupos"] == []


def test_revisao_mostra_o_botao_das_fotos_de_comparacao(ambiente):
    _consentir(ambiente)
    _adicionar(ambiente)
    cliente = TestClient(app)
    _entrar(cliente, "criadora_v1")

    pagina = cliente.get("/revisao")
    assert pagina.status_code == 200
    assert "Fotos de comparação (1)" in pagina.text
    assert "Enviadas por você" in pagina.text

    # O operador vê a base no console dele, não na fila da criadora.
    operador = TestClient(app)
    _entrar(operador, "operador_v1", "/operador")
    pagina = operador.get(f"/revisao?target_user_id={ambiente['criadora']}")
    assert pagina.status_code == 200
    assert "Fotos de comparação" not in pagina.text


def _falso_importar_do_perfil(monkeypatch):
    """Troca a leitura da rede por uma imagem sintética com prévia pública."""
    chamadas = []

    def falso(criadora_id, *, ator=None, em_nome_de=0):
        chamadas.append(criadora_id)
        resultado = referencias.adicionar_imagem(
            criadora_id,
            _imagem_bytes(deslocamento=len(chamadas) * 7),
            origem="perfil_publico",
            midia_origem=f"post-{len(chamadas)}",
            ator=ator,
            em_nome_de=em_nome_de,
        )
        return {
            "ok": True,
            "adicionadas": 0 if resultado["duplicada"] else 1,
            "duplicadas": 1 if resultado["duplicada"] else 0,
            "falhas": 0,
            "perfil": "anaanax",
        }

    monkeypatch.setattr(referencias, "importar_do_perfil", falso)
    return chamadas


def test_base_automatica_do_perfil_roda_uma_vez_so(ambiente, monkeypatch):
    # Sem consentimento de imagem não há leitura nenhuma.
    assert referencias.importar_perfil_automatico(ambiente["criadora"]) is None

    _consentir(ambiente)
    chamadas = _falso_importar_do_perfil(monkeypatch)
    job_id = referencias.importar_perfil_automatico(ambiente["criadora"])
    assert job_id
    # Com um job já pedido, nem a automação nem um pedido novo duplicam.
    assert referencias.importar_perfil_automatico(ambiente["criadora"]) is None
    with pytest.raises(referencias.ErroMidia):
        referencias.enfileirar_perfil(ambiente["criadora"])

    referencias.processar_job(job_id)
    assert chamadas == [ambiente["criadora"]]
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1
    assert db.contar_referencias_por_origem(
        ambiente["criadora"], "perfil_publico"
    ) == 1

    # Com a base pública já preenchida, gravar o passo 1 de novo não relê.
    assert referencias.importar_perfil_automatico(ambiente["criadora"]) is None
    assert chamadas == [ambiente["criadora"]]


def test_passo_1_ja_com_consentimento_traz_as_fotos_do_perfil(ambiente, monkeypatch):
    _consentir(ambiente)
    chamadas = _falso_importar_do_perfil(monkeypatch)
    cliente = TestClient(app)
    token = _entrar(cliente, "criadora_v1", "/onboarding?passo=1")

    resposta = cliente.post(
        "/onboarding/perfis",
        data={"csrf_token": token, "plataforma": ["x"], "arroba": ["ana_no_x"]},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert chamadas == [ambiente["criadora"]]
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1
    jobs = [job for job in db.listar_referencia_jobs(ambiente["criadora"]) if job["tipo"] == "perfil"]
    assert jobs and jobs[0]["status"] == "concluido"


def test_consentimento_do_passo_3_ja_traz_as_fotos_do_perfil(ambiente, monkeypatch):
    _falso_importar_do_perfil(monkeypatch)
    cliente = TestClient(app)
    token = _entrar(cliente, "criadora_v1", "/onboarding?passo=3")

    resposta = cliente.post(
        "/onboarding/imagens",
        data={"csrf_token": token, "aceite_imagem": "on", "titularidade": "on"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1


def test_criadora_busca_as_fotos_do_perfil_na_tela_de_imagens(ambiente, monkeypatch):
    _consentir(ambiente)
    chamadas = _falso_importar_do_perfil(monkeypatch)
    cliente = TestClient(app)
    token = _entrar(cliente, "criadora_v1")

    pagina = cliente.get("/conta?secao=imagens")
    assert pagina.status_code == 200
    assert "Do seu perfil público" in pagina.text
    assert "@anaanax" in pagina.text
    assert "Buscar fotos do perfil" in pagina.text

    resposta = cliente.post(
        "/conta/imagens/perfil", data={"csrf_token": token}, follow_redirects=False
    )
    assert resposta.status_code == 303
    assert chamadas == [ambiente["criadora"]]
    jobs = [job for job in db.listar_referencia_jobs(ambiente["criadora"]) if job["tipo"] == "perfil"]
    assert jobs and jobs[0]["status"] == "concluido"
    assert db.contar_referencias_imagem(ambiente["criadora"])["fotos"] == 1


def test_tela_de_imagens_sem_instagram_ensina_o_caminho(ambiente, monkeypatch):
    _consentir(ambiente)
    with db.conexao() as conn:
        conn.execute("UPDATE perfil_monitorado SET status = 'pausado'")
    cliente = TestClient(app)
    _entrar(cliente, "criadora_v1")

    pagina = cliente.get("/conta?secao=imagens")
    assert "cadastre o seu Instagram" in pagina.text
    assert "Buscar fotos do perfil" not in pagina.text
