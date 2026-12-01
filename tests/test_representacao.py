"""Fase R: representacao, autorizacao, trava de envio e auditoria append-only.

Os nove cenarios de aceite da fase estao cobertos sem rede: a trava e testada
no modulo e nas rotas do operador, a fila cancelada e conferida no banco e a
trilha de auditoria e exercitada por UPDATE e DELETE diretos.
"""

import os
import re
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, representacao
from app.main import app

SENHA = "senha-teste-representacao"
URL_A = "https://site-exemplo.example/a/1"
DOMINIO = "site-exemplo.example"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _entrar(cliente: TestClient, usuario: str) -> str:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": usuario, "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    # O login troca a sessão, então o token CSRF válido é o da página seguinte.
    return _csrf(cliente.get("/").text)


@pytest.fixture()
def ambiente(tmp_path):
    with patch.object(db, "CAMINHO_DB", tmp_path / "representacao.db"), patch.dict(
        os.environ, {"CONTRATOS_DIR": str(tmp_path / "contratos")}
    ):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_r",
            "criadora_r@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        outra = db.criar_usuario(
            "outra_r",
            "outra_r@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        operador = db.criar_usuario(
            "operador_r",
            "operador_r@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Caio",
            public_handle="caio",
        )
        db.atualizar_perfil_usuario(operador, "operador")
        db.atribuir_operador(operador, criadora)
        for usuario in (criadora, outra, operador):
            db.confirmar_email(usuario)
        perfil = db.adicionar_perfil_monitorado(criadora, "instagram", "anaanax")
        db.adicionar_site_vazado(
            criadora, criadora, URL_A, "Ana album", DOMINIO, "", "", "serpapi", {}
        )
        pedido = db.criar_pedido_remocao(
            criadora,
            DOMINIO,
            "pt",
            "texto do pedido",
            "abuso@site-exemplo.example",
            "",
            "serpapi",
            [{"url": URL_A, "titulo": "Ana album"}],
        )
        yield {
            "criadora": criadora,
            "outra": outra,
            "operador": operador,
            "perfil": perfil,
            "pedido": pedido,
        }


def _autorizacao(ambiente, escopo=("avisos_site",), status="ativa", perfis=None):
    autorizacao_id = db.criar_autorizacao(
        ambiente["criadora"],
        list(escopo),
        perfis if perfis is not None else [ambiente["perfil"]],
        representacao.modos_padrao(),
        contrato_versao="2026-11",
        contrato_referencia="contrato assinado em 30/11/2026",
        criado_por=ambiente["criadora"],
    )
    if status == "ativa":
        db.assinar_autorizacao(
            autorizacao_id,
            ambiente["criadora"],
            "upload_assinado",
            contrato_versao="2026-11",
        )
    return autorizacao_id


def _acao(ambiente, camada="site", autorizacao_id=0, aprovacao="automatica"):
    acao_id = db.criar_acao_remocao(
        ambiente["criadora"],
        ambiente["pedido"],
        DOMINIO,
        camada,
        f"{camada}_teste",
        url=URL_A,
        destino="abuso@site-exemplo.example",
        canal="email",
        prazo_dias=4,
        proximo_passo_em=date.today().isoformat(),
    )
    if autorizacao_id:
        if aprovacao == "pendente":
            db.marcar_aprovacao_pendente(
                acao_id, autorizacao_id, "2026-11", "aprovar_cada_item"
            )
        else:
            db.marcar_aprovacao_automatica(
                acao_id, autorizacao_id, "2026-11", "automatico_no_escopo"
            )
    return acao_id


def test_sem_autorizacao_ativa_a_trava_bloqueia(ambiente):
    perfis = [dict(item) for item in db.listar_perfis_monitorados(ambiente["criadora"])]

    sem_contrato = representacao.avaliar_envio(
        None, "site", perfis_criadora=perfis, midias_confirmadas=True
    )
    assert sem_contrato["ok"] is False
    assert sem_contrato["motivo"] == "sem_autorizacao"
    assert "assinado" in sem_contrato["mensagem"]

    pendente_id = _autorizacao(ambiente, status="pendente")
    pendente = db.obter_autorizacao(pendente_id, ambiente["criadora"])
    avaliacao = representacao.avaliar_envio(
        pendente, "site", perfis_criadora=perfis, midias_confirmadas=True
    )
    assert avaliacao["ok"] is False
    assert avaliacao["motivo"] == "pendente"


