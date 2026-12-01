"""Tema claro/escuro/automatico: atributo no HTML, cookie e preferencia salva.

Cobre o aceite da fase T: o tema chega pronto na primeira resposta (sem
piscada), a escolha vale antes do login (cookie) e depois dele (banco), o
alternador tem os tres rotulos e o escuro continua sendo a identidade antiga.
"""

import re
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-tema"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _entrar(cliente: TestClient, usuario: str) -> None:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": usuario, "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text


@pytest.fixture()
def ambiente(tmp_path):
    with patch.object(db, "CAMINHO_DB", tmp_path / "tema.db"):
        db.iniciar_banco()
        usuario = db.criar_usuario(
            "ana_tema",
            "ana_tema@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="ana",
        )
        db.confirmar_email(usuario)
        yield {"usuario": usuario}


def test_tema_padrao_e_claro_para_quem_nunca_escolheu():
    pagina = TestClient(app).get("/login")
    assert pagina.status_code == 200
    assert 'data-tema="claro"' in pagina.text
    # A barra do navegador combina com o fundo do tema.
    assert 'name="theme-color" content="#fbf8f5"' in pagina.text
    # Fora do "auto" nao ha meta por preferencia do sistema.
    assert "prefers-color-scheme" not in pagina.text


def test_cookie_aplica_tema_antes_de_autenticar():
    visitante = TestClient(app)
    visitante.cookies.set("tema", "escuro")
    pagina = visitante.get("/cadastro")
    assert 'data-tema="escuro"' in pagina.text
    assert 'name="theme-color" content="#111014"' in pagina.text


def test_automatico_traz_meta_para_os_dois_esquemas():
    visitante = TestClient(app)
    visitante.cookies.set("tema", "auto")
    html = visitante.get("/login").text
    assert 'data-tema="auto"' in html
    assert 'content="#fbf8f5" media="(prefers-color-scheme: light)"' in html
    assert 'content="#111014" media="(prefers-color-scheme: dark)"' in html


def test_cookie_com_valor_invalido_cai_no_padrao():
    visitante = TestClient(app)
    visitante.cookies.set("tema", "roxo")
    assert 'data-tema="claro"' in visitante.get("/login").text


def test_alternador_tem_tres_opcoes_com_rotulo_e_cabecalho():
    html = TestClient(app).get("/login").text
    assert 'role="group"' in html and 'aria-label="Tema da interface"' in html
    for valor, rotulo in (("claro", "Claro"), ("escuro", "Escuro"), ("auto", "Automático")):
        assert f'value="{valor}"' in html, valor
        assert rotulo in html, rotulo
    # Rodeio de radios acessiveis: cada opcao tem label com "for".
    for sufixo in ("claro", "escuro", "auto"):
        assert f'for="tema-publico-{sufixo}"' in html, sufixo


