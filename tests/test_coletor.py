"""Coletor seguro (K0): SSRF, robots, limites, conteúdo e auditoria."""

import httpx
import pytest

from app import db
from app.core import autenticacao, coletor, dominios_admin


@pytest.fixture(autouse=True)
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "coletor.db")
    monkeypatch.setenv("COLETOR_ATIVO", "1")
    monkeypatch.setenv("COLETOR_INTERVALO_SEGUNDOS", "0")
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    coletor._limpar_estado()
    http_original = coletor._BACKENDS["http"]
    tinyfish_original = coletor._BACKENDS["tinyfish"]
    db.iniciar_banco()
    db.salvar_configuracao("coletor_ativo", "1")
    db.salvar_configuracao("coletor_backend", "http")
    db.salvar_configuracao("coletor_intervalo", "0")
    yield
    coletor._BACKENDS["http"] = http_original
    coletor._BACKENDS["tinyfish"] = tinyfish_original
    coletor._limpar_estado()


def _dns_publico(monkeypatch):
    original = coletor._resolver_ips

    def resolver(host, porta):
        if host.endswith(".example"):
            return ["93.184.216.34"]
        return original(host, porta)

    monkeypatch.setattr(coletor, "_resolver_ips", resolver)


def _html(corpo: str, titulo: str = "Página") -> bytes:
    return (
        f"<html><head><title>{titulo}</title></head><body>{corpo}</body></html>"
    ).encode("utf-8")


def _instalar(handler):
    coletor._TRANSPORTE = httpx.MockTransport(handler)


def _pagina_simples(corpo="12 respostas", titulo="Tópico"):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=_html(corpo, titulo),
        )

    return handler


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://[::1]/",
        "http://192.168.0.10/",
        "file:///etc/passwd",
        "http://usuario:senha@site.example/",
    ],
)
def test_bloqueia_enderecos_internos_e_esquemas_perigosos(ambiente, url):
    chamadas = []
    coletor.registrar_backend("http", lambda u, **k: chamadas.append(u) or {})
    resultado = coletor.buscar_pagina(url)
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo in {"ssrf", "url_invalida"}
    assert chamadas == []


def test_redirecionamento_para_ip_interno_e_bloqueado(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
        )

    _instalar(handler)
    resultado = coletor.buscar_pagina("https://site.example/pagina")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "ssrf"
    assert "169.254.169.254" not in hosts


def test_backend_tinyfish_nao_pode_terminar_em_ip_interno(ambiente, monkeypatch):
    monkeypatch.setenv("TINYFISH_API_KEY", "chave-de-teste")
    _dns_publico(monkeypatch)

    def fake(url, *, timeout, max_bytes):
        if url.endswith("/robots.txt"):
            return {"status": 404, "headers": {}, "corpo": b"", "final_url": url}
        return {
            "status": 200,
            "headers": {"content-type": "text/html"},
            "corpo": _html("conteúdo"),
            "final_url": "http://169.254.169.254/",
        }

    coletor.registrar_backend("tinyfish", fake)
    resultado = coletor.buscar_pagina(
        "https://site.example/forum/1", backend="tinyfish"
    )
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "redirecionamento_interno"
    assert resultado.texto == ""


def test_recusa_midia_sem_baixar_conteudo(ambiente, monkeypatch):
    _dns_publico(monkeypatch)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8\xff" * 10
        )

    _instalar(handler)
    resultado = coletor.buscar_pagina("https://site.example/foto.jpg")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "tipo_conteudo"
    assert resultado.texto == ""
    assert resultado.hash_conteudo == ""


