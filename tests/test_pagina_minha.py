"""Cadastro de página/perfil da criadora na revisão (card #34)."""

import uuid

import pytest

from app import db
from app.core import pagina_minha, pontuacao


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "pagina.db")
    db.iniciar_banco()


def _criadora(handle="morph1ne"):
    db.iniciar_banco()
    sufixo = uuid.uuid4().hex[:10]
    return db.criar_usuario(
        f"pm_{sufixo}",
        f"pm_{sufixo}@example.com",
        "hash",
        public_name="Morph1ne",
        public_handle=handle,
    )


def _candidato(criadora_id, url, chave=""):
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
                "chave_grupo": chave,
            }
        ],
    )
    return dict(db.listar_candidatos(criadora_id)[0])["id"]


def test_detecta_perfil_e_pagina():
    perfil = pagina_minha.detectar("https://instagram.com/novo.perfil")
    assert perfil["tipo"] == "perfil"
    assert perfil["plataforma"] == "instagram"
    assert perfil["arroba"] == "novo.perfil"
    pagina = pagina_minha.detectar("https://meusite.example/sobre")
    assert pagina["tipo"] == "pagina"


def test_url_invalida_e_esquema_perigoso():
    for valor in ("javascript:alert(1)", "data:text/html,oi", "sem dominio"):
        with pytest.raises(ValueError):
            pagina_minha.validar(valor)


def test_rede_social_nao_oferece_todo_o_site():
    permitido, frase = pagina_minha.escopo_permitido("instagram.com")
    assert permitido is False
    assert "rede social" in frase


def test_hospedagem_e_vazamento_bloqueiam_todo_o_site():
    db.iniciar_banco()
    dominio = f"hosp-{uuid.uuid4().hex[:8]}.example"
    db.semear_dominios(
        [{"dominio": dominio, "tipo": "hospedagem_arquivos", "status": "aprovado"}]
    )
    permitido, frase = pagina_minha.escopo_permitido(dominio)
    assert permitido is False
    assert "compartilhado" in frase


def test_cadastra_perfil_novo_e_entra_nas_buscas():
    criadora = _criadora()
    dados = pagina_minha.cadastrar(criadora, "https://instagram.com/novo.perfil")
    assert dados["criado_perfil"] is True
    perfis = db.listar_perfis_monitorados(criadora)
    assert any(
        perfil["plataforma"] == "instagram" and perfil["arroba"] == "novo.perfil"
        for perfil in perfis
    )
    paginas = db.listar_paginas_oficiais(criadora)
    assert any("novo.perfil" in pagina["url"] for pagina in paginas)


def test_cadastra_pagina_oficial_e_duplicado_e_humano():
    criadora = _criadora()
    primeiro = pagina_minha.cadastrar(criadora, "https://meusite.example/sobre")
    assert primeiro["criado_pagina"] is True
    segundo = pagina_minha.cadastrar(criadora, "https://meusite.example/sobre")
    assert segundo["ja_cadastrada"] is True
    assert "já está cadastrada" in segundo["mensagem"]


def test_marca_o_grupo_inteiro_e_desfaz():
    criadora = _criadora()
    um = _candidato(criadora, "https://site-a.example/a/1", chave="album:1")
    _candidato(criadora, "https://site-b.example/albums/1", chave="album:1")
    dados = pagina_minha.cadastrar(
        criadora,
        "https://site-a.example/a/1",
        modo="pagina",
        candidato_id=um,
    )
    assert len(dados["ids"]) == 2
    for linha in db.listar_candidatos(criadora, status="official"):
        assert linha["chave_grupo"] == "album:1"
    revertidos = pagina_minha.desfazer(criadora, dados)
    assert revertidos == 2
    assert len(db.listar_candidatos(criadora, status="pending")) == 2
    assert db.listar_paginas_oficiais(criadora) == []


def test_remover_cadastro_reabre_os_itens():
    criadora = _criadora()
    _candidato(criadora, "https://meusite.example/sobre")
    dados = pagina_minha.cadastrar(criadora, "https://meusite.example/sobre")
    db.remover_pagina_oficial(criadora, dados["url"])
    reabertos = pagina_minha.reabrir_itens(criadora, dados["url"])
    assert reabertos == 1
    assert len(db.listar_candidatos(criadora, status="pending")) == 1


def test_operador_cadastra_em_nome_da_criadora_com_auditoria():
    criadora = _criadora()
    _criadora_ator = _criadora(handle="operador")
    ator = dict(db.obter_usuario_por_id(_criadora_ator))
    pagina_minha.cadastrar(
        criadora,
        "https://meusite.example/pagina",
        ator=ator,
        em_nome_de=criadora,
    )
    eventos = db.listar_auditoria(limite=20, acao="pagina_minha")
    assert any(
        evento["alvo_id"] == str(criadora) and evento["em_nome_de"] == criadora
        for evento in eventos
    )


def test_cadastro_nao_afeta_outra_criadora():
    dona = _criadora()
    outra = _criadora(handle="outra")
    _candidato(outra, "https://meusite.example/sobre")
    pagina_minha.cadastrar(dona, "https://meusite.example/sobre")
    assert len(db.listar_candidatos(outra, status="pending")) == 1
    assert db.listar_candidatos(outra, status="official") == []
