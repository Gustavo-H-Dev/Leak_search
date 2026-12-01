"""Navegação da criadora na J2: menu, Minha conta e Acompanhar."""

import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-navegacao"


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
def criadora(tmp_path):
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "navegacao.db"),
        patch.dict(os.environ, {"SERPAPI_API_KEY": "", "TINYFISH_API_KEY": ""}),
    ):
        db.iniciar_banco()
        user_id = db.criar_usuario(
            "criadora_nav",
            "criadora_nav@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        db.confirmar_email(user_id)
        with TestClient(app) as cliente:
            _entrar(cliente, "criadora_nav")
            yield SimpleNamespace(cliente=cliente, id=user_id)


def test_menu_da_criadora_tem_quatro_itens(criadora):
    pagina = criadora.cliente.get("/")
    assert pagina.status_code == 200
    barra = pagina.text.split('data-nav="inferior"', 1)[1].split("</nav>", 1)[0]
    for destino in ('href="/"', 'href="/revisao"', 'href="/acompanhar"', 'href="/conta"'):
        assert destino in barra, destino
    assert barra.count("data-nav-inferior-item") == 4
    assert 'href="/busca-web"' not in barra
    assert 'href="/precisa-de-voce"' not in barra


def test_minha_conta_abre_em_perfis(criadora):
    pagina = criadora.cliente.get("/conta")
    assert pagina.status_code == 200
    assert "Perfis monitorados" in pagina.text
    assert 'aria-current="page"' in pagina.text


@pytest.mark.parametrize(
    "secao, trecho",
    [
        ("perfis", "Perfis monitorados"),
        ("autorizacao", "Criar autorização"),
        ("aparencia", "Aparência"),
        ("dados", "Excluir conta"),
    ],
)
def test_minha_conta_mostra_a_secao_pedida(criadora, secao, trecho):
    pagina = criadora.cliente.get(f"/conta?secao={secao}")
    assert pagina.status_code == 200
    assert trecho in pagina.text


def test_rotas_antigas_redirecionam_para_a_conta(criadora):
    for caminho, destino in (
        ("/configuracoes/perfis", "/conta?secao=perfis"),
        ("/autorizacao", "/conta?secao=autorizacao"),
        ("/configuracoes/conta", "/conta?secao=dados"),
    ):
        resposta = criadora.cliente.get(caminho, follow_redirects=False)
        assert resposta.status_code == 303, caminho
        assert resposta.headers["location"] == destino, caminho


def test_redirecionamento_preserva_mensagem(criadora):
    resposta = criadora.cliente.get(
        "/configuracoes/perfis?mensagem=Salvo", follow_redirects=False
    )
    assert resposta.status_code == 303
    assert "mensagem=Salvo" in resposta.headers["location"]


def test_revisao_da_criadora_nao_mostra_nota_provedor_nem_confianca(criadora):
    pagina = criadora.cliente.get("/revisao")
    assert pagina.status_code == 200
    for termo in ("Nota mínima", "filtro-provedor", "Confiança"):
        assert termo not in pagina.text, termo


def test_perfil_busca_nao_tem_mais_upload_de_fotos(criadora):
    pagina = criadora.cliente.get("/perfil-busca")
    assert pagina.status_code == 200
    assert "Fotos para suas buscas" not in pagina.text
    assert "Salvar foto" not in pagina.text
    assert "busca visual" not in pagina.text.lower()


def test_upload_de_foto_foi_removido(criadora):
    token = _csrf(criadora.cliente.get("/perfil-busca").text)
    resposta = criadora.cliente.post(
        "/perfil-busca/fotos",
        data={"csrf_token": token},
        files={"arquivo": ("foto.jpg", b"x", "image/jpeg")},
        follow_redirects=False,
    )
    assert resposta.status_code == 404


def test_aviso_tecnico_de_smtp_nao_aparece_para_a_criadora(criadora):
    pagina = criadora.cliente.get("/conta?secao=perfis")
    assert pagina.status_code == 200
    assert "SMTP_HOST" not in pagina.text
    assert "Avisos por e-mail: em breve" in pagina.text


def test_acompanhar_e_somente_leitura(criadora):
    pagina = criadora.cliente.get("/acompanhar")
    assert pagina.status_code == 200
    assert "Pedidos de retirada" in pagina.text
    assert "O que já aconteceu" in pagina.text
    assert "Tarefas de hoje" not in pagina.text
    assert "o texto é copiado por você" not in pagina.text
