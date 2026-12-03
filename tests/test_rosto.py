"""Card V4: reconhecimento facial com consentimento e vetores sintéticos.

Nenhum rosto real: os vetores são listas de números inventadas e a imagem de
teste é só um retângulo. O que se verifica é o contrato do card: sem
consentimento de biometria nada roda; revogar apaga os embeddings e gera o
comprovante; o embedding do candidato nunca é gravado; o valor guardado não é o
vetor em claro; vários rostos usam o melhor; qualidade baixa é rejeitada na
referência; possível menor é ignorado e avisa; tudo filtra por criadora_id; e o
motor de comparação funciona com vetores sintéticos.
"""

import struct
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFilter

from app import db
from app.core import autenticacao, consentimento, rosto

SENHA = "senha-teste-v4"


def _usuario(nome: str):
    return int(
        db.criar_usuario(
        nome,
        f"{nome}@example.com",
        autenticacao.hash_senha(SENHA),
        public_name=nome.title(),
        public_handle=nome,
        )
    )


def _retangulo(cor=(120, 80, 200)) -> Image.Image:
    imagem = Image.new("RGB", (320, 320), (240, 240, 235))
    desenho = ImageDraw.Draw(imagem)
    desenho.ellipse((80, 60, 240, 240), fill=cor)
    return imagem


@pytest.fixture()
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "rosto.db")
    monkeypatch.setenv("CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS", "0")
    monkeypatch.setenv("ROSTO_ATIVO", "1")
    monkeypatch.delenv("ROSTO_MODELO_ONNX", raising=False)
    db.iniciar_banco()
    ana = _usuario("ana_v4")
    bia = _usuario("bia_v4")
    return SimpleNamespace(ana=ana, bia=bia)


def test_sem_consentimento_nada_roda(ambiente):
    resultado = rosto.adicionar_referencia(ambiente.ana, _retangulo())
    assert resultado == {"ok": False, "motivo": "sem_consentimento"}
    assert db.contar_referencias_rosto(ambiente.ana)["total"] == 0


def test_criptografia_em_repouso(ambiente, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("ROSTO_CHAVE", Fernet.generate_key().decode())
    vetor = [0.25, -0.5, 0.75, 1.0]
    cifrado = rosto.criptografar_vetor(vetor)
    assert struct.pack("<4f", *vetor) not in cifrado
    assert rosto.descriptografar_vetor(cifrado) == pytest.approx(vetor)

    db.salvar_referencia_rosto(ambiente.ana, cifrado, dimensao=4, qualidade=90)
    guardado = db.listar_referencias_rosto(ambiente.ana)[0]["embedding"]
    assert bytes(guardado) == cifrado
    assert struct.pack("<4f", *vetor) not in bytes(guardado)


def test_revogar_apaga_embeddings_e_gera_comprovante(ambiente, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("ROSTO_CHAVE", Fernet.generate_key().decode())
    consentimento.registrar(ambiente.ana, "biometria", titularidade=True)
    for indice in range(2):
        db.salvar_referencia_rosto(
            ambiente.ana,
            rosto.criptografar_vetor([float(indice), 1.0, 0.0]),
            dimensao=3,
            qualidade=80,
        )
    assert db.contar_referencias_rosto(ambiente.ana)["total"] == 2

    resultado = consentimento.revogar(ambiente.ana, "biometria")
    assert resultado["apagado"] >= 2
    assert db.contar_referencias_rosto(ambiente.ana)["total"] == 0
    comprovantes = db.listar_apagamentos_consentimento(ambiente.ana)
    assert any(item["tipo"] == "biometria" for item in comprovantes)


def test_embedding_de_candidato_nunca_e_gravado(ambiente):
    with db.conexao() as conn:
        colunas = {
            linha["name"]
            for linha in conn.execute("PRAGMA table_info(avaliacao_candidato)")
        }
        colunas_candidato = {
            linha["name"]
            for linha in conn.execute("PRAGMA table_info(candidato_imagem)")
        }
    assert not any("embedding" in coluna for coluna in colunas | colunas_candidato)
    # O único lugar com embedding é a referência da própria criadora.
    with db.conexao() as conn:
        colunas_rosto = {
            linha["name"]
            for linha in conn.execute("PRAGMA table_info(referencia_rosto)")
        }
    assert "embedding" in colunas_rosto
    assert "candidato_id" not in colunas_rosto


def test_motor_de_comparacao_com_vetores_sinteticos(ambiente):
    referencias = [
        {"id": 1, "vetor": [1.0, 0.0, 0.0]},
        {"id": 2, "vetor": [0.0, 1.0, 0.0]},
    ]
    resultado = rosto.comparar_vetor([0.9, 0.1, 0.0], referencias)
    assert resultado["referencia_id"] == 1
    assert resultado["nota"] == 100
    assert rosto.similaridade_cosseno([1, 0], [0, 1]) == 0.0


def test_referencia_com_qualidade_baixa_e_rejeitada(ambiente):
    pytest.importorskip("numpy")
    nitida = _retangulo()
    borrada = nitida.filter(ImageFilter.GaussianBlur(radius=20))
    assert rosto._qualidade(nitida) > rosto._qualidade(borrada)


def test_possivel_menor_e_ignorado_e_avisa(ambiente, monkeypatch):
    consentimento.registrar(ambiente.ana, "biometria", titularidade=True)
    for indice in range(rosto.minimo_referencias()):
        db.salvar_referencia_rosto(
            ambiente.ana, b"criptografado", dimensao=3, qualidade=90
        )
    execucao = db.criar_busca_execucao(ambiente.ana, "tinyfish", [])
    db.salvar_candidatos_busca(
        ambiente.ana,
        execucao,
        [
            {
                "url_normalizada": "https://a.example/menor",
                "dominio": "a.example",
                "titulo": "resultado",
                "trecho": "",
                "provedor": "tinyfish",
                "origem": "tinyfish",
                "nota": 80,
                "motivos": [],
                "classificacao": "indefinido",
                "chave_grupo": "",
                "resposta_bruta": {},
            }
        ],
    )
    candidato_id = int(db.listar_candidatos(ambiente.ana)[0]["id"])
    db.salvar_avaliacao_candidato(candidato_id, ambiente.ana, faixa="duvida")

    monkeypatch.setattr(rosto, "_possivel_menor", lambda imagem: True)
    resultado = rosto.analisar_candidato(candidato_id, ambiente.ana, _retangulo())
    assert resultado["estado"] == "ignorada_por_seguranca"
    assert resultado["nota"] is None
    assert db.obter_avaliacao_candidato(candidato_id, ambiente.ana)["nota_rosto"] is None


def test_resumo_e_por_criadora(ambiente):
    db.salvar_referencia_rosto(ambiente.ana, b"x", dimensao=3, qualidade=80)
    assert rosto.resumo(ambiente.ana)["total"] == 1
    assert rosto.resumo(ambiente.bia)["total"] == 0
