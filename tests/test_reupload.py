"""Fase 5D: impressao de metadados, casamento, vigilancia e reincidencia.

Sem rede: a vigilancia usa um `buscar` injetado e a deteccao so compara
metadados que o banco ja tem.
"""

import re
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, escada, reupload
from app.main import app

SENHA = "senha-teste-reupload"
URL_ORIGEM = "https://site-a.example/a/abc123"
URL_NOVA = "https://site-b.example/album/xyz789"
URL_NOVA_2 = "https://site-c.example/a/outro999"
TITULO = "anaclara album completo 25 files 2.63 GB"
TRECHO = "Anaclara - 25 files - 2.63 GB"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _entrar(cliente: TestClient, usuario: str) -> None:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={
            "csrf_token": token,
            "username": usuario,
            "senha": SENHA,
            "next": "/",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text


@pytest.fixture()
def ambiente(tmp_path):
    with patch.object(db, "CAMINHO_DB", tmp_path / "reupload.db"):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_reupload",
            "criadora_reupload@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana Clara",
            public_handle="anaclara",
        )
        outra = db.criar_usuario(
            "outra_reupload",
            "outra_reupload@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia Souza",
            public_handle="biasouza",
        )
        for usuario in (criadora, outra):
            db.confirmar_email(usuario)
        yield {"criadora": criadora, "outra": outra}


def _execucao(criadora_id, provedor="serpapi"):
    return db.criar_busca_execucao(criadora_id, provedor, ["consulta"])


def _item(url, titulo=TITULO, trecho=TRECHO, dominio=""):
    dominio = dominio or url.split("/")[2]
    return {
        "url_normalizada": url,
        "dominio": dominio,
        "titulo": titulo,
        "trecho": trecho,
        "miniatura_url": "",
        "provedor": "serpapi",
        "origem": dominio,
        "nota": 80,
        "motivos": ["teste"],
        "classificacao": "provavel_vazamento",
        "resposta_bruta": {},
        "chave_grupo": "",
        "consulta_log_id": None,
        "posicao_busca": 1,
    }


def _salvar(criadora_id, execucao_id, itens):
    return db.salvar_candidatos_busca(criadora_id, execucao_id, itens)


def _id(criadora_id, url):
    ids = db.ids_candidatos_por_urls(criadora_id, [url])
    assert ids, f"candidato nao encontrado: {url}"
    return ids[0]


def _origem_confirmada(ambiente, execucao_id, url=URL_ORIGEM, **kwargs):
    _salvar(ambiente["criadora"], execucao_id, [_item(url, **kwargs)])
    candidato_id = _id(ambiente["criadora"], url)
    db.atualizar_status_candidato(candidato_id, ambiente["criadora"], "leaked")
    db.adicionar_site_vazado(
        ambiente["criadora"],
        ambiente["criadora"],
        url,
        kwargs.get("titulo", TITULO),
        "dominio",
        kwargs.get("trecho", TRECHO),
        "",
        "serpapi",
        {},
    )
    return candidato_id


def _no_ar(url):
    return True


def _criar_pedido_removido(ambiente, url=URL_ORIGEM):
    pedido_id = db.criar_pedido_remocao(
        ambiente["criadora"],
        "site-a.example",
        "pt",
        "texto",
        "",
        "",
        "serpapi",
        [{"url": url, "titulo": TITULO}],
    )
    acao_id = db.criar_acao_remocao(
        ambiente["criadora"],
        pedido_id,
        "site-a.example",
        "site",
        "site",
        url=url,
        destino="abuso@site-a.example",
        prazo_dias=4,
        proximo_passo_em="2026-11-01",
    )
    db.atualizar_status_acao(ambiente["criadora"], acao_id, "enviado")
    db.atualizar_status_acao(ambiente["criadora"], acao_id, "removido")
    pedido = db.obter_pedido_remocao(ambiente["criadora"], pedido_id)
    vigilancia = db.obter_vigilancia_da_acao(ambiente["criadora"], acao_id)
    return pedido, acao_id, vigilancia


def _origem_removida(ambiente, execucao_id, url=URL_ORIGEM, **kwargs):
    """Item confirmado e já removido: a única origem válida de reupload."""
    candidato_id = _origem_confirmada(ambiente, execucao_id, url=url, **kwargs)
    _criar_pedido_removido(ambiente, url=url)
    return candidato_id


# --- Casamento por metadados ----------------------------------------------