def test_respeita_o_tamanho_maximo(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_max_bytes", "1024")
    _instalar(_pagina_simples("x" * 4000))
    resultado = coletor.buscar_pagina("https://site.example/grande")
    assert resultado.estado == "erro"
    assert resultado.motivo_codigo == "tamanho"


def test_timeout_vira_erro_sem_texto(ambiente, monkeypatch):
    _dns_publico(monkeypatch)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ReadTimeout("demorou", request=request)

    _instalar(handler)
    resultado = coletor.buscar_pagina("https://site.example/lento")
    assert resultado.estado == "erro"
    assert resultado.motivo_codigo == "tempo"
    assert resultado.texto == ""


def test_robots_txt_proibido_impede_a_leitura(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    pedidos = []

    def handler(request):
        pedidos.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                content=b"User-agent: *\nDisallow: /\n",
            )
        raise AssertionError("a página não deveria ser lida")

    _instalar(handler)
    resultado = coletor.buscar_pagina("https://site.example/pagina")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "robots"
    assert pedidos == ["/robots.txt"]


def test_robots_txt_restrito_bloqueia(ambiente, monkeypatch):
    _dns_publico(monkeypatch)

    def handler(request):
        return httpx.Response(403)

    _instalar(handler)
    resultado = coletor.buscar_pagina("https://site.example/pagina")
    assert resultado.motivo_codigo == "robots"
    assert "restrito" in resultado.motivo


def test_login_e_captcha_viram_bloqueada(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    _instalar(_pagina_simples("Faça login para continuar", "Entrar"))
    resultado = coletor.buscar_pagina("https://site.example/privado")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "login"

    _instalar(_pagina_simples("Just a moment... cf-challenge", "Aguarde"))
    resultado = coletor.buscar_pagina("https://site.example/desafio")
    assert resultado.estado == "bloqueada"
    assert resultado.motivo_codigo == "captcha"


def test_limite_por_dominio(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_intervalo", "60")
    paginas = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        paginas.append(request.url.path)
        return httpx.Response(
            200, headers={"content-type": "text/html"}, content=_html("ok")
        )

    _instalar(handler)
    assert coletor.buscar_pagina("https://site.example/1").estado == "ok"
    segundo = coletor.buscar_pagina("https://site.example/2")
    assert segundo.estado == "bloqueada"
    assert segundo.motivo_codigo == "limite"
    assert paginas == ["/1"]


def test_disjuntor_pausa_o_dominio_apos_falhas(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    paginas = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        paginas.append(request.url.path)
        raise httpx.ConnectError("sem rede", request=request)

    _instalar(handler)
    for indice in range(3):
        resultado = coletor.buscar_pagina(f"https://site.example/{indice}")
        assert resultado.estado == "erro"
    quarto = coletor.buscar_pagina("https://site.example/4")
    assert quarto.estado == "bloqueada"
    assert quarto.motivo_codigo == "disjuntor"
    assert len(paginas) == 3


def test_auditoria_nao_guarda_conteudo(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    _instalar(_pagina_simples("12 respostas e 34 visualizações", "Tópico secreto"))
    resultado = coletor.buscar_pagina("https://site.example/topico")
    assert resultado.estado == "ok"
    assert len(resultado.hash_conteudo) == 64

    log = db.listar_coleta_log(1)[0]
    assert log["dominio"] == "site.example"
    assert log["estado"] == "ok"
    assert log["gatilho"] == "manual"
    assert "12 respostas" not in str(log)
    assert "Tópico secreto" not in str(log)
    assert log["hash_conteudo"] == resultado.hash_conteudo


def test_conteudo_suspeito_e_bloqueado_e_avisa_o_operador(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    admin = db.criar_usuario(
        "admin_coletor", "admin_coletor@example.com", autenticacao.hash_senha("senha-de-teste-123")
    )
    db.confirmar_email(admin)
    db.atualizar_perfil_usuario(admin, "admin")
    _instalar(_pagina_simples("conteúdo com menor de idade", "Alerta"))

    resultado = coletor.buscar_pagina("https://site.example/alerta")

    assert resultado.estado == "bloqueado_seguranca"
    assert resultado.texto == ""
    assert resultado.titulo == ""
    assert resultado.url == ""
    log = db.listar_coleta_log(1)[0]
    assert log["url"] == ""
    assert log["estado"] == "bloqueado_seguranca"
    assert "menores" in log["motivo_bloqueio"]
    avisos = db.listar_notificacoes_operador(admin)
    assert any("menores" in (aviso.get("mensagem") or "") for aviso in avisos)


def test_coletor_desligado_nao_chama_backend(ambiente):
    db.salvar_configuracao("coletor_ativo", "0")
    chamadas = []
    coletor.registrar_backend("http", lambda u, **k: chamadas.append(u) or {})
    resultado = coletor.buscar_pagina("https://site.example/")
    assert resultado.estado == "desativado"
    assert chamadas == []


def test_teto_por_execucao(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.salvar_configuracao("coletor_max_por_execucao", "1")
    _instalar(_pagina_simples("ok"))
    coletor.iniciar_execucao()
    try:
        assert coletor.buscar_pagina("https://site.example/1").estado == "ok"
        segundo = coletor.buscar_pagina("https://outro.example/2")
        assert segundo.estado == "bloqueada"
        assert segundo.motivo_codigo == "limite_execucao"
    finally:
        coletor.finalizar_execucao()


def test_forum_usa_tinyfish_no_modo_automatico(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    monkeypatch.setenv("TINYFISH_API_KEY", "chave-de-teste")
    db.salvar_configuracao("coletor_backend", "auto")
    db.semear_dominios(
        [{"dominio": "forum.example", "tipo": "forum", "status": "aprovado"}]
    )
    usados = []

    def fake(url, *, timeout, max_bytes):
        usados.append(url)
        if url.endswith("/robots.txt"):
            return {"status": 404, "headers": {}, "corpo": b"", "final_url": url}
        return {
            "status": 200,
            "headers": {"content-type": "text/html"},
            "corpo": _html("12 respostas"),
            "final_url": url,
        }

    coletor.registrar_backend("tinyfish", fake)
    resultado = coletor.buscar_pagina("https://forum.example/topico/1")
    assert resultado.estado == "ok"
    assert resultado.backend == "tinyfish"
    assert any(url.startswith("https://forum.example/") for url in usados)


def test_tinyfish_fetch_envia_url_e_nao_pede_midia(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    monkeypatch.setenv("TINYFISH_API_KEY", "chave-de-teste")
    chamadas = []

    def post(url, **kwargs):
        chamadas.append(kwargs)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://site.example/topico",
                        "final_url": "https://site.example/topico",
                        "title": "Tópico",
                        "text": _html("12 respostas", "Tópico").decode("utf-8"),
                    }
                ],
                "errors": [],
            },
        )

    monkeypatch.setattr(coletor.httpx, "post", post)
    resultado = coletor.buscar_pagina(
        "https://site.example/topico", backend="tinyfish"
    )
    assert resultado.estado == "ok"
    corpo = chamadas[-1]["json"]
    assert corpo["urls"] == ["https://site.example/topico"]
    assert corpo["format"] == "html"
    assert corpo["image_links"] is False
    assert corpo["links"] is False
    assert chamadas[-1]["headers"]["X-API-Key"] == "chave-de-teste"


def test_verificar_dominio_detecta_redirecionamento(ambiente, monkeypatch):
    _dns_publico(monkeypatch)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "site.example":
            return httpx.Response(
                302, headers={"location": "https://outro.example/"}
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=_html("novo endereço", "Novo"),
        )

    _instalar(handler)
    resultado = coletor.verificar_dominio("site.example")
    assert resultado["estado"] == "ok"
    assert resultado["ativo"] == "sim"
    assert resultado["redireciona_para"] == "outro.example"
    assert resultado["titulo"] == "Novo"


def test_verificar_agora_atualiza_o_dominio_e_sugere_o_destino(ambiente, monkeypatch):
    _dns_publico(monkeypatch)
    db.semear_dominios(
        [{"dominio": "site.example", "status": "aprovado", "tipo": "site_vazamento"}]
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "site.example":
            return httpx.Response(
                302, headers={"location": "https://outro.example/"}
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=_html("novo endereço", "Novo"),
        )

    _instalar(handler)
    resultado = dominios_admin.verificar("site.example")
    assert resultado["estado"] == "ok"
    atualizado = db.obter_dominio_suspeito("site.example")
    assert atualizado["ativo"] == "sim"
    assert atualizado["redireciona_para"] == "outro.example"
    assert atualizado["verificado_em"]
    sugestao = db.obter_dominio_suspeito("outro.example")
    assert sugestao is not None
    assert sugestao["status"] == "sugerido"


def test_configuracao_do_coletor(ambiente):
    coletor.salvar_configuracao(
        ativo_ligado=True,
        backend="tinyfish",
        dominios_nunca_texto="a.example\nhttps://www.b.example/x",
        max_por_execucao=7,
        intervalo=9,
    )
    config = coletor.configuracao()
    assert config["ativo"] is True
    assert config["backend"] == "tinyfish"
    assert config["dominios_nunca"].splitlines() == ["a.example", "b.example"]
    assert config["max_por_execucao"] == 7
    assert config["intervalo"] == 9

    with pytest.raises(ValueError):
        coletor.salvar_configuracao(
            ativo_ligado=True,
            backend="inventado",
            dominios_nunca_texto="",
            max_por_execucao=7,
            intervalo=9,
        )