def test_trocar_tema_grava_cookie_e_preferencia_da_conta(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "ana_tema")
    token = _csrf(cliente.get("/configuracoes/conta").text)
    resposta = cliente.post(
        "/tema",
        data={
            "csrf_token": token,
            "tema": "escuro",
            "proximo": "/configuracoes/conta",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert cliente.cookies.get("tema") == "escuro"
    assert db.obter_usuario_por_id(ambiente["usuario"])["tema"] == "escuro"
    # A proxima pagina ja nasce no escuro, sem JavaScript.
    assert 'data-tema="escuro"' in cliente.get("/configuracoes/conta").text


def test_login_sincroniza_cookie_com_a_escolha_da_conta(ambiente):
    db.definir_tema_usuario(ambiente["usuario"], "escuro")
    cliente = TestClient(app)
    cliente.cookies.set("tema", "claro")
    _entrar(cliente, "ana_tema")
    # O cookie anonimo e substituido pelo valor salvo na conta.
    valores = [item.value for item in cliente.cookies.jar if item.name == "tema"]
    assert valores and valores[-1] == "escuro", valores
    assert 'data-tema="escuro"' in cliente.get("/").text


def test_tema_invalido_e_recusado(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "ana_tema")
    token = _csrf(cliente.get("/").text)
    resposta = cliente.post(
        "/tema",
        data={"csrf_token": token, "tema": "roxo", "proximo": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 400
    assert db.obter_usuario_por_id(ambiente["usuario"])["tema"] == "claro"


def test_configuracoes_tem_aparencia_com_o_alternador(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "ana_tema")
    html = cliente.get("/configuracoes/conta").text
    assert "Aparência" in html
    assert "Automático" in html
    for sufixo in ("claro", "escuro", "auto"):
        assert f'id="tema-conta-{sufixo}"' in html, sufixo


def test_coluna_tema_existe_e_nasce_claro(ambiente):
    usuario = db.obter_usuario_por_id(ambiente["usuario"])
    assert usuario["tema"] == "claro"
    db.definir_tema_usuario(ambiente["usuario"], "auto")
    assert db.obter_usuario_por_id(ambiente["usuario"])["tema"] == "auto"
    with pytest.raises(ValueError):
        db.definir_tema_usuario(ambiente["usuario"], "roxo")


def test_escuro_mantem_os_valores_da_identidade_antiga():
    from scripts.contraste import paletas

    temas = paletas()
    escuro = temas["escuro"]
    # Valores que existiam antes da fase de tema.
    assert escuro["bg"] == "#111014"
    assert escuro["surface"] == "#19171d"
    assert escuro["surface-2"] == "#201d24"
    assert escuro["text"] == "#f5f0f5"
    assert escuro["primary"] == "#f078ad"
    assert escuro["border"] == "#302b34"


def test_claro_usa_a_identidade_nova():
    from scripts.contraste import paletas

    claro = paletas()["claro"]
    assert claro["bg"] == "#fbf8f5"
    assert claro["surface"] == "#ffffff"
    assert claro["surface-2"] == "#fce8ef"
    assert claro["text"] == "#1e2a47"
    assert claro["text-muted"] == "#5b6478"
    assert claro["primary"] == "#c2255c"
    assert claro["primary-contrast"] == "#ffffff"
    assert claro["focus-ring"] == "#1e2a47"


def test_contraste_passa_nos_dois_temas():
    from scripts import contraste

    assert contraste.main([]) == 0


def test_warning_rgb_acompanha_o_tom_do_aviso():
    from scripts.contraste import paletas

    # O aviso escureceu para passar no contraste; o rgb() com alfa segue o tom.
    claro = paletas()["claro"]
    assert claro["warning"] == "#9a6208"
    assert claro["warning-rgb"] == "154 98 8"


def test_impressao_sai_no_claro_mesmo_com_tema_escuro():
    css = Path("app/static/css/tema.css").read_text(encoding="utf-8")
    tela = css.index("@media screen {")
    impressao = css.index("@media print {")
    # Os dois temas escuros (escuro e automatico) so existem na tela...
    assert tela < css.index('[data-tema="escuro"] {') < impressao
    assert tela < css.index('[data-tema="auto"]', tela) < impressao
    # ...entao no papel a pagina herda o claro de :root e fixa o esquema.
    papel = css[impressao:]
    assert "color-scheme: light;" in papel
    assert "background: var(--bg);" in papel
    assert "color: var(--text);" in papel


def test_marca_em_arquivo_nas_duas_versoes():
    from app.core import paleta

    pasta = Path("app/static/img")
    for nome in ("escudo-claro.svg", "escudo-escuro.svg", "favicon.svg"):
        assert (pasta / nome).exists(), nome
    # Os arquivos sao gerados dos tokens, nao pintados a mao.
    assert paleta.cor("claro", "primary") in (pasta / "escudo-claro.svg").read_text()
    assert paleta.cor("escuro", "primary") in (pasta / "escudo-escuro.svg").read_text()
    assert "prefers-color-scheme: dark" in (pasta / "favicon.svg").read_text()


def test_favicon_acompanha_o_tema():
    cliente = TestClient(app)
    assert 'href="/static/img/escudo-claro.svg"' in cliente.get("/login").text
    cliente.cookies.set("tema", "escuro")
    assert 'href="/static/img/escudo-escuro.svg"' in cliente.get("/login").text
    cliente.cookies.set("tema", "auto")
    assert 'href="/static/img/favicon.svg"' in cliente.get("/login").text


def test_email_sai_sempre_no_claro():
    from app.core import avisos, paleta

    assunto, texto, html_email = avisos.montar_email_novos(
        {"public_name": "Ana", "username": "ana_tema"},
        2,
        [{"dominio": "exemplo.com", "title": "Um titulo"}],
    )
    assert assunto and texto and "exemplo.com" in texto
    assert '<meta name="color-scheme" content="light">' in html_email
    for token in ("surface", "text", "text-muted", "primary-soft"):
        assert paleta.cor("claro", token) in html_email, token
    # Nenhum tom do escuro e nenhum cinza escrito a mao.
    assert paleta.cor("escuro", "surface") not in html_email
    assert "#1a1a1a" not in html_email


def test_pdf_sai_sempre_no_claro():
    from app.core import paleta, pdf_simples

    dados = pdf_simples.gerar_pdf(
        paleta.bruto("claro", "text"), pdf_simples.subtitulo_padrao(), ["uma linha"]
    )
    assert dados.startswith(b"%PDF-1.4")
    vermelho, verde, azul = paleta.rgb("claro", "text")
    assert f"{vermelho / 255:.3f} {verde / 255:.3f} {azul / 255:.3f} rg".encode() in dados


def test_nome_do_produto_vem_da_configuracao(monkeypatch):
    monkeypatch.setenv("APP_NOME", "Guarda Exemplo")
    html = TestClient(app).get("/login").text
    assert 'aria-label="Guarda Exemplo, página inicial"' in html
    assert '<span class="hidden sm:inline">Guarda Exemplo</span>' in html
    # Sem a variavel o nome volta ao padrao; com ela, o padrao nao aparece.
    assert '<span class="hidden sm:inline">Monitoramento</span>' not in html
