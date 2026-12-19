"""Painel e fila de revisão (fase 4).

Cobre o aceite: nada de outra criadora aparece (nem por GET, nem por POST), 20
itens cabem no celular sem rolagem lateral, e cada ação atualiza os contadores
de domínio, com desfazer.
"""

import json
import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

SENHA = "senha-teste-revisao"
LIMIAR = 30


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


def _semear(criadora_id, itens):
    execucao_id = db.criar_busca_execucao(criadora_id, "tinyfish", [])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao_id,
        [
            {
                "url_normalizada": item["url"],
                "dominio": item.get("dominio") or "site-vazado.com",
                "titulo": item.get("titulo") or item["url"],
                "trecho": item.get("trecho") or "trecho do resultado",
                "provedor": item.get("engine") or "tinyfish",
                "origem": item.get("engine") or "tinyfish",
                "nota": item.get("nota", 80),
                "motivos": item.get("motivos") or ["nome aparece no título"],
                "classificacao": "provavel_vazamento",
                "chave_grupo": item.get("chave_grupo") or "",
                "tipo_fonte": item.get("tipo_fonte"),
                "resposta_bruta": {},
            }
            for item in itens
        ],
    )


@pytest.fixture()
def ambiente(tmp_path):
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "revisao.db"),
        patch.dict(
            os.environ,
            {
                "SERPAPI_API_KEY": "",
                "TINYFISH_API_KEY": "",
                "REDIS_URL": "",
                "COMPARACAO_IMAGEM_ATIVA": "false",
            },
        ),
    ):
        db.iniciar_banco()
        ana = db.criar_usuario(
            "ana_revisao",
            "ana_revisao@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        bia = db.criar_usuario(
            "bia_revisao",
            "bia_revisao@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="biaanax",
        )
        db.confirmar_email(ana)
        db.confirmar_email(bia)
        db.semear_dominios(
            [
                {
                    "dominio": "site-vazado.com",
                    "tipo": "hospedagem_arquivos",
                    "status": "aprovado",
                }
            ]
        )
        with TestClient(app) as cliente:
            _entrar(cliente, "ana_revisao")
            yield SimpleNamespace(cliente=cliente, ana=ana, bia=bia)


def _ids(criadora_id):
    return {
        linha["url"]: linha["id"] for linha in db.listar_candidatos(criadora_id)
    }


def _acao(cliente, ids, status):
    token = _csrf(cliente.get("/revisao").text)
    return cliente.post(
        "/revisao/acao",
        data={"csrf_token": token, "ids": ids, "status": status, "target_user_id": 0},
        headers={"Accept": "application/json"},
    )


# --------------------------------------------------------------- isolamento


