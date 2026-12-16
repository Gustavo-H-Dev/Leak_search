"""Registro de plataformas de perfil: link colado, @ válido e ajustes."""

import json

import pytest

from app.core import plataformas_perfil


@pytest.fixture()
def configuracao(monkeypatch):
    """Configuração em memória no lugar da tabela de configuração."""
    dados: dict[str, str] = {}
    monkeypatch.setattr(
        plataformas_perfil.db,
        "obter_configuracao",
        lambda nome, padrao="": dados.get(nome, padrao),
    )
    monkeypatch.setattr(
        plataformas_perfil.db,
        "salvar_configuracao",
        lambda nome, valor: dados.__setitem__(nome, valor),
    )
    return dados


@pytest.mark.parametrize(
    "link, plataforma, arroba",
    [
        ("https://instagram.com/@marianax", "instagram", "marianax"),
        ("https://www.x.com/marianax?s=20", "x", "marianax"),
        ("https://twitter.com/Marianax", "x", "marianax"),
        ("https://www.tiktok.com/@marianax/video/123", "tiktok", "marianax"),
        ("https://privacy.com.br/@marianax", "privacy", "marianax"),
        ("https://privacy.com.br/checkout/marianax", "privacy", "marianax"),
        ("https://fatalfans.com/u/marianax", "fatalfans", "marianax"),
        ("https://onlyfans.com/marianax", "onlyfans", "marianax"),
        ("https://linktr.ee/Marianax", "linktree", "marianax"),
        ("https://redlinks.bio/marianax", "redlinks", "marianax"),
        # Reddit: /u/ e /user/ são o mesmo perfil.
        ("https://www.reddit.com/u/Marianax/", "reddit", "marianax"),
        ("https://www.reddit.com/user/Marianax", "reddit", "marianax"),
        ("https://www.facebook.com/marianax", "facebook", "marianax"),
        ("instagram.com/marianax/", "instagram", "marianax"),
    ],
)
def test_detecta_a_plataforma_e_o_arroba_do_link(configuracao, link, plataforma, arroba):
    detectado = plataformas_perfil.detectar(link)

    assert detectado is not None
    assert detectado["plataforma"] == plataforma
    assert detectado["arroba"] == arroba


def test_link_de_outro_site_nao_e_detectado(configuracao):
    assert plataformas_perfil.detectar("https://exemplo.com/marianax") is None


def test_arroba_digitado_sem_link_nao_e_detectado(configuracao):
    assert plataformas_perfil.detectar("@marianax") is None


def test_esquema_perigoso_e_recusado(configuracao):
    for link in ("javascript:alert(1)", "data:text/html,<b>x</b>", "file:///etc/passwd"):
        assert plataformas_perfil.detectar(link) is None


def test_validacao_usa_os_caracteres_da_plataforma(configuracao):
    assert plataformas_perfil.validar_arroba("tiktok", "@Mari.nax") == "mari.nax"
    # X não aceita ponto e tem limite de 15 caracteres.
    with pytest.raises(ValueError, match="arroba"):
        plataformas_perfil.validar_arroba("x", "mari.nax")
    with pytest.raises(ValueError, match="arroba"):
        plataformas_perfil.validar_arroba("x", "a" * 16)


def test_url_do_perfil_segue_o_endereco_real_da_plataforma(configuracao):
    # Na Privacy o perfil público é a própria página de checkout.
    assert plataformas_perfil.url_do_perfil("privacy", "marianax") == (
        "https://privacy.com.br/checkout/marianax"
    )
    assert plataformas_perfil.url_do_perfil("fatalfans", "marianax") == (
        "https://fatalfans.com/marianax"
    )
    assert plataformas_perfil.url_do_perfil("instagram", "marianax") == (
        "https://instagram.com/marianax"
    )
    assert plataformas_perfil.url_do_perfil("reddit", "marianax") == (
        "https://www.reddit.com/user/marianax"
    )
    assert plataformas_perfil.url_do_perfil("redlinks", "marianax") == (
        "https://redlinks.bio/marianax"
    )


def test_ajustes_do_operador_entram_por_cima_do_padrao(configuracao):
    plataformas_perfil.salvar_ajustes(
        "privacy",
        estrategias_escolhidas=["serpapi_site", "coletor"],
        ativo=False,
    )

    assert plataformas_perfil.estrategias("privacy") == []
    guardado = json.loads(configuracao[plataformas_perfil.CHAVE_AJUSTES])
    assert guardado["privacy"]["estrategias"] == ["serpapi_site", "coletor"]

    plataformas_perfil.salvar_ajustes("privacy", ativo=True)
    assert plataformas_perfil.estrategias("privacy") == ["serpapi_site", "coletor"]
    # Instagram segue como estava.
    assert plataformas_perfil.estrategias("instagram") == [
        "serpapi_instagram",
        "coletor",
    ]


def test_estrategia_desconhecida_e_recusada(configuracao):
    with pytest.raises(ValueError, match="Estratégia desconhecida"):
        plataformas_perfil.salvar_ajustes("x", estrategias_escolhidas=["inventada"])


def test_modelo_de_url_precisa_de_https_e_do_lugar_do_arroba(configuracao):
    with pytest.raises(ValueError, match="modelo"):
        plataformas_perfil.salvar_ajustes("x", modelo="http://x.com/{}")
    with pytest.raises(ValueError, match="modelo"):
        plataformas_perfil.salvar_ajustes("x", modelo="https://x.com/perfil")

    plataformas_perfil.salvar_ajustes("x", modelo="https://x.com/{}")
    assert plataformas_perfil.url_do_perfil("x", "marianax") == "https://x.com/marianax"

    # O marcador diz o que a página precisa ter para provar o perfil.
    plataformas_perfil.salvar_ajustes("x", marcador="Mari Oficial")
    assert plataformas_perfil.obter("x")["marcador"] == "Mari Oficial"
    plataformas_perfil.salvar_ajustes("x", marcador="")
    assert plataformas_perfil.obter("x")["marcador"] == ""


def test_registro_cobre_as_cinco_plataformas_pedidas(configuracao):
    registro = plataformas_perfil.registro()
    for chave in ("instagram", "x", "tiktok", "privacy", "fatalfans"):
        assert chave in registro
        assert registro[chave]["estrategias"]
        assert registro[chave]["modelo"].startswith("https://")
