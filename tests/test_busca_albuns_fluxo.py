"""Fluxo completo sem rede: M1/M2, pontuacao do album, log e agrupamento."""

import uuid

import pytest

from app import db
from app.core import busca_provedores, fluxo_busca, pontuacao
from app.core.busca_provedores import Candidato

CONSULTA_M1 = "Morph1ne2.0 OR Morph1neee_ vazado"
CONSULTA_M2 = "morph1ne videos bunkr"
ALBUM_BUNKR = "https://bunkr.cr/a/7W7gu1yU"
ALBUM_INDICE = "https://bunkrsearch.com/albums/7W7gu1yU"


def _candidato(url, titulo="", trecho=""):
    normalizada = pontuacao.normalizar_url(url)
    return Candidato(
        url=normalizada,
        dominio=pontuacao.dominio_de(normalizada),
        titulo=titulo,
        trecho=trecho,
        provedor="tinyfish",
        resposta_bruta={"query": titulo, "resultado": {"url": normalizada}},
    )


def _criadora_teste():
    db.iniciar_banco()
    sufixo = uuid.uuid4().hex[:10]
    user_id = db.criar_usuario(
        f"teste_album_{sufixo}",
        f"teste_album_{sufixo}@example.com",
        "hash",
        public_name="Morph1ne",
        public_handle="Morph1ne2.0",
    )
    return {"id": user_id, "public_name": "Morph1ne", "public_handle": "Morph1ne2.0"}


def test_fluxo_acha_album_com_modelos_e_registra_log(monkeypatch):
    criadora = _criadora_teste()

    def fake_buscar(provedor, consulta, **opcoes):
        if consulta == CONSULTA_M1:
            return [
                _candidato(f"https://exemplo.example/pagina-{indice}", "Pagina sem relacao")
                for indice in range(5)
            ] + [_candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos")]
        if consulta == CONSULTA_M2:
            return [
                _candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos"),
                _candidato(ALBUM_INDICE, "morph1ne - Videos", ""),
                _candidato("https://bunkr.net/video/123", "Bunkr - Video hosting", ""),
            ]
        return []

    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (
            ["Morph1ne2.0", "Morph1neee_"],
            ["morph1ne2.0", "morph1ne", "morph1neee"],
            [],
        ),
    )
    monkeypatch.setattr(busca_provedores, "buscar", fake_buscar)

    resumo = fluxo_busca.executar(
        criadora,
        "tinyfish",
        termos=["vazado"],
        sites=[],
        limite=18,
    )

    assert resumo["nome_base"] == "morph1ne"
    assert CONSULTA_M1 in resumo["consultas"]
    assert CONSULTA_M2 in resumo["consultas"]
    assert resumo["consultas"][0] == CONSULTA_M1

    log = db.listar_consulta_log(resumo["execucao_id"])
    por_consulta = {item["consulta_exata"]: item for item in log}
    assert por_consulta[CONSULTA_M1]["modelo"] == "M1"
    assert por_consulta[CONSULTA_M2]["modelo"] == "M2"
    # O album estava na posicao 6 da M1.
    assert por_consulta[CONSULTA_M1]["posicao_do_candidato"] == 6
    # O album do bunkr ja veio da M1; a M2 contribuiu com o indice na posicao 2.
    assert por_consulta[CONSULTA_M2]["posicao_do_candidato"] == 2

    candidatos = {
        linha["url"]: linha
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    album = candidatos[ALBUM_BUNKR]
    assert album["chave_grupo"] == "album:7W7gu1yU"
    assert album["consulta_modelo"] == "M1"
    assert album["posicao_busca"] == 6
    assert album["nota"] >= 45

    indice = candidatos[ALBUM_INDICE]
    assert indice["chave_grupo"] == "album:7W7gu1yU"
    assert indice["consulta_modelo"] == "M2"

    # O bunkr.net (empresa de video) nao entra na revisao.
    assert "https://bunkr.net/video/123" not in candidatos
    assert resumo["grupos"] == 1


def test_sem_sinal_da_criadora_nao_entra_na_fila(monkeypatch):
    """Album de hospedagem sem o nome/@ dela fica de fora, mesmo com 'porn'."""
    criadora = _criadora_teste()
    generico = _candidato(
        "https://bunkr.cr/a/OutroAlbum1",
        "Bunkr - porn videos",
        "porn download pack",
    )
    relacionado = _candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos")
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (
            ["Morph1ne2.0", "Morph1neee_"],
            ["morph1ne2.0", "morph1ne", "morph1neee"],
            [],
        ),
    )
    monkeypatch.setattr(
        busca_provedores,
        "buscar",
        lambda provedor, consulta, **opcoes: [generico, relacionado],
    )

    resumo = fluxo_busca.executar(
        criadora, "tinyfish", termos=["vazado"], sites=[], limite=2
    )

    salvos = {
        linha["url"]
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert ALBUM_BUNKR in salvos
    assert generico.url not in salvos
    assert resumo["descartados"] >= 1


def test_paginas_do_site_nao_entram_na_fila(monkeypatch):
    """Home do indice de albuns e lista de forum sao o site, nao a criadora."""
    criadora = _criadora_teste()
    home = _candidato(
        "https://bunkrsearch.com/",
        "morph1ne - Videos, Images & Leaks | Search Bunkr Albums",
        "Find video albums indexed from Bunkr file hosts.",
    )
    forum = _candidato(
        "https://socialmediagirls.com/forums/requests.12/",
        "Requests onlyfans. Latest: outro",
        "Requests Thyara Moira. Latest: outro.",
    )
    relacionado = _candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos")
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (
            ["Morph1ne2.0", "Morph1neee_"],
            ["morph1ne2.0", "morph1ne", "morph1neee"],
            [],
        ),
    )
    monkeypatch.setattr(
        busca_provedores,
        "buscar",
        lambda provedor, consulta, **opcoes: [home, forum, relacionado],
    )

    resumo = fluxo_busca.executar(
        criadora, "tinyfish", termos=["vazado"], sites=[], limite=1
    )

    salvos = {
        linha["url"]
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert ALBUM_BUNKR in salvos
    assert home.url not in salvos
    assert forum.url not in salvos
    assert resumo["descartados"] >= 2


def test_executar_informa_o_progresso_de_cada_consulta(monkeypatch):
    criadora = _criadora_teste()
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (["Morph1ne2.0"], ["morph1ne2.0"], []),
    )
    monkeypatch.setattr(busca_provedores, "buscar", lambda *args, **opcoes: [])

    etapas = []
    fluxo_busca.executar(
        criadora,
        "tinyfish",
        termos=["vazado"],
        sites=[],
        limite=2,
        progresso=lambda *argumentos: etapas.append(argumentos),
    )

    assert etapas[0] == ("Consultando o Instagram", 0, 0, 0)
    assert etapas[-1][0] == "Pontuando e salvando os resultados"
    total = etapas[-1][2]
    assert total >= 1
    # Uma chamada por consulta, na ordem, com o acumulado de resultados.
    assert [etapa[1] for etapa in etapas[1:-1]] == list(range(1, total + 1))
    assert all(etapa[2] == total for etapa in etapas[1:])