def test_criadora_nao_ve_candidatos_de_outra(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/ana", "nota": 90}])
    _semear(ambiente.bia, [{"url": "https://site-vazado.com/bia", "nota": 95}])

    pagina = ambiente.cliente.get("/revisao")
    assert pagina.status_code == 200
    assert "https://site-vazado.com/ana" in pagina.text
    assert "https://site-vazado.com/bia" not in pagina.text


def test_nao_sei_guarda_mensagem_opcional_para_a_equipe(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/ana", "nota": 90}])
    candidato_id = _ids(ambiente.ana)["https://site-vazado.com/ana"]
    token = _csrf(ambiente.cliente.get("/revisao").text)
    resposta = ambiente.cliente.post(
        "/revisao/acao",
        data={
            "csrf_token": token,
            "ids": candidato_id,
            "status": "unsure",
            "observacao": "Acho que é uma foto antiga minha.",
            "target_user_id": 0,
        },
        headers={"Accept": "application/json"},
    )
    assert resposta.status_code == 200
    assert resposta.json()["observacao_salva"] is True
    guardado = db.obter_candidato(candidato_id, ambiente.ana)
    assert guardado["status"] == "unsure"
    assert guardado["nota_criadora"] == "Acho que é uma foto antiga minha."

    # A criadora não vê a própria mensagem; a equipe vê na fila.
    assert "Acho que é uma foto antiga minha." not in ambiente.cliente.get(
        "/revisao?status=unsure"
    ).text
    admin_id = db.criar_usuario(
        "admin_revisao",
        "admin_revisao@example.com",
        autenticacao.hash_senha(SENHA),
    )
    db.confirmar_email(admin_id)
    db.atualizar_perfil_usuario(admin_id, "admin")
    with TestClient(app) as admin:
        _entrar(admin, "admin_revisao")
        equipe = admin.get(
            f"/revisao?status=unsure&target_user_id={ambiente.ana}"
        )
    assert "Mensagem da criadora no “não sei”" in equipe.text
    assert "Acho que é uma foto antiga minha." in equipe.text


def test_acao_em_candidato_alheio_da_404(ambiente):
    _semear(ambiente.bia, [{"url": "https://site-vazado.com/bia", "nota": 95}])
    alheio = _ids(ambiente.bia)["https://site-vazado.com/bia"]

    resposta = _acao(ambiente.cliente, [alheio], "leaked")
    assert resposta.status_code == 404
    assert db.obter_candidato(alheio, ambiente.bia)["status"] == "pending"


# ------------------------------------------------------------- ações e mapa


def test_acoes_mapeiam_status_e_contadores_do_dominio(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/um", "nota": 90},
            {"url": "https://site-vazado.com/dois", "nota": 80},
            {"url": "https://site-vazado.com/tres", "nota": 70},
        ],
    )
    ids = _ids(ambiente.ana)

    assert _acao(ambiente.cliente, [ids["https://site-vazado.com/um"]], "leaked").json()["ok"]
    assert _acao(ambiente.cliente, [ids["https://site-vazado.com/dois"]], "not_me").json()["ok"]
    assert _acao(ambiente.cliente, [ids["https://site-vazado.com/tres"]], "unsure").json()["ok"]

    assert db.obter_candidato(ids["https://site-vazado.com/um"], ambiente.ana)["status"] == "leaked"
    assert db.obter_candidato(ids["https://site-vazado.com/dois"], ambiente.ana)["status"] == "not_me"
    assert db.obter_candidato(ids["https://site-vazado.com/tres"], ambiente.ana)["status"] == "unsure"
    dominio = db.obter_dominio_suspeito("site-vazado.com")
    assert dominio["n_confirmados"] == 1
    assert dominio["n_falsos"] == 1
    assert db.site_vazado_existe(ambiente.ana, "https://site-vazado.com/um")


def test_desfazer_volta_status_contadores_e_relato(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/um", "nota": 90}])
    candidato_id = _ids(ambiente.ana)["https://site-vazado.com/um"]

    salvo = _acao(ambiente.cliente, [candidato_id], "leaked").json()
    assert db.obter_candidato(candidato_id, ambiente.ana)["status"] == "leaked"

    token = _csrf(ambiente.cliente.get("/revisao?status=leaked").text)
    resposta = ambiente.cliente.post(
        "/revisao/desfazer",
        data={
            "csrf_token": token,
            "anteriores": json.dumps(salvo["anteriores"]),
            "leaks_criados": json.dumps(salvo["leaks_criados"]),
            "target_user_id": 0,
        },
        headers={"Accept": "application/json"},
    )
    assert resposta.status_code == 200
    assert resposta.json()["revertidos"] == 1
    assert db.obter_candidato(candidato_id, ambiente.ana)["status"] == "pending"
    assert not db.site_vazado_existe(ambiente.ana, "https://site-vazado.com/um")
    assert db.obter_dominio_suspeito("site-vazado.com")["n_confirmados"] == 0


def test_minha_pagina_cadastra_e_desfazer_remove(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/pagina", "nota": 90}])
    candidato_id = _ids(ambiente.ana)["https://site-vazado.com/pagina"]

    salvo = _acao(ambiente.cliente, [candidato_id], "official").json()
    assert salvo["paginas_criadas"] == [
        {
            "pagina": "https://site-vazado.com/pagina",
            "url": "https://site-vazado.com/pagina",
        }
    ]
    assert [item["url"] for item in db.listar_paginas_oficiais(ambiente.ana)] == [
        "https://site-vazado.com/pagina"
    ]
    assert db.obter_candidato(candidato_id, ambiente.ana)["status"] == "official"

    token = _csrf(ambiente.cliente.get("/revisao").text)
    resposta = ambiente.cliente.post(
        "/revisao/desfazer",
        data={
            "csrf_token": token,
            "anteriores": json.dumps(salvo["anteriores"]),
            "leaks_criados": "[]",
            "paginas_criadas": json.dumps(salvo["paginas_criadas"]),
            "target_user_id": 0,
        },
        headers={"Accept": "application/json"},
    )
    assert resposta.status_code == 200
    assert db.listar_paginas_oficiais(ambiente.ana) == []
    assert db.obter_candidato(candidato_id, ambiente.ana)["status"] == "pending"


def test_sugere_ignorar_dominio_apos_tres_nao_e(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/1", "nota": 90},
            {"url": "https://site-vazado.com/2", "nota": 80},
            {"url": "https://site-vazado.com/3", "nota": 70},
        ],
    )
    ids = _ids(ambiente.ana)
    for numero in (1, 2):
        assert _acao(ambiente.cliente, [ids[f"https://site-vazado.com/{numero}"]], "not_me").json()["ok"]
    terceira = _acao(ambiente.cliente, [ids["https://site-vazado.com/3"]], "not_me").json()
    assert terceira["sugerir_ignorar"] == {"dominio": "site-vazado.com", "total": 3}

    token = _csrf(ambiente.cliente.get("/revisao").text)
    ambiente.cliente.post(
        "/revisao/ignorar-dominio",
        data={"csrf_token": token, "dominio": "site-vazado.com", "target_user_id": 0},
        follow_redirects=False,
    )
    assert db.dominio_ignorado("site-vazado.com")


# --------------------------------------------------------- agrupar e filtrar


def test_mesma_chave_grupo_vira_um_card(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://site-vazado.com/album/a1",
                "dominio": "site-vazado.com",
                "chave_grupo": "album-1",
                "nota": 90,
            },
            {
                "url": "https://outro-site.com/albums/a1",
                "dominio": "outro-site.com",
                "chave_grupo": "album-1",
                "nota": 85,
            },
        ],
    )

    pagina = ambiente.cliente.get("/revisao").text
    assert pagina.count("data-card-revisao") == 1
    assert "Mesmo álbum em outros 1 site(s)" in pagina