def test_mesmo_titulo_e_arquivos_em_outro_dominio_nivel_alta(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])

    criados = reupload.detectar_reuploads(execucao, verificar=_no_ar)

    assert criados == 1
    alerta = db.listar_possiveis_reuploads(ambiente["criadora"], "novo")[0]
    assert alerta["nivel"] == "alta"
    assert alerta["novo_dominio"] == "site-b.example"
    assert "outro domínio" in " ".join(alerta["motivos"])
    assert "mesma contagem de arquivos" in " ".join(alerta["motivos"])


def test_titulo_diferente_mesmos_arquivos_e_tamanho_nivel_media(ambiente):
    _origem_removida(
        ambiente,
        _execucao(ambiente["criadora"]),
        titulo="anaclara ensaio fotografico completo na praia de copacabana 25 files 2.63 GB",
        trecho="25 files 2.63 GB",
    )
    execucao = _execucao(ambiente["criadora"])
    _salvar(
        ambiente["criadora"],
        execucao,
        [_item(URL_NOVA, titulo="anaclara 25 files 2.63 GB", trecho="25 files 2.63 GB")],
    )

    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 1
    alerta = db.listar_possiveis_reuploads(ambiente["criadora"], "novo")[0]
    assert alerta["nivel"] == "media"


def test_titulo_so_com_palavras_genericas_nao_gera_alerta(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(
        ambiente["criadora"],
        execucao,
        [
            _item(
                URL_NOVA,
                titulo="videos fotos album solo leaked download 25 files 2.63 GB",
                trecho="25 files 2.63 GB",
            )
        ],
    )

    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 0
    assert db.listar_possiveis_reuploads(ambiente["criadora"], "novo") == []


def test_candidatos_de_criadoras_diferentes_nunca_se_comparam(ambiente):
    _origem_confirmada(ambiente, _execucao(ambiente["criadora"]))
    execucao_outra = _execucao(ambiente["outra"])
    _salvar(ambiente["outra"], execucao_outra, [_item(URL_NOVA)])

    assert reupload.detectar_reuploads(execucao_outra) == 0
    assert db.listar_possiveis_reuploads(ambiente["outra"], "novo") == []
    assert db.listar_possiveis_reuploads(ambiente["criadora"], "novo") == []


def test_um_unico_alerta_por_grupo_mesmo_com_varias_consultas(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    # A mesma URL vinda de duas consultas vira um candidato so no banco.
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])

    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 1
    # Rodar de novo (como faria a proxima execucao) nao duplica o alerta.
    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 0
    assert len(db.listar_possiveis_reuploads(ambiente["criadora"], "novo")) == 1


# --- Vigilancia ------------------------------------------------------------


def test_item_so_confirmado_sem_remocao_nao_serve_de_origem(ambiente):
    # "É meu" sozinho não prova que saiu do ar: não gera alerta de reupload.
    _origem_confirmada(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])

    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 0
    assert db.listar_possiveis_reuploads(ambiente["criadora"], "novo") == []


def test_link_que_sumiu_nao_vira_alerta(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])

    assert reupload.detectar_reuploads(execucao, verificar=lambda url: False) == 0
    assert db.listar_possiveis_reuploads(ambiente["criadora"], "novo") == []


def test_mesmo_album_em_dois_links_vira_um_alerta_so(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA), _item(URL_NOVA_2)])

    assert reupload.detectar_reuploads(execucao, verificar=_no_ar) == 1
    assert len(db.listar_possiveis_reuploads(ambiente["criadora"], "novo")) == 1


def test_vigilancia_ignora_resultado_sem_sinal_da_criadora(ambiente):
    from types import SimpleNamespace

    achados = [
        SimpleNamespace(
            url="https://socialmediagirls.com/forums/requests.12/",
            dominio="socialmediagirls.com",
            titulo="Requests onlyfans. Latest: outro",
            trecho="Requests Thyara Moira. Latest: outro.",
            miniatura_url="",
            provedor="serpapi",
            resposta_bruta={},
        ),
        SimpleNamespace(
            url="https://site-b.example/album/xyz789",
            dominio="site-b.example",
            titulo="anaclara album completo",
            trecho="",
            miniatura_url="",
            provedor="serpapi",
            resposta_bruta={},
        ),
    ]

    itens = reupload._candidatos_para_salvar(ambiente["criadora"], achados)

    assert [item["url_normalizada"] for item in itens] == [
        "https://site-b.example/album/xyz789"
    ]


def test_vigilancia_encerrada_nao_enfileira_mais_consultas(ambiente):
    _origem_confirmada(ambiente, _execucao(ambiente["criadora"]))
    _pedido, _acao_id, vigilancia = _criar_pedido_removido(ambiente)
    assert vigilancia and vigilancia["status"] == "ativa"
    db.encerrar_vigilancia(vigilancia["id"])
    chamadas = []

    resultado = reupload.executar_vigilancia(
        vigilancia["id"],
        agora=reupload.hoje() + timedelta(days=10),
        buscar=lambda provedor, consulta: chamadas.append(consulta) or [],
    )

    assert resultado["executada"] is False
    assert chamadas == []


