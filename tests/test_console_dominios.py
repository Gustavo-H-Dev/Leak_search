"""Telas do operador: domínios de foco e links persistentes (K1/K3)."""

import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-console-dominios"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado"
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
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "console.db"),
        patch.dict(
            os.environ,
            {
                "SERPAPI_API_KEY": "",
                "TINYFISH_API_KEY": "",
                "REDIS_URL": "",
                "COMPARACAO_IMAGEM_ATIVA": "false",
            },
        ),
    ):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_console",
            "admin_console@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Admin",
        )
        cliente_id = db.criar_usuario(
            "cliente_console",
            "cliente_console@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Cliente",
        )
        db.confirmar_email(admin)
        db.confirmar_email(cliente_id)
        db.atualizar_perfil_usuario(admin, "admin")
        with TestClient(app) as cliente:
            _entrar(cliente, "admin_console")
            yield SimpleNamespace(cliente=cliente, admin=admin, cliente_id=cliente_id)


def test_admin_acessa_o_console_de_dominios(ambiente):
    resposta = ambiente.cliente.get("/admin/dominios")
    assert resposta.status_code == 200
    assert "Domínios" in resposta.text
    assert "Cadastrar em massa" in resposta.text
    assert "Coletor seguro (K0)" in resposta.text

    # O cadastro de um dominio traz os dados e as acoes (grid -> item).
    detalhe = ambiente.cliente.get("/admin/dominios/bunkr.cr")
    assert detalhe.status_code == 200
    assert "Verificar agora" in detalhe.text


def test_admin_liga_o_coletor_seguro(ambiente):
    token = _csrf(ambiente.cliente.get("/admin/dominios").text)
    resposta = ambiente.cliente.post(
        "/admin/coletor",
        data={
            "csrf_token": token,
            "ativo": "sim",
            "backend": "http",
            "dominios_nunca": "nunca.example",
            "max_por_execucao": "10",
            "intervalo": "30",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.obter_configuracao("coletor_ativo") == "1"
    assert db.obter_configuracao("coletor_backend") == "http"
    assert db.obter_configuracao("coletor_dominios_nunca") == "nunca.example"
    pagina = ambiente.cliente.get("/admin/dominios")
    assert "Coletor seguro (K0)" in pagina.text
    assert "Ligado" in pagina.text


def test_admin_importa_lista_pelo_console(ambiente):
    token = _csrf(ambiente.cliente.get("/admin/dominios").text)
    resposta = ambiente.cliente.post(
        "/admin/dominios/importar",
        data={"csrf_token": token, "lista": "console-teste.example\n sem-ponto\n"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.obter_dominio_suspeito("console-teste.example") is not None


def test_admin_ve_links_persistentes(ambiente):
    resposta = ambiente.cliente.get("/admin/links-persistentes")
    assert resposta.status_code == 200
    assert "Links persistentes" in resposta.text


def test_criadora_nao_acessa_os_consoles(ambiente):
    with TestClient(app) as cliente:
        _entrar(cliente, "cliente_console")
        assert cliente.get("/admin/dominios").status_code == 403
        assert cliente.get("/admin/links-persistentes").status_code == 403