def test_filtros_por_provedor_e_nota(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/tiny", "nota": 90, "engine": "tinyfish"},
            {"url": "https://site-vazado.com/serp", "nota": 90, "engine": "serpapi"},
            {"url": "https://site-vazado.com/baixo", "nota": 10, "engine": "tinyfish"},
        ],
    )

    sem_filtro = ambiente.cliente.get("/revisao").text
    assert "site-vazado.com/tiny" in sem_filtro
    assert "site-vazado.com/serp" in sem_filtro
    assert "site-vazado.com/baixo" not in sem_filtro

    so_serpapi = ambiente.cliente.get("/revisao?engine=serpapi").text
    assert "site-vazado.com/serp" in so_serpapi
    assert "site-vazado.com/tiny" not in so_serpapi

    inclui_baixo = ambiente.cliente.get("/revisao?nota=10").text
    assert "site-vazado.com/baixo" in inclui_baixo


def test_paginacao_de_dez_cards(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": f"https://site-vazado.com/p{item}", "nota": 90 - item}
            for item in range(12)
        ],
    )

    primeira = ambiente.cliente.get("/revisao").text
    assert primeira.count("data-card-revisao") == 10
    assert "Página 1 de 2" in primeira

    segunda = ambiente.cliente.get("/revisao?pagina=2").text
    assert segunda.count("data-card-revisao") == 2


