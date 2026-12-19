"""Onboarding de 4 passos e perfis monitorados (fase 1).

Percorre o caminho HTTP real: a criadora salva perfis e variações, retoma pelo
`?passo=` e dispara a primeira busca.
"""

import json
import os
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db, main
from app.core import autenticacao, fluxo_busca, perfis_monitorados, representacao
from app.main import app

SENHA = "senha-teste-onboarding"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _autorizar(criadora_id):
    autorizacao_id = db.criar_autorizacao(
        criadora_id,
        ["monitoramento"],
        [],
        representacao.modos_padrao(),
        contrato_versao="2026-11",
        contrato_referencia="teste",
        criado_por=criadora_id,
    )
    db.assinar_autorizacao(
        autorizacao_id,
        criadora_id,
        "referencia_externa",
        contrato_versao="2026-11",
    )
    return autorizacao_id


def _entrar(cliente: TestClient, usuario: str) -> None:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": usuario, "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text


@pytest.fixture()
def criadora(tmp_path):
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "onboarding.db"),
        patch.dict(
            os.environ,
            {
                "SERPAPI_API_KEY": "",
                "TINYFISH_API_KEY": "",
                "PERFIS_MONITORADOS_LIMITE": "2",
            },
        ),
    ):
        db.iniciar_banco()
        user_id = db.criar_usuario(
            "criadora_nova",
            "criadora_nova@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        db.confirmar_email(user_id)
        _autorizar(user_id)
        with TestClient(app) as cliente:
            _entrar(cliente, "criadora_nova")
            yield SimpleNamespace(cliente=cliente, id=user_id)


def test_avatar_do_perfil_nao_pede_login(criadora):
    """O avatar público não fica atrás do login.

    Na busca do passo 1 os pedidos de imagem voltavam 303 (redirecionamento
    para o login) e as contas apareciam só com as iniciais.
    """
    with TestClient(app) as visitante:
        resposta = visitante.get("/perfil-foto/linktree/marianax", follow_redirects=False)

    assert resposta.status_code == 404
    assert "location" not in {chave.lower() for chave in resposta.headers}


def test_limite_do_dia_conta_perfis_e_nao_tentativas(criadora):
    """O limite diário vale por perfil consultado, não por estratégia.

    Uma busca do passo 1 consulta todas as plataformas de uma vez. Contando
    cada linha, uma única busca gastava o limite do dia e as contas que não
    estavam em cache deixavam de aparecer na lista.
    """
    for estrategia in ("coletor", "serpapi_site"):
        db.registrar_resolucao_perfil(
            criadora.id, "x", "marianax", estrategia, "nao_encontrado", 10
        )
    db.registrar_resolucao_perfil(
        criadora.id, "tiktok", "marianax", "oembed", "encontrado", 10
    )

    assert db.contar_resolucoes_perfil_dia(criadora.id) == 2


def test_onboarding_abre_no_passo_1_com_tres_etapas(criadora):
    pagina = criadora.cliente.get("/onboarding")
    assert pagina.status_code == 200
    assert "Passo 1 de 4" in pagina.text
    assert "aria-current=\"step\"" in pagina.text
    # Perfil e páginas são uma coisa só: não existe etapa separada de site.
    for titulo in (
        "Seu perfil e suas páginas",
        "Como seu nome aparece",
        "Suas imagens",
        "Autorizar e buscar",
    ):
        assert titulo in pagina.text
    assert "Suas páginas" in pagina.text
    assert "Onde você publica" not in pagina.text
    # Todas as plataformas oferecidas aparecem no cadastro, não só o Instagram.
    for plataforma in ("Instagram", "Privacy", "X (Twitter)", "Fatal Fans", "TikTok"):
        assert plataforma in pagina.text
    # Um cadastro só: a página é um campo do mesmo formulário de perfil.
    assert 'name="pagina_url"' in pagina.text
    assert "/onboarding/paginas" not in pagina.text


def test_onboarding_deixa_o_agendamento_semanal_ativo(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(os.environ, {"SERPAPI_API_KEY": "chave-teste"}),
        patch("app.main.consultas_vazamento.gerar_consultas_busca", return_value=[]),
        patch("app.main._executar_busca_provedor"),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert resposta.status_code == 303
    registro = db.obter_agendamento_busca(criadora.id)
    assert registro is not None
    assert int(registro["ativo"]) == 1
    assert registro["frequencia"] == "semanal"


def test_status_da_busca_expoe_o_progresso_ao_vivo(criadora):
    chave = f"vazamento_status_{criadora.id}"
    comeco = time.time()
    db.salvar_status_busca_usuario(
        criadora.id,
        chave,
        json.dumps(
            {
                "estado": "rodando",
                "iniciado": comeco,
                "consultas": ["a", "b", "c"],
                "etapa": "consulta b",
                "concluidas": 2,
                "total": 3,
                "resultados": 7,
            }
        ),
    )
    dados = criadora.cliente.get("/busca-vazamentos/status").json()
    # `iniciado` vai cru para a tela mostrar ha quanto tempo a busca roda.
    assert dados.pop("iniciado") == comeco
    assert dados == {
        "estado": "rodando",
        "etapa": "consulta b",
        "concluidas": 2,
        "total": 3,
        "resultados": 7,
        "erro": "",
    }

    # Antes da primeira consulta, o total vem da lista de consultas planejadas.
    db.salvar_status_busca_usuario(
        criadora.id,
        chave,
        json.dumps(
            {"estado": "rodando", "iniciado": time.time(), "consultas": ["a", "b"]}
        ),
    )
    inicio = criadora.cliente.get("/busca-vazamentos/status").json()
    assert inicio["total"] == 2 and inicio["concluidas"] == 0

    # Sem busca registrada o endpoint responde vazio, sem quebrar a pagina.
    db.salvar_status_busca_usuario(criadora.id, chave, "{}")
    vazio = criadora.cliente.get("/busca-vazamentos/status").json()
    assert vazio["estado"] == "" and vazio["total"] == 0


def test_passo_1_salva_perfis_e_respeita_o_limite(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram", "tiktok"],
            "arroba": ["@Marianax", "marianax"],
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert "2 perfil(is) salvo(s)." in resposta.text

    perfis = db.listar_perfis_monitorados(criadora.id)
    assert {(p["plataforma"], p["arroba"]) for p in perfis} == {
        ("instagram", "marianax"),
        ("tiktok", "marianax"),
    }
    assert all(p["status"] == "ativo" for p in perfis)

    excedente = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["youtube"],
            "arroba": ["marianax"],
        },
        follow_redirects=True,
    )
    assert "limite de 2 perfis monitorados" in excedente.text
    assert len(db.listar_perfis_monitorados(criadora.id)) == 2


def test_passo_1_preenche_o_perfil_de_busca_com_o_instagram(criadora):
    db.atualizar_perfil_busca(criadora.id, "Mari", "")
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["@Marianax"],
        },
        follow_redirects=True,
    )
    assert "1 perfil(is) salvo(s)." in resposta.text

    usuario = db.obter_usuario_por_id(criadora.id)
    assert usuario["public_name"] == "Mari"
    assert usuario["public_handle"] == "marianax"

    # Um perfil de busca ja preenchido nao e sobrescrito.
    db.atualizar_perfil_busca(criadora.id, "Mari", "outro_arroba")
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["tiktok", "instagram"],
            "arroba": ["marianax", "marianax2"],
        },
        follow_redirects=True,
    )
    assert db.obter_usuario_por_id(criadora.id)["public_handle"] == "outro_arroba"


