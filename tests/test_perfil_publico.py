"""Consulta do perfil público usada no modal de confirmação das plataformas."""

import base64
import json
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import pytest

from app.core import coletor, perfil_publico, serpapi


def _resposta(status=200, corpo_json=None, texto="", url="https://exemplo.com"):
    if corpo_json is not None:
        return httpx.Response(
            status, json=corpo_json, request=httpx.Request("GET", url)
        )
    return httpx.Response(
        status, text=texto, request=httpx.Request("GET", url)
    )


@pytest.fixture(autouse=True)
def limpar_fotos_em_memoria():
    perfil_publico._FOTOS.clear()
    perfil_publico._REMOTAS.clear()
    yield
    perfil_publico._FOTOS.clear()
    perfil_publico._REMOTAS.clear()


@pytest.fixture()
def banco(monkeypatch):
    """Configuração e registro em memória, sem tocar no banco de verdade."""
    dados: dict[str, str] = {}
    registros: list[tuple] = []
    monkeypatch.setattr(
        perfil_publico.db,
        "obter_configuracao",
        lambda nome, padrao="": dados.get(nome, padrao),
    )
    monkeypatch.setattr(
        perfil_publico.db,
        "salvar_configuracao",
        lambda nome, valor: dados.__setitem__(nome, valor),
    )
    monkeypatch.setattr(
        perfil_publico.db,
        "registrar_resolucao_perfil",
        lambda *args, **kwargs: registros.append(args),
    )
    monkeypatch.setattr(
        perfil_publico.db, "contar_resolucoes_perfil_dia", lambda criadora_id: 0
    )
    return dados, registros


@pytest.fixture()
def sem_chaves(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "")
    monkeypatch.setattr(coletor, "ativo", lambda: False)


def test_link_colado_descobre_plataforma_e_arroba(banco):
    perfil_publico.db.obter_configuracao  # o fixture garante o banco falso

    with patch.object(
        perfil_publico, "_ESTRATEGIAS", {"oembed": lambda *_: {"estado": "encontrado"}}
    ), patch.object(perfil_publico.plataformas_perfil, "estrategias", lambda _: []):
        perfil = perfil_publico.consultar(
            "", url="https://www.tiktok.com/@marianax?lang=pt"
        )

    assert perfil["plataforma"] == "tiktok"
    assert perfil["arroba"] == "marianax"


def test_plataforma_sem_previa_devolve_estado_nao_encontrado(banco, sem_chaves):
    perfil = perfil_publico.consultar("facebook", "@Fulana")

    assert perfil["consulta"] is False
    assert perfil["estado"] == "nao_encontrado"
    assert perfil["plataforma_nome"] == "Facebook"
    assert perfil["arroba"] == "fulana"
    assert perfil["link"] == "https://facebook.com/fulana"
    assert "Não encontramos esse perfil no Facebook" in perfil["aviso"]
    assert "estratégia" not in perfil["aviso"].lower()


def test_tiktok_usa_o_oembed_publico(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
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
    assert perfil["estado"] == "encontrado"
    assert perfil["fonte"] == "TikTok"
    assert perfil["nome"] == "Mari Nax"
    # A foto nunca vem direto do site de terceiros: o site serve pelo coletor.
    assert perfil["foto"] == "/perfil-foto/tiktok/marianax"
    assert perfil["link"] == "https://www.tiktok.com/@marianax"


def test_sem_coletor_nao_pede_avatar_quebrado(banco, sem_chaves):
    corpo = {
        "author_name": "Mari Nax",
        "author_url": "https://www.tiktok.com/@marianax",
        "thumbnail_url": "https://p16-sign.tiktokcdn.com/foto.jpeg",
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ):
        perfil = perfil_publico.consultar("tiktok", "marianax")

    # Sem coletor o site não consegue buscar o avatar: nada de foto quebrada.
    assert perfil["consulta"] is True
    assert perfil["foto"] == ""


def test_tiktok_sem_perfil_segue_a_cadeia_sem_quebrar(banco, sem_chaves):
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(status=404)
    ):
        perfil = perfil_publico.consultar("tiktok", "marianax")

    assert perfil["consulta"] is False
    assert perfil["estado"] == "nao_encontrado"
    assert "Não encontramos esse perfil no TikTok" in perfil["aviso"]


