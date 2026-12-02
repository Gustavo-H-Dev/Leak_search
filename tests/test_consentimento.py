"""Card V0: consentimentos de imagem e de biometria.

Sem rede: a fila de V1 a V5 é simulada pela tabela `job_imagem` e os dados
derivados são só hashes/vetores gravados direto no banco.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, consentimento, representacao
from app.main import app

SENHA = "senha-teste-consentimento"


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert achado, "token CSRF nao encontrado na pagina"
    return achado.group(1)


def _entrar(cliente: TestClient, usuario: str, pagina: str = "/") -> str:
    token = _csrf(cliente.get("/login").text)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": usuario, "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    return _csrf(cliente.get(pagina).text)


@pytest.fixture()
def ambiente(tmp_path):
    with patch.object(db, "CAMINHO_DB", tmp_path / "consentimento.db"), patch.dict(
        os.environ,
        {
            "CONTRATOS_DIR": str(tmp_path / "contratos"),
            "CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS": "0",
        },
    ):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_v0",
            "criadora_v0@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        outra = db.criar_usuario(
            "outra_v0",
            "outra_v0@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        operador = db.criar_usuario(
            "operador_v0",
            "operador_v0@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Caio",
            public_handle="caio",
        )
        db.atualizar_perfil_usuario(operador, "operador")
        db.atribuir_operador(operador, criadora)
        for usuario in (criadora, outra, operador):
            db.confirmar_email(usuario)
        perfil = db.adicionar_perfil_monitorado(criadora, "instagram", "anaanax")
        yield {
            "criadora": criadora,
            "outra": outra,
            "operador": operador,
            "perfil": perfil,
        }


def _consentir(ambiente, tipo="imagem", **kwargs):
    return consentimento.registrar(
        ambiente["criadora"],
        tipo,
        ator={"id": ambiente["criadora"], "username": "criadora_v0"},
        titularidade=True,
        **kwargs,
    )


def test_sem_consentimento_o_job_nao_roda_e_fica_o_motivo(ambiente):
    assert consentimento.exige_consentimento(ambiente["criadora"], "imagem") is False
    assert (
        consentimento.exigir_para_job(ambiente["criadora"], "imagem", "foto-1") is False
    )
    assert consentimento.enfileirar_job(ambiente["criadora"], "imagem", "foto-2") is None

    eventos = db.listar_eventos_consentimento(ambiente["criadora"])
    bloqueios = [item for item in eventos if item["evento"] == "job_bloqueado"]
    assert bloqueios and "sem consentimento" in bloqueios[0]["detalhe"]
    assert db.listar_jobs_imagem(ambiente["criadora"]) == []
    assert db.listar_auditoria(acao="job_imagem_bloqueado")


def test_consentimento_de_imagem_nao_libera_biometria(ambiente):
    _consentir(ambiente, "imagem")

    assert consentimento.exige_consentimento(ambiente["criadora"], "imagem") is True
    assert consentimento.exige_consentimento(ambiente["criadora"], "biometria") is False
    job = consentimento.enfileirar_job(ambiente["criadora"], "imagem", "foto-1")
    assert job
    assert consentimento.enfileirar_job(ambiente["criadora"], "biometria", "rosto-1") is None


def test_revogar_cancela_a_fila_e_apaga_com_comprovante(ambiente):
    _consentir(ambiente, "imagem")
    for indice in range(3):
        db.adicionar_dado_derivado(ambiente["criadora"], "imagem", f"foto-{indice}", "hash")
    consentimento.enfileirar_job(ambiente["criadora"], "imagem", "foto-1")
    consentimento.enfileirar_job(ambiente["criadora"], "imagem", "foto-2")

    resultado = consentimento.revogar(
        ambiente["criadora"],
        "imagem",
        ator={"id": ambiente["criadora"]},
        motivo="mudei de ideia",
    )

    assert resultado == {"canceladas": 2, "apagado": 3, "agendado": 0}
    jobs = db.listar_jobs_imagem(ambiente["criadora"])
    assert jobs and all(job["status"] == "cancelado" for job in jobs)
    assert db.contar_dados_derivados(ambiente["criadora"], "imagem") == 0
    comprovantes = db.listar_apagamentos_consentimento(ambiente["criadora"])
    assert comprovantes and comprovantes[0]["quantidade"] == 3
    assert db.consentimento_ativo(ambiente["criadora"], "imagem") is None
    assert db.listar_auditoria(acao="consentimento_revogado")
    assert db.listar_auditoria(acao="consentimento_dados_apagados")
    assert consentimento.exige_consentimento(ambiente["criadora"], "imagem") is False


def test_suspender_para_o_uso_e_reativar_volta(ambiente):
    _consentir(ambiente, "imagem")

    assert consentimento.suspender(ambiente["criadora"], "imagem", motivo="pausa") is True
    assert consentimento.exige_consentimento(ambiente["criadora"], "imagem") is False
    assert consentimento.revogar(ambiente["criadora"], "imagem") is None
    assert consentimento.reativar(ambiente["criadora"], "imagem") is True
    assert consentimento.exige_consentimento(ambiente["criadora"], "imagem") is True


def test_textos_provisorios_estao_marcados():
    for item in consentimento.TIPOS.values():
        assert "PROVISÓRIO" in item["texto"]
    assert "PROVISÓRIO" in consentimento.AVISO_TEXTO_PROVISORIO


def test_escopos_de_imagem_e_rosto_entram_na_autorizacao():
    assert "comparar_imagens" in representacao.ESCOPOS_VALIDOS
    assert "reconhecimento_facial" in representacao.ESCOPOS_VALIDOS
    assert representacao.modos_padrao()["comparar_imagens"] == "aprovar_lote"
    assert representacao.modos_padrao()["reconhecimento_facial"] == "aprovar_cada_item"


def test_prazo_configuravel_agenda_e_cumpre_o_apagamento(ambiente):
    _consentir(ambiente, "imagem")
    db.adicionar_dado_derivado(ambiente["criadora"], "imagem", "foto-1", "hash")
    with patch.dict(os.environ, {"CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS": "24"}):
        resultado = consentimento.revogar(ambiente["criadora"], "imagem")
    assert resultado["agendado"] == 24
    assert db.contar_dados_derivados(ambiente["criadora"], "imagem") == 1

    depois = datetime.now(timezone.utc) + timedelta(hours=25)
    assert consentimento.rotina_diaria(agora=depois)["apagamentos"] == 1
    assert db.contar_dados_derivados(ambiente["criadora"], "imagem") == 0


def test_outra_criadora_nao_ve_o_consentimento(ambiente):
    _consentir(ambiente, "imagem")
    db.adicionar_dado_derivado(ambiente["criadora"], "imagem", "foto-1", "hash")

    situacao_outra = consentimento.situacao(ambiente["outra"])
    assert situacao_outra["tipos"]["imagem"]["status"] == "sem_consentimento"
    assert situacao_outra["tipos"]["imagem"]["referencias"] == 0
    assert situacao_outra["tipos"]["biometria"]["referencias"] == 0


def test_criadora_registra_pela_tela_e_o_operador_registra_em_nome_dela(ambiente):
    cliente = TestClient(app)
    token = _entrar(cliente, "criadora_v0")

    resposta = cliente.post(
        "/consentimento/imagem",
        data={"csrf_token": token, "aceite": "1", "titularidade": "1"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    ativo = db.consentimento_ativo(ambiente["criadora"], "imagem")
    assert ativo and ativo["metodo"] == "propria_criadora"

    # Falta a confirmação de titularidade: nada é registrado.
    resposta = cliente.post(
        "/consentimento/biometria",
        data={"csrf_token": token, "aceite": "1"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.consentimento_ativo(ambiente["criadora"], "biometria") is None

    cliente_operador = TestClient(app)
    token_operador = _entrar(cliente_operador, "operador_v0", "/operador")
    resposta = cliente_operador.post(
        f"/operador/consentimento/{ambiente['criadora']}/biometria",
        data={
            "csrf_token": token_operador,
            "referencia": "pedido por e-mail em 02/12/2026",
            "confirmacao": "1",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    biometria = db.consentimento_ativo(ambiente["criadora"], "biometria")
    assert biometria and biometria["metodo"] == "operador_a_pedido"
    assert biometria["referencia"] == "pedido por e-mail em 02/12/2026"
    assert biometria["em_nome_de"] == ambiente["criadora"]
    assert db.listar_auditoria(acao="consentimento_registrado")


def test_a_tela_da_criadora_mostra_os_dois_consentimentos(ambiente):
    _consentir(ambiente, "imagem")
    cliente = TestClient(app)
    _entrar(cliente, "criadora_v0")

    pagina = cliente.get("/autorizacao")
    assert pagina.status_code == 200
    assert "Imagens e reconhecimento facial" in pagina.text
    assert "Comparar imagens" in pagina.text
    assert "Reconhecimento facial" in pagina.text
    assert "PROVISÓRIO" in pagina.text
    assert "O que guardamos sobre as suas imagens" in pagina.text