def test_escopo_que_nao_cobre_a_camada_bloqueia(ambiente):
    _autorizacao(ambiente, escopo=("monitoramento",))
    avaliacao = representacao.avaliacao_da_acao(
        ambiente["criadora"], "site", urls=[URL_A]
    )
    assert avaliacao["ok"] is False
    assert avaliacao["motivo"] == "escopo"
    assert avaliacao["escopo"] == "avisos_site"


def test_midia_nao_marcada_como_e_meu_bloqueia(ambiente):
    _autorizacao(ambiente, escopo=("avisos_site",))
    # URL que nunca foi confirmada como "é meu" pela criadora.
    avaliacao = representacao.avaliacao_da_acao(
        ambiente["criadora"], "site", urls=["https://outro.example/x"]
    )
    assert avaliacao["ok"] is False
    assert avaliacao["motivo"] == "midia"

    confirmada = representacao.avaliacao_da_acao(
        ambiente["criadora"], "site", urls=[URL_A]
    )
    assert confirmada["ok"] is True
    assert db.midias_confirmadas(ambiente["criadora"], [URL_A]) is True


def test_suspender_e_revogar_cancelam_a_fila_nao_enviada(ambiente):
    autorizacao_id = _autorizacao(ambiente)
    acao_id = _acao(ambiente, autorizacao_id=autorizacao_id)

    resultado = db.mudar_status_autorizacao(
        autorizacao_id, ambiente["criadora"], "suspensa", "pedido da criadora"
    )
    assert resultado["canceladas"] == 1
    acao = db.obter_acao_remocao(ambiente["criadora"], acao_id)
    assert acao["status"] == "nao_aplicavel"
    assert acao["proximo_passo_em"] is None

    suspensa = db.obter_autorizacao(autorizacao_id, ambiente["criadora"])
    assert representacao.ativa(suspensa) is False
    assert representacao.situacao(suspensa) == "suspensa"

    db.mudar_status_autorizacao(
        autorizacao_id, ambiente["criadora"], "revogada", "fim do contrato"
    )
    revogada = db.obter_autorizacao(autorizacao_id, ambiente["criadora"])
    assert representacao.situacao(revogada) == "revogada"
    with pytest.raises(ValueError):
        db.mudar_status_autorizacao(
            autorizacao_id, ambiente["criadora"], "ativa", "voltar atras"
        )


def test_maior_impacto_fica_retido_ate_a_aprovacao(ambiente):
    autorizacao_id = _autorizacao(ambiente, escopo=("dominio",))
    acao_id = _acao(
        ambiente, camada="registrador", autorizacao_id=autorizacao_id,
        aprovacao="pendente",
    )
    avaliacao = representacao.avaliacao_da_acao(
        ambiente["criadora"], "registrador", urls=[URL_A]
    )
    assert avaliacao["ok"] is True
    assert avaliacao["exige_aprovacao"] is True
    assert avaliacao["modo"] == "aprovar_cada_item"

    operador = TestClient(app)
    token = _entrar(operador, "operador_r")
    bloqueado = operador.post(
        f"/operador/acao/{acao_id}/enviar",
        data={"csrf_token": token, "resultado": "enviado"},
        follow_redirects=False,
    )
    assert bloqueado.status_code == 303
    assert "aprova" in bloqueado.headers["location"]
    assert db.obter_acao_remocao(ambiente["criadora"], acao_id)["status"] == "a_enviar"

    criadora = TestClient(app)
    token_criadora = _entrar(criadora, "criadora_r")
    assert criadora.post(
        f"/aprovacao/{acao_id}",
        data={"csrf_token": token_criadora},
        follow_redirects=False,
    ).status_code == 303
    assert (
        db.obter_acao_remocao(ambiente["criadora"], acao_id)["aprovacao_status"]
        == "aprovada"
    )

    liberado = operador.post(
        f"/operador/acao/{acao_id}/enviar",
        data={"csrf_token": token, "resultado": "enviado", "nota": "enviado por e-mail"},
        follow_redirects=False,
    )
    assert liberado.status_code == 303
    assert "mensagem" in liberado.headers["location"]
    acao = db.obter_acao_remocao(ambiente["criadora"], acao_id)
    assert acao["status"] == "enviado"
    assert acao["enviado_por"] == ambiente["operador"]
    assert acao["em_nome_de"] == ambiente["criadora"]
    assert acao["autorizacao_id"] == autorizacao_id
    assert acao["autorizacao_versao"] == "2026-11"

    eventos = [
        evento for evento in db.listar_auditoria(50)
        if evento["acao"] == "envio_representacao"
    ]
    assert eventos and eventos[0]["em_nome_de"] == ambiente["criadora"]
    assert eventos[0]["autorizacao_id"] == autorizacao_id
    assert eventos[0]["camada"] == "registrador"
    assert eventos[0]["resultado"] == "enviado"