def test_coletor_le_a_pagina_publica_sem_html_bruto(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    pagina = {
        "estado": "ok",
        "titulo": "Mari (@marianax) / X",
        "descricao": "bio da mari",
        "previa_imagem": "https://pbs.twimg.com/foto.jpg",
        "texto": "Mari @marianax",
        "final_url": "https://x.com/marianax",
        "motivo_codigo": "",
    }
    with patch.object(coletor, "ler_pagina", return_value=pagina):
        perfil = perfil_publico.consultar("x", "marianax")

    assert perfil["consulta"] is True
    assert perfil["estado"] == "encontrado"
    assert perfil["fonte"] == "Página pública"
    assert perfil["nome"] == "Mari (@marianax) / X"
    assert perfil["bio"] == "bio da mari"
    assert perfil["foto"] == "/perfil-foto/x/marianax"


def test_leitura_do_coletor_entrega_a_previa_da_pagina(banco):
    """A prévia da página ia ficando de fora e o perfil aparecia sem foto."""
    pagina = coletor.ResultadoPagina(
        url="https://redlinks.bio/marianax",
        estado="ok",
        titulo="Marianax — redlinks",
        texto="Marianax",
        descricao="bio da mari",
        previa_imagem="https://cdn.exemplo/avatar.jpg",
    )
    with patch.object(coletor, "buscar_pagina", return_value=pagina):
        lido = coletor.ler_pagina("https://redlinks.bio/marianax")

    assert lido["previa_imagem"] == "https://cdn.exemplo/avatar.jpg"
    assert lido["descricao"] == "bio da mari"
    # Continua sem HTML bruto: a leitura devolve só metadados e texto.
    assert lido["html"] == ""


def test_pagina_de_perfil_indisponivel_nao_vira_conta_encontrada(
    banco, sem_chaves, monkeypatch
):
    """"Profile isn't available" não é uma conta: o @morph1ne não existe."""
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    with patch.object(
        serpapi, "pesquisar", side_effect=serpapi.SerpApiNaoConfigurada("sem chave")
    ):
        pagina = {
            "estado": "ok",
            "titulo": "Profile isn't available • Instagram",
            "texto": "morph1ne",
            "descricao": "",
            "previa_imagem": "",
            "final_url": "https://www.instagram.com/morph1ne/",
            "motivo_codigo": "",
        }
        with patch.object(coletor, "ler_pagina", return_value=pagina):
            perfil = perfil_publico.consultar("instagram", "morph1ne")

    assert perfil["consulta"] is False
    assert perfil["estado"] == "nao_encontrado"
    assert "Não encontramos esse perfil no Instagram" in perfil["aviso"]


def test_pagina_de_tiktok_sem_conta_nao_vira_perfil(banco, monkeypatch):
    """"Couldn't find this account" no corpo da página do TikTok não é perfil."""
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    pagina = {
        "estado": "ok",
        "titulo": "TikTok - Make Your Day",
        "texto": (
            "Couldn\u2019t find this account. Visit TikTok to discover more "
            "trending creators, hashtags, and sounds. @morph1ne"
        ),
        "descricao": "",
        "previa_imagem": "",
        "final_url": "https://www.tiktok.com/@morph1ne",
        "motivo_codigo": "",
    }
    with (
        patch.object(
            perfil_publico, "_requisitar", return_value=_resposta(status=404)
        ),
        patch.object(coletor, "ler_pagina", return_value=pagina),
    ):
        perfil = perfil_publico.consultar("tiktok", "morph1ne")

    assert perfil["consulta"] is False
    assert perfil["estado"] == "nao_encontrado"
    assert "Não encontramos esse perfil no TikTok" in perfil["aviso"]


def test_login_ou_captcha_vira_estado_bloqueado(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    pagina = {
        "estado": "bloqueada",
        "titulo": "",
        "texto": "",
        "descricao": "",
        "previa_imagem": "",
        "final_url": "https://x.com/login",
        "motivo_codigo": "login",
    }
    with patch.object(coletor, "ler_pagina", return_value=pagina):
        perfil = perfil_publico.consultar("x", "marianax")

    assert perfil["estado"] == "bloqueado"
    assert perfil["consulta"] is False
    assert "login" in perfil["aviso"]


def test_varios_candidatos_pede_escolha(banco, sem_chaves):
    resposta = {
        "organic_results": [
            {
                "title": "Mari (@marianax) / X",
                "link": "https://x.com/marianax",
                "snippet": "conta principal",
            },
            {
                "title": "Mari antiga (@marianax2) / X",
                "link": "https://x.com/marianax2",
                "snippet": "conta antiga",
            },
        ]
    }
    with patch.object(serpapi, "pesquisar", return_value=resposta):
        perfil = perfil_publico.consultar("x", "marianax")

    assert perfil["estado"] == "varios_candidatos"
    assert perfil["consulta"] is False
    assert len(perfil["candidatos"]) == 2
    assert "mais de uma conta" in perfil["aviso"]


def test_posts_da_conta_nao_viram_candidatos(banco, sem_chaves):
    """A busca do X traz posts da própria conta; só a página do perfil serve."""
    resposta = {
        "organic_results": [
            {
                "title": "Morph1ne ࣪𖤐 (@morph1neee_) / X",
                "link": "https://x.com/morph1neee_",
                "snippet": "perfil",
            },
            {
                "title": "Morph1ne ࣪𖤐 (@morph1neee_) / X",
                "link": "https://x.com/morph1neee_/",
                "snippet": "mesmo perfil, com barra no fim",
            },
            {
                "title": 'Morph1ne ࣪𖤐 on X: "RT @morph1neee_: Da tapa ou …"',
                "link": "https://x.com/morph1neee_/status/1800000000000000001",
                "snippet": "post",
            },
            {
                "title": 'Morph1ne ࣪𖤐 on X: "Wataa"',
                "link": "https://x.com/morph1neee_/status/1800000000000000002",
                "snippet": "post",
            },
        ]
    }
    with patch.object(serpapi, "pesquisar", return_value=resposta):
        perfil = perfil_publico.consultar("x", "morph1neee_")

    assert perfil["estado"] == "encontrado"
    assert perfil["consulta"] is True
    assert perfil["link"] == "https://x.com/morph1neee_"
    assert perfil["nome"] == "Morph1ne ࣪𖤐 (@morph1neee_) / X"
    assert perfil["candidatos"] == []


def test_cache_evita_consultar_de_novo(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    corpo = {
        "author_name": "Mari Nax",
        "author_url": "https://www.tiktok.com/@marianax",
        "thumbnail_url": "https://p16-sign.tiktokcdn.com/foto.jpeg",
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ):
        perfil_publico.consultar("tiktok", "marianax")

    with patch.object(
        perfil_publico, "_requisitar", side_effect=AssertionError("não devia consultar")
    ):
        perfil = perfil_publico.consultar("tiktok", "marianax")

    assert perfil["consulta"] is True
    assert perfil["foto"] == "/perfil-foto/tiktok/marianax"


def test_cache_antigo_sem_avatar_e_consultado_de_novo(banco, monkeypatch):
    """Entrada guardada antes da prévia da página não deixa a conta sem foto."""
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    dados, _ = banco
    dados[f"{perfil_publico.CHAVE_CACHE}:tiktok:marianax"] = json.dumps(
        {
            "em": datetime.now(timezone.utc).isoformat(),
            "perfil": {
                "nome": "Mari Nax",
                "link": "https://www.tiktok.com/@marianax",
                "fonte": "TikTok",
                "foto_remota": "",
            },
        }
    )
    corpo = {
        "author_name": "Mari Nax",
        "author_url": "https://www.tiktok.com/@marianax",
        "thumbnail_url": "https://p16-sign.tiktokcdn.com/foto.jpeg",
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ) as requisitar:
        perfil = perfil_publico.consultar("tiktok", "marianax")

    assert requisitar.called
    assert perfil["foto"] == "/perfil-foto/tiktok/marianax"


def test_avatar_embutido_na_busca_vira_foto(banco, monkeypatch):
    """O Google às vezes devolve a foto do perfil embutida (data URI)."""
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    conteudo = b"\xff\xd8\xff\xe0foto-do-perfil"
    embutida = base64.b64encode(conteudo).decode()
    dados, _ = banco
    dados[f"{perfil_publico.CHAVE_CACHE}:linktree:marianax"] = json.dumps(
        {
            "em": datetime.now(timezone.utc).isoformat(),
            "versao": perfil_publico.CACHE_VERSAO,
            "perfil": {
                "nome": "Mari Nax",
                "link": "https://linktr.ee/marianax",
                "fonte": "Google (SerpApi)",
                "foto_remota": f"data:image/jpeg;base64,{embutida}",
            },
        }
    )
    perfil_publico._lembrar_remota(
        "linktree", "marianax", f"data:image/jpeg;base64,{embutida}"
    )
    with patch.object(
        coletor, "buscar_imagem", side_effect=AssertionError("não devia baixar")
    ):
        imagem, tipo = perfil_publico.foto_publica("linktree", "marianax")

    assert tipo == "image/jpeg"
    assert imagem == conteudo


def test_cache_antigo_com_avatar_continua_valendo(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    dados, _ = banco
    dados[f"{perfil_publico.CHAVE_CACHE}:tiktok:marianax"] = json.dumps(
        {
            "em": datetime.now(timezone.utc).isoformat(),
            "perfil": {
                "nome": "Mari Nax",
                "link": "https://www.tiktok.com/@marianax",
                "fonte": "TikTok",
                "foto_remota": "https://p16-sign.tiktokcdn.com/foto.jpeg",
            },
        }
    )
    with patch.object(
        perfil_publico, "_requisitar", side_effect=AssertionError("não devia consultar")
    ):
        perfil = perfil_publico.consultar("tiktok", "marianax")

    assert perfil["consulta"] is True
    assert perfil["foto"] == "/perfil-foto/tiktok/marianax"


def test_cache_antigo_sem_foto_nao_some_quando_bate_o_limite(banco, monkeypatch):
    """Conta guardada sem avatar continua na busca mesmo com o limite do dia."""
    dados, _ = banco
    dados[f"{perfil_publico.CHAVE_CACHE}:x:marianax"] = json.dumps(
        {
            "em": datetime.now(timezone.utc).isoformat(),
            "perfil": {
                "nome": "Mari Nax",
                "link": "https://x.com/marianax",
                "fonte": "Google (SerpApi)",
                "foto_remota": "",
            },
        }
    )
    monkeypatch.setattr(
        perfil_publico.db, "contar_resolucoes_perfil_dia", lambda criadora_id: 20
    )
    with patch.object(
        perfil_publico, "_requisitar", side_effect=AssertionError("não devia consultar")
    ):
        perfil = perfil_publico.consultar("x", "marianax", criadora_id=7)

    assert perfil["estado"] == "encontrado"
    assert perfil["consulta"] is True
    assert perfil["nome"] == "Mari Nax"
    assert perfil["foto"] == ""


def test_cache_antigo_sem_foto_volta_quando_a_consulta_falha(banco, sem_chaves):
    """Sem como conferir de novo, vale a conta guardada em vez de nada."""
    dados, _ = banco
    dados[f"{perfil_publico.CHAVE_CACHE}:facebook:fulana"] = json.dumps(
        {
            "em": datetime.now(timezone.utc).isoformat(),
            "perfil": {
                "nome": "Fulana",
                "link": "https://facebook.com/fulana",
                "fonte": "coletor",
                "foto_remota": "",
            },
        }
    )

    perfil = perfil_publico.consultar("facebook", "fulana")

    assert perfil["estado"] == "encontrado"
    assert perfil["nome"] == "Fulana"
    assert perfil["aviso"] == ""
    assert perfil["foto"] == ""


def test_limite_de_tentativas_do_dia(banco, monkeypatch):
    monkeypatch.setattr(
        perfil_publico.db, "contar_resolucoes_perfil_dia", lambda criadora_id: 20
    )
    with pytest.raises(perfil_publico.LimiteDeTentativas):
        perfil_publico.consultar("tiktok", "marianax", criadora_id=7)


def test_instagram_sem_chave_nao_quebra_o_cadastro(banco, sem_chaves):
    def sem_chave(*args, **kwargs):
        raise serpapi.SerpApiNaoConfigurada("Configure a SERPAPI_API_KEY.")

    with patch.object(serpapi, "pesquisar", side_effect=sem_chave):
        perfil = perfil_publico.consultar("instagram", "marianax")

    assert perfil["consulta"] is False
    assert perfil["aviso"]
    assert "SERPAPI" not in perfil["aviso"]


def test_registro_guarda_estrategia_e_estado(banco):
    dados, registros = banco
    corpo = {
        "author_name": "Mari Nax",
        "author_url": "https://www.tiktok.com/@marianax",
        "thumbnail_url": "",
    }
    with patch.object(
        perfil_publico, "_requisitar", return_value=_resposta(corpo_json=corpo)
    ):
        perfil_publico.consultar("tiktok", "marianax", criadora_id=3)

    assert registros
    assert registros[0][1:5] == ("tiktok", "marianax", "oembed", "encontrado")


def test_avatar_e_servido_pelo_coletor_em_memoria(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    perfil_publico._FOTOS.clear()
    monkeypatch.setattr(
        perfil_publico, "_cache_obter", lambda *_: {"foto_remota": "https://cdn/f.jpg"}
    )
    resultado = coletor.ResultadoImagem(
        url="https://cdn/f.jpg", estado="ok", tipo="image/png", conteudo=b"png"
    )
    with patch.object(coletor, "buscar_imagem", return_value=resultado) as buscar:
        assert perfil_publico.foto_publica("tiktok", "marianax") == (b"png", "image/png")
        assert perfil_publico.foto_publica("tiktok", "marianax") == (b"png", "image/png")

    assert buscar.call_count == 1


def test_avatar_sem_cache_nao_consulta_nada(banco, monkeypatch):
    monkeypatch.setattr(perfil_publico, "_cache_obter", lambda *_: None)
    with patch.object(coletor, "buscar_imagem") as buscar:
        assert perfil_publico.foto_publica("tiktok", "marianax") == (b"", "")
    buscar.assert_not_called()


def test_modal_usa_textcontent_para_dados_de_terceiros():
    from pathlib import Path

    fonte = Path("app/static/js/perfis_confirmacao.js").read_text(encoding="utf-8")
    assert "textContent" in fonte
    # Avatar que falha ao carregar some, em vez de deixar a imagem quebrada.
    assert 'foto.addEventListener("error"' in fonte
    # Nome, bio ou link de terceiros nunca entram como HTML.
    assert "innerHTML = dados" not in fonte
    assert "innerHTML = perfil" not in fonte


def test_plataforma_desconhecida_falha_com_mensagem(banco):
    with pytest.raises(ValueError, match="Plataforma desconhecida"):
        perfil_publico.consultar("orkut", "marianax")


def test_link_perigoso_e_recusado(banco):
    with pytest.raises(ValueError, match="@ ou o link"):
        perfil_publico.consultar("", url="javascript:alert(1)")


def test_perfil_do_x_encontrado_pelo_post_quando_a_pagina_nao_aparece(banco, sem_chaves):
    """@morph1ne existe, mas o Google só devolveu posts: a conta é encontrada."""
    resposta = {
        "organic_results": [
            {
                "title": 'Morph1ne on X: "oi"',
                "link": "https://x.com/morph1ne/status/1800000000000000001",
                "snippet": "post",
            },
            {
                "title": 'Morph1ne on X: "tchau"',
                "link": "https://twitter.com/morph1ne/status/1800000000000000002",
                "snippet": "post",
            },
        ]
    }
    with patch.object(serpapi, "pesquisar", return_value=resposta):
        perfil = perfil_publico.consultar("x", "morph1ne")

    assert perfil["estado"] == "encontrado"
    assert perfil["consulta"] is True
    # O link mostrado é o do perfil, nunca o do post.
    assert perfil["link"] == "https://x.com/morph1ne"


def test_pagina_bloqueada_da_privacy_nao_vira_perfil(banco, monkeypatch):
    """"Acesso Bloqueado — Privacy" é bloqueio, não conta encontrada."""
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    pagina = {
        "estado": "ok",
        "titulo": "Acesso Bloqueado — Privacy",
        "texto": (
            "Acesso Bloqueado · 403. Sua solicitação foi bloqueada. Nosso "
            "sistema de segurança identificou um comportamento incomum."
        ),
        "descricao": "",
        "previa_imagem": "",
        "final_url": (
            "https://privacy.com.br/auth?route=sign-in"
            "&returnUrl=%2Fcheckout%2Fmorph1ne"
        ),
        "motivo_codigo": "",
    }
    with (
        patch.object(coletor, "ler_pagina", return_value=pagina),
        patch.object(
            serpapi, "pesquisar", side_effect=serpapi.SerpApiNaoConfigurada("sem chave")
        ),
    ):
        perfil = perfil_publico.consultar("privacy", "morph1ne")

    assert perfil["consulta"] is False
    assert perfil["estado"] == "bloqueado"
    assert "Privacy" in perfil["aviso"]


def test_conta_parecida_nao_vira_a_conta_pedida(banco, sem_chaves):
    resposta = {
        "organic_results": [
            {
                "title": "Marianax (@marianax2) | Privacy",
                "link": "https://privacy.com.br/checkout/marianax2",
                "snippet": "outra conta",
            }
        ]
    }
    with patch.object(serpapi, "pesquisar", return_value=resposta):
        perfil = perfil_publico.consultar("privacy", "marianax")

    assert perfil["estado"] == "varios_candidatos"
    assert perfil["consulta"] is False
    assert perfil["candidatos"][0]["arroba"] == "marianax2"


def test_privacy_usa_a_miniatura_do_resultado_como_avatar(banco, monkeypatch):
    monkeypatch.setattr(coletor, "ativo", lambda: True)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.setenv("SERPAPI_API_KEY", "chave-teste")
    def sem_leitura(link):
        raise perfil_publico.ConsultaIndisponivel("sem leitura")

    monkeypatch.setattr(perfil_publico.coletor, "ler_pagina", sem_leitura)
    resposta = {
        "organic_results": [
            {
                "title": "Marianax (@marianax) | Privacy",
                "link": "https://privacy.com.br/checkout/marianax",
                "snippet": "conteúdo",
                "thumbnail": "https://img.exemplo/foto.jpg",
            }
        ]
    }
    with patch.object(serpapi, "pesquisar", return_value=resposta):
        perfil = perfil_publico.consultar("privacy", "marianax")

    assert perfil["estado"] == "encontrado"
    assert perfil["link"] == "https://privacy.com.br/checkout/marianax"
    assert perfil["foto"] == "/perfil-foto/privacy/marianax"
