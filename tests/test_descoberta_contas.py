"""Descoberta de contas oficiais pelo TinyFish Fetch.

Cobre as fases: endereços montados pela tabela de sites, leitura em lote casada
pela URL, erros e limites sem travar, links da bio como sugestão, reserva no
SerpApi só para inconclusivo e só com cota, e consumo por etapa.
"""

import json
from unittest.mock import patch

import httpx
import pytest

from app import db
from app.core import autenticacao, descoberta_contas, limite_taxa, perfis_monitorados, tinyfish


@pytest.fixture()
def criadora(tmp_path, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "")
    monkeypatch.setenv("TINYFISH_API_KEY", "chave-teste")
    with patch.object(db, "CAMINHO_DB", tmp_path / "descoberta.db"):
        db.iniciar_banco()
        user_id = db.criar_usuario(
            "criadora_descoberta",
            "criadora_descoberta@example.com",
            autenticacao.hash_senha("senha-teste-descoberta"),
            public_name="Mari",
            public_handle="marianax",
        )
        db.confirmar_email(user_id)
        yield user_id


def _fetch_ok(urls, marcar=None, links_por_url=None):
    def fetch(urls_recebidas, **kwargs):
        results, errors = [], []
        for url in urls_recebidas:
            if marcar is not None and not marcar(url):
                errors.append({"url": url, "error": "page_not_found"})
                continue
            results.append(
                {
                    "url": url,
                    "title": "Mari Oficial",
                    "text": "@marianax",
                    "links": list((links_por_url or {}).get(url, [])),
                }
            )
        return {"results": results, "errors": errors, "urls_consultadas": len(urls_recebidas)}

    return fetch


def test_uma_chamada_de_fetch_cobre_todos_os_sites_oficiais(criadora):
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.append(list(urls))
        return _fetch_ok(urls)(urls, **kwargs)

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("@Marianax", criadora)

    assert len(chamadas) == 1
    assert len(chamadas[0]) == len(perfis_monitorados.PLATAFORMAS_OFERECIDAS)
    assert dados["consumo"]["tinyfish_fetch"] == 10
    assert dados["consumo"]["serpapi"] == 0
    assert {item["plataforma"] for item in dados["encontrados"]} == set(
        perfis_monitorados.PLATAFORMAS_OFERECIDAS
    )
    # Sem SerpApi: tudo foi resolvido pelo Fetch.
    assert all(
        item["provedor"] == descoberta_contas.PROVEDOR_FETCH
        for item in dados["encontrados"]
    )


