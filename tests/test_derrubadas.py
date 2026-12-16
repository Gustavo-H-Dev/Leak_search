"""Fila de derrubada: tela, regras de limite e ações."""

import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-derrubadas"
URL_A = "https://site-exemplo.example/a/1"
URL_B = "https://site-exemplo.example/a/2"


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
    with patch.object(db, "CAMINHO_DB", tmp_path / "derrubadas.db"):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_derrubadas",
            "admin_derrubadas@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Admin",
        )
        criadora = db.criar_usuario(
            "criadora_derrubadas",
            "criadora_derrubadas@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        outra = db.criar_usuario(
            "outra_derrubadas",
            "outra_derrubadas@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        cliente = db.criar_usuario(
            "cliente_derrubadas",
            "cliente_derrubadas@example.com",
            autenticacao.hash_senha(SENHA),
        )
        for usuario in (admin, criadora, outra, cliente):
            db.confirmar_email(usuario)
        db.atualizar_perfil_usuario(admin, "admin")
        perfil_id = db.adicionar_perfil_monitorado(criadora, "instagram", "anaanax")
        perfil_outra = db.adicionar_perfil_monitorado(outra, "instagram", "bia")
        yield {
            "admin": admin,
            "criadora": criadora,
            "outra": outra,
            "cliente": cliente,
            "perfil_id": perfil_id,
            "perfil_outra": perfil_outra,
        }


def _criar_leak(user_id: int, url: str) -> int:
    db.adicionar_site_vazado(
        user_id,
        user_id,
        url,
        f"Titulo {url}",
        "site-exemplo.example",
        "trecho",
        "",
        "tinyfish",
        {},
    )
    return db.obter_leak(user_id, url)["id"]


def _liberar_remocao(user_id: int, perfil_id: int, escopos=("avisos_site",), fim="") -> int:
    db.atualizar_plano_usuario(user_id, "pro")
    return db.criar_autorizacao(
        user_id,
        list(escopos),
        [perfil_id],
        {},
        status="ativa",
        fim=fim,
    )


def _admin_entra():
    admin = TestClient(app)
    _entrar(admin, "admin_derrubadas")
    return admin


def test_tela_exige_admin_e_mostra_mais_antigo_primeiro(ambiente):
    primeiro = _criar_leak(ambiente["criadora"], URL_A)
    segundo = _criar_leak(ambiente["criadora"], URL_B)

    visitante = TestClient(app)
    resposta = visitante.get("/admin/derrubadas", follow_redirects=False)
    assert resposta.status_code == 303
    assert resposta.headers["location"].startswith("/login")

    cliente = TestClient(app)
    _entrar(cliente, "cliente_derrubadas")
    assert cliente.get("/admin/derrubadas").status_code == 403

    admin = _admin_entra()
    pagina = admin.get("/admin/derrubadas")
    assert pagina.status_code == 200
    assert "Fila de derrubada" in pagina.text
    assert "Plano sem remoção" in pagina.text
    assert pagina.text.find(URL_A) < pagina.text.find(URL_B)
    assert f'id="item-{primeiro}"' in pagina.text
    assert f'id="item-{segundo}"' in pagina.text