def test_pagina_de_perfis_traz_o_modal_de_confirmacao(criadora):
    for caminho in ("/onboarding", "/configuracoes/perfis"):
        pagina = criadora.cliente.get(caminho)
        assert pagina.status_code == 200
        assert 'id="modal-confirmar-perfil"' in pagina.text
        assert "Essa é a sua conta?" in pagina.text
        assert "/static/js/perfis_confirmacao.js" in pagina.text


def test_verificar_perfil_devolve_os_dados_para_o_modal(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    perfil = {
        "plataforma": "tiktok",
        "plataforma_nome": "TikTok",
        "arroba": "marianax",
        "link": "https://tiktok.com/@marianax",
        "nome": "Mari",
        "consulta": True,
        "aviso": "",
    }
    with patch("app.main.perfil_publico.consultar", return_value=perfil):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/verificar",
            data={"csrf_token": token, "plataforma": "tiktok", "arroba": "@Marianax"},
        )

    assert resposta.status_code == 200
    assert resposta.json() == {"ok": True, "perfil": perfil}


def test_verificar_perfil_exige_csrf_e_arroba_valida(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    sem_csrf = criadora.cliente.post(
        "/onboarding/perfis/verificar",
        data={"csrf_token": "outro", "plataforma": "tiktok", "arroba": "marianax"},
    )
    assert sem_csrf.status_code == 403
    assert sem_csrf.json()["ok"] is False

    invalida = criadora.cliente.post(
        "/onboarding/perfis/verificar",
        data={"csrf_token": token, "plataforma": "tiktok", "arroba": "a"},
    )
    assert invalida.status_code == 400
    assert "arroba" in invalida.json()["erro"].lower()


def test_passo_2_guarda_variacoes_e_desliga_as_nao_marcadas(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["marianax"],
        },
    )
    criadora.cliente.post(
        "/onboarding/variantes",
        data={
            "csrf_token": token,
            "nova_variante": ["mariana", "marianax"],
            "texto_novo": "mari",
        },
        follow_redirects=True,
    )
    variantes = {v["texto"]: v for v in db.listar_variantes_nome(criadora.id)}
    assert set(variantes) == {"mariana", "marianax", "mari"}
    assert all(int(v["ativo"]) for v in variantes.values())

    mariana = variantes["mariana"]["id"]
    criadora.cliente.post(
        "/onboarding/variantes",
        data={"csrf_token": token, "variante_ativa": [mariana]},
        follow_redirects=True,
    )
    ligadas = [v["texto"] for v in db.listar_variantes_nome(criadora.id) if v["ativo"]]
    assert ligadas == ["mariana"]

    pagina = criadora.cliente.get("/onboarding?passo=2").text
    assert "1 ligadas" in pagina


