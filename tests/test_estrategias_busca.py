"""Estratégia de busca: padrão, vínculo por conta, CRUD e prévia.

A regra que estes testes protegem: com a estratégia padrão, as consultas são
exatamente as de antes; toda conta nova nasce vinculada a ela; excluir uma
estratégia em uso é bloqueado com um pedido para remover o vínculo.
"""

import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from app import db, main
from app.core import autenticacao
from app.core import estrategias_busca as eb
from app.main import app

SENHA = "senha-teste-estrategia"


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
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "estrategias.db"),
        patch.dict(os.environ, {"SERPAPI_API_KEY": "", "TINYFISH_API_KEY": ""}),
    ):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_estrategia",
            "admin_estrategia@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Admin",
            public_handle="admin",
        )
        cliente = db.criar_usuario(
            "cliente_estrategia",
            "cliente_estrategia@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        for user_id in (admin, cliente):
            db.confirmar_email(user_id)
        db.atualizar_perfil_usuario(admin, "admin")
        painel = TestClient(app)
        _entrar(painel, "admin_estrategia")
        yield SimpleNamespace(
            admin=admin, cliente=cliente, painel=painel, caminho=tmp_path
        )


def test_estrategia_padrao_reproduz_a_busca_de_hoje(ambiente):
    estrategias = db.listar_estrategias_busca()
    padrao = next(item for item in estrategias if item["padrao"])
    assert padrao["nome"] == eb.PADRAO_NOME
    config = padrao["config"]
    assert config["modelos"] == ["M1", "M2"]
    assert config["maximo_consultas"] == 18
    assert config["termos"] == list(eb.consultas_vazamento.TERMOS_PADRAO)
    assert config["sites"] == list(eb.consultas_vazamento.SITES_PADRAO)

    # As receitas prontas vêm junto (card 06), sem mexer na padrão.
    nomes = {item["nome"] for item in estrategias}
    for receita in (
        "Equilibrada",
        "Econômica",
        "Ampla (investigação)",
        "Cirúrgica por site",
        "Só identidade",
        "Nome comum",
        "Homônimo famoso",
    ):
        assert receita in nomes

    arrobas = ["Morph1ne2.0", "Morph1neee_"]
    antigo = eb.consultas_vazamento.gerar_consultas_priorizadas(
        arrobas,
        list(eb.consultas_vazamento.TERMOS_PADRAO),
        list(eb.consultas_vazamento.SITES_PADRAO),
        18,
        nome="Mari",
        focos=db.dominios_foco(),
    )
    novo = eb.gerar_planos(config, arrobas, "Mari")
    # Nada da busca antiga some: os hosts da lista inicial (card 03) entram
    # depois, respeitando o teto e sem repetir consulta.
    consultas_novas = [p["consulta"] for p in novo]
    assert len(consultas_novas) == len(set(consultas_novas))
    assert len(consultas_novas) <= config["maximo_consultas"]
    assert {p["consulta"] for p in antigo} <= set(consultas_novas)


def test_conta_nova_nasce_vinculada_a_estrategia_padrao(ambiente):
    padrao = db.estrategia_padrao_busca()
    assert db.obter_estrategia_do_usuario(ambiente.cliente) == padrao["id"]


def test_normalizacao_corta_valores_fora_da_faixa(ambiente):
    config = eb.config_do_formulario(
        {
            "termos": "vazado\nleaked",
            "sites": "erome.com",
            "modelos": ["M1", "M9"],
            "maximo_consultas": "999",
            "maximo_termos_m1": "0",
            "busca_imagem_limite": "99",
            "provedor": "outro",
            "periodo": "x",
            "limiar_revisao": "-5",
        }
    )
    assert config["termos"] == ["vazado", "leaked"]
    assert config["sites"] == ["erome.com"]
    assert config["modelos"] == ["M1"]
    assert config["maximo_consultas"] == eb.MAXIMO_CONSULTAS
    assert config["maximo_termos_m1"] == 1
    assert config["busca_imagem_limite"] == eb.MAXIMO_LENS
    assert config["provedor"] == ""
    assert config["periodo"] == ""
    assert config["limiar_revisao"] == 0
    # Checkbox ausente é desligado; nenhuma chave do JSON perde o padrão.
    assert config["pos_busca_imagens"] is False


def test_excluir_estrategia_em_uso_pede_para_remover_vinculo(ambiente):
    padrao = db.estrategia_padrao_busca()
    nova = db.criar_estrategia_busca(
        "Somente teste", "Uma cópia.", padrao["config"]
    )
    db.definir_estrategia_do_usuario(ambiente.cliente, nova)
    with pytest.raises(ValueError) as erro:
        db.excluir_estrategia_busca(nova)
    assert "Troque a estratégia" in str(erro.value)


def test_excluir_a_padrao_e_bloqueado(ambiente):
    padrao = db.estrategia_padrao_busca()
    with pytest.raises(ValueError) as erro:
        db.excluir_estrategia_busca(padrao["id"])
    assert "padrão" in str(erro.value)


def test_rotas_criam_editam_duplicam_e_trocam_a_padrao(ambiente):
    painel = ambiente.painel
    token = _csrf(painel.get("/admin/estrategias").text)
    resposta = painel.post(
        "/admin/estrategias",
        data={
            "csrf_token": token,
            "nome": "Só M1",
            "descricao": "Uma consulta por busca.",
            "termos": "vazado\nleaked",
            "sites": "erome.com",
            "modelos": ["M1"],
            "maximo_consultas": "5",
            "maximo_termos_m1": "2",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    criada = next(
        item for item in db.listar_estrategias_busca() if item["nome"] == "Só M1"
    )
    assert criada["config"]["maximo_consultas"] == 5
    assert criada["config"]["modelos"] == ["M1"]
    assert criada["config"]["pos_busca_imagens"] is False

    token = _csrf(painel.get(f"/admin/estrategias/{criada['id']}").text)
    resposta = painel.post(
        f"/admin/estrategias/{criada['id']}",
        data={
            "csrf_token": token,
            "nome": "Só M1 revisada",
            "descricao": "",
            "termos": "vazado",
            "sites": "",
            "modelos": ["M1", "M2"],
            "maximo_consultas": "7",
            "maximo_termos_m1": "3",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    atualizada = db.obter_estrategia_busca(criada["id"])
    assert atualizada["nome"] == "Só M1 revisada"
    assert atualizada["config"]["maximo_consultas"] == 7

    token = _csrf(painel.get("/admin/estrategias").text)
    resposta = painel.post(
        f"/admin/estrategias/{criada['id']}/duplicar",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    assert any(
        item["nome"] == "Só M1 revisada (cópia)"
        for item in db.listar_estrategias_busca()
    )

    resposta = painel.post(
        f"/admin/estrategias/{criada['id']}/padrao",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    padrao = db.estrategia_padrao_busca()
    assert padrao["id"] == criada["id"]
    assert sum(1 for item in db.listar_estrategias_busca() if item["padrao"]) == 1


def test_previa_devolve_consultas_sem_salvar(ambiente):
    painel = ambiente.painel
    token = _csrf(painel.get("/admin/estrategias").text)
    antes = len(db.listar_estrategias_busca())
    resposta = painel.post(
        "/admin/estrategias/previa",
        data={
            "nome": "Prévia",
            "termos": "vazado",
            "sites": "erome.com",
            "modelos": ["M1", "M3"],
            "maximo_consultas": "6",
            "maximo_termos_m1": "1",
            "amostra_arroba": "marianax",
            "amostra_nome": "Mari",
        },
        headers={"X-CSRFToken": token},
    )
    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert dados["total"] == len(dados["consultas"])
    assert 0 < dados["total"] <= 6
    modelos = {item["modelo"] for item in dados["consultas"]}
    assert {"M1", "M3"} <= modelos
    # O foco do operador sempre entra, mesmo com o bloco de site desligado.
    assert modelos <= {"M1", "M3", "M4"}
    assert any("marianax" in item["consulta"] for item in dados["consultas"])
    assert len(db.listar_estrategias_busca()) == antes


def test_tela_de_usuario_troca_a_estrategia(ambiente):
    padrao = db.estrategia_padrao_busca()
    nova = db.criar_estrategia_busca("Outra", "", padrao["config"])
    painel = ambiente.painel
    token = _csrf(painel.get(f"/usuarios/{ambiente.cliente}/editar").text)
    resposta = painel.post(
        f"/usuarios/{ambiente.cliente}/editar",
        data={
            "csrf_token": token,
            "username": "cliente_estrategia",
            "email": "cliente_estrategia@example.com",
            "nome_publico": "Mari",
            "arroba": "marianax",
            "role": "cliente",
            "plano": "gratis",
            "senha": "",
            "confirmar_senha": "",
            "estrategia_busca_id": str(nova),
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    assert db.obter_estrategia_do_usuario(ambiente.cliente) == nova


def test_busca_iniciada_usa_a_estrategia_da_conta(ambiente, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "chave-teste")
    config = {
        **eb.config_padrao(),
        "termos": ["segredo"],
        "modelos": ["M1"],
        "maximo_consultas": 2,
        # Os dois modos também respeitam o teto pequeno desta estratégia.
        "varredura_inicial": {"modelos": ["M1"], "maximo_consultas": 2},
        "monitoramento": {"modelos": ["M1"], "maximo_consultas": 2},
    }
    nova = db.criar_estrategia_busca("Só um termo", "", config)
    db.definir_estrategia_do_usuario(ambiente.cliente, nova)
    alvo = dict(db.obter_usuario_por_id(ambiente.cliente))

    tarefas = BackgroundTasks()
    with patch("app.main._executar_busca_provedor"):
        ok, _ = main._iniciar_busca_de_vazamentos(alvo, tarefas)

    assert ok is True
    assert len(tarefas.tasks) == 1
    assert tarefas.tasks[0].kwargs["estrategia"]["maximo_consultas"] == 2
    assert tarefas.tasks[0].kwargs["estrategia"]["termos"] == ["segredo"]
    status = main._status_vazamento(alvo["id"])
    assert status["consultas"]
    assert len(status["consultas"]) <= 2
    assert any("segredo" in consulta for consulta in status["consultas"])