def test_resposta_casa_pela_url_e_nao_pela_posicao(criadora):
    def fetch(urls, **kwargs):
        results = []
        for url in reversed(urls):
            results.append(
                {
                    "url": url,
                    "title": "Perfil " + url.split("/")[2],
                    "text": "@marianax",
                    "links": [],
                }
            )
        return {"results": results, "errors": [], "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("marianax", criadora)

    por_plataforma = {item["plataforma"]: item for item in dados["encontrados"]}
    assert "instagram" in por_plataforma["instagram"]["nome"]
    assert "tiktok" in por_plataforma["tiktok"]["nome"]
    assert por_plataforma["instagram"]["nome"] == "Perfil instagram.com"


def test_404_e_nao_encontrado_e_login_e_inconclusivo(criadora):
    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url:
                results.append(
                    {"url": url, "title": "Mari", "text": "@marianax", "links": []}
                )
            elif "x.com" in url:
                errors.append({"url": url, "error": "login_required"})
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("marianax", criadora)

    assert [item["plataforma"] for item in dados["encontrados"]] == ["instagram"]
    assert "X (Twitter)" in dados["inconclusivas"]
    assert "Privacy" in dados["nao_encontradas"]
    guardados = {
        item["plataforma"]: item["status"]
        for item in db.listar_perfil_descoberta(criadora)
    }
    assert guardados["instagram"] == descoberta_contas.STATUS_ENCONTRADA
    assert guardados["x"] == descoberta_contas.STATUS_INCONCLUSIVA
    assert guardados["privacy"] == descoberta_contas.STATUS_NAO_ENCONTRADA


def test_pagina_de_perfil_indisponivel_nao_vira_conta(criadora):
    """"Profile isn't available" não é conta: o @morph1ne não existe."""

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url:
                results.append(
                    {
                        "url": url,
                        "title": "Profile isn't available • Instagram",
                        "text": "@morph1ne",
                        "links": [],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("morph1ne", criadora)

    assert dados["encontrados"] == []
    assert dados["sugestoes"] == []
    assert "Instagram" in dados["nao_encontradas"]
    assert "Instagram" not in dados["inconclusivas"]
    assert dados["aviso"]
    guardados = {
        item["plataforma"]: item["status"]
        for item in db.listar_perfil_descoberta(criadora)
    }
    assert guardados["instagram"] == descoberta_contas.STATUS_NAO_ENCONTRADA


def test_pagina_de_tiktok_sem_conta_nao_vira_conta(criadora):
    """"Couldn't find this account" no TikTok não é conta."""

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "tiktok.com" in url:
                results.append(
                    {
                        "url": url,
                        # A página real usa apóstrofo tipográfico no título.
                        "title": (
                            "Couldn\u2019t find this account. Visit TikTok to "
                            "discover more trending creators, hashtags, and sounds."
                        ),
                        "text": "@morph1ne",
                        "links": [],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("morph1ne", criadora)

    assert dados["encontrados"] == []
    assert dados["sugestoes"] == []
    assert "TikTok" in dados["nao_encontradas"]
    assert "TikTok" not in dados["inconclusivas"]
    assert dados["aviso"]
    guardados = {
        item["plataforma"]: item["status"]
        for item in db.listar_perfil_descoberta(criadora)
    }
    assert guardados["tiktok"] == descoberta_contas.STATUS_NAO_ENCONTRADA


def test_titulo_generico_com_texto_de_conta_inexistente_nao_vira_conta(criadora):
    """Título genérico ("TikTok - Make Your Day") com erro no corpo não é conta."""

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "tiktok.com" in url:
                results.append(
                    {
                        "url": url,
                        "title": "TikTok - Make Your Day",
                        "text": (
                            "Couldn't find this account. Visit TikTok to discover "
                            "more trending creators, hashtags, and sounds. @morph1ne"
                        ),
                        "links": [],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("morph1ne", criadora)

    assert dados["encontrados"] == []
    assert "TikTok" in dados["nao_encontradas"]
    assert dados["aviso"]


def test_pagina_bloqueada_da_privacy_nao_vira_conta(criadora):
    """"Acesso Bloqueado — Privacy" não é a conta: o @ só está no endereço."""

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "privacy.com.br" in url:
                results.append(
                    {
                        "url": url,
                        "final_url": (
                            "https://privacy.com.br/auth?route=sign-in"
                            "&returnUrl=%2Fcheckout%2Fmorph1ne"
                        ),
                        "title": "Acesso Bloqueado — Privacy",
                        "text": (
                            "Acesso Bloqueado · 403. Sua solicitação foi "
                            "bloqueada. Nosso sistema de segurança identificou "
                            "um comportamento incomum."
                        ),
                        "links": [],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("morph1ne", criadora)

    assert dados["encontrados"] == []
    assert dados["sugestoes"] == []
    assert "Privacy" in dados["inconclusivas"]
    assert "Privacy" not in dados["nao_encontradas"]
    assert dados["aviso"]
    guardados = {
        item["plataforma"]: item["status"]
        for item in db.listar_perfil_descoberta(criadora)
    }
    assert guardados["privacy"] == descoberta_contas.STATUS_INCONCLUSIVA


def test_pagina_generica_da_privacy_com_o_arroba_so_no_endereco_nao_vira_conta(
    criadora,
):
    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "privacy.com.br" in url:
                results.append(
                    {
                        "url": url,
                        "title": "Privacy",
                        "text": "Venda conteúdo exclusivo e receba em dia.",
                        "links": [],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with patch.object(tinyfish, "buscar_paginas", side_effect=fetch):
        dados = descoberta_contas.descobrir("morph1ne", criadora)

    assert dados["encontrados"] == []
    assert "Privacy" in dados["inconclusivas"]


def test_limite_do_fetch_nao_trava_a_descoberta(criadora):
    for erro in (
        tinyfish.TinyFishLimiteTaxa("HTTP 429", retry_after=60),
        tinyfish.TinyFishSemCreditos("sem saldo"),
        tinyfish.TinyFishLimiteDiario("limite diário"),
    ):
        with patch.object(tinyfish, "buscar_paginas", side_effect=erro):
            dados = descoberta_contas.descobrir("marianax", criadora)
        assert dados["ok"] is True
        assert dados["encontrados"] == []
        assert dados["aviso"]
        assert len(dados["inconclusivas"]) == 10


def test_links_da_bio_viram_sugestoes(criadora):
    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url:
                # Página comum traz sugestões e rodapé: não podem virar conta.
                results.append(
                    {
                        "url": url,
                        "title": "Mari",
                        "text": "@marianax",
                        "links": [
                            "https://instagram.com/conta_sugerida",
                            "https://facebook.com/outra_conta",
                            "https://linktr.ee/marianax",
                        ],
                    }
                )
            elif "linktr.ee" in url:
                # Página de bio: os links foram escolhidos pela criadora.
                results.append(
                    {
                        "url": url,
                        "title": "Mari",
                        "text": "links da Mari",
                        "links": [
                            "https://onlyfans.com/mari.oficial",
                            "https://linktr.ee/login",
                        ],
                    }
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {
            "results": results,
            "errors": errors,
            "urls_consultadas": len(urls),
        }

    with (
        patch.object(tinyfish, "buscar_paginas", side_effect=fetch),
        patch.object(
            descoberta_contas,
            "urls_candidatas",
            lambda arroba, alvos=None: [
                {
                    "plataforma": "instagram",
                    "plataforma_nome": "Instagram",
                    "arroba": "marianax",
                    "url": "https://instagram.com/marianax",
                },
                {
                    "plataforma": "linktree",
                    "plataforma_nome": "Linktree",
                    "arroba": "marianax",
                    "url": "https://linktr.ee/marianax",
                },
            ],
        ),
    ):
        dados = descoberta_contas.descobrir("marianax", criadora)

    sugeridas = {(item["plataforma"], item["arroba"]) for item in dados["sugestoes"]}
    assert sugeridas == {("onlyfans", "mari.oficial")}
    assert all(item["id"] for item in dados["sugestoes"])


def test_fallback_serpapi_so_para_inconclusivo_e_so_com_cota(criadora, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "chave-serpapi")

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url:
                results.append({"url": url, "title": "Mari", "text": "@marianax", "links": []})
            elif "x.com" in url:
                errors.append({"url": url, "error": "bot_blocked"})
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    consultadas = []

    def consultar(plataforma, arroba, **kwargs):
        consultadas.append(plataforma)
        return {
            "estado": "encontrado",
            "nome": "Mari no X",
            "link": f"https://x.com/{arroba}",
            "foto": "",
            "fonte": "Google (SerpApi)",
        }

    with (
        patch.object(tinyfish, "buscar_paginas", side_effect=fetch),
        patch("app.core.serpapi.obter_status_conta", return_value={"total_searches_left": 5}),
        patch.object(descoberta_contas.perfil_publico, "consultar", side_effect=consultar),
    ):
        dados = descoberta_contas.descobrir("marianax", criadora)

    assert consultadas == ["x"]
    assert dados["consumo"]["serpapi"] == 1
    x = next(item for item in dados["encontrados"] if item["plataforma"] == "x")
    assert x["provedor"] == descoberta_contas.PROVEDOR_SERPAPI

    # Cota zerada em cache: não chama o SerpApi de novo.
    db.salvar_configuracao(
        descoberta_contas.CHAVE_COTA_SERPAPI,
        json.dumps(
            {
                "em": __import__("datetime")
                .datetime.now(__import__("datetime").timezone.utc)
                .isoformat(),
                "restantes": 0,
            }
        ),
    )
    consultadas.clear()
    with (
        patch.object(tinyfish, "buscar_paginas", side_effect=fetch),
        patch.object(descoberta_contas.perfil_publico, "consultar", side_effect=consultar) as chamada,
    ):
        dados = descoberta_contas.descobrir("marianax", criadora)
    assert not chamada.called
    assert dados["consumo"]["serpapi"] == 0


def test_tinyfish_fetch_usa_post_e_conta_urls(monkeypatch):
    monkeypatch.setenv("TINYFISH_API_KEY", "segredo")
    limite_taxa.configurar(limite_taxa.Limitador(limite_taxa.StoreMemoria()))
    resposta = httpx.Response(
        200,
        json={
            "results": [
                {"url": "https://instagram.com/marianax", "title": "Mari", "text": "@marianax"}
            ],
            "errors": [{"url": "https://x.com/marianax", "error": "page_not_found"}],
        },
        request=httpx.Request("POST", tinyfish.FETCH_URL),
    )
    try:
        with patch.object(tinyfish.httpx, "post", return_value=resposta) as post:
            dados = tinyfish.buscar_paginas(
                ["https://instagram.com/marianax", "https://x.com/marianax"],
                finalidade="conferir perfis",
            )
    finally:
        limite_taxa.configurar(None)

    assert dados["urls_consultadas"] == 2
    assert dados["results"][0]["url"] == "https://instagram.com/marianax"
    assert dados["errors"][0]["url"] == "https://x.com/marianax"
    chamada = post.call_args
    assert chamada.args[0] == tinyfish.FETCH_URL
    assert chamada.kwargs["headers"] == {"X-API-Key": "segredo"}
    assert chamada.kwargs["json"]["format"] == "markdown"
    assert chamada.kwargs["json"]["links"] is True
    assert chamada.kwargs["json"]["per_url_timeout_ms"] == 45000
    assert len(chamada.kwargs["json"]["urls"]) == 2


def test_tinyfish_fetch_429_respeita_retry_after_e_402_e_saldo(monkeypatch):
    monkeypatch.setenv("TINYFISH_API_KEY", "segredo")
    limite_taxa.configurar(limite_taxa.Limitador(limite_taxa.StoreMemoria()))
    r429 = httpx.Response(
        429,
        headers={"Retry-After": "30"},
        json={},
        request=httpx.Request("POST", tinyfish.FETCH_URL),
    )
    r402 = httpx.Response(
        402,
        json={"code": "INSUFFICIENT_CREDITS"},
        request=httpx.Request("POST", tinyfish.FETCH_URL),
    )
    try:
        with (
            patch.object(tinyfish.httpx, "post", return_value=r429) as post,
            patch.object(tinyfish.time, "sleep") as dormir,
        ):
            with pytest.raises(tinyfish.TinyFishLimiteTaxa) as erro:
                tinyfish.buscar_paginas(["https://x.com/marianax"])
        assert post.call_count == 1
        assert erro.value.retry_after == 30
        assert not dormir.called

        with patch.object(tinyfish.httpx, "post", return_value=r402):
            with pytest.raises(tinyfish.TinyFishSemCreditos):
                tinyfish.buscar_paginas(["https://x.com/marianax"])
    finally:
        limite_taxa.configurar(None)


def test_consumo_por_etapa_agrupa_por_provedor(criadora):
    db.registrar_consumo_api(criadora, "Descoberta de contas", "tinyfish_fetch", 10)
    db.registrar_consumo_api(criadora, "Descoberta de contas", "serpapi", 2)
    db.registrar_consumo_api(criadora, "Primeira busca", "tinyfish_search", 15)
    db.registrar_consumo_api(criadora, "Primeira busca", "serpapi", 3)
    linhas = {
        linha["etapa"]: linha for linha in db.consumo_api_por_cadastro(7)
    }
    descoberta = linhas["Descoberta de contas"]
    assert descoberta["tinyfish_fetch"] == 10
    assert descoberta["serpapi"] == 2
    assert descoberta["tinyfish_search"] == 0
    primeira = linhas["Primeira busca"]
    assert primeira["tinyfish_search"] == 15
    assert primeira["serpapi"] == 3
    assert primeira["total"] == 18
    hoje = db.consumo_api_hoje()
    assert hoje["tinyfish_fetch"] == 10
    assert hoje["tinyfish_search"] == 15
    assert hoje["serpapi"] == 5