def test_vinte_itens_sem_rolagem_lateral(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": f"https://site-vazado.com/longo/{item}",
                "titulo": "Título muito comprido " * 6,
                "nota": 90 - item,
            }
            for item in range(20)
        ],
    )
    fila = ambiente.cliente.get("/revisao")
    assert fila.status_code == 200
    # Nenhuma tabela ou largura fixa que force rolagem no celular.
    assert "<table" not in fila.text
    assert "min-w-0" in fila.text
    assert "break-words" in fila.text


# --------------------------------------------------------------- painel/etc


def test_painel_conta_fila_e_varreduras(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/1", "nota": 90},
            {"url": "https://site-vazado.com/2", "nota": 80},
        ],
    )
    candidato_id = _ids(ambiente.ana)["https://site-vazado.com/1"]
    _acao(ambiente.cliente, [candidato_id], "leaked")

    painel = ambiente.cliente.get("/")
    assert painel.status_code == 200
    assert "Sua situação" in painel.text
    assert "Precisa de você" in painel.text
    assert "O que fazer agora" in painel.text
    assert "Ainda no ar" in painel.text
    assert "Comece por 1" in painel.text
    assert "Última busca" in painel.text


def test_situacao_da_remocao_muda_no_painel(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/1", "nota": 90}])
    candidato_id = _ids(ambiente.ana)["https://site-vazado.com/1"]
    _acao(ambiente.cliente, [candidato_id], "leaked")

    token = _csrf(ambiente.cliente.get("/revisao?status=leaked").text)
    ambiente.cliente.post(
        f"/revisao/{candidato_id}/remocao",
        data={
            "csrf_token": token,
            "situacao": "em_remocao",
            "status": "leaked",
            "target_user_id": 0,
        },
        follow_redirects=False,
    )
    assert db.situacoes_leaks(ambiente.ana)["https://site-vazado.com/1"] == "em_remocao"
    assert db.contar_painel_revisao(ambiente.ana, LIMIAR)["em_remocao"] == 1
    # O contador da aba "No ar" segue a lista: o item ainda está lá.
    no_ar = ambiente.cliente.get("/revisao?status=leaked").text
    assert "No ar (1)" in no_ar
    assert "https://site-vazado.com/1" in no_ar


def test_link_externo_so_aparece_com_aviso(ambiente):
    _semear(ambiente.ana, [{"url": "https://site-vazado.com/1", "nota": 90}])
    pagina = ambiente.cliente.get("/revisao").text
    assert "Abrir site (pode conter conteúdo adulto)" in pagina
    assert 'rel="noopener noreferrer nofollow"' in pagina
    assert pagina.index("pode conter conteúdo adulto") < pagina.index(
        'href="https://site-vazado.com/1"'
    )


def test_ordem_sugerida_poe_pagina_parecida_e_imagem_primeiro(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://site-vazado.com/sem-imagem",
                "titulo": "Ana sem imagem",
                "nota": 95,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
            {
                "url": "https://site-vazado.com/com-imagem",
                "titulo": "Ana com imagem",
                "nota": 60,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
            {
                "url": "https://instagram.com/ana_anax",
                "titulo": "Ana Anax",
                "nota": 50,
                "motivos": ["@anaanax aparece no título ou na URL"],
                "tipo_fonte": {
                    "tipo_fonte": "rede_social",
                    "plataforma": "instagram",
                    "perfil_arroba": "ana_anax",
                    "tipo_pagina": "perfil",
                    "relacao_perfil": "parecido",
                },
            },
        ],
    )
    com_imagem = _ids(ambiente.ana)["https://site-vazado.com/com-imagem"]
    db.salvar_avaliacao_candidato(
        com_imagem,
        ambiente.ana,
        nota_texto=60,
        nota_imagem=90,
        nota_final=85,
        faixa="validado",
        decisao_maquina="validado",
    )

    pagina = ambiente.cliente.get("/revisao").text
    parecida = pagina.index("https://instagram.com/ana_anax")
    imagem = pagina.index("https://site-vazado.com/com-imagem")
    sem_imagem = pagina.index("https://site-vazado.com/sem-imagem")
    assert parecida < imagem < sem_imagem
    assert "Pode ser sua página" in pagina


def test_sinal_forte_nao_some_abaixo_da_nota_minima(ambiente):
    """A ordem sugerida não perde a pista forte só porque a nota é baixa."""
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://instagram.com/ana_anax",
                "nota": 5,
                "motivos": [],
                "tipo_fonte": {
                    "tipo_fonte": "rede_social",
                    "plataforma": "instagram",
                    "perfil_arroba": "ana_anax",
                    "tipo_pagina": "perfil",
                    "relacao_perfil": "parecido",
                },
            },
            {
                "url": "https://site-vazado.com/nome-baixo",
                "titulo": "Ana no site",
                "nota": 5,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
        ],
    )

    sugerida = ambiente.cliente.get("/revisao").text
    assert "https://instagram.com/ana_anax" in sugerida
    assert "https://site-vazado.com/nome-baixo" in sugerida
    assert "Pode ser sua página" in sugerida

    por_nota = ambiente.cliente.get("/revisao?ordem=nota").text
    assert "https://instagram.com/ana_anax" not in por_nota
    assert "https://site-vazado.com/nome-baixo" not in por_nota