def test_nao_existe_cadastro_de_sites_oficiais(criadora):
    for caminho in ("/configuracoes/perfis", "/onboarding?passo=3"):
        pagina = criadora.cliente.get(caminho)
        assert pagina.status_code == 200
        assert "Páginas oficiais" not in pagina.text
        assert "/onboarding/oficiais" not in pagina.text

    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/oficiais",
        data={"csrf_token": token, "url": "https://marianax.com"},
        follow_redirects=False,
    )
    assert resposta.status_code == 404


def test_dados_da_busca_usam_so_variantes_ativas_e_ignoram_oficiais(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    perfis_monitorados.salvar_variantes(
        criadora.id, ["mariana", "marianax"], origem="manual"
    )
    variantes = {v["texto"]: v["id"] for v in db.listar_variantes_nome(criadora.id)}
    db.atualizar_variante_nome(variantes["marianax"], criadora.id, False)
    db.adicionar_pagina_oficial(
        criadora.id, "https://marianax.com/links", "marianax.com", origem="bio"
    )

    arrobas, textos, paginas = fluxo_busca.dados_do_perfil(
        dict(db.obter_usuario_por_id(criadora.id))
    )
    assert arrobas == ["marianax"]
    assert textos == ["mariana"]
    assert paginas == ["https://marianax.com/links"]


def test_configuracoes_perfis_mostra_e_remove(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    pagina = criadora.cliente.get("/configuracoes/perfis")
    assert pagina.status_code == 200
    assert "@marianax" in pagina.text

    perfil = db.listar_perfis_monitorados(criadora.id)[0]
    token = _csrf(pagina.text)
    resposta = criadora.cliente.post(
        f"/onboarding/perfis/{perfil['id']}/excluir",
        data={"csrf_token": token, "voltar_para": "config"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    # A rota antiga de "meus dados" nao existe mais: tudo fica no passo a passo.
    assert resposta.headers["location"].startswith("/onboarding")
    assert db.listar_perfis_monitorados(criadora.id) == []


def test_cadastro_pede_so_usuario_email_e_senha(criadora):
    pagina = criadora.cliente.get("/cadastro")
    assert pagina.status_code == 200
    assert 'name="nome_publico"' not in pagina.text
    assert 'name="confirmar_senha"' not in pagina.text
    assert "Mostrar senha" in pagina.text


def test_passo_1_cadastra_uma_conta_por_vez(criadora):
    pagina = criadora.cliente.get("/onboarding")
    assert pagina.text.count("data-perfil-linha") == 1
    assert "Adicionar outro perfil" not in pagina.text
    assert "Salvar e continuar" not in pagina.text

    token = _csrf(pagina.text)
    salvo = criadora.cliente.post(
        "/onboarding/perfis",
        data={"csrf_token": token, "plataforma": "instagram", "arroba": "@marianax"},
        follow_redirects=True,
    )
    assert "1 perfil(is) salvo(s)." in salvo.text
    assert "@marianax" in salvo.text
    # Salvar uma conta não avança de passo: ela fica livre para cadastrar a
    # próxima e só segue quando pedir.
    assert "Passo 1 de 4" in salvo.text
    assert "/onboarding?passo=2" in salvo.text
    assert salvo.text.count("data-perfil-linha") == 1
    assert 'value="@marianax"' not in salvo.text


def test_passo_1_salva_e_so_avanca_quando_pedido(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    ficou = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "nome_publico": "Mari Nova",
            "plataforma": "instagram",
            "arroba": "marianax",
            "avancar": "nao",
        },
        follow_redirects=False,
    )
    assert ficou.status_code == 303
    # Sem "continuar", a criadora fica no passo 1 e cadastra mais contas.
    assert "passo=1" in ficou.headers["location"]
    assert db.obter_usuario_por_id(criadora.id)["public_name"] == "Mari Nova"

    token = _csrf(criadora.cliente.get("/onboarding").text)
    seguiu = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "nome_publico": "Mari Nova",
            "plataforma": "instagram",
            "arroba": "marianax",
            "avancar": "sim",
        },
        follow_redirects=False,
    )
    assert seguiu.status_code == 303
    assert "passo=2" in seguiu.headers["location"]


def test_telas_da_criadora_nao_mostram_jargao(criadora):
    termos = (
        "provedor",
        "score",
        "consulta",
        "cota",
        "endpoint",
        "reupload",
        "varredura",
        "rdap",
        "smtp",
        "automatico_no_escopo",
    )
    for url in (
        "/",
        "/onboarding",
        "/onboarding?passo=2",
        "/onboarding?passo=3",
        "/onboarding?passo=4",
        "/cadastro",
    ):
        pagina = criadora.cliente.get(url)
        assert pagina.status_code == 200, url
        html = pagina.text.lower()
        for termo in termos:
            assert termo not in html, f"{termo} apareceu em {url}"


def test_onboarding_retoma_no_passo_seguinte(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "nome_publico": "Mari",
            "plataforma": "instagram",
            "arroba": "marianax",
            "avancar": "sim",
        },
        follow_redirects=False,
    )
    retomada = criadora.cliente.get("/onboarding", follow_redirects=False)
    assert retomada.status_code == 200
    assert "Passo 2 de 4" in retomada.text


