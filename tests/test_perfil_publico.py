"""Consulta do perfil publico usado no modal de confirmacao das plataformas."""

from unittest.mock import patch

import httpx
import pytest

from app.core import perfil_publico


def _resposta(status=200, corpo_json=None, texto="", url="https://exemplo.com"):
    if corpo_json is not None:
        return httpx.Response(
            status, json=corpo_json, request=httpx.Request("GET", url)
        )
    return httpx.Response(
        status, text=texto, request=httpx.Request("GET", url)
    )


def test_plataforma_sem_consulta_mostra_plataforma_arroba_e_link():
    perfil = perfil_publico.consultar("facebook", "@Fulana")

    assert perfil["consulta"] is False
    assert perfil["plataforma_nome"] == "Facebook"
    assert perfil["arroba"] == "fulana"
    assert perfil["link"] == "https://facebook.com/fulana"
    assert "não oferece consulta pública" in perfil["aviso"]


def test_tiktok_usa_o_oembed_publico():
    corpo = {
        "author_name": "Mari Nax",
        "author_url": "https://www.tiktok.com/@marianax",
        "thumbnail_url": "https://p16-sign.tiktokcdn.com/foto.jpeg",
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ) as requisitar:
        perfil = perfil_publico.consultar("tiktok", "@Marianax")

    assert requisitar.call_args[0][0] == "https://www.tiktok.com/oembed"
    assert perfil["consulta"] is True
    assert perfil["fonte"] == "TikTok"
    assert perfil["nome"] == "Mari Nax"
    assert perfil["foto"].endswith("foto.jpeg")
    assert perfil["link"] == "https://www.tiktok.com/@marianax"


def test_tiktok_sem_perfil_avisa_para_corrigir_o_arroba():
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(status=404)
    ):
        with pytest.raises(perfil_publico.PerfilNaoEncontrado, match="TikTok"):
            perfil_publico.consultar("tiktok", "marianax")


def test_bluesky_usa_a_api_publica():
    corpo = {
        "handle": "marianax.bsky.social",
        "displayName": "Mari",
        "description": "bio",
        "avatar": "https://cdn.bsky.app/avatar.jpg",
        "followersCount": 1900,
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ):
        perfil = perfil_publico.consultar("bluesky", "marianax")

    assert perfil["consulta"] is True
    assert perfil["nome"] == "Mari"
    assert perfil["bio"] == "bio"
    assert perfil["seguidores"] == "1.900"
    assert perfil["link"] == "https://bsky.app/profile/marianax.bsky.social"


def test_open_graph_le_a_pagina_publica_do_x():
    corpo = (
        '<meta property="og:title" content="Mari (@marianax) / X">'
        '<meta property="og:description" content="bio da mari">'
        '<meta property="og:image" content="https://pbs.twimg.com/foto.jpg">'
    )
    with patch.object(
        perfil_publico,
        "_requisitar",
        return_value=_resposta(texto=corpo, url="https://x.com/marianax"),
    ):
        perfil = perfil_publico.consultar("x", "marianax")

    assert perfil["consulta"] is True
    assert perfil["fonte"] == "X (Twitter)"
    assert perfil["nome"] == "Mari (@marianax) / X"
    assert perfil["bio"] == "bio da mari"
    assert perfil["foto"] == "https://pbs.twimg.com/foto.jpg"


def test_pagina_sem_o_perfil_cai_na_confirmacao_manual():
    corpo = "<html><title>Facebook</title></html>"
    with patch.object(
        perfil_publico,
        "_requisitar",
        return_value=_resposta(texto=corpo, url="https://www.facebook.com/login/"),
    ):
        perfil = perfil_publico.consultar("x", "marianax")

    assert perfil["consulta"] is False
    assert "não devolveu os dados públicos" in perfil["aviso"]
    assert perfil["link"] == "https://x.com/marianax"


def test_falha_de_rede_tambem_permite_confirmar_na_mao():
    with patch.object(
        perfil_publico,
        "_requisitar",
        side_effect=perfil_publico.ConsultaIndisponivel(
            "Não foi possível consultar o perfil agora."
        ),
    ):
        perfil = perfil_publico.consultar("youtube", "marianax")

    assert perfil["consulta"] is False
    assert "Confira o @ e o link" in perfil["aviso"]


def test_instagram_sem_chave_nao_quebra_o_cadastro(monkeypatch):
    from app.core import serpapi

    def sem_chave(*args, **kwargs):
        raise serpapi.SerpApiNaoConfigurada("Configure a SERPAPI_API_KEY.")

    with patch("app.core.perfil_publico.serpapi.pesquisar", side_effect=sem_chave):
        perfil = perfil_publico.consultar("instagram", "marianax")

    assert perfil["consulta"] is False
    assert perfil["aviso"]


def test_plataforma_desconhecida_falha_com_mensagem():
    with pytest.raises(ValueError, match="Plataforma desconhecida"):
        perfil_publico.consultar("orkut", "marianax")
