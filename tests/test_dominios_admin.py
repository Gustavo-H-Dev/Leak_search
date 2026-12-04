"""Console de dominios de foco (card K1)."""

import uuid

import pytest

from app import db
from app.core import dominios_admin, pontuacao


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "admin.db")
    db.iniciar_banco()


def _dominio(nome="foco"):
    return f"{nome}-{uuid.uuid4().hex[:8]}.example"


def _admin():
    """Ator real: a auditoria tem chave estrangeira para users(id)."""
    db.iniciar_banco()
    sufixo = uuid.uuid4().hex[:10]
    usuario_id = db.criar_usuario(
        f"adm_{sufixo}", f"adm_{sufixo}@example.com", "hash"
    )
    return dict(db.obter_usuario_por_id(usuario_id))


def test_normalizacao_e_validacao():
    assert dominios_admin.normalizar("https://www.Site.com/path?x=1") == "site.com"
    assert dominios_admin.normalizar("@site.com") == "site.com"
    assert dominios_admin.dominio_valido("site.com") is True
    assert dominios_admin.dominio_valido("sem-ponto") is False
    assert dominios_admin.dominio_valido("-errado.com") is False


def test_importar_deduplica_e_nao_sobrescreve():
    db.iniciar_banco()
    dominio = _dominio("manual")
    existente = _dominio("existente")
    db.semear_dominios(
        [{"dominio": existente, "tipo": "forum", "status": "observado"}]
    )
    relatorio = dominios_admin.importar(
        f"{dominio}\nhttps://www.{dominio}/\n{dominio}, forum, sugerido, sim, nao, observação\n"
        f"{existente}, agregador_vazamento, aprovado\n"
        "sem-ponto\n",
        ator=_admin(),
    )
    assert relatorio["criados"] == [dominio]
    assert existente in relatorio["mantidos"]
    assert len(relatorio["invalidos"]) == 1
    criado = db.obter_dominio_suspeito(dominio)
    assert criado["tipo"] == "forum"
    assert criado["foco"] == 1
    assert criado["observacao"] == "observação"
    mantido = db.obter_dominio_suspeito(existente)
    assert mantido["tipo"] == "forum"
    assert mantido["status"] == "observado"


def test_foco_entra_nas_consultas():
    from app.core import consultas_vazamento as cv

    sem_foco = cv.gerar_consultas_priorizadas(["morph1ne"], ["vazado"], [], 10)
    assert not any(
        plano["parametros"].get("origem_site") == "focos" for plano in sem_foco
    )
    planos = cv.gerar_consultas_priorizadas(
        ["morph1ne"],
        ["vazado"],
        [],
        10,
        focos=[{"dominio": "socialmediagirls.com", "prioridade": 9}],
    )
    posicoes = [plano["modelo"] for plano in planos]
    # O antigo bloco de foco virou a primeira origem do bloco de site.
    assert "M4" in posicoes
    assert posicoes.index("M4") < posicoes.index("M2")
    foco = next(
        plano
        for plano in planos
        if plano["parametros"].get("origem_site") == "focos"
    )
    assert foco["consulta"] == "morph1ne site:socialmediagirls.com"


def test_foco_entra_nas_buscas():
    db.iniciar_banco()
    dominio = _dominio("prioridade")
    db.semear_dominios([{"dominio": dominio, "tipo": "forum", "status": "aprovado"}])
    dominios_admin.alterar(dominio, {"foco": 1, "prioridade": 7}, ator=_admin())
    focos = {item["dominio"]: item for item in db.dominios_foco()}
    assert dominio in focos
    assert focos[dominio]["prioridade"] == 7


def test_verificar_agora_simulado_atualiza_campos_e_nao_aprova_destino(monkeypatch):
    db.iniciar_banco()
    dominio = _dominio("verificar")
    destino = _dominio("destino")
    db.semear_dominios([{"dominio": dominio, "tipo": "forum", "status": "sugerido"}])
    monkeypatch.setattr(
        dominios_admin.coletor,
        "verificar_dominio",
        lambda valor: {
            "estado": "ok",
            "ativo": "sim",
            "redireciona_para": destino,
            "verificado_em": "2026-12-02T10:00:00",
        },
    )
    resultado = dominios_admin.verificar(dominio, ator=_admin())
    assert resultado["estado"] == "ok"
    atualizado = db.obter_dominio_suspeito(dominio)
    assert atualizado["ativo"] == "sim"
    assert atualizado["redireciona_para"] == destino
    assert atualizado["verificado_em"].startswith("2026-12-02")
    sugestao = db.obter_dominio_suspeito(destino)
    assert sugestao["status"] == "sugerido"


def test_verificar_sem_coletor_nao_altera_nada():
    db.iniciar_banco()
    dominio = _dominio("semcoletor")
    db.semear_dominios([{"dominio": dominio, "tipo": "forum", "status": "sugerido"}])
    resultado = dominios_admin.verificar(dominio, ator=_admin())
    assert resultado["estado"] == "indisponivel"
    assert db.obter_dominio_suspeito(dominio)["ativo"] == "desconhecido"


def test_uso_misto_pesa_menos_na_pontuacao():
    normal = pontuacao.avaliar(
        "https://site.example/a/1", nome="Morph1ne", dominios_vazamento=["site.example"]
    )
    misto = pontuacao.avaliar(
        "https://site.example/a/1",
        nome="Morph1ne",
        dominios_vazamento=["site.example"],
        uso_misto=True,
    )
    assert misto["nota"] < normal["nota"]


def test_campos_do_console_atualizam_com_auditoria():
    db.iniciar_banco()
    dominio = _dominio("auditoria")
    db.semear_dominios([{"dominio": dominio, "tipo": "outro", "status": "observado"}])
    dominios_admin.alterar(
        dominio,
        {"tipo": "forum", "uso_misto": 1, "observacao": "revisado"},
        ator=_admin(),
    )
    item = db.obter_dominio_suspeito(dominio)
    assert item["tipo"] == "forum"
    assert item["uso_misto"] == 1
    assert item["observacao"] == "revisado"
    eventos = db.listar_auditoria(limite=20, acao="dominio_alterado")
    assert any(evento["alvo_id"] == dominio for evento in eventos)


def test_lote_atualiza_so_os_dominios_escolhidos():
    db.iniciar_banco()
    um = _dominio("lote1")
    dois = _dominio("lote2")
    db.semear_dominios(
        [
            {"dominio": um, "tipo": "forum", "status": "sugerido"},
            {"dominio": dois, "tipo": "forum", "status": "sugerido"},
        ]
    )
    total = dominios_admin.alterar_lote([um], {"foco": 1}, ator=_admin())
    assert total == 1
    assert db.obter_dominio_suspeito(um)["foco"] == 1
    assert db.obter_dominio_suspeito(dois)["foco"] == 0
