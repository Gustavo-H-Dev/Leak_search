"""Tipo da fonte: site, fórum e rede social parecida (card #33)."""

import uuid

import pytest

from app import db
from app.core import pontuacao, tipo_fonte


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "tipo_fonte.db")
    db.iniciar_banco()


def _criadora(handle="Morph1ne2.0", nome="Morph1ne"):
    db.iniciar_banco()
    sufixo = uuid.uuid4().hex[:10]
    return db.criar_usuario(
        f"tf_{sufixo}",
        f"tf_{sufixo}@example.com",
        "hash",
        public_name=nome,
        public_handle=handle,
    )


def _salvar(criadora_id, url, tipo=""):
    execucao = db.criar_busca_execucao(criadora_id, "teste", [])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao,
        [
            {
                "url_normalizada": pontuacao.normalizar_url(url),
                "dominio": pontuacao.dominio_de(pontuacao.normalizar_url(url)),
                "titulo": "resultado",
                "trecho": "trecho",
                "provedor": "teste",
                "nota": 70,
                "motivos": [],
                "classificacao": "indefinido",
            }
        ],
    )
    return execucao


def test_perfil_com_arroba_igual_e_dela():
    fonte = tipo_fonte.classificar(
        "https://tiktok.com/@morph1ne2.0/video/123",
        arrobas=["Morph1ne2.0"],
    )
    assert fonte["tipo_fonte"] == "rede_social"
    assert fonte["plataforma"] == "tiktok"
    assert fonte["perfil_arroba"] == "morph1ne2.0"
    assert fonte["tipo_pagina"] == "video"
    assert fonte["relacao_perfil"] == "igual"


def test_perfil_parecido_usa_distancia_configuravel():
    fonte = tipo_fonte.classificar(
        "https://instagram.com/morph1ne.oficial",
        arrobas=["Morph1ne2.0"],
        variantes=["morph1ne"],
        nome_base="morph1ne",
    )
    assert fonte["relacao_perfil"] == "parecido"
    assert "parece o seu perfil" in fonte["rotulo"]


def test_perfil_sem_relacao_e_descartado_da_fila():
    criadora = _criadora()
    _salvar(criadora, "https://tiktok.com/@outra.pessoa")
    linhas = db.listar_candidatos_revisao_filtrada(
        criadora, status="pending", nota_minima=0
    )
    assert linhas == []
    incluidas = db.listar_candidatos_revisao_filtrada(
        criadora, status="pending", nota_minima=0, incluir_descartados=True
    )
    assert len(incluidas) == 1
    assert incluidas[0]["relacao_perfil"] == "sem_relacao"


def test_perfil_igual_vira_oficial_na_fila():
    criadora = _criadora()
    db.adicionar_perfil_monitorado(criadora, "tiktok", "morph1ne2.0")
    _salvar(criadora, "https://tiktok.com/@morph1ne2.0")
    linhas = db.listar_candidatos_revisao_filtrada(criadora, status="pending")
    assert linhas == []
    candidatos = db.listar_candidatos(criadora, status="official")
    assert len(candidatos) == 1


def test_thread_de_forum_e_persistente_provavel():
    fonte = tipo_fonte.classificar("https://socialmediagirls.com/threads/123-titulo/")
    assert fonte["tipo_fonte"] == "forum"
    assert fonte["persistente_provavel"] is True
    assert fonte["rotulo"] == "Fórum"


def test_album_em_hospedagem_cadastrada_vence_a_regra_generica():
    fonte = tipo_fonte.classificar(
        "https://mega.nz/file/abc", tipos_dominio={"mega.nz": "hospedagem_arquivos"}
    )
    assert fonte["tipo_fonte"] == "hospedagem_arquivos"


def test_tipo_cadastrado_do_dominio_vence_rede_social():
    # O operador corrigiu o tipo: vale daí em diante.
    fonte = tipo_fonte.classificar(
        "https://tiktok.com/@alguem",
        tipos_dominio={"tiktok.com": "forum"},
    )
    assert fonte["tipo_fonte"] == "forum"


def test_rede_social_nunca_recebe_peso_de_dominio_de_vazamento():
    com_peso = pontuacao.avaliar(
        "https://exemplo-vazado.example/@zzz/video/1",
        arrobas=["morph1ne"],
        dominios_vazamento=["exemplo-vazado.example"],
    )
    sem_peso = pontuacao.avaliar(
        "https://exemplo-vazado.example/@zzz/video/1",
        arrobas=["morph1ne"],
        dominios_vazamento=["exemplo-vazado.example"],
        tipo_fonte="rede_social",
    )
    assert sem_peso["nota"] < com_peso["nota"]
    assert any("sem peso em rede social" in motivo for motivo in sem_peso["motivos"])


def test_rede_social_com_nome_alto_nao_vira_provavel_vazamento():
    resultado = pontuacao.avaliar(
        "https://instagram.com/reel/abc123",
        "morph1ne",
        arrobas=["morph1ne"],
        nome="Morph1ne",
        variantes=["morph1ne"],
        tipo_fonte="rede_social",
    )
    assert resultado["nota"] >= 60
    assert resultado["classificacao"] == "indefinido"


def test_uso_misto_pesa_menos_no_dominio():
    normal = pontuacao.avaliar(
        "https://mega.nz/file/abc",
        nome="Morph1ne",
        dominios_vazamento=["mega.nz"],
    )
    misto = pontuacao.avaliar(
        "https://mega.nz/file/abc",
        nome="Morph1ne",
        dominios_vazamento=["mega.nz"],
        uso_misto=True,
    )
    assert misto["nota"] < normal["nota"]
    assert any("uso misto" in motivo for motivo in misto["motivos"])


def test_classificacao_nao_faz_requisicao_http(monkeypatch):
    import httpx

    def proibido(*args, **kwargs):
        raise AssertionError("classificação não pode acessar a rede")

    monkeypatch.setattr(httpx.Client, "get", proibido)
    monkeypatch.setattr(httpx, "get", proibido)
    fonte = tipo_fonte.classificar("https://instagram.com/@morph1ne/", arrobas=["morph1ne"])
    assert fonte["tipo_fonte"] == "rede_social"


def test_criadora_so_ve_os_proprios_candidatos():
    dona = _criadora()
    outra = _criadora(handle="outra", nome="Outra")
    _salvar(dona, "https://site-a.example/@morph1ne2.0")
    _salvar(outra, "https://site-b.example/@outra")
    da_dona = db.listar_candidatos_revisao_filtrada(dona, status="pending", nota_minima=0)
    da_outra = db.listar_candidatos_revisao_filtrada(outra, status="pending", nota_minima=0)
    assert all(linha["user_id"] == dona for linha in da_dona)
    assert all(linha["user_id"] == outra for linha in da_outra)


def test_contadores_por_tipo_fonte():
    criadora = _criadora()
    _salvar(criadora, "https://mega.nz/file/abc")
    _salvar(criadora, "https://socialmediagirls.com/threads/1/")
    contagens = db.contar_candidatos_por_tipo_fonte(criadora)
    assert contagens.get("forum") == 1
    assert contagens.get("hospedagem_arquivos") == 1
