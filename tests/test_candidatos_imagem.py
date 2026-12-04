"""Card V2: imagens dos candidatos, coleta em memória e hashes.

Sem rede e sem imagens reais: as imagens são desenhadas no teste e servidas por
um transporte falso do httpx. O que se verifica é o contrato do card: o original
nunca é gravado, o tipo é decidido pelos magic bytes, limites de tamanho e de
pixels, SSRF, limite por domínio, estados (incluindo "sem imagem" e "ignorada
por segurança"), consentimento, fila e filtro por criadora_id.
"""

import io

import httpx
import pytest
from PIL import Image, ImageDraw

from app import db
from app.core import autenticacao, candidatos_imagem, coletor, consentimento

SENHA = "senha-teste-v2"


def _dns_publico(monkeypatch):
    original = coletor._resolver_ips

    def resolver(host, porta):
        if host.endswith(".example"):
            return ["93.184.216.34"]
        return original(host, porta)

    monkeypatch.setattr(coletor, "_resolver_ips", resolver)


def _instalar(handler):
    coletor._TRANSPORTE = httpx.MockTransport(handler)


def _imagem_bytes(tamanho=(640, 480), formato="PNG") -> bytes:
    imagem = Image.new("RGB", tamanho, (245, 240, 230))
    desenho = ImageDraw.Draw(imagem)
    largura, altura = tamanho
    desenho.rectangle((largura // 8, altura // 8, largura // 2, altura // 2), fill=(200, 30, 90))
    desenho.ellipse((largura // 3, altura // 3, largura - 20, altura - 20), fill=(20, 60, 200))
    for indice in range(6):
        y = 20 + indice * (altura // 8)
        desenho.line((0, y, largura, y + 10), fill=(10, 10, 10), width=3)
    saida = io.BytesIO()
    imagem.save(saida, format=formato)
    return saida.getvalue()


def _html(conteudo: str) -> bytes:
    return f"<html><head><title>Página</title></head><body>{conteudo}</body></html>".encode()


@pytest.fixture()
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "candidatos.db")
    monkeypatch.setenv("COLETOR_ATIVO", "1")
    monkeypatch.setenv("COLETOR_INTERVALO_SEGUNDOS", "0")
    monkeypatch.setenv("CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS", "0")
    monkeypatch.delenv("CANDIDATO_VIDEO_AMOSTRA", raising=False)
    coletor._limpar_estado()
    db.iniciar_banco()
    db.salvar_configuracao("coletor_ativo", "1")
    db.salvar_configuracao("coletor_backend", "http")
    db.salvar_configuracao("coletor_intervalo", "0")

    criadora = db.criar_usuario(
        "criadora_v2",
        "criadora_v2@example.com",
        autenticacao.hash_senha(SENHA),
        public_name="Ana",
        public_handle="anaanax",
    )
    outra = db.criar_usuario(
        "outra_v2",
        "outra_v2@example.com",
        autenticacao.hash_senha(SENHA),
        public_name="Bia",
        public_handle="bia",
    )
    operador = db.criar_usuario(
        "operador_v2",
        "operador_v2@example.com",
        autenticacao.hash_senha(SENHA),
        public_name="Caio",
        public_handle="caio",
    )
    db.atualizar_perfil_usuario(operador, "operador")
    db.atribuir_operador(operador, criadora)
    for usuario in (criadora, outra, operador):
        db.confirmar_email(usuario)
    yield {
        "criadora": criadora,
        "outra": outra,
        "operador": operador,
        "tmp": tmp_path,
    }
    coletor._limpar_estado()


def _consentir(ambiente, criadora_id=None):
    alvo = criadora_id or ambiente["criadora"]
    return consentimento.registrar(
        alvo,
        "imagem",
        ator={"id": alvo, "username": "criadora_v2"},
        titularidade=True,
    )


def _candidato(ambiente, *, titulo="Ana vazamento", thumbnail="", url="https://site.example/post"):
    criadora_id = ambiente["criadora"]
    execucao = db.criar_busca_execucao(criadora_id, "serpapi", ["ana"])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao,
        [
            {
                "url_normalizada": url,
                "dominio": "site.example",
                "titulo": titulo,
                "trecho": "fotos",
                "miniatura_url": thumbnail,
                "provedor": "SerpApi",
                "origem": "site.example",
                "nota": 80,
                "motivos": [],
                "classificacao": "suspeito",
                "resposta_bruta": {},
                "chave_grupo": "",
                "consulta_log_id": None,
                "posicao_busca": 1,
                "tipo_fonte": {
                    "tipo_fonte": "site_vazamento",
                    "plataforma": "",
                    "perfil_arroba": "",
                    "tipo_pagina": "",
                    "relacao_perfil": "",
                },
            }
        ],
    )
    return execucao, db.listar_candidatos_completos_da_execucao(execucao)[0]["id"]


def _handler_imagem(conteudo=None, *, status=200, content_type="image/png"):
    corpo = _imagem_bytes() if conteudo is None else conteudo

    def handler(request):
        return httpx.Response(
            status, headers={"content-type": content_type}, content=corpo
        )

    return handler


# --- Coletor ----------------------------------------------------------------


def test_buscar_imagem_devolve_bytes_sem_gravar_arquivo(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem(content_type="text/html"))
    antes = {caminho for caminho in ambiente["tmp"].rglob("*") if caminho.is_file()}

    resultado = coletor.buscar_imagem("https://site.example/foto")

    assert resultado.estado == "ok"
    assert resultado.tipo == "png"
    assert resultado.largura == 640 and resultado.altura == 480
    assert resultado.conteudo
    depois = {caminho for caminho in ambiente["tmp"].rglob("*") if caminho.is_file()}
    assert depois == antes
    log = db.listar_coleta_log(1)[0]
    assert log["gatilho"] == "imagem"
    assert log["hash_conteudo"] == ""
    assert "PNG" not in str(log)


def test_html_disfarcado_de_imagem_e_recusado(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem(b"<html>nao sou imagem</html>", content_type="image/jpeg"))
    resultado = coletor.buscar_imagem("https://site.example/falsa.jpg")
    assert resultado.estado == "erro"
    assert resultado.motivo_codigo == "tipo_conteudo"
    assert resultado.conteudo == b""


def test_tamanho_acima_do_limite_e_recusado(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_imagem_max_bytes", "1024")
    _instalar(_handler_imagem(_imagem_bytes((2000, 2000))))
    resultado = coletor.buscar_imagem("https://site.example/grande.png")
    assert resultado.estado == "erro"
    assert resultado.motivo_codigo == "tamanho"


def test_pixels_acima_do_limite_sao_recusados(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_imagem_max_pixels", "1000")
    _instalar(_handler_imagem())
    resultado = coletor.buscar_imagem("https://site.example/bomba.png")
    assert resultado.estado == "erro"
    assert resultado.motivo_codigo == "pixels"


def test_endereco_interno_e_bloqueado_sem_conexao(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    pedidos = []
    _instalar(lambda request: pedidos.append(request.url) or httpx.Response(200))
    resultado = coletor.buscar_imagem("http://169.254.169.254/latest/meta-data/")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "ssrf"
    assert pedidos == []


def test_limite_por_dominio_vale_para_imagens(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_intervalo", "60")
    _instalar(_handler_imagem())
    assert coletor.buscar_imagem("https://site.example/1.png").estado == "ok"
    segunda = coletor.buscar_imagem("https://site.example/2.png")
    assert segunda.estado == "bloqueada"
    assert segunda.motivo_codigo == "limite"


# --- Coleta de candidato ----------------------------------------------------


def test_coleta_guarda_hashes_e_previa_inteira(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(
        ambiente, thumbnail="https://site.example/miniatura.png"
    )
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem())

    resultado = candidatos_imagem.coletar_candidato(candidato_id)

    assert resultado["estado"] == "ok"
    linha = db.obter_candidato_imagem(candidato_id)
    assert linha["estado"] == "ok"
    assert linha["largura"] == 640 and linha["altura"] == 480
    assert "conteudo" not in linha and "bytes" not in linha
    import json

    hashes = json.loads(linha["hashes"])
    assert len(hashes["phash"]) == 5
    assert len(hashes["dhash"]) == 5
    assert len(hashes["whash"]) == 5

    previa = db.obter_miniatura_candidato(candidato_id)
    assert 0 < len(previa) <= candidatos_imagem.previa_max_bytes()
    with Image.open(io.BytesIO(previa)) as imagem:
        # Sem corte: a prévia mantém a proporção original da imagem (640x480).
        assert imagem.size == (640, 480)


def test_sem_miniatura_usa_a_previa_da_pagina(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(ambiente)
    _dns_publico(monkeypatch)
    png = _imagem_bytes()

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/post":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=_html(
                    '<meta property="og:image" content="https://site.example/previa.png">'
                ),
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png)

    _instalar(handler)
    resultado = candidatos_imagem.coletar_candidato(candidato_id)
    assert resultado["estado"] == "ok"
    assert resultado["origem"] == "previa_pagina"


def test_sem_imagem_e_registrado(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(ambiente)
    _dns_publico(monkeypatch)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=_html("<p>sem imagem</p>"),
        )

    _instalar(handler)
    resultado = candidatos_imagem.coletar_candidato(candidato_id)
    assert resultado["estado"] == "sem_imagem"
    assert db.obter_candidato_imagem(candidato_id)["estado"] == "sem_imagem"
    assert db.obter_miniatura_candidato(candidato_id) == b""


def test_conteudo_suspeito_e_ignorado_sem_baixar(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(
        ambiente,
        titulo="Ana menor de idade",
        thumbnail="https://site.example/miniatura.png",
    )
    _dns_publico(monkeypatch)
    pedidos = []
    _instalar(lambda request: pedidos.append(request.url) or httpx.Response(200))

    resultado = candidatos_imagem.coletar_candidato(candidato_id)

    assert resultado["estado"] == "ignorada_por_seguranca"
    assert pedidos == []
    linha = db.obter_candidato_imagem(candidato_id)
    assert linha["estado"] == "ignorada_por_seguranca"
    assert linha["hashes"] in ("{}", "{}", None) or linha["hashes"] == {}
    avisos = db.listar_notificacoes_operador(ambiente["operador"])
    assert any("menores" in (aviso.get("mensagem") or "").lower() for aviso in avisos)


def test_sem_consentimento_nao_coleta(ambiente, monkeypatch):
    _, candidato_id = _candidato(
        ambiente, thumbnail="https://site.example/miniatura.png"
    )
    _dns_publico(monkeypatch)
    pedidos = []
    _instalar(lambda request: pedidos.append(request.url) or httpx.Response(200))

    resultado = candidatos_imagem.coletar_candidato(candidato_id)

    assert resultado["estado"] == "sem_consentimento"
    assert db.obter_candidato_imagem(candidato_id) is None
    assert pedidos == []


def test_criadora_nao_processa_candidato_de_outra(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(ambiente)
    resultado = candidatos_imagem.coletar_candidato(
        candidato_id, criadora_id=ambiente["outra"]
    )
    assert resultado["estado"] == "erro"


# --- Fila e consentimento ---------------------------------------------------


def test_fila_enfileira_espera_o_coletor_e_processa(ambiente, monkeypatch):
    _consentir(ambiente)
    execucao, candidato_id = _candidato(
        ambiente, thumbnail="https://site.example/miniatura.png"
    )
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem())

    assert candidatos_imagem.enfileirar_da_execucao(
        ambiente["criadora"], execucao
    ) == 1
    # Enfileirar de novo não duplica o job.
    assert candidatos_imagem.enfileirar_da_execucao(
        ambiente["criadora"], execucao
    ) == 0

    db.salvar_configuracao("coletor_ativo", "0")
    assert candidatos_imagem.processar_pendentes(ambiente["criadora"])["processados"] == 0

    db.salvar_configuracao("coletor_ativo", "1")
    assert candidatos_imagem.processar_pendentes(ambiente["criadora"])["processados"] == 1
    assert db.obter_candidato_imagem(candidato_id)["estado"] == "ok"
    assert db.contar_candidato_imagem_jobs(ambiente["criadora"]).get("concluido") == 1


def test_revogar_apaga_hashes_miniaturas_e_jobs(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(
        ambiente, thumbnail="https://site.example/miniatura.png"
    )
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem())
    candidatos_imagem.coletar_candidato(candidato_id)
    assert db.obter_candidato_imagem(candidato_id) is not None

    consentimento.revogar(
        ambiente["criadora"],
        "imagem",
        ator={"id": ambiente["criadora"], "username": "criadora_v2"},
    )

    assert db.obter_candidato_imagem(candidato_id) is None
    assert db.contar_candidato_imagens(ambiente["criadora"])["total"] == 0


def test_resumo_conta_por_origem_e_filtra_por_criadora(ambiente, monkeypatch):
    _consentir(ambiente)
    _, candidato_id = _candidato(
        ambiente, thumbnail="https://site.example/miniatura.png"
    )
    _dns_publico(monkeypatch)
    _instalar(_handler_imagem())
    candidatos_imagem.coletar_candidato(candidato_id)

    resumo = candidatos_imagem.resumo(ambiente["criadora"])
    assert resumo["contagem"]["total"] == 1
    assert resumo["contagem"]["por_estado"].get("ok") == 1
    assert resumo["contagem"]["por_origem"].get("miniatura") == 1
    assert candidatos_imagem.resumo(ambiente["outra"])["contagem"]["total"] == 0