def test_criadora_so_ve_o_que_e_dela(ambiente):
    _autorizacao(ambiente)
    pedido_outra = db.criar_pedido_remocao(
        ambiente["outra"],
        "outro.example",
        "pt",
        "texto",
        "abuso@outro.example",
        "",
        "serpapi",
        [{"url": "https://outro.example/x", "titulo": "Bia"}],
    )
    criadora = TestClient(app)
    _entrar(criadora, "criadora_r")
    assert criadora.get(f"/remocao/{pedido_outra}").status_code == 404
    assert criadora.get(f"/remocao/{ambiente['pedido']}").status_code == 200
    assert criadora.get("/revisao?status=pending").status_code == 200
    assert (
        criadora.get(
            f"/remocao?target_user_id={ambiente['outra']}"
        ).status_code
        == 403
    )


def test_operador_so_ve_as_criadoras_atribuidas(ambiente):
    _autorizacao(ambiente)
    _acao(ambiente, autorizacao_id=db.autorizacao_vigente(ambiente["criadora"])["id"])
    operador = TestClient(app)
    _entrar(operador, "operador_r")

    assert operador.get(f"/remocao?target_user_id={ambiente['criadora']}").status_code == 200
    assert operador.get(f"/remocao?target_user_id={ambiente['outra']}").status_code == 403

    console = operador.get("/operador")
    assert console.status_code == 200
    assert "Ana" in console.text
    assert "Bia" not in console.text

    assert (
        operador.get("/autorizacao", follow_redirects=False).status_code == 303
    )


def test_auditoria_nao_aceita_edicao_nem_exclusao(ambiente):
    db.registrar_auditoria(
        "envio_representacao",
        actor=db.obter_usuario_por_id(ambiente["operador"]),
        alvo_tipo="acao",
        alvo_id=1,
        detalhe="evento imutavel",
        em_nome_de=ambiente["criadora"],
        autorizacao_id=7,
        autorizacao_versao="2026-11",
        camada="site",
        canal="email",
        resultado="enviado",
    )
    with pytest.raises(Exception):
        with db.conexao() as conn:
            conn.execute(
                "UPDATE auditoria_evento SET detalhe = 'mudado'"
                " WHERE detalhe = 'evento imutavel'"
            )
    with pytest.raises(Exception):
        with db.conexao() as conn:
            conn.execute("DELETE FROM auditoria_evento")
    assert db.purgar_auditoria() == 0
    evento = [
        item for item in db.listar_auditoria(20)
        if item["detalhe"] == "evento imutavel"
    ][0]
    assert evento["em_nome_de"] == ambiente["criadora"]
    assert evento["autorizacao_versao"] == "2026-11"
    assert evento["resultado"] == "enviado"


def test_telas_da_representacao_renderizam(ambiente):
    _autorizacao(ambiente)
    criadora = TestClient(app)
    _entrar(criadora, "criadora_r")
    assert criadora.get("/autorizacao").status_code == 200
    assert criadora.get("/precisa-de-voce").status_code == 200
    assert criadora.get("/configuracoes/perfis").status_code == 200

    operador = TestClient(app)
    _entrar(operador, "operador_r")
    assert operador.get("/operador").status_code == 200
    assert operador.get("/admin/atribuicoes", follow_redirects=False).status_code == 403

    db.atualizar_perfil_usuario(ambiente["operador"], "admin")
    admin = TestClient(app)
    _entrar(admin, "operador_r")
    assert admin.get("/admin/atribuicoes").status_code == 200
    assert admin.get("/operador").status_code == 200


