"""Design system: layout base, componentes, telas de acesso e vitrine de dev.

Cobre o que a Fase 0 promete sem tocar em regra de negocio: assets servidos,
navegacao por papel, login/cadastro com os mesmos campos e a vitrine restrita
ao ambiente de desenvolvimento.
"""

import re
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db, main
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-design"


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
    with patch.object(db, "CAMINHO_DB", tmp_path / "design.db"):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_design",
            "admin_design@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="ana",
        )
        cliente = db.criar_usuario(
            "cliente_design",
            "cliente_design@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        db.confirmar_email(admin)
        db.confirmar_email(cliente)
        db.atualizar_perfil_usuario(admin, "admin")
        yield {"admin": admin, "cliente": cliente}


def _barra_inferior(html: str) -> str:
    return html.split('data-nav="inferior"', 1)[1].split("</nav>", 1)[0]


def _itens_da_barra_inferior(html: str) -> list[str]:
    return re.findall(r"data-nav-inferior-item", _barra_inferior(html))


def _barra_superior(html: str) -> str:
    return html.split("<header", 1)[1].split("</header>", 1)[0]


def test_css_e_js_do_design_system_carregam_para_visitante():
    visitante = TestClient(app)
    for caminho, tipo in (
        ("/static/css/app.css", "text/css"),
        ("/static/css/legado.css", "text/css"),
        ("/static/js/ui.js", "javascript"),
    ):
        resposta = visitante.get(caminho)
        assert resposta.status_code == 200, caminho
        assert tipo in resposta.headers["content-type"], caminho
        assert resposta.text.strip(), caminho


def test_login_usa_componentes_do_design_system_sem_mudar_os_campos():
    pagina = TestClient(app).get("/login")
    assert pagina.status_code == 200
    assert "ds-input" in pagina.text
    assert "ds-btn" in pagina.text
    # O formulario continua o mesmo: campos, action e CSRF.
    assert 'action="/login"' in pagina.text
    assert 'name="username"' in pagina.text
    assert 'name="senha"' in pagina.text
    assert 'name="csrf_token"' in pagina.text
    # A navegacao antiga (hamburguer) nao existe mais.
    assert "menu-toggle" not in pagina.text


def test_cadastro_nao_pede_o_instagram_antes_do_onboarding():
    pagina = TestClient(app).get("/cadastro")
    assert pagina.status_code == 200
    for marcador in (
        'id="form-cadastro"',
        'id="register-username"',
        'id="register-email"',
        'id="register-password"',
        'id="btn-cadastrar"',
        'id="mostrar-senha"',
    ):
        assert marcador in pagina.text, marcador
    # Nome, @ e confirmacao saem do cadastro: ficam no onboarding.
    for removido in (
        'id="register-public-name"',
        'id="register-confirm"',
        'name="nome_publico"',
        'name="confirmar_senha"',
        'id="register-handle"',
        'name="arroba"',
        'id="instagram-arroba"',
        'id="btn-verificar-instagram"',
        'id="modal-instagram"',
        'id="csrf-token-instagram"',
    ):
        assert removido not in pagina.text, removido
    assert "Verificar Instagram" not in pagina.text


def test_barra_inferior_segue_o_fluxo_do_onboarding(ambiente):
    admin = TestClient(app)
    _entrar(admin, "admin_design")
    pagina = admin.get("/")
    assert pagina.status_code == 200
    # Fluxo do usuario: dados do onboarding, revisao, remocoes e configuracoes.
    assert len(_itens_da_barra_inferior(pagina.text)) == 4
    assert 'data-nav="inferior"' in pagina.text
    barra = _barra_inferior(pagina.text)
    destinos = [
        'href="/configuracoes/perfis"',
        'href="/revisao"',
        'href="/remocao"',
        'href="/perfil-busca"',
    ]
    posicoes = [barra.index(destino) for destino in destinos]
    assert posicoes == sorted(posicoes), posicoes
    # O painel (landing) saiu da navegacao.
    assert 'href="/"' not in barra
    # Conta e administracao ficam no topo do celular, fora da barra inferior.
    topo = _barra_superior(pagina.text)
    assert "Mais" in topo and "Admin" in topo
    for destino in (
        'href="/busca-web"',
        'href="/configuracoes/conta"',
        'href="/execucoes"',
        'href="/admin"',
        'href="/usuarios"',
        'href="/limites"',
    ):
        assert destino in topo, destino
        assert destino not in barra, destino
    # As telas do fluxo marcam o item da barra como pagina atual.
    for caminho in ("/revisao", "/configuracoes/perfis"):
        tela = admin.get(caminho)
        assert tela.status_code == 200, caminho
        assert 'aria-current="page"' in _barra_inferior(tela.text), caminho


def test_cliente_nao_ve_historico_de_execucoes(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "cliente_design")
    pagina = cliente.get("/")
    assert pagina.status_code == 200
    # Menu da criadora: quatro itens, sem busca na web e sem telas do operador.
    assert len(_itens_da_barra_inferior(pagina.text)) == 4
    barra = _barra_inferior(pagina.text)
    for destino in ('href="/"', 'href="/revisao"', 'href="/acompanhar"', 'href="/conta"'):
        assert destino in barra, destino
    topo = _barra_superior(pagina.text)
    assert "Mais" in topo
    assert 'href="/busca-web"' not in topo
    assert "Admin" not in topo
    assert "/execucoes" not in pagina.text
    assert "/usuarios" not in pagina.text
    assert "/limites" not in pagina.text


def test_vitrine_de_componentes_so_existe_em_desenvolvimento(ambiente):
    admin = TestClient(app)
    _entrar(admin, "admin_design")
    with patch.object(main, "COMPONENTES_DEV_ATIVO", False):
        assert admin.get("/dev/componentes").status_code == 404
    with patch.object(main, "COMPONENTES_DEV_ATIVO", True):
        pagina = admin.get("/dev/componentes")
    assert pagina.status_code == 200
    for componente in (
        "ds-btn--perigo",
        "ds-badge--alerta",
        "ds-tabela",
        "ds-estado-vazio",
        "ds-skeleton",
        "ds-toast",
        "data-abrir-modal",
        'data-rotulo="Modelo"',
    ):
        assert componente in pagina.text, componente


def test_vitrine_de_componentes_exige_admin(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "cliente_design")
    with patch.object(main, "COMPONENTES_DEV_ATIVO", True):
        assert cliente.get("/dev/componentes").status_code == 403


def test_novo_usuario_do_admin_nao_pede_instagram_antes_do_onboarding(ambiente):
    admin = TestClient(app)
    _entrar(admin, "admin_design")
    pagina = admin.get("/usuarios/novo")
    assert pagina.status_code == 200
    for marcador in (
        'id="form-usuario"',
        'name="username"',
        'name="email"',
        'name="nome_publico"',
        'name="senha"',
        'name="confirmar_senha"',
    ):
        assert marcador in pagina.text, marcador
    # O @ e os demais perfis sao pedidos no onboarding, nao no cadastro.
    for removido in (
        'name="arroba"',
        'id="instagram-verificacao"',
        'id="instagram-arroba"',
        'id="btn-verificar-instagram"',
        'id="modal-instagram"',
        'id="csrf-token-instagram"',
    ):
        assert removido not in pagina.text, removido
    assert "Verificar Instagram" not in pagina.text