def test_passo_1_guarda_pagina_oficial_sem_sair_do_passo(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["marianax"],
            "pagina_url": "https://marianax.com",
            "avancar": "nao",
        },
        follow_redirects=True,
    )
    assert resposta.status_code == 200
    assert "Página adicionada." in resposta.text
    paginas = db.listar_paginas_oficiais(criadora.id)
    assert [pagina["dominio"] for pagina in paginas] == ["marianax.com"]


def test_passo_4_tem_um_unico_botao_comecar(criadora):
    pagina = criadora.cliente.get("/onboarding?passo=4")
    assert pagina.status_code == 200
    assert "/onboarding/comecar" in pagina.text
    assert 'name="ciencia"' in pagina.text
    assert "Autorizar e buscar" in pagina.text
    assert "Só concluir" not in pagina.text
    assert "Fazer primeira busca" not in pagina.text
    assert "Nada é agendado automaticamente" not in pagina.text


def test_passo_3_guarda_o_consentimento_de_imagem_e_segue(criadora):
    token = _csrf(criadora.cliente.get("/onboarding?passo=3").text)
    resposta = criadora.cliente.post(
        "/onboarding/imagens",
        data={
            "csrf_token": token,
            "aceite_imagem": "sim",
            "titularidade": "sim",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert resposta.headers["location"].startswith("/onboarding?passo=4")
    registro = db.consentimento_ativo(criadora.id, "imagem")
    assert registro is not None

    pagina = criadora.cliente.get("/onboarding?passo=4")
    assert "comparação de fotos" in pagina.text


def test_passo_3_exige_a_confirmacao_de_titularidade(criadora):
    token = _csrf(criadora.cliente.get("/onboarding?passo=3").text)
    resposta = criadora.cliente.post(
        "/onboarding/imagens",
        data={"csrf_token": token, "aceite_imagem": "sim"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert "passo=3" in resposta.headers["location"]
    assert "erro=" in resposta.headers["location"]
    assert db.consentimento_ativo(criadora.id, "imagem") is None


def test_passo_3_pode_ser_pulado(criadora):
    token = _csrf(criadora.cliente.get("/onboarding?passo=3").text)
    resposta = criadora.cliente.post(
        "/onboarding/imagens/pular",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert resposta.headers["location"] == "/onboarding?passo=4"
    assert db.consentimento_ativo(criadora.id, "imagem") is None


def test_aceite_do_onboarding_libera_a_busca_sem_o_contrato(criadora):
    # Conta nova não tem contrato assinado: o aceite do passo 4 é o que
    # libera a busca, só com o escopo de monitoramento.
    autorizacao_id = db.listar_autorizacoes(criadora.id)[0]["id"]
    db.mudar_status_autorizacao(
        autorizacao_id, criadora.id, "revogada", "teste", ator=None
    )
    assert representacao.situacao_para_tela(criadora.id)["ativa"] is False

    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(os.environ, {"SERPAPI_API_KEY": "chave-teste"}),
        patch("app.main._executar_busca_provedor") as executar,
        patch(
            "app.main.consultas_vazamento.gerar_consultas_busca",
            return_value=[{"modelo": "M1", "consulta": "marianax"}],
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert resposta.status_code == 303
    assert executar.call_count == 1

    situacao = representacao.situacao_para_tela(criadora.id)
    assert situacao["ativa"] is True
    assert situacao["escopos"] == ["monitoramento"]
    assert situacao["perfis"] == [db.listar_perfis_monitorados(criadora.id)[0]["id"]]


def test_passo_4_sem_o_aceite_nao_autoriza_nem_busca(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with patch("app.main._executar_busca_provedor") as executar:
        resposta = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token},
            follow_redirects=False,
        )
    assert resposta.status_code == 303
    assert "passo=4" in resposta.headers["location"]
    assert "erro=" in resposta.headers["location"]
    assert not executar.called


def test_revisao_mostra_o_status_da_busca(criadora):
    db.salvar_status_busca_usuario(
        criadora.id,
        f"vazamento_status_{criadora.id}",
        json.dumps(
            {
                "estado": "rodando",
                "iniciado": time.time(),
                "etapa": "procurando o seu @",
                "concluidas": 1,
                "total": 4,
                "resultados": 2,
            }
        ),
    )
    pagina = criadora.cliente.get("/revisao")
    assert pagina.status_code == 200
    assert "Sua busca" in pagina.text
    assert "procurando o seu @" in pagina.text
    # A criadora precisa ver que a busca comecou, mesmo sem saber quanto falta.
    assert "A busca começou" in pagina.text
    assert "pode levar alguns minutos" in pagina.text
    assert "1 de 4 consultas" in pagina.text

    # Sem total conhecido a barra aparece mesmo assim (indeterminada).
    db.salvar_status_busca_usuario(
        criadora.id,
        f"vazamento_status_{criadora.id}",
        json.dumps({"estado": "rodando", "iniciado": time.time()}),
    )
    pagina = criadora.cliente.get("/revisao")
    assert 'id="status-busca-barra"' in pagina.text
    assert "Preparando as consultas" in pagina.text


def test_busca_inicial_roda_uma_vez_com_as_consultas_configuradas(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(
            os.environ,
            {"SERPAPI_API_KEY": "chave-teste", "TINYFISH_API_KEY": ""},
        ),
        patch("app.main._executar_busca_provedor") as executar,
        patch(
            "app.main.estrategias_busca.gerar_planos",
            return_value=[{"modelo": "M1", "consulta": "marianax"}],
        ) as gerar,
    ):
        resposta = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
        assert resposta.status_code == 303
        assert resposta.headers["location"].startswith("/revisao?mensagem=")
        assert gerar.call_args.args[0]["maximo_consultas"] == (
            main._limite_consultas_busca()
        )
        assert executar.call_count == 1

        token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
        repetida = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
        assert repetida.status_code == 303
        assert executar.call_count == 1


def test_busca_inicial_nao_repete_as_consultas_em_dois_provedores(criadora):
    """A busca inicial usa um provedor só, como qualquer busca do site."""
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(
            os.environ,
            {"SERPAPI_API_KEY": "chave-teste", "TINYFISH_API_KEY": "outra-chave"},
        ),
        patch("app.main._executar_busca_provedor") as executar,
        patch(
            "app.main.consultas_vazamento.gerar_consultas_busca",
            return_value=[{"modelo": "M1", "consulta": "marianax"}],
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert resposta.status_code == 303
    assert executar.call_count == 1
    # Com as duas chaves, o automático usa o TinyFish: a cota é muito maior.
    assert executar.call_args.args[1] == "tinyfish"


def test_busca_na_web_e_busca_inicial_disparam_o_mesmo_trabalho(criadora):
    """O onboarding não tem uma busca própria: mesmos termos, site e limite."""
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    consulta = [{"modelo": "M1", "consulta": "marianax"}]
    with (
        patch.dict(os.environ, {"SERPAPI_API_KEY": "chave-teste"}),
        patch("app.main._executar_busca_provedor") as executar,
        patch(
            "app.main.consultas_vazamento.gerar_consultas_busca",
            return_value=consulta,
        ),
    ):
        resposta = criadora.cliente.post(
            "/buscar-vazamentos",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        da_web = executar.call_args
        db.salvar_status_busca_usuario(
            criadora.id, f"vazamento_status_{criadora.id}", "{}"
        )
        criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
        do_onboarding = executar.call_args
    # O POST redireciona para a página de busca: atualizar não reenvia o formulário.
    assert resposta.status_code == 303
    assert resposta.headers["location"].startswith("/busca-web?")
    assert da_web.args[1] == do_onboarding.args[1] == "serpapi"
    assert da_web.args[2] == do_onboarding.args[2]
    assert da_web.args[3] == do_onboarding.args[3]
    assert da_web.args[4] == do_onboarding.args[4] == main._limite_consultas_busca()
    assert da_web.args[5] == do_onboarding.args[5] == "google"
    assert da_web.args[6] == do_onboarding.args[6]


def test_falha_do_provedor_nao_queima_a_busca_inicial(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    chave = f"primeira_busca_disparada:{criadora.id}"
    consulta = [{"modelo": "M1", "consulta": "marianax"}]

    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(os.environ, {"SERPAPI_API_KEY": "chave-teste"}),
        patch(
            "app.main.consultas_vazamento.gerar_consultas_busca",
            return_value=consulta,
        ),
        patch(
            "app.main.fluxo_busca.executar",
            side_effect=RuntimeError("provedor fora do ar"),
        ),
    ):
        falhou = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert falhou.status_code == 303
    assert db.obter_configuracao(chave) in (None, "")

    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with (
        patch.dict(os.environ, {"SERPAPI_API_KEY": "chave-teste"}),
        patch(
            "app.main.consultas_vazamento.gerar_consultas_busca",
            return_value=consulta,
        ),
        patch("app.main.fluxo_busca.executar", return_value={}),
    ):
        tentou_de_novo = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert tentou_de_novo.status_code == 303
    assert db.obter_configuracao(chave) == "1"

    # Depois de uma execução bem-sucedida, não dispara outra.
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    with patch("app.main._executar_busca_provedor") as executar:
        terceira = criadora.cliente.post(
            "/onboarding/comecar",
            data={"csrf_token": token, "ciencia": "sim"},
            follow_redirects=False,
        )
    assert terceira.status_code == 303
    assert not executar.called


def test_primeira_busca_sem_provedor_avisa_em_vez_de_quebrar(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding?passo=4").text)
    resposta = criadora.cliente.post(
        "/onboarding/busca",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    destino = resposta.headers["location"]
    assert destino.startswith("/onboarding?passo=4")
    assert "erro=" in destino
    assert "A%20busca%20ainda%20n%C3%A3o%20est%C3%A1%20dispon%C3%ADvel" in destino


def test_usuario_criado_pelo_admin_passa_pelo_onboarding_no_primeiro_acesso(criadora):
    with patch.dict(os.environ, {"EMAIL_VERIFICATION_REQUIRED": "false"}):
        db.criar_admin_se_ausente(
            "admin_onboarding",
            "admin@example.com",
            autenticacao.hash_senha(SENHA),
        )
        with TestClient(app) as admin:
            _entrar(admin, "admin_onboarding")
            token = _csrf(admin.get("/usuarios/novo").text)
            criado = admin.post(
                "/usuarios",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "email": "cliente_novo@example.com",
                    "nome_publico": "Cliente Novo",
                    "senha": "senha-inicial-segura",
                    "confirmar_senha": "senha-inicial-segura",
                },
                follow_redirects=False,
            )
        assert criado.status_code == 303

        novo_id = db.obter_usuario_por_login("cliente_novo")["id"]
        assert db.listar_perfis_monitorados(novo_id) == []

        with TestClient(app) as novo:
            token = _csrf(novo.get("/login").text)
            primeiro = novo.post(
                "/login",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "senha": "senha-inicial-segura",
                    "next": "/",
                },
                follow_redirects=False,
            )
            assert primeiro.status_code == 303
            assert primeiro.headers["location"] == "/onboarding"

            pagina = novo.get("/onboarding")
            assert pagina.status_code == 200
            assert "Passo 1 de 4" in pagina.text

            # O aviso de primeiro acesso vale uma vez: depois segue o fluxo normal.
            token = _csrf(novo.get("/").text)
            segundo = novo.post(
                "/login",
                data={
                    "csrf_token": token,
                    "username": "cliente_novo",
                    "senha": "senha-inicial-segura",
                    "next": "/",
                },
                follow_redirects=False,
            )
            assert segundo.status_code == 303
            assert segundo.headers["location"] == "/"


def test_link_colado_cadastra_a_plataforma_certa(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["instagram"],
            "arroba": ["https://www.tiktok.com/@marianax?lang=pt"],
        },
        follow_redirects=False,
    )
    perfis = {
        (perfil["plataforma"], perfil["arroba"])
        for perfil in db.listar_perfis_monitorados(criadora.id)
    }
    assert ("tiktok", "marianax") in perfis


def test_confirmacao_do_perfil_grava_tipo_e_data(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    criadora.cliente.post(
        "/onboarding/perfis",
        data={
            "csrf_token": token,
            "plataforma": ["x"],
            "arroba": ["marianax"],
            "confirmacao": ["x:marianax:sem_previa"],
        },
        follow_redirects=False,
    )
    perfil = next(
        item
        for item in db.listar_perfis_monitorados(criadora.id)
        if item["plataforma"] == "x"
    )
    assert perfil["confirmado_como"] == "sem_previa"
    assert perfil["confirmado_pela_criadora_em"]
    assert perfil["proximo_lembrete_em"]


def test_salvar_perfil_devolve_json_para_a_tela_nao_recarregar(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    resposta = criadora.cliente.post(
        "/onboarding/perfis",
        data={"csrf_token": token, "plataforma": "instagram", "arroba": "@marianax"},
        headers={"Accept": "application/json"},
    )

    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados["ok"] is True
    assert dados["mensagem"] == "1 perfil(is) salvo(s)."
    assert [perfil["arroba"] for perfil in dados["perfis"]] == ["marianax"]
    assert "proximo" not in dados


def test_descobrir_encontra_o_mesmo_arroba_nas_outras_plataformas(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    achado = {
        "plataforma": "tiktok",
        "plataforma_nome": "TikTok",
        "arroba": "marianax",
        "nome": "Mari",
        "foto": "",
        "link": "https://tiktok.com/@marianax",
        "estado": "encontrado",
        "consulta": True,
    }
    with patch("app.main.perfil_publico.consultar", return_value=achado):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/descobrir",
            data={"csrf_token": token, "plataforma": "instagram", "arroba": "@Marianax"},
        )

    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados["ok"] is True
    # Procura nas outras plataformas oferecidas, nunca na que já foi informada.
    assert {item["plataforma"] for item in dados["encontrados"]} == (
        set(perfis_monitorados.PLATAFORMAS_OFERECIDAS) - {"instagram"}
    )


def test_descobrir_nao_repete_plataforma_ja_salva(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "tiktok", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding").text)
    achado = {
        "plataforma": "tiktok",
        "plataforma_nome": "TikTok",
        "arroba": "marianax",
        "nome": "Mari",
        "foto": "",
        "link": "https://tiktok.com/@marianax",
        "estado": "encontrado",
        "consulta": True,
    }
    with patch("app.main.perfil_publico.consultar", return_value=achado):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/descobrir",
            data={"csrf_token": token, "plataforma": "instagram", "arroba": "marianax"},
        )

    assert resposta.status_code == 200
    assert "tiktok" not in {item["plataforma"] for item in resposta.json()["encontrados"]}


def test_passo_1_pede_so_o_arroba_e_tem_busca(criadora):
    pagina = criadora.cliente.get("/onboarding")
    assert pagina.status_code == 200
    assert pagina.text.count('name="arroba"') == 1
    assert 'name="nome_publico"' not in pagina.text
    assert "Buscar minhas contas" in pagina.text


def test_busca_do_passo_1_procura_em_todas_as_plataformas(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.append(list(urls))
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url or "tiktok.com" in url:
                results.append(
                    {"url": url, "title": "Mari", "text": "@marianax", "links": []}
                )
            else:
                errors.append({"url": url, "error": "page_not_found"})
        return {"results": results, "errors": errors, "urls_consultadas": len(urls)}

    with (
        patch.dict(
            os.environ,
            {"TINYFISH_API_KEY": "chave-teste", "SERPAPI_API_KEY": ""},
        ),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={"csrf_token": token, "entrada": "@Marianax"},
        )

    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados["ok"] is True
    # Uma chamada de Fetch cobre todos os sites oficiais.
    assert len(chamadas) == 1
    assert len(chamadas[0]) == 10
    assert {item["plataforma"] for item in dados["encontrados"]} == {
        "instagram",
        "tiktok",
    }
    assert {item["arroba"] for item in dados["encontrados"]} == {"marianax"}
    assert "Privacy" in dados["nao_encontradas"]
    assert dados["consumo"]["tinyfish_fetch"] == 10
    assert dados["consumo"]["serpapi"] == 0


def test_busca_do_passo_1_com_link_consulta_so_a_plataforma_do_link(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.append(list(urls))
        return {
            "results": [
                {
                    "url": urls[0],
                    "title": "Mari",
                    "text": "@marianax",
                    "links": [],
                }
            ],
            "errors": [],
            "urls_consultadas": len(urls),
        }

    with (
        patch.dict(os.environ, {"TINYFISH_API_KEY": "chave-teste"}),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={"csrf_token": token, "entrada": "https://www.tiktok.com/@marianax"},
        )

    assert resposta.status_code == 200
    assert chamadas == [["https://tiktok.com/@marianax"]]
    assert [item["plataforma"] for item in resposta.json()["encontrados"]] == ["tiktok"]


def test_busca_do_passo_1_cobre_link_na_bio_reddit_e_onlyfans(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.extend(urls)
        return {
            "results": [],
            "errors": [{"url": url, "error": "page_not_found"} for url in urls],
            "urls_consultadas": len(urls),
        }

    with (
        patch.dict(os.environ, {"TINYFISH_API_KEY": "chave-teste"}),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={"csrf_token": token, "entrada": "@morph1ne"},
        )

    assert resposta.status_code == 200
    # As contas que ela usa além das cinco primeiras plataformas.
    for dominio in (
        "onlyfans.com/morph1ne",
        "linktr.ee/morph1ne",
        "redlinks.bio/morph1ne",
        "reddit.com/user/morph1ne",
        "facebook.com/morph1ne",
    ):
        assert any(dominio in url for url in chamadas), dominio


def test_busca_do_passo_1_le_o_link_do_reddit_como_um_perfil(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.append(list(urls))
        return {
            "results": [
                {
                    "url": urls[0],
                    "title": "Morph1ne",
                    "text": "@morphine666",
                    "links": [],
                }
            ],
            "errors": [],
            "urls_consultadas": len(urls),
        }

    with (
        patch.dict(os.environ, {"TINYFISH_API_KEY": "chave-teste"}),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={
                "csrf_token": token,
                "entrada": "https://www.reddit.com/u/Morphine666/",
            },
        )

    assert resposta.status_code == 200
    # O link curto /u/ é o mesmo perfil de /user/: uma leitura só, na Reddit.
    assert chamadas == [["https://www.reddit.com/user/morphine666"]]
    assert [item["plataforma"] for item in resposta.json()["encontrados"]] == [
        "reddit"
    ]


def test_busca_do_passo_1_marca_a_conta_que_ja_esta_salva(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    token = _csrf(criadora.cliente.get("/onboarding").text)
    chamadas = []

    def fetch(urls, **kwargs):
        chamadas.extend(urls)
        return {
            "results": [
                {"url": url, "title": "Mari", "text": "@marianax", "links": []}
                for url in urls
            ],
            "errors": [],
            "urls_consultadas": len(urls),
        }

    with (
        patch.dict(os.environ, {"TINYFISH_API_KEY": "chave-teste"}),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={"csrf_token": token, "entrada": "marianax"},
        )

    salvas = {
        item["plataforma"]: item["ja_salvo"] for item in resposta.json()["encontrados"]
    }
    assert salvas["instagram"] is True
    assert salvas["tiktok"] is False
    # A conta já salva volta marcada sem gastar leitura.
    assert not any("instagram.com" in url for url in chamadas)


def test_confirmar_e_rejeitar_conta_da_descoberta(criadora):
    token = _csrf(criadora.cliente.get("/onboarding").text)

    def fetch(urls, **kwargs):
        results, errors = [], []
        for url in urls:
            if "instagram.com" in url or "tiktok.com" in url:
                results.append(
                    {
                        "url": url,
                        "title": "Mari",
                        "text": "@marianax",
                        "links": [],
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
        patch.dict(
            os.environ,
            {"TINYFISH_API_KEY": "chave-teste", "SERPAPI_API_KEY": ""},
        ),
        patch(
            "app.main.descoberta_contas.tinyfish.buscar_paginas", side_effect=fetch
        ),
    ):
        buscado = criadora.cliente.post(
            "/onboarding/perfis/buscar",
            data={"csrf_token": token, "entrada": "@marianax"},
        ).json()

    por_plataforma = {item["plataforma"]: item for item in buscado["encontrados"]}
    confirmado = criadora.cliente.post(
        f"/onboarding/descoberta/{por_plataforma['instagram']['id']}/confirmar",
        data={"csrf_token": token},
    )
    assert confirmado.status_code == 200
    assert confirmado.json()["ok"] is True
    assert [p["plataforma"] for p in confirmado.json()["perfis"]] == ["instagram"]
    perfis = db.listar_perfis_monitorados(criadora.id)
    assert [(p["plataforma"], p["arroba"]) for p in perfis] == [
        ("instagram", "marianax")
    ]
    assert perfis[0]["confirmado_como"] == "com_descoberta"
    registros = db.listar_perfil_descoberta(criadora.id)
    status_por_plataforma = {r["plataforma"]: r["status"] for r in registros}
    assert status_por_plataforma["instagram"] == "confirmada"

    rejeitado = criadora.cliente.post(
        f"/onboarding/descoberta/{por_plataforma['tiktok']['id']}/rejeitar",
        data={"csrf_token": token},
    )
    assert rejeitado.status_code == 200
    assert rejeitado.json()["ok"] is True
    registros = db.listar_perfil_descoberta(criadora.id)
    status_por_plataforma = {r["plataforma"]: r["status"] for r in registros}
    assert status_por_plataforma["tiktok"] == "rejeitada"
    assert len(db.listar_perfis_monitorados(criadora.id)) == 1


def test_nome_publico_vem_do_perfil_confirmado(criadora):
    db.atualizar_perfil_busca(criadora.id, "", None)
    token = _csrf(criadora.cliente.get("/onboarding").text)
    with patch(
        "app.main.perfil_publico.resumo_confirmacao", return_value={"nome": "Mari Nova"}
    ):
        resposta = criadora.cliente.post(
            "/onboarding/perfis",
            data={
                "csrf_token": token,
                "arroba": "@marianax",
                "confirmacao": "instagram:marianax:com_previa",
            },
            follow_redirects=False,
        )

    assert resposta.status_code == 303
    usuario = dict(db.obter_usuario_por_id(criadora.id))
    assert usuario["public_name"] == "Mari Nova"
    assert usuario["public_handle"] == "marianax"


def test_sem_nome_no_perfil_o_arroba_vira_o_nome(criadora):
    db.atualizar_perfil_busca(criadora.id, "", None)
    token = _csrf(criadora.cliente.get("/onboarding").text)
    with patch("app.main.perfil_publico.resumo_confirmacao", return_value={"nome": ""}):
        criadora.cliente.post(
            "/onboarding/perfis",
            data={"csrf_token": token, "arroba": "@marianax"},
            follow_redirects=False,
        )

    usuario = dict(db.obter_usuario_por_id(criadora.id))
    assert usuario["public_name"] == "marianax"


def test_onboarding_busca_sozinho_o_nick_do_cadastro_uma_vez(criadora):
    pagina = criadora.cliente.get("/onboarding")
    assert pagina.status_code == 200
    # O campo já vem preenchido e o formulário dispara a busca sozinho.
    assert 'data-busca-automatica="marianax"' in pagina.text
    assert 'value="@marianax"' in pagina.text

    # Recarregar não repete a busca nem gasta Fetch de novo.
    denovo = criadora.cliente.get("/onboarding?passo=1")
    assert "data-busca-automatica" not in denovo.text
    assert 'value="@marianax"' in denovo.text


def test_onboarding_nao_busca_sozinho_com_perfil_ja_salvo(criadora):
    perfis_monitorados.salvar_perfil(criadora.id, "instagram", "marianax")
    pagina = criadora.cliente.get("/onboarding?passo=1")
    assert "data-busca-automatica" not in pagina.text
