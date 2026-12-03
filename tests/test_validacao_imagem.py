"""Card V3: validação por imagem, faixas e modo sombra.

Dados sintéticos: hashes são hexadecimais inventados, sem nenhuma imagem real.
O que se verifica é o contrato do card: o homônimo com o mesmo texto e hashes
diferentes cai em faixas diferentes, texto sozinho nunca valida, rosto sozinho
não aciona aviso, as faixas e os limites são configuráveis, o modo sombra não
age, a amostra de auditoria é sorteada, a rejeição por hash arquiva parecidos, a
criadora não vê números e tudo filtra por criadora_id.
"""

from types import SimpleNamespace

import pytest

from app import db
from app.core import autenticacao, consentimento, validacao_imagem

SENHA = "senha-teste-v3"


def _usuario(nome: str, handle: str):
    return int(
        db.criar_usuario(
        nome,
        f"{nome}@example.com",
        autenticacao.hash_senha(SENHA),
        public_name=nome.title(),
        public_handle=handle,
        )
    )


def _hashes(valor: str = "0" * 16) -> dict:
    return {
        "phash": [valor],
        "dhash": [valor],
        "whash": [valor],
        "variantes": ["original"],
    }


def _referencia(criadora_id: int, valor: str, midia: str = "ref-1"):
    db.criar_referencia_imagem(
        criadora_id,
        origem="upload_criadora",
        tipo="foto",
        midia_origem=midia,
        hashes=_hashes(valor),
        impressao=valor,
    )


def _candidato(criadora_id: int, url: str, *, nota: int = 80) -> int:
    execucao = db.criar_busca_execucao(criadora_id, "tinyfish", [])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao,
        [
            {
                "url_normalizada": url,
                "dominio": "site-vazado.example",
                "titulo": "morph1ne vídeos",
                "trecho": "pacote completo",
                "provedor": "tinyfish",
                "origem": "tinyfish",
                "nota": nota,
                "motivos": ["nome aparece no título"],
                "classificacao": "provavel_vazamento",
                "chave_grupo": "",
                "resposta_bruta": {},
            }
        ],
    )
    for linha in db.listar_candidatos(criadora_id):
        if linha["url"] == url:
            return int(linha["id"])
    raise AssertionError("candidato não foi salvo")


def _imagem(candidato_id: int, criadora_id: int, valor: str | None):
    estado = "ok" if valor else "sem_imagem"
    db.salvar_candidato_imagem(
        candidato_id,
        criadora_id,
        origem="miniatura" if valor else "",
        hashes=_hashes(valor) if valor else {},
        largura=640 if valor else 0,
        altura=480 if valor else 0,
        estado=estado,
        motivo="" if valor else "Não há imagem pública para este resultado.",
        miniatura=b"\xff\xd8\xff\xe0miniatura",
        provedor="tinyfish",
    )


@pytest.fixture()
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "validacao.db")
    monkeypatch.setenv("CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS", "0")
    monkeypatch.delenv("VALIDACAO_MODO_SOMBRA", raising=False)
    monkeypatch.delenv("VALIDACAO_AMOSTRA_PERCENTUAL", raising=False)
    db.iniciar_banco()
    ana = _usuario("ana_v3", "ana")
    bia = _usuario("bia_v3", "bia")
    consentimento.registrar(ana, "imagem", titularidade=True)
    consentimento.registrar(bia, "imagem", titularidade=True)
    _referencia(ana, "0" * 16)
    return SimpleNamespace(ana=ana, bia=bia)


def test_homonimo_mesmo_texto_faixas_diferentes(ambiente):
    perto = _candidato(ambiente.ana, "https://a.example/perto")
    longe = _candidato(ambiente.ana, "https://a.example/cantor")
    _imagem(perto, ambiente.ana, "0" * 16)
    _imagem(longe, ambiente.ana, "f" * 16)

    avaliacao_perto = validacao_imagem.avaliar_candidato(perto, criadora_id=ambiente.ana)
    avaliacao_longe = validacao_imagem.avaliar_candidato(longe, criadora_id=ambiente.ana)

    assert avaliacao_perto["faixa"] == "validado"
    assert avaliacao_perto["nota_imagem"] == 100
    assert avaliacao_perto["concordancia"] == 3
    assert avaliacao_longe["faixa"] == "improvavel"
    assert avaliacao_longe["nota_imagem"] == 0
    assert avaliacao_perto["explicacao"] != avaliacao_longe["explicacao"]


