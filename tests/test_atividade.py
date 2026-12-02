"""Sinais de atividade em links que não caem (card K3)."""

import uuid
from datetime import datetime, timezone

import pytest

from app import db
from app.core import atividade, busca_provedores, pontuacao


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "atividade.db")
    db.iniciar_banco()


def _criadora():
    db.iniciar_banco()
    sufixo = uuid.uuid4().hex[:10]
    return db.criar_usuario(
        f"at_{sufixo}",
        f"at_{sufixo}@example.com",
        "hash",
        public_name="Morph1ne",
        public_handle="morph1ne",
    )


def _link_persistente(criadora_id, url="https://forum-teste.example/threads/1/"):
    execucao = db.criar_busca_execucao(criadora_id, "teste", [])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao,
        [
            {
                "url_normalizada": pontuacao.normalizar_url(url),
                "dominio": pontuacao.dominio_de(pontuacao.normalizar_url(url)),
                "titulo": "Morph1ne - vídeos",
                "trecho": "10 respostas",
                "provedor": "teste",
                "nota": 80,
                "motivos": [],
                "classificacao": "provavel_vazamento",
            }
        ],
    )
    candidatos = db.listar_candidatos(criadora_id)
    candidato_id = dict(candidatos[0])["id"]
    db.marcar_link_persistente(
        candidato_id,
        criadora_id,
        url=url,
        dominio="forum-teste.example",
        titulo="Morph1ne - vídeos",
        motivo="teste",
    )
    return candidato_id


def test_extrai_numeros_e_data():
    sinais = atividade.extrair_sinais(
        "Thread da Morph1ne",
        "1.234 respostas · 56.789 visualizações · 42 curtidas · há 2 dias",
    )
    assert sinais["respostas"] == 1234
    assert sinais["visualizacoes"] == 56789
    assert sinais["curtidas"] == 42
    assert sinais["ultima_atividade"]
    assert sinais["posts_com_pedido"] == 0


def test_ausente_e_none_e_nao_zero():
    sinais = atividade.extrair_sinais("Thread", "sem contadores")
    assert sinais["respostas"] is None
    assert sinais["visualizacoes"] is None
    assert sinais["curtidas"] is None
    comparacao = atividade.comparar({}, sinais)
    assert comparacao["nivel"] == "sem_dados"


def test_comparacao_estavel_e_crescendo():
    estavel = atividade.comparar({"respostas": 10}, {"respostas": 10, "curtidas": 2})
    assert estavel["nivel"] == "estavel"
    assert estavel["alertar"] is False
    crescendo = atividade.comparar({"respostas": 10}, {"respostas": 20})
    assert crescendo["nivel"] == "crescendo"
    assert crescendo["alertar"] is True


def test_alerta_so_acima_do_limite_de_pedidos():
    abaixo = atividade.comparar({}, {"respostas": 5, "posts_com_pedido": 0})
    assert abaixo["alertar"] is False
    acima = atividade.comparar(
        {}, {"respostas": 5, "posts_com_pedido": atividade.limite_pedidos()}
    )
    assert acima["nivel"] == "crescendo"
    assert acima["alertar"] is True


def test_rotina_le_por_busca_sem_guardar_texto(monkeypatch):
    criadora_id = _criadora()
    candidato_id = _link_persistente(criadora_id)

    monkeypatch.setattr(atividade.busca_provedores, "configurado", lambda _p: True)
    monkeypatch.setattr(
        atividade.busca_provedores,
        "buscar",
        lambda _p, _q: [
            busca_provedores.Candidato(
                url="https://forum-teste.example/threads/1/",
                dominio="forum-teste.example",
                titulo="Morph1ne - vídeos",
                trecho="10 respostas · 5 curtidas · alguém tem o link?",
                provedor="teste",
            )
        ],
    )
    primeiro = atividade.rotina_diaria()
    assert primeiro["lidos"] >= 1
    sinal = db.ultimo_sinal_atividade(candidato_id)
    assert sinal["respostas"] == 10
    assert sinal["curtidas"] == 5
    assert sinal["fonte"] == "busca"
    assert "trecho" not in sinal
    assert "texto" not in str(sinal.keys())

    # Segunda leitura, com a proxima leitura vencida de novo.
    db.atualizar_link_persistente(
        candidato_id, {"proxima_leitura": datetime.now(timezone.utc).isoformat()}
    )
    monkeypatch.setattr(
        atividade.busca_provedores,
        "buscar",
        lambda _p, _q: [
            busca_provedores.Candidato(
                url="https://forum-teste.example/threads/1/",
                dominio="forum-teste.example",
                titulo="Morph1ne - vídeos",
                trecho="40 respostas · 60 curtidas",
                provedor="teste",
            )
        ],
    )
    segundo = atividade.rotina_diaria()
    assert segundo["alertas"] >= 1
    link = db.obter_link_persistente(candidato_id)
    assert link["nivel"] == "crescendo"


def test_sem_coletor_registra_estado_sem_dados(monkeypatch):
    criadora_id = _criadora()
    candidato_id = _link_persistente(criadora_id)
    monkeypatch.setattr(atividade.busca_provedores, "configurado", lambda _p: False)
    atividade.rotina_diaria()
    sinal = db.ultimo_sinal_atividade(candidato_id)
    assert sinal["estado"] == "bloqueado"
    assert sinal["respostas"] is None