def test_plano_sem_remocao_bloqueia_item_e_acao_no_backend(ambiente):
    _liberar_remocao(
        ambiente["criadora"],
        ambiente["perfil_id"],
    )
    db.atualizar_plano_usuario(ambiente["criadora"], "gratis")
    item_id = _criar_leak(ambiente["criadora"], URL_A)
    admin = _admin_entra()

    pagina = admin.get("/admin/derrubadas").text
    assert "Plano sem remoção" in pagina
    assert "Bloqueado" in pagina

    token = _csrf(pagina)
    resposta = admin.post(
        f"/admin/derrubadas/{item_id}/status",
        data={
            "csrf_token": token,
            "status": "em_andamento",
            "canal": "email",
            "nota": "tentativa",
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert "Plano sem remoção" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"
    assert db.listar_eventos_derrubada(item_id) == []

    resposta = admin.post(
        "/admin/derrubadas/lote",
        data={"csrf_token": token, "item_ids": [item_id], "canal": "email"},
        follow_redirects=True,
    )
    assert "Plano sem remoção" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"


def test_autorizacao_ausente_expirada_revogada_e_fora_do_escopo(ambiente):
    db.atualizar_plano_usuario(ambiente["criadora"], "pro")
    item_id = _criar_leak(ambiente["criadora"], URL_A)
    admin = _admin_entra()
    token = _csrf(admin.get("/admin/derrubadas").text)

    # Sem autorização.
    pagina = admin.get("/admin/derrubadas").text
    assert "Sem autorização" in pagina
    resposta = admin.post(
        f"/admin/derrubadas/{item_id}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert "Bloqueado: Sem autorização" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"

    # Autorização vencida.
    ontem = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
    db.criar_autorizacao(
        ambiente["criadora"],
        ["avisos_site"],
        [ambiente["perfil_id"]],
        {},
        status="ativa",
        fim=ontem,
    )
    pagina = admin.get("/admin/derrubadas").text
    assert "Autorização vencida" in pagina
    resposta = admin.post(
        f"/admin/derrubadas/{item_id}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert "Bloqueado: Autorização vencida" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"

    # Autorização revogada.
    db.criar_autorizacao(
        ambiente["criadora"],
        ["avisos_site"],
        [ambiente["perfil_id"]],
        {},
        status="revogada",
    )
    pagina = admin.get("/admin/derrubadas").text
    assert "Autorização revogada" in pagina
    resposta = admin.post(
        f"/admin/derrubadas/{item_id}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert "Bloqueado: Autorização revogada" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"

    # Autorização ativa, mas sem o escopo do item.
    db.criar_autorizacao(
        ambiente["criadora"],
        ["denuncias"],
        [ambiente["perfil_id"]],
        {},
        status="ativa",
    )
    pagina = admin.get("/admin/derrubadas").text
    assert "Autorização não cobre este tipo de ação" in pagina
    resposta = admin.post(
        f"/admin/derrubadas/{item_id}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert "Bloqueado: Autorização não cobre este tipo de ação" in resposta.text
    assert db.obter_item_derrubada(item_id)["derrubada_status"] == "pendente"


def test_cota_estourada_bloqueia_novo_item(ambiente):
    db.salvar_plano(
        "pro",
        "Pro",
        20,
        12,
        6,
        "Plano com cota de uma derrubada.",
        permite_remocao=1,
        limite_remocao=1,
    )
    _liberar_remocao(ambiente["criadora"], ambiente["perfil_id"])
    primeiro = _criar_leak(ambiente["criadora"], URL_A)
    segundo = _criar_leak(ambiente["criadora"], URL_B)
    admin = _admin_entra()
    token = _csrf(admin.get("/admin/derrubadas").text)

    resposta = admin.post(
        f"/admin/derrubadas/{primeiro}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert db.obter_item_derrubada(primeiro)["derrubada_status"] == "em_andamento"

    agrupada = admin.get("/admin/derrubadas?agrupar=1").text
    assert "1/1" in agrupada
    assert "Cota do plano estourada" in agrupada

    resposta = admin.post(
        f"/admin/derrubadas/{segundo}/status",
        data={"csrf_token": token, "status": "em_andamento", "canal": "email"},
        follow_redirects=True,
    )
    assert "Bloqueado: Cota do plano estourada" in resposta.text
    assert db.obter_item_derrubada(segundo)["derrubada_status"] == "pendente"


def test_acao_liberada_registra_historico_e_lote_so_com_liberados(ambiente):
    _liberar_remocao(ambiente["criadora"], ambiente["perfil_id"])
    item_a = _criar_leak(ambiente["criadora"], URL_A)
    item_b = _criar_leak(ambiente["criadora"], URL_B)
    admin = _admin_entra()
    pagina = admin.get("/admin/derrubadas").text
    assert "Liberado" in pagina
    token = _csrf(pagina)

    resposta = admin.post(
        f"/admin/derrubadas/{item_a}/status",
        data={
            "csrf_token": token,
            "status": "em_andamento",
            "canal": "email",
            "nota": "Enviado ao site",
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    item = db.obter_item_derrubada(item_a)
    assert item["derrubada_status"] == "em_andamento"
    assert item["situacao"] == "em_remocao"
    eventos = db.listar_eventos_derrubada(item_a)
    assert len(eventos) == 1
    assert eventos[0]["status"] == "em_andamento"
    assert eventos[0]["canal"] == "email"
    assert eventos[0]["nota"] == "Enviado ao site"
    assert eventos[0]["ator_label"] == "admin_derrubadas"

    resposta = admin.post(
        f"/admin/derrubadas/{item_a}/status",
        data={
            "csrf_token": token,
            "status": "removido",
            "canal": "formulario",
            "nota": "Saiu do ar",
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    item = db.obter_item_derrubada(item_a)
    assert item["derrubada_status"] == "removido"
    assert item["situacao"] == "removido"
    assert [evento["status"] for evento in db.listar_eventos_derrubada(item_a)] == [
        "em_andamento",
        "removido",
    ]

    resposta = admin.post(
        "/admin/derrubadas/lote",
        data={
            "csrf_token": token,
            "item_ids": [item_b],
            "canal": "formulario",
            "nota": "Lote",
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert db.obter_item_derrubada(item_b)["derrubada_status"] == "em_andamento"

    # Item de criadora no plano sem remoção: o lote inteiro é recusado.
    bloqueado = _criar_leak(ambiente["outra"], "https://outro-site.example/b/1")
    item_c = _criar_leak(ambiente["criadora"], "https://site-exemplo.example/a/3")
    resposta = admin.post(
        "/admin/derrubadas/lote",
        data={
            "csrf_token": token,
            "item_ids": [bloqueado, item_c],
            "canal": "email",
        },
        follow_redirects=True,
    )
    assert "Bloqueado: Item #" in resposta.text
    assert "Plano sem remoção" in resposta.text
    assert db.obter_item_derrubada(bloqueado)["derrubada_status"] == "pendente"
    assert db.obter_item_derrubada(item_c)["derrubada_status"] == "pendente"

    # Nota fica no histórico mesmo em item bloqueado.
    resposta = admin.post(
        f"/admin/derrubadas/{bloqueado}/nota",
        data={"csrf_token": token, "nota": "Aguardando upgrade da criadora."},
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    eventos = db.listar_eventos_derrubada(bloqueado)
    assert len(eventos) == 1
    assert eventos[0]["status"] == "pendente"
    assert eventos[0]["nota"] == "Aguardando upgrade da criadora."


def test_filtros_tipos_e_visao_agrupada(ambiente):
    _liberar_remocao(
        ambiente["criadora"],
        ambiente["perfil_id"],
        escopos=("avisos_site", "denuncias", "desindexacao"),
    )
    urls = {
        "telegram": "https://t.me/canal-da-ana",
        "google": "https://www.google.com/search?q=ana",
        "tube": "https://www.xvideos.com/ana",
    }
    for url in urls.values():
        _criar_leak(ambiente["criadora"], url)
    admin = _admin_entra()

    pagina = admin.get("/admin/derrubadas?tipo=telegram").text
    assert urls["telegram"] in pagina
    assert urls["google"] not in pagina
    assert urls["tube"] not in pagina

    pagina = admin.get("/admin/derrubadas?host=google.com").text
    assert urls["google"] in pagina
    assert urls["telegram"] not in pagina

    pagina = admin.get("/admin/derrubadas?situacao=bloqueado").text
    assert "Nenhum item nesta visão" in pagina

    agrupada = admin.get("/admin/derrubadas?agrupar=1").text
    assert "Agrupar por criadora" not in agrupada or "Ver em lista" in agrupada
    assert "Ver em lista" in agrupada
    assert "Plano: Pro (futuro)" in agrupada
    assert "Cota usada: 0/sem limite" in agrupada
    assert "Autorização: Ativa" in agrupada
    assert "3 item(ns)" in agrupada