def test_texto_forte_sem_imagem_nunca_valida(ambiente):
    candidato = _candidato(ambiente.ana, "https://a.example/sem-imagem", nota=100)
    _imagem(candidato, ambiente.ana, None)

    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["faixa"] == "sem_imagem"
    assert avaliacao["nota_texto"] == 100
    assert avaliacao["nota_final"] <= validacao_imagem.limite_improvavel()
    assert avaliacao["explicacao"] == "Não encontramos imagem para comparar."


def test_rosto_sozinho_nao_valida_nem_aciona_aviso(ambiente):
    candidato = _candidato(ambiente.ana, "https://a.example/rosto", nota=20)
    _imagem(candidato, ambiente.ana, "0123456789abcdef")
    validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    db.atualizar_nota_rosto(candidato, ambiente.ana, 95, 1)

    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["faixa"] == "duvida"
    assert avaliacao["nota_rosto"] == 95
    assert validacao_imagem.pode_enviar_aviso(avaliacao) is False


def test_modo_sombra_ligado_por_padrao_nao_age(ambiente, monkeypatch):
    candidato = _candidato(ambiente.ana, "https://a.example/sombra")
    _imagem(candidato, ambiente.ana, "0" * 16)
    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["modo_sombra"] is True
    assert validacao_imagem.acao_automatica(avaliacao) == ""

    monkeypatch.setenv("VALIDACAO_MODO_SOMBRA", "0")
    assert validacao_imagem.modo_sombra() is False
    atualizada = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    # Opção B: fora do modo sombra a única ação é pedir confirmação à criadora.
    assert validacao_imagem.acao_automatica(atualizada) == "pedir_confirmacao_criadora"


def test_rejeicao_por_hash_arquiva_parecidos(ambiente):
    candidato = _candidato(ambiente.ana, "https://a.example/outra-pessoa")
    _imagem(candidato, ambiente.ana, "aaaaaaaaaaaaaaaa")
    db.adicionar_rejeicoes_hash(
        ambiente.ana, _hashes("aaaaaaaaaaaaaaaa"), candidato_id=candidato
    )

    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["faixa"] == "improvavel"
    assert any("outra pessoa" in motivo for motivo in avaliacao["motivos"])


def test_filtro_por_criadora_id(ambiente):
    candidato_bia = _candidato(ambiente.bia, "https://b.example/sem-referencia")
    _imagem(candidato_bia, ambiente.bia, "0" * 16)

    avaliacao = validacao_imagem.avaliar_candidato(candidato_bia, criadora_id=ambiente.bia)
    assert avaliacao["faixa"] == "sem_imagem"
    assert avaliacao["referencia_id"] is None

    # A referência da Ana não pode ser usada para a Bia.
    assert db.obter_avaliacao_candidato(candidato_bia, ambiente.ana) is None
    resultado = validacao_imagem.avaliar_candidato(candidato_bia, criadora_id=ambiente.ana)
    assert resultado["ok"] is False


def test_amostra_de_auditoria_sorteia(ambiente, monkeypatch):
    monkeypatch.setenv("VALIDACAO_AMOSTRA_PERCENTUAL", "100")
    candidato = _candidato(ambiente.ana, "https://a.example/auditoria")
    _imagem(candidato, ambiente.ana, "f" * 16)
    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["amostra_auditoria"] is True
    assert db.listar_amostra_auditoria(ambiente.ana)[0]["candidato_id"] == candidato


def test_limites_configuraveis(ambiente, monkeypatch):
    candidato = _candidato(ambiente.ana, "https://a.example/limite")
    _imagem(candidato, ambiente.ana, "0" * 16)
    monkeypatch.setenv("VALIDACAO_LIMITE_VALIDADO", "100")
    avaliacao = validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    assert avaliacao["nota_imagem"] == 100
    assert avaliacao["faixa"] == "validado"


def test_calibracao_conta_decisoes_humanas(ambiente):
    candidato = _candidato(ambiente.ana, "https://a.example/calibra")
    _imagem(candidato, ambiente.ana, "0" * 16)
    validacao_imagem.avaliar_candidato(candidato, criadora_id=ambiente.ana)
    db.definir_decisao_humana(candidato, ambiente.ana, "confirmado", ambiente.ana)

    dados = validacao_imagem.calibracao(ambiente.ana)
    assert dados["total"] == 1
    assert dados["confirmados"] == 1
    assert dados["precisao"] == 100
    assert dados["distribuicao"]
    assert dados["simulacao"]
    assert dados["semanas"]