def test_faixas_contam_e_filtram_a_fila(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://instagram.com/ana_anax",
                "nota": 5,
                "motivos": [],
                "tipo_fonte": {
                    "tipo_fonte": "rede_social",
                    "plataforma": "instagram",
                    "perfil_arroba": "ana_anax",
                    "tipo_pagina": "perfil",
                    "relacao_perfil": "parecido",
                },
            },
            {
                "url": "https://site-vazado.com/nome-imagem",
                "nota": 70,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
            {
                "url": "https://site-vazado.com/so-nome",
                "nota": 70,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
        ],
    )
    ids = _ids(ambiente.ana)
    db.salvar_avaliacao_candidato(
        ids["https://site-vazado.com/nome-imagem"],
        ambiente.ana,
        nota_texto=70,
        nota_imagem=90,
        nota_final=85,
        faixa="validado",
    )

    # A criadora tem uma fila só: as faixas não são um segundo conjunto de
    # filtros na tela dela, e sim uma pista por card.
    pagina = ambiente.cliente.get("/revisao").text
    assert "Pode ser sua página" in pagina
    assert "Pode ser sua página (1)" not in pagina
    assert "Nome e imagem parecidos (1)" not in pagina

    # A equipe filtra a pista no seletor do formulário, com as contagens.
    admin_id = db.criar_usuario(
        "admin_revisao_faixas",
        "admin_revisao_faixas@example.com",
        autenticacao.hash_senha(SENHA),
    )
    db.confirmar_email(admin_id)
    db.atualizar_perfil_usuario(admin_id, "admin")
    with TestClient(app) as admin:
        _entrar(admin, "admin_revisao_faixas")
        equipe = admin.get(f"/revisao?target_user_id={ambiente.ana}").text
    assert "Pode ser sua página (1)" in equipe
    assert "Nome e imagem parecidos (1)" in equipe
    assert "Nome parecido, imagem diferente (1)" in equipe

    so_faixa_2 = ambiente.cliente.get("/revisao?faixa=2").text
    assert "https://site-vazado.com/so-nome" in so_faixa_2
    assert "https://site-vazado.com/nome-imagem" not in so_faixa_2
    assert "https://instagram.com/ana_anax" not in so_faixa_2

    so_faixa_0 = ambiente.cliente.get("/revisao?faixa=0").text
    assert "https://instagram.com/ana_anax" in so_faixa_0
    assert "https://site-vazado.com/so-nome" not in so_faixa_0