def test_provedor_sem_cota_e_pulado_e_vigilancia_continua(ambiente, monkeypatch):
    origem_id = _origem_confirmada(ambiente, _execucao(ambiente["criadora"]))
    execucao_serp = db.obter_candidato_por_id(origem_id)["execucao_id"]
    execucao_tiny = _execucao(ambiente["criadora"], "tinyfish")
    for execucao_id in (execucao_serp, execucao_tiny):
        db.registrar_consulta_log(
            execucao_id,
            "M1",
            "anaclara vazado",
            {},
            [{"url": URL_ORIGEM, "posicao": 1}],
            {},
        )
    _pedido, _acao_id, vigilancia = _criar_pedido_removido(ambiente)
    monkeypatch.setenv("SERPAPI_API_KEY", "chave-teste")
    monkeypatch.setenv("TINYFISH_API_KEY", "chave-teste")
    monkeypatch.setenv("REUPLOAD_PROVEDORES_SEM_COTA", "tinyfish")
    chamadas = []

    resultado = reupload.executar_vigilancia(
        vigilancia["id"],
        agora=reupload.hoje() + timedelta(days=8),
        buscar=lambda provedor, consulta: chamadas.append(provedor) or [],
    )

    assert resultado["executada"] is True
    assert resultado["consultas"] == 1
    assert resultado["puladas"] == 1
    assert chamadas == ["serpapi"]
    cota = db.contar_consultas_vigilancia(ambiente["criadora"])
    por_provedor = {item["provedor"]: item for item in cota}
    assert por_provedor["tinyfish"]["puladas"] == 1
    assert por_provedor["serpapi"]["executadas"] == 1
    assert db.obter_vigilancia(vigilancia["id"])["status"] == "ativa"


# --- Decisao, escada e reincidencia ---------------------------------------


def test_confirmar_reupload_cria_acao_no_degrau_de_reincidencia(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])
    reupload.detectar_reuploads(execucao, verificar=_no_ar)
    alerta = db.listar_possiveis_reuploads(ambiente["criadora"], "novo")[0]

    resultado = reupload.revisar_reupload(
        ambiente["criadora"], alerta["id"], "confirmado", ambiente["criadora"]
    )

    acao = db.obter_acao_remocao(ambiente["criadora"], resultado["acao_id"])
    assert acao["degrau"] == "hospedagem_reenvio"
    assert "reincidência" in (acao["anotacoes"] or "")
    pedido = db.obter_pedido_remocao(ambiente["criadora"], resultado["pedido_id"])
    assert pedido["degrau_inicial"] == "hospedagem_reenvio"
    prazos = escada.calcular_prazos(
        pedido, agora=reupload.hoje() + timedelta(days=30)
    )
    assert [item["chave"] for item in prazos][0] == "hospedagem_reenvio"
    assert "site" not in [item["chave"] for item in prazos]

    registro = db.dominio_reincidente(ambiente["criadora"], "site-b.example")
    assert registro is None  # 1 ocasião ainda não é reincidência (limiar 3)
    dominio = db.obter_dominio_suspeito("site-b.example")
    assert int(dominio["n_reuploads"]) == 1


# --- Tela de revisao -------------------------------------------------------


def test_tela_de_revisao_mostra_e_permite_descartar_reupload(ambiente):
    _origem_removida(ambiente, _execucao(ambiente["criadora"]))
    execucao = _execucao(ambiente["criadora"])
    _salvar(ambiente["criadora"], execucao, [_item(URL_NOVA)])
    reupload.detectar_reuploads(execucao, verificar=_no_ar)
    alerta = db.listar_possiveis_reuploads(ambiente["criadora"], "novo")[0]

    with TestClient(app) as cliente:
        _entrar(cliente, "criadora_reupload")
        pagina = cliente.get("/revisao")
        assert pagina.status_code == 200
        assert "Parecido com um item que você confirmou (1)" in pagina.text
        assert "A remoção deste item foi confirmada em" in pagina.text
        token = _csrf(pagina.text)
        resposta = cliente.post(
            f"/revisao/reupload/{alerta['id']}",
            data={
                "csrf_token": token,
                "target_user_id": ambiente["criadora"],
                "decisao": "descartado",
            },
            follow_redirects=False,
        )
    assert resposta.status_code == 303
    assert db.obter_possivel_reupload(ambiente["criadora"], alerta["id"])["status"] == "descartado"