def test_lembrete_de_perfis_e_gerado_no_prazo(ambiente):
    atrasado = (date.today() - timedelta(days=1)).isoformat()
    with db.conexao() as conn:
        conn.execute(
            "UPDATE perfil_monitorado SET proximo_lembrete_em = ? WHERE id = ?",
            (atrasado, ambiente["perfil"]),
        )
    assert db.perfis_com_lembrete_vencido()

    resultado = representacao.rotina_diaria(agora=date.today())
    assert resultado["perfis_pendentes"] == 1
    assert resultado["avisos"] == 1
    avisos = db.listar_notificacoes_operador(ambiente["operador"])
    assert any(aviso["tipo"] == "lembrete_perfis" for aviso in avisos)

    # Confirmar reinicia o lembrete e o perfil sai da pendência.
    db.confirmar_perfis_criadora(ambiente["criadora"], 30)
    assert db.perfis_com_lembrete_vencido() == []
    perfil = db.obter_perfil_monitorado(ambiente["perfil"], ambiente["criadora"])
    assert perfil["confirmado_pela_criadora_em"]
    assert perfil["proximo_lembrete_em"] > date.today().isoformat()

    # Conferência manual do operador grava data, como e quem.
    assert db.registrar_conferencia_perfil(
        ambiente["perfil"], ambiente["criadora"], "operador_r", "manual"
    )
    perfil = db.obter_perfil_monitorado(ambiente["perfil"], ambiente["criadora"])
    assert perfil["conferido_em"]
    assert perfil["conferido_por"] == "operador_r"
    assert perfil["conferido_como"] == "manual"


def test_uma_autorizacao_por_criadora(ambiente):
    criadora = TestClient(app)
    _entrar(criadora, "criadora_r")
    pagina = criadora.get("/autorizacao")
    dados = {
        "csrf_token": _csrf(pagina.text),
        "escopo": "avisos_site",
        "perfil": str(ambiente["perfil"]),
        "contrato_versao": "2026-12",
    }
    primeira = criadora.post("/autorizacao", data=dados, follow_redirects=True)
    assert "Autoriza" in primeira.text
    assert len(db.listar_autorizacoes(ambiente["criadora"])) == 1

    pagina = criadora.get("/autorizacao")
    assert "Criar autorização" not in pagina.text
    dados["csrf_token"] = _csrf(pagina.text)
    segunda = criadora.post("/autorizacao", data=dados, follow_redirects=True)
    assert "já tem uma autorização" in segunda.text
    assert len(db.listar_autorizacoes(ambiente["criadora"])) == 1


def test_revogada_libera_criar_outra(ambiente):
    autorizacao_id = _autorizacao(ambiente)
    db.mudar_status_autorizacao(
        autorizacao_id, ambiente["criadora"], "revogada", "teste"
    )
    criadora = TestClient(app)
    _entrar(criadora, "criadora_r")
    assert "Criar autorização" in criadora.get("/autorizacao").text


def test_assinar_nao_exige_pdf_nem_referencia(ambiente):
    autorizacao_id = db.criar_autorizacao(
        ambiente["criadora"],
        ["avisos_site"],
        [ambiente["perfil"]],
        representacao.modos_padrao(),
        contrato_versao="2026-12",
        criado_por=ambiente["criadora"],
    )
    criadora = TestClient(app)
    _entrar(criadora, "criadora_r")
    token = _csrf(criadora.get("/autorizacao").text)
    resposta = criadora.post(
        f"/autorizacao/{autorizacao_id}/assinar",
        data={
            "csrf_token": token,
            "ciencia": "1",
            "metodo_assinatura": "referencia_externa",
        },
        follow_redirects=True,
    )
    assert "Autorização ativa." in resposta.text
    assert db.obter_autorizacao(autorizacao_id)["status"] == "ativa"