def test_fluxo_usa_imagem_e_registra_modelo_l1(monkeypatch):
    criadora = _criadora_teste()
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (["Morph1ne2.0"], ["morph1ne2.0", "morph1ne"], []),
    )
    monkeypatch.setattr(busca_provedores, "buscar", lambda *args, **opcoes: [])
    monkeypatch.setattr(
        fluxo_busca.busca_imagem,
        "planos",
        lambda criadora_id: [
            {
                "modelo": "L1",
                "consulta": "imagem: https://cdn.example/a.jpg",
                "parametros": {"engine": "google_lens"},
                "imagem_url": "https://cdn.example/a.jpg",
            }
        ],
    )
    imagem_url = "https://site-novo.example/post/1"
    monkeypatch.setattr(
        busca_provedores,
        "buscar_imagem",
        lambda url: [_candidato(imagem_url, "Ensaio", "")],
    )

    resumo = fluxo_busca.executar(
        criadora, "serpapi", termos=["vazado"], sites=[], limite=1
    )

    log = db.listar_consulta_log(resumo["execucao_id"])
    assert [item["modelo"] for item in log] == ["M1", "L1"]
    candidatos = {
        linha["url"]: linha
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert imagem_url in candidatos
    assert "imagem das suas fotos" in candidatos[imagem_url]["motivos_json"]
    # A foto igual entra sem ganhar pontos: o texto fica em zero e a validação
    # por imagem é quem decide, na mesma fila.
    assert candidatos[imagem_url]["nota"] == 0


def test_consulta_vai_para_a_revisao_antes_da_proxima_comecar(monkeypatch):
    criadora = _criadora_teste()
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (["Morph1ne2.0"], ["morph1ne2.0"], []),
    )
    chamadas = []

    def fake_buscar(provedor, consulta, **opcoes):
        chamadas.append(consulta)
        if len(chamadas) == 1:
            return [_candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos")]
        raise RuntimeError("queda no meio da busca")

    monkeypatch.setattr(busca_provedores, "buscar", fake_buscar)

    with pytest.raises(RuntimeError):
        fluxo_busca.executar(
            criadora, "tinyfish", termos=["vazado"], sites=[], limite=18
        )

    salvos = {
        linha["url"]
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert ALBUM_BUNKR in salvos


def test_todos_os_dominios_das_buscas_entram_na_lista_e_o_omitido_fica_de_fora(monkeypatch):
    criadora = _criadora_teste()
    spotify = _candidato(
        "https://open.spotify.com/album/123",
        "Morph1ne - album",
        "ouca agora",
    )
    youtube = _candidato(
        "https://music.youtube.com/watch?v=abc",
        "Morph1ne - Video",
        "clipe oficial",
    )
    apple = _candidato(
        "https://music.apple.com/br/album/123",
        "Morph1ne - Album",
        "Apple Music",
    )
    omitido = _candidato(
        "https://site-omitido.example/post/1",
        "Morph1ne - Videos",
        "album de videos",
    )
    relacionado = _candidato(ALBUM_BUNKR, "Morph1ne - Videos", "album de videos")
    monkeypatch.setattr(fluxo_busca, "_passo_instagram", lambda alvo: ("", False))
    monkeypatch.setattr(
        fluxo_busca,
        "dados_do_perfil",
        lambda alvo: (
            ["Morph1ne2.0"],
            ["morph1ne2.0", "morph1ne"],
            [],
        ),
    )
    monkeypatch.setattr(
        busca_provedores,
        "buscar",
        lambda provedor, consulta, **opcoes: [
            spotify,
            youtube,
            apple,
            omitido,
            relacionado,
        ],
    )
    db.ignorar_dominio("site-omitido.example")

    resumo = fluxo_busca.executar(
        criadora, "tinyfish", termos=["vazado"], sites=[], limite=1
    )

    salvos = {
        linha["url"]
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert ALBUM_BUNKR in salvos
    assert omitido.url not in salvos
    assert resumo["omitidos"] == 1

    # Mesmo resultados descartados ou omitidos aparecem na lista de dominios.
    for dominio in (
        "open.spotify.com",
        "music.youtube.com",
        "music.apple.com",
        "site-omitido.example",
        "bunkr.cr",
    ):
        registro = db.obter_dominio_suspeito(dominio)
        assert registro is not None, dominio
        if dominio != "bunkr.cr":
            assert registro["n_aparicoes"] >= 1, dominio


def test_busca_segue_quando_o_instagram_nao_encontra_o_perfil(monkeypatch):
    """O onboarding nao pode terminar sem consulta so porque o Instagram falhou."""
    from app.core import instagram, perfis_monitorados

    criadora = _criadora_teste()
    perfis_monitorados.salvar_perfil(criadora["id"], "instagram", "Morph1ne2.0")

    def sem_perfil(handle):
        raise instagram.PerfilInstagramNaoEncontrado(
            f"O Instagram nao encontrou o perfil @{handle}."
        )

    monkeypatch.setattr(fluxo_busca.instagram, "buscar_perfil", sem_perfil)
    monkeypatch.setattr(
        busca_provedores,
        "buscar",
        lambda provedor, consulta, **opcoes: [
            _candidato(ALBUM_BUNKR, "morph1ne - Videos", "album de videos")
        ],
    )

    resumo = fluxo_busca.executar(
        criadora, "tinyfish", termos=["vazado"], sites=[], limite=1
    )

    assert not resumo.get("erro")
    assert "Instagram nao encontrou" in resumo["erro_instagram"]
    assert resumo["unicos"] == 1
    salvos = {
        linha["url"]
        for linha in db.listar_candidatos_revisao(criadora["id"], "pending", 0)
    }
    assert ALBUM_BUNKR in salvos


def test_sem_perfil_monitorado_o_instagram_invalido_ainda_interrompe(monkeypatch):
    """O @ do cadastro e a unica fonte: errado, a busca para antes de gastar."""
    from app.core import instagram

    criadora = _criadora_teste()

    def sem_perfil(handle):
        raise instagram.PerfilInstagramNaoEncontrado(
            f"O Instagram nao encontrou o perfil @{handle}."
        )

    monkeypatch.setattr(fluxo_busca.instagram, "buscar_perfil", sem_perfil)
    monkeypatch.setattr(
        busca_provedores,
        "buscar",
        lambda *args, **opcoes: pytest.fail("nao deveria consultar o provedor"),
    )

    resumo = fluxo_busca.executar(
        criadora, "tinyfish", termos=["vazado"], sites=[], limite=1
    )

    assert resumo["erro"]
    assert resumo["unicos"] == 0
