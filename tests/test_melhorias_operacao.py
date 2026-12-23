"""Melhorias de operação: versão do esquema, funil, filtros e saldo do dia."""

import os
import re
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-melhorias"


def _csrf(html):
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF não encontrado"
    return achado.group(1)


def _entrar(cliente, usuario):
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
        patch.object(db, "CAMINHO_DB", tmp_path / "melhorias.db"),
        patch.dict(
            os.environ,
            {
                "SERPAPI_API_KEY": "",
                "TINYFISH_API_KEY": "",
                "REDIS_URL": "",
                "BUSCAS_POR_DIA_LIMITE": "4",
            },
        ),
    ):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_melhorias",
            "admin_melhorias@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="ana",
        )
        db.confirmar_email(admin)
        db.atualizar_perfil_usuario(admin, "admin")
        with TestClient(app) as cliente:
            _entrar(cliente, "admin_melhorias")
            yield cliente, admin


def test_versao_do_esquema_fica_registrada_e_o_boot_repete_sem_erro(ambiente):
    _, _ = ambiente
    assert db.versao_schema() == 1
    db.iniciar_banco()
    assert db.versao_schema() == 1
    with db.conexao() as conn:
        linhas = conn.execute("SELECT versao, descricao FROM schema_versao").fetchall()
    assert [(linha["versao"], linha["descricao"]) for linha in linhas] == [
        (1, "esquema inicial")
    ]


def test_funil_conta_encontrados_e_mostra_as_etapas(ambiente):
    cliente, admin = ambiente
    execucao_id = db.criar_busca_execucao(admin, "tinyfish", [])
    db.salvar_candidatos_busca(
        admin,
        execucao_id,
        [
            {
                "url_normalizada": "https://site-vazado.com/a",
                "dominio": "site-vazado.com",
                "titulo": "Ana vazado",
                "trecho": "trecho",
                "provedor": "tinyfish",
                "origem": "tinyfish",
                "nota": 90,
                "motivos": ["nome no título"],
                "classificacao": "provavel_vazamento",
                "chave_grupo": "",
                "tipo_fonte": "conteudo",
                "resposta_bruta": {},
            }
        ],
    )
    dados = db.contar_funil()
    assert dados["encontrados"] == 1
    assert dados["na_fila"] == 1

    pagina = cliente.get("/admin/funil")
    assert pagina.status_code == 200
    for texto in (
        "Resultados guardados",
        "Resultados revisados",
        "Confirmados como vazados",
        "Pedidos de remoção",
        "Pedidos enviados",
        "Links removidos",
    ):
        assert texto in pagina.text, texto


def test_filtros_da_revisao_ficam_recolhidos_com_contagem(ambiente):
    cliente, _ = ambiente
    recolhido = cliente.get("/revisao").text
    assert 'id="filtros-revisao">' in recolhido
    assert "Filtros (" not in recolhido.split('id="filtros-revisao"', 1)[1].split(
        "</summary>", 1
    )[0]

    com_filtro = cliente.get("/revisao?engine=serpapi").text
    assert "Filtros (1 ativo)" in com_filtro
    assert 'id="filtros-revisao" open' in com_filtro


def test_busca_mostra_saldo_do_dia_ao_lado_do_botao(ambiente):
    cliente, _ = ambiente
    pagina = cliente.get("/busca-web").text
    assert 'id="busca-saldo"' in pagina
    assert "Restam <strong>4</strong> de 4 busca(s) hoje." in pagina


def test_menu_admin_agrupado_e_versao_do_banco(ambiente):
    cliente, _ = ambiente
    pagina = cliente.get("/admin").text
    assert "versão 1" in pagina
    assert 'href="/admin/funil"' in pagina
    for grupo in ("Busca", "Operação", "Contas"):
        assert f">{grupo}</p>" in pagina
