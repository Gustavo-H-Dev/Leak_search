"""Dashboard da criadora: prioridade da situação, tarefas e tela."""

import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, dashboard
from app.main import app

SENHA = "senha-teste-dashboard"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


@pytest.fixture()
def criadora(tmp_path):
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "dashboard.db"),
        patch.dict(
            os.environ,
            {"SERPAPI_API_KEY": "", "TINYFISH_API_KEY": ""},
        ),
    ):
        db.iniciar_banco()
        user_id = db.criar_usuario(
            "criadora_dash",
            "criadora_dash@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        db.confirmar_email(user_id)
        with TestClient(app) as cliente:
            token = _csrf(cliente.get("/login").text)
            resposta = cliente.post(
                "/login",
                data={
                    "csrf_token": token,
                    "username": "criadora_dash",
                    "senha": SENHA,
                    "next": "/",
                },
                follow_redirects=False,
            )
            assert resposta.status_code == 303
            yield SimpleNamespace(cliente=cliente, id=user_id)


def _contadores(**valores):
    base = {
        "encontrados": 0,
        "para_ver": 0,
        "em_andamento": 0,
        "removidos": 0,
        "voltaram": 0,
        "decididos": 0,
    }
    base.update(valores)
    return base


def test_situacao_precisa_de_voce_vence_tudo():
    tarefa = [{"chave": "revisar"}]
    contadores = _contadores(para_ver=4, em_andamento=2, voltaram=1)
    busca = {"ultima": "hoje às 08:00"}
    assert dashboard.situacao_de(tarefa, contadores, busca)["chave"] == "precisa"


def test_situacao_novidades_vence_cuidando():
    contadores = _contadores(para_ver=3, em_andamento=2, voltaram=0)
    busca = {"ultima": "hoje às 08:00"}
    resultado = dashboard.situacao_de([], contadores, busca)
    assert resultado["chave"] == "novidades"
    assert resultado["titulo"] == "Tem novidades"


def test_situacao_voltou_conta_como_novidade():
    contadores = _contadores(voltaram=1)
    busca = {"ultima": "hoje às 08:00"}
    assert dashboard.situacao_de([], contadores, busca)["chave"] == "novidades"


def test_situacao_cuidando_quando_ha_remocao_em_andamento():
    contadores = _contadores(em_andamento=1)
    busca = {"ultima": "hoje às 08:00"}
    assert dashboard.situacao_de([], contadores, busca)["chave"] == "cuidando"


def test_situacao_primeira_busca_quando_nunca_rodou():
    assert (
        dashboard.situacao_de([], _contadores(), {"ultima": ""})["chave"]
        == "primeira"
    )


def test_situacao_tudo_sob_controle_quando_nada_acontece():
    resultado = dashboard.situacao_de(
        [], _contadores(), {"ultima": "ontem às 09:00"}
    )
    assert resultado["chave"] == "calmo"
    assert resultado["titulo"] == "Tudo sob controle"


def test_tarefas_respeitam_ordem_e_limite_de_tres():
    tarefas = dashboard.montar_tarefas(
        novos=5,
        perfis_para_confirmar=2,
        mensagens_operador=1,
        aprovacoes=1,
        autorizacao_ativa=False,
    )
    assert [item["chave"] for item in tarefas] == ["revisar", "perfis", "operador"]


def test_tarefas_sem_pendencias_ficam_vazias():
    assert (
        dashboard.montar_tarefas(
            novos=0,
            perfis_para_confirmar=0,
            mensagens_operador=0,
            aprovacoes=0,
            autorizacao_ativa=True,
        )
        == []
    )


def test_autorizacao_inativa_vira_tarefa():
    tarefas = dashboard.montar_tarefas(
        novos=0,
        perfis_para_confirmar=0,
        mensagens_operador=0,
        aprovacoes=0,
        autorizacao_ativa=False,
    )
    assert tarefas[0]["chave"] == "autorizacao"


def test_painel_mostra_situacao_tarefas_numeros_e_eventos(criadora):
    dashboard.limpar_cache()
    pagina = criadora.cliente.get("/")
    assert pagina.status_code == 200
    texto = pagina.text
    assert "Sua situação" in texto
    assert "O que fazer agora" in texto
    assert "O que está acontecendo" in texto
    assert "O que fizemos" in texto
    assert "Encontrados" in texto
    assert "Voltaram a aparecer" in texto
    assert "Falar com a equipe" in texto
    assert "Precisa de você" in texto


def test_painel_nao_mostra_jargao_de_provedor(criadora):
    dashboard.limpar_cache()
    html = criadora.cliente.get("/").text
    texto = re.sub(r"<[^>]+>", " ", html)
    for termo in ("SerpAPI", "TinyFish", "M1", "consulta(s)", "nota mínima"):
        assert termo not in texto


def test_painel_mostra_aguardando_ativacao_sem_autorizacao(criadora):
    dashboard.limpar_cache()
    texto = criadora.cliente.get("/").text
    assert "Aguardando ativação" in texto
    assert "Sua situação" in texto


def test_cache_curto_evita_recalculo(criadora):
    dashboard.limpar_cache()
    with patch("app.core.dashboard.db.contar_painel_revisao", wraps=db.contar_painel_revisao) as contagem:
        dashboard.resumo_dashboard(criadora.id)
        dashboard.resumo_dashboard(criadora.id)
    assert contagem.call_count == 1