def test_contadores_das_abas_seguem_os_mesmos_filtros_da_lista(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/fora", "nota": 90},
            {"url": "https://site-vazado.com/baixo", "nota": 10},
            {
                "url": "https://instagram.com/outra_pessoa",
                "nota": 90,
                "tipo_fonte": {
                    "tipo_fonte": "rede_social",
                    "plataforma": "instagram",
                    "perfil_arroba": "outra_pessoa",
                    "tipo_pagina": "perfil",
                    "relacao_perfil": "sem_relacao",
                },
            },
        ],
    )

    # O perfil sem relação e o item abaixo do corte não podem contar nas abas.
    perfis = ambiente.cliente.get("/revisao?aba=perfis").text
    assert "Perfis parecidos (0)" in perfis
    assert "Novos (0)" in perfis
    # A contagem do outro tipo continua mostrando o que a aba abriria.
    assert "Para você ver (1)" in perfis
    # Trocar o estado mantém a aba de tipo escolhida.
    assert "status=leaked&aba=perfis" in perfis

    tudo = ambiente.cliente.get("/revisao").text
    assert "Novos (1)" in tudo
    assert "Para você ver (1)" in tudo
    assert "Perfis parecidos (0)" in tudo


def test_contadores_de_novos_seguem_a_regra_da_fila_em_todos_os_estados(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/fora", "nota": 90},
            {"url": "https://site-vazado.com/baixo", "nota": 10},
        ],
    )
    ids = _ids(ambiente.ana)
    _acao(ambiente.cliente, [ids["https://site-vazado.com/fora"]], "leaked")

    # Na tela de "No ar", a aba Novos continua contando só o que a fila de
    # Novos mostraria: o item abaixo do corte não soma.
    no_ar = ambiente.cliente.get("/revisao?status=leaked").text
    assert "No ar (1)" in no_ar
    assert "Novos (0)" in no_ar


def test_resumo_da_busca_mostra_a_conta_fechada_e_a_fila_atual(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/um", "nota": 90},
            {"url": "https://site-vazado.com/baixo", "nota": 10},
        ],
    )
    db.salvar_status_busca_usuario(
        ambiente.ana,
        f"vazamento_status_{ambiente.ana}",
        json.dumps(
            {
                "estado": "ok",
                "iniciado": 1,
                "fim": 2,
                "resumo": {
                    "unicos": 679,
                    "novos": 0,
                    "atualizados": 1,
                    "oficiais": 9,
                    "descartados": 670,
                },
            }
        ),
    )
    pagina = ambiente.cliente.get("/revisao").text
    assert "679 resultado(s) único(s)" in pagina
    assert "0 novo(s) na Revisão" in pagina
    assert "1 já conhecido(s) atualizado(s)" in pagina
    assert "9 página(s) sua(s) fora da Revisão" in pagina
    assert "670 descartado(s)" in pagina
    # O número da fila bate com a aba Novos logo abaixo.
    assert "Novos (1)" in pagina
    assert "Na fila de Novos agora: <strong>1</strong>" in pagina


def test_aba_oficiais_mostra_paginas_cadastradas(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://instagram.com/anaanax",
                "titulo": "Ana Anax",
                "nota": 80,
                "tipo_fonte": {
                    "tipo_fonte": "rede_social",
                    "plataforma": "instagram",
                    "perfil_arroba": "anaanax",
                    "tipo_pagina": "perfil",
                    "relacao_perfil": "igual",
                },
            }
        ],
    )

    pagina = ambiente.cliente.get("/revisao").text
    assert "Oficiais (1)" in pagina

    oficiais = ambiente.cliente.get("/revisao?status=official").text
    assert "Esta página já está cadastrada como sua" in oficiais
    assert 'name="status" value="leaked"' not in oficiais


