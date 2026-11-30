"""Onboarding de 3 passos e perfis monitorados (fase 1).

Percorre o caminho HTTP real: a criadora salva perfis e variações, retoma pelo
`?passo=` e dispara a primeira busca.
"""

import json
import os
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, fluxo_busca, perfis_monitorados
from app.main import app

SENHA = "senha-teste-onboarding"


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
        patch.object(db, "CAMINHO_DB", tmp_path / "onboarding.db"),
        patch.dict(
            os.environ,
            {
                "SERPAPI_API_KEY": "",
                "TINYFISH_API_KEY": "",
                "PERFIS_MONITORADOS_LIMITE": "2",
            },
        ),
    ):
        db.iniciar_banco()
        user_id = db.criar_usuario(
            "criadora_nova",
            "criadora_nova@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        db.confirmar_email(user_id)
        with TestClient(app) as cliente:
            _entrar(cliente, "criadora_nova")
            yield SimpleNamespace(cliente=cliente, id=user_id)


def test_onboarding_abre_no_passo_1_com_tres_etapas(criadora):
    pagina = criadora.cliente.get("/onboarding")
    assert pagina.status_code == 200
    assert "Passo 1 de 3" in pagina.text
    assert "aria-current=\"step\"" in pagina.text
    for titulo in ("Perfis", "Variações", "Resumo"):
        assert titulo in pagina.text


def test_status_da_busca_expoe_o_progresso_ao_vivo(criadora):
    chave = f"vazamento_status_{criadora.id}"
    db.salvar_status_busca_usuario(
        criadora.id,
        chave,
        json.dumps(
            {
                "estado": "rodando",
                "iniciado": time.time(),
                "consultas": ["a", "b", "c"],
                "etapa": "consulta b",
                "concluidas": 2,
                "total": 3,
                "resultados": 7,
            }
        ),
    )
    dados = criadora.cliente.get("/busca-vazamentos/status").json()
    assert dados == {
        "estado": "rodando",
        "etapa": "consulta b",
        "concluidas": 2,
        "total": 3,
        "resultados": 7,
        "erro": "",
    }

    # Antes da primeira consulta, o total vem da lista de consultas planejadas.
    db.salvar_status_busca_usuario(
        criadora.id,
        chave,
        json.dumps(
            {"estado": "rodando", "iniciado": time.time(), "consultas": ["a", "b"]}
        ),
    )
    inicio = criadora.cliente.get("/busca-vazamentos/status").json()
    assert inicio["total"] == 2 and inicio["concluidas"] == 0

    # Sem busca registrada o endpoint responde vazio, sem quebrar a pagina.
    db.salvar_status_busca_usuario(criadora.id, chave, "{}")
    vazio = criadora.cliente.get("/busca-vazamentos/status").json()
    assert vazio["estado"] == "" and vazio["total"] == 0


def test_passo_1_salva_perfis_e_respeita_o_limite(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram", "tiktok"],
            "arroba": ["@Marianax", "marianax"],
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert "2 perfil(is) salvo(s)." in resposta.text

    perfis = db.listar_perfis_monitorados(criadora.id)
    assert {(p["plataforma"], p["arroba"]) for p in perfis} == {
        ("instagram", "marianax"),
        ("tiktok", "marianax"),
    }
    assert all(p["status"] == "ativo" for p in perfis)

    excedente = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["youtube"],
            "arroba": ["marianax"],
        },
        follow_redirects=True,
    )
    assert "limite de 2 perfis monitorados" in excedente.text
    assert len(db.listar_perfis_monitorados(criadora.id)) == 2


def test_passo_1_preenche_o_perfil_de_busca_com_o_instagram(criadora):
    db.atualizar_perfil_busca(criadora.id, "Mari", "")
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["@Marianax"],
        },
        follow_redirects=True,
    )
    assert "1 perfil(is) salvo(s)." in resposta.text

    usuario = db.obter_usuario_por_id(criadora.id)
    assert usuario["public_name"] == "Mari"
    assert usuario["public_handle"] == "marianax"

    # Um perfil de busca ja preenchido nao e sobrescrito.
    db.atualizar_perfil_busca(criadora.id, "Mari", "outro_arroba")
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["tiktok", "instagram"],
            "arroba": ["marianax", "marianax2"],
        },
        follow_redirects=True,
    )
    assert db.obter_usuario_por_id(criadora.id)["public_handle"] == "outro_arroba"


def test_pagina_de_perfis_traz_o_modal_de_confirmacao(criadora):
    for caminho in ("/onboarding", "/configuracoes/perfis"):
        pagina = criadora.cliente.get(caminho)
        assert pagina.status_code == 200
        assert 'id="modal-confirmar-perfil"' in pagina.text
        assert "Essa é a sua conta?" in pagina.text
        assert "/static/js/perfis_confirmacao.js" in pagina.text


def test_verificar_perfil_devolve_os_dados_para_o_modal(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    perfil = {
        "plataforma": "tiktok",
        "plataforma_nome": "TikTok",
        "arroba": "marianax",
        "link": "https://tiktok.com/@marianax",
        "nome": "Mari",
        "consulta": True,
        "aviso": "",
    }
    with patch("app.main.perfil_publico.consultar", return_value=perfil):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/verificar",
            data={"csrf_token": token, "plataforma": "tiktok", "arroba": "@Marianax"},
        )

    assert resposta.status_code == 200
    assert resposta.json() == {"ok": True, "perfil": perfil}


