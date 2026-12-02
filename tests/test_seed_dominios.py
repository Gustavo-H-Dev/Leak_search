"""Seed inicial de dominios: idempotente e sem sobrescrever (card K2)."""

import uuid

import pytest

from app import db
from app.core import dominios_suspeitos


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "seed.db")
    db.iniciar_banco()


def _dominio():
    return f"seed-{uuid.uuid4().hex[:8]}.example"


def test_seed_do_arquivo_tem_os_dominios_do_card():
    itens, _ignorados = dominios_suspeitos.carregar_seed()
    por_dominio = {item["dominio"]: item for item in itens}
    esperados = {
        "bunkr.cr",
        "bunkrsearch.com",
        "masterfap.net",
        "thefap.net",
        "xamadores.com",
        "erome.com",
        "socialmediagirls.com",
        "simpcity.su",
        "coomer.su",
        "fapello.com",
        "leakedzone.com",
        "thothub",
        "cyberdrop.me",
        "gofile.io",
        "pixeldrain.com",
        "mega.nz",
    }
    assert esperados <= set(por_dominio)
    assert por_dominio["socialmediagirls.com"]["foco"] is True
    assert por_dominio["socialmediagirls.com"]["tipo"] == "forum"
    assert por_dominio["mega.nz"]["uso_misto"] is True
    assert por_dominio["bunkr.cr"]["status"] == "aprovado"


def test_uso_misto_nunca_e_aprovado_pelo_seed(tmp_path, monkeypatch):
    arquivo = tmp_path / "seed.yaml"
    arquivo.write_text(
        """seed:
  - dominio: misto-teste.example
    tipo: hospedagem_arquivos
    status: aprovado
    uso_misto: true
  - dominio: forum-teste.example
    tipo: forum
    status: sugerido
    foco: true
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("DOMINIOS_SEED_ARQUIVO", str(arquivo))
    itens, _ignorados = dominios_suspeitos.carregar_seed()
    por_dominio = {item["dominio"]: item for item in itens}
    assert por_dominio["misto-teste.example"]["uso_misto"] is True
    assert por_dominio["misto-teste.example"]["status"] == "sugerido"
    assert por_dominio["forum-teste.example"]["foco"] is True


def test_seed_do_arquivo_marca_foco_no_banco():
    db.iniciar_banco()
    dominios_suspeitos.garantir_seed()
    focos = {item["dominio"] for item in db.dominios_foco()}
    assert "socialmediagirls.com" in focos


def test_rodar_duas_vezes_nao_duplica_e_nao_sobrescreve():
    db.iniciar_banco()
    dominio = _dominio()
    itens = [
        {
            "dominio": dominio,
            "tipo": "forum",
            "status": "sugerido",
            "observacao": "visto em teste",
            "foco": True,
        }
    ]
    primeiro = db.semear_dominios(itens)
    assert primeiro["criados"] == [dominio]
    assert primeiro["mantidos"] == []

    existente = db.obter_dominio_suspeito(dominio)
    assert existente["tipo"] == "forum"
    assert existente["foco"] == 1
    assert existente["observacao"] == "visto em teste"

    segundo = db.semear_dominios(
        [
            {
                "dominio": dominio,
                "tipo": "agregador_vazamento",
                "status": "aprovado",
                "observacao": "não pode sobrescrever",
            }
        ]
    )
    assert segundo["criados"] == []
    assert segundo["mantidos"] == [dominio]
    assert segundo["conflitos"] == [
        {
            "dominio": dominio,
            "status_no_banco": "sugerido",
            "status_pedido": "aprovado",
        }
    ]
    depois = db.obter_dominio_suspeito(dominio)
    assert depois["tipo"] == "forum"
    assert depois["status"] == "sugerido"
    assert depois["observacao"] == "visto em teste"