def test_decisao_em_lote_abre_os_ids_do_card(ambiente):
    _semear(
        ambiente.ana,
        [
            {"url": "https://site-vazado.com/a", "nota": 90},
            {"url": "https://site-vazado.com/b", "nota": 90},
        ],
    )
    ids = _ids(ambiente.ana)
    pagina = ambiente.cliente.get("/revisao").text
    assert 'id="revisao-lote"' in pagina
    assert 'form="revisao-lote"' in pagina

    token = _csrf(pagina)
    resposta = ambiente.cliente.post(
        "/revisao/acao",
        data={
            "csrf_token": token,
            "target_user_id": ambiente.ana,
            "status": "leaked",
            "grupos": [
                f"{ids['https://site-vazado.com/a']},"
                f"{ids['https://site-vazado.com/b']}"
            ],
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303

    status = {linha["url"]: linha["status"] for linha in db.listar_candidatos(ambiente.ana)}
    assert status["https://site-vazado.com/a"] == "leaked"
    assert status["https://site-vazado.com/b"] == "leaked"


def test_diluir_dominios_nao_repete_o_mesmo_site_seguido():
    from app.core import revisao as revisao_core

    grupos = [
        {"principal": {"dominio": dominio}, "outros": [], "ids": []}
        for dominio in ("a.com", "a.com", "b.com", "c.com")
    ]
    ordem = [grupo["principal"]["dominio"] for grupo in revisao_core.diluir_dominios(grupos)]
    assert ordem[0] == "a.com"
    assert all(ordem[i] != ordem[i + 1] for i in range(len(ordem) - 1))


def test_resumo_de_conversao_conta_so_o_que_foi_decidido():
    from app.core import revisao as revisao_core

    motivos = json.dumps(['nome público "Ana" aparece no resultado'])
    linhas = [
        {"status": "leaked", "motivos_json": motivos, "imagem_faixa": "sem_imagem"},
        {"status": "not_me", "motivos_json": motivos, "imagem_faixa": "sem_imagem"},
        {"status": "pending", "motivos_json": motivos, "imagem_faixa": "sem_imagem"},
        {
            "status": "pending",
            "motivos_json": "[]",
            "tipo_fonte": "rede_social",
            "relacao_perfil": "parecido",
        },
    ]
    resumo = {item["faixa"]: item for item in revisao_core.resumo_conversao(linhas)}
    assert resumo[2]["vazados"] == 1
    assert resumo[2]["descartados"] == 1
    assert resumo[2]["em_aberto"] == 1
    assert resumo[2]["taxa"] == 50
    assert resumo[0]["em_aberto"] == 1
    assert resumo[0]["taxa"] is None


def test_card_mostra_explicacao_da_imagem_e_resumo_por_faixa(ambiente):
    _semear(
        ambiente.ana,
        [
            {
                "url": "https://site-vazado.com/1",
                "nota": 90,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
            {
                "url": "https://site-vazado.com/2",
                "nota": 90,
                "motivos": ['nome público "Ana" aparece no resultado'],
            },
        ],
    )
    ids = _ids(ambiente.ana)
    db.salvar_avaliacao_candidato(
        ids["https://site-vazado.com/1"],
        ambiente.ana,
        nota_texto=90,
        nota_imagem=90,
        nota_final=90,
        faixa="validado",
        explicacao="a imagem combina com a sua referência",
    )
    db.atualizar_perfil_usuario(ambiente.ana, "admin")
    _entrar(ambiente.cliente, "ana_revisao")

    pagina = ambiente.cliente.get("/revisao").text
    assert "a imagem combina com a sua referência" in pagina

    _acao(
        ambiente.cliente,
        [ids["https://site-vazado.com/1"]],
        "leaked",
    )
    _acao(
        ambiente.cliente,
        [ids["https://site-vazado.com/2"]],
        "not_me",
    )
    resumo = ambiente.cliente.get("/revisao").text
    assert "Como cada faixa está acertando" in resumo
    assert "1 vazado(s)" in resumo
    assert "1 descartado(s)" in resumo
    assert "100% de acerto entre os decididos" in resumo