def test_verificar_perfil_exige_csrf_e_arroba_valida(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    sem_csrf = criadora.cliente.post(
        "/onboarding/perfis/verificar",
        data={"csrf_token": "outro", "plataforma": "tiktok", "arroba": "marianax"},
    )
    assert sem_csrf.status_code == 403
    assert sem_csrf.json()["ok"] is False

    invalida = criadora.cliente.post(
        "/onboarding/perfis/verificar",
        data={"csrf_token": token, "plataforma": "tiktok", "arroba": "a"},
    )
    assert invalida.status_code == 400
    assert "arroba" in invalida.json()["erro"].lower()


def test_passo_2_guarda_variacoes_e_desliga_as_nao_marcadas(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["marianax"],
        },
    )
    criadora.cliente.post(
        "/onboarding/variantes",
        data={
            "csrf_token": token,
            "nova_variante": ["mariana", "marianax"],
            "texto_novo": "mari",
        },
        follow_redirects=True,
    )
    variantes = {v["texto"]: v for v in db.listar_variantes_nome(criadora.id)}
    assert set(variantes) == {"mariana", "marianax", "mari"}
    assert all(int(v["ativo"]) for v in variantes.values())

    mariana = variantes["mariana"]["id"]
    criadora.cliente.post(
        "/onboarding/variantes",
        data={"csrf_token": token, "variante_ativa": [mariana]},
        follow_redirects=True,
    )
    ligadas = [v["texto"] for v in db.listar_variantes_nome(criadora.id) if v["ativo"]]
    assert ligadas == ["mariana"]

    pagina = criadora.cliente.get("/onboarding?passo=2").text
    assert "1 ligadas" in pagina


def test_nao_existe_cadastro_de_sites_oficiais(criadora):
    for caminho in ("/configuracoes/perfis", "/onboarding?passo=3"):
        pagina = criadora.cliente.get(caminho)
        assert pagina.status_code == 200
        assert "Páginas oficiais" not in pagina.text
        assert "/onboarding/oficiais" not in pagina.text

    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/oficiais",
        data={"csrf_token": token, "url": "https://marianax.com"},
        follow_redirects=False,
    )
    assert resposta.status_code == 404


def test_dados_da_busca_usam_so_variantes_ativas_e_ignoram_oficiais(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    perfis_monitorados.salvar_variantes(
        criadora.id, ["mariana", "marianax"], origem="manual"
    )
    variantes = {v["texto"]: v["id"] for v in db.listar_variantes_nome(criadora.id)}
    db.atualizar_variante_nome(variantes["marianax"], criadora.id, False)
    db.adicionar_pagina_oficial(
        criadora.id, "https://marianax.com/links", "marianax.com", origem="bio"
    )

    arrobas, textos, paginas = fluxo_busca.dados_do_perfil(
        dict(db.obter_usuario_por_id(criadora.id))
    )
    assert arrobas == ["marianax"]
    assert textos == ["mariana"]
    assert paginas == ["https://marianax.com/links"]


def test_configuracoes_perfis_mostra_e_remove(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    pagina = criadora.cliente.get("/configuracoes/perfis")
    assert pagina.status_code == 200
    assert "@marianax" in pagina.text

    perfil = db.listar_perfis_monitorados(criadora.id)[0]
    token = _csrf(pagina.text)
    resposta = criadora.cliente.post(
        f"/onboarding/perfis/{perfil['id']}/excluir",
        data={"csrf_token": token, "voltar_para": "config"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert resposta.headers["location"].startswith("/configuracoes/perfis")
    assert db.listar_perfis_monitorados(criadora.id) == []


def test_primeira_busca_sem_provedor_avisa_em_vez_de_quebrar(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=3").text)
    resposta = criadora.cliente.post(
        "/onboarding/busca",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    destino = resposta.headers["location"]
    assert destino.startswith("/onboarding?passo=3")
    assert "erro=" in destino
    assert "SERPAPI_API_KEY" in destino


def test_usuario_criado_pelo_admin_passa_pelo_onboarding_no_primeiro_acesso(criadora):
    with patch.dict(os.environ, {"EMAIL_VERIFICATION_REQUIRED": "false"}):
        db.criar_admin_se_ausente(
            "admin_onboarding",
            "admin@example.com",
            autenticacao.hash_senha(SENHA),
        )
        with TestClient(app) as admin:
            _entrar(admin, "admin_onboarding")
            token = _csrf(admin.get("/usuarios/novo").text)
            criado = admin.post(
                "/usuarios",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "email": "cliente_novo@example.com",
                    "nome_publico": "Cliente Novo",
                    "senha": "senha-inicial-segura",
                    "confirmar_senha": "senha-inicial-segura",
                },
                follow_redirects=False,
            )
        assert criado.status_code == 303

        novo_id = db.obter_usuario_por_login("cliente_novo")["id"]
        assert db.listar_perfis_monitorados(novo_id) == []

        with TestClient(app) as novo:
            token = _csrf(novo.get("/login").text)
            primeiro = novo.post(
                "/login",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "senha": "senha-inicial-segura",
                    "next": "/",
                },
                follow_redirects=False,
            )
            assert primeiro.status_code == 303
            assert primeiro.headers["location"] == "/onboarding"

            pagina = novo.get("/onboarding")
            assert pagina.status_code == 200
            assert "Passo 1 de 3" in pagina.text

            # O aviso de primeiro acesso vale uma vez: depois segue o fluxo normal.
            token = _csrf(novo.get("/").text)
            segundo = novo.post(
                "/login",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "senha": "senha-inicial-segura",
                    "next": "/",
                },
                follow_redirects=False,
            )
            assert segundo.status_code == 303
            assert segundo.headers["location"] == "/"
