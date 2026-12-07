"""Card V5: revisão com imagem para a criadora e para o operador.

Sem imagens reais. As miniaturas são bytes de teste e os cartões são montados a
partir de avaliações sintéticas. Cobre o aceite: a criadora não vê números nem
faixas técnicas, o "improvável" não aparece para ela, "É outra pessoa" cria a
rejeição por hash, o lote respeita 10, o desfazer funciona, a amostra de
auditoria é registrada, o toque no site original é auditado e tudo filtra por
criadora_id / atribuição.
"""

import json
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, consentimento, revisao_imagem, validacao_imagem
from app.main import app

SENHA = "senha-teste-v5"


def _usuario(nome: str, papel: str = "cliente"):
    usuario_id = int(
        db.criar_usuario(
            nome,
            f"{nome}@example.com",
            autenticacao.hash_senha(SENHA),
            public_name=nome.title(),
            public_handle=nome,
        )
    )
    if papel != "cliente":
        db.atualizar_perfil_usuario(usuario_id, papel)
    return usuario_id


def _hashes(valor: str) -> dict:
    return {"phash": [valor], "dhash": [valor], "whash": [valor]}


def _candidato(
    criadora_id: int,
    url: str,
    *,
    nota: int = 80,
    texto: str = "resultado",
    chave_grupo: str = "",
):
    execucao = db.criar_busca_execucao(criadora_id, "tinyfish", [])
    db.salvar_candidatos_busca(
        criadora_id,
        execucao,
        [
            {
                "url_normalizada": url,
                "dominio": "site.example",
                "titulo": texto,
                "trecho": "",
                "provedor": "tinyfish",
                "origem": "tinyfish",
                "nota": nota,
                "motivos": [],
                "classificacao": "indefinido",
                "chave_grupo": chave_grupo,
                "resposta_bruta": {},
            }
        ],
    )
    for linha in db.listar_candidatos(criadora_id):
        if linha["url"] == url:
            return int(linha["id"])
    raise AssertionError("candidato não salvo")


def _avaliar(
    criadora_id: int,
    url: str,
    faixa: str,
    hashes: str = "abcabcabcabcabca",
    chave_grupo: str = "",
    nota: int = 80,
):
    candidato_id = _candidato(
        criadora_id, url, nota=nota, chave_grupo=chave_grupo
    )
    db.salvar_candidato_imagem(
        candidato_id,
        criadora_id,
        origem="miniatura",
        hashes=_hashes(hashes),
        largura=640,
        altura=480,
        estado="ok",
        miniatura=b"\xff\xd8\xff\xe0borrada",
        provedor="tinyfish",
    )
    db.salvar_avaliacao_candidato(
        candidato_id,
        criadora_id,
        nota_texto=70,
        nota_imagem=90 if faixa == "validado" else 50,
        nota_final=85 if faixa == "validado" else 60,
        faixa=faixa,
        explicacao=validacao_imagem.FAIXAS_CRIADORA[faixa],
        decisao_maquina=faixa,
    )
    return candidato_id


@pytest.fixture()
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CAMINHO_DB", tmp_path / "revisao_imagem.db")
    monkeypatch.setenv("CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS", "0")
    db.iniciar_banco()
    ana = _usuario("ana_v5")
    bia = _usuario("bia_v5")
    operador = _usuario("operador_v5", "operador")
    consentimento.registrar(ana, "imagem", titularidade=True)
    consentimento.registrar(bia, "imagem", titularidade=True)
    return SimpleNamespace(ana=ana, bia=bia, operador=operador)


def test_lote_respeita_10_e_mostra_progresso(ambiente):
    for indice in range(12):
        _avaliar(ambiente.ana, f"https://a.example/{indice}", "duvida")
    dados = revisao_imagem.fila_criadora(ambiente.ana)
    assert len(dados["fila"]) == 10
    assert dados["total_fila"] == 12
    assert dados["restantes"] == 2
    assert dados["limite"] == 10


def test_improvarel_nao_aparece_para_criadora(ambiente):
    _avaliar(ambiente.ana, "https://a.example/duvida", "duvida")
    _avaliar(ambiente.ana, "https://a.example/cantor", "improvavel")
    _avaliar(ambiente.ana, "https://a.example/certo", "validado")
    dados = revisao_imagem.fila_criadora(ambiente.ana)
    faixas = {item["faixa"] for item in dados["fila"]}
    assert faixas == {"duvida"}
    assert dados["improaveis"] == 1
    assert len(dados["identificados"]) == 1


def test_outra_pessoa_cria_rejeicao_e_arquiva_parecidos(ambiente):
    primeiro = _avaliar(ambiente.ana, "https://a.example/um", "duvida", "1111111111111111")
    parecido = _avaliar(ambiente.ana, "https://a.example/dois", "duvida", "1111111111111111")

    resultado = revisao_imagem.decidir(
        ambiente.ana, [primeiro], "outra_pessoa", ambiente.ana
    )
    assert db.obter_candidato(primeiro, ambiente.ana)["status"] == "not_me"
    assert resultado["rejeicoes"]
    assert db.listar_rejeicoes_hash(ambiente.ana)
    avaliacao_par = db.obter_avaliacao_candidato(parecido, ambiente.ana)
    assert avaliacao_par["faixa"] == "improvavel"


def test_e_meu_grava_hash_vazado_confirmado(ambiente):
    candidato = _avaliar(ambiente.ana, "https://a.example/meu", "validado")
    revisao_imagem.decidir(ambiente.ana, [candidato], "meu", ambiente.ana)
    assert db.obter_candidato(candidato, ambiente.ana)["status"] == "leaked"
    assert db.listar_hashes_vazados_confirmados(ambiente.ana)


def test_desfazer_reverte_decisao_rejeicoes_e_arquivamento(ambiente):
    primeiro = _avaliar(ambiente.ana, "https://a.example/um", "duvida", "2222222222222222")
    parecido = _avaliar(ambiente.ana, "https://a.example/dois", "duvida", "2222222222222222")
    resultado = revisao_imagem.decidir(
        ambiente.ana, [primeiro], "outra_pessoa", ambiente.ana
    )

    desfeito = revisao_imagem.desfazer(
        ambiente.ana,
        resultado["anteriores"],
        rejeicoes=resultado["rejeicoes"],
        faixas_anteriores=resultado["faixas_anteriores"],
    )
    assert desfeito["revertidos"] == 1
    assert db.obter_candidato(primeiro, ambiente.ana)["status"] == "pending"
    assert db.listar_rejeicoes_hash(ambiente.ana) == []
    assert db.obter_avaliacao_candidato(parecido, ambiente.ana)["faixa"] == "duvida"


def test_lote_acima_de_10_e_recusado(ambiente):
    ids = [int(linha["id"]) for linha in db.listar_candidatos(ambiente.ana)]
    with pytest.raises(ValueError):
        revisao_imagem.decidir(ambiente.ana, list(range(1, 12)), "nao_sei", ambiente.ana)
    assert ids == []


def test_contestar_volta_para_a_fila(ambiente):
    candidato = _avaliar(ambiente.ana, "https://a.example/contestar", "validado")
    revisao_imagem.contestar(ambiente.ana, candidato, ambiente.ana)
    avaliacao = db.obter_avaliacao_candidato(candidato, ambiente.ana)
    assert avaliacao["faixa"] == "duvida"
    assert avaliacao["decisao_humana"] == "contestado"
    assert revisao_imagem.fila_criadora(ambiente.ana)["fila"][0]["candidato_id"] == candidato


def test_amostra_de_auditoria_registra_correcao(ambiente):
    candidato = _avaliar(ambiente.ana, "https://a.example/amostra", "improvavel")
    db.salvar_avaliacao_candidato(
        candidato,
        ambiente.ana,
        nota_texto=70,
        nota_imagem=30,
        nota_final=40,
        faixa="improvavel",
        amostra_auditoria=True,
        decisao_maquina="improvavel",
    )
    assert revisao_imagem.fila_operador(ambiente.ana)["amostra"]

    revisao_imagem.corrigir_amostra(ambiente.ana, candidato, False, ambiente.operador)
    avaliacao = db.obter_avaliacao_candidato(candidato, ambiente.ana)
    assert avaliacao["faixa"] == "duvida"
    assert avaliacao["decisao_humana"] == "corrigido"


def test_fila_e_por_criadora(ambiente):
    _avaliar(ambiente.ana, "https://a.example/ana", "duvida")
    _avaliar(ambiente.bia, "https://b.example/bia", "duvida")
    dados = revisao_imagem.fila_criadora(ambiente.ana)
    assert dados["total_fila"] == 1
    assert dados["fila"][0]["criadora_id"] == ambiente.ana


def test_tela_unica_da_criadora_mostra_a_imagem_em_duvida(ambiente):
    candidato = _avaliar(ambiente.ana, "https://a.example/olhar", "duvida")
    cliente = TestClient(app)
    token = re.search(r'name="csrf-token" content="([^"]+)"', cliente.get("/login").text).group(1)
    resposta = cliente.post(
        "/login",
        data={"csrf_token": token, "username": "ana_v5", "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303

    # A tela separada virou um redirecionamento para a fila única.
    antiga = cliente.get("/revisao/imagem", follow_redirects=False)
    assert antiga.status_code == 303
    assert antiga.headers["location"] == "/revisao"

    pagina = cliente.get("/revisao")
    assert pagina.status_code == 200
    assert "imagem em dúvida" in pagina.text
    assert "É meu" in pagina.text
    assert "É outra pessoa com o mesmo nome" in pagina.text
    assert "nota final" not in pagina.text.lower()
    assert "concordância" not in pagina.text.lower()
    assert "validado" not in pagina.text.lower()
    assert "improvável" not in pagina.text.lower()
    assert str(candidato) in pagina.text

    miniatura = cliente.get(f"/imagens-candidatos/{candidato}/miniatura")
    assert miniatura.status_code == 200
    assert miniatura.headers["content-type"].startswith("image/jpeg")
    assert miniatura.content.startswith(b"\xff\xd8")

    aberto = cliente.get(f"/revisao/imagem/{candidato}/abrir", follow_redirects=False)
    assert aberto.status_code == 303
    assert aberto.headers["location"] == "https://a.example/olhar"


def test_item_em_duvida_abaixo_do_corte_entra_na_fila_unica(ambiente):
    candidato = _avaliar(
        ambiente.ana, "https://a.example/corte", "duvida", nota=1
    )
    cliente = TestClient(app)
    token = re.search(r'name="csrf-token" content="([^"]+)"', cliente.get("/login").text).group(1)
    cliente.post(
        "/login",
        data={"csrf_token": token, "username": "ana_v5", "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )

    pagina = cliente.get("/revisao")
    assert pagina.status_code == 200
    # A nota de texto ficou abaixo do corte (30), mas a imagem deixou dúvida.
    assert f"candidato-{candidato}" in pagina.text
    assert "imagem em dúvida" in pagina.text


def test_desfazer_pela_fila_unica_restaura_a_rejeicao(ambiente):
    candidato = _avaliar(
        ambiente.ana, "https://a.example/desfazer", "duvida", "4444444444444444"
    )
    resultado = revisao_imagem.decidir(
        ambiente.ana, [candidato], "outra_pessoa", ambiente.ana
    )
    cliente = TestClient(app)
    token = re.search(r'name="csrf-token" content="([^"]+)"', cliente.get("/login").text).group(1)
    cliente.post(
        "/login",
        data={"csrf_token": token, "username": "ana_v5", "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    pagina = cliente.get("/revisao")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina.text).group(1)

    resposta = cliente.post(
        "/revisao/desfazer",
        data={
            "csrf_token": csrf,
            "target_user_id": str(ambiente.ana),
            "anteriores": json.dumps(resultado["anteriores"]),
            "rejeicoes": json.dumps(resultado["rejeicoes"]),
            "faixas_anteriores": json.dumps(resultado["faixas_anteriores"]),
            "imagem": "1",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert db.obter_candidato(candidato, ambiente.ana)["status"] == "pending"
    assert db.listar_rejeicoes_hash(ambiente.ana) == []


def test_reclassificar_grupo_e_listar_ignorados(ambiente):
    primeiro = _avaliar(
        ambiente.ana, "https://a.example/g1", "duvida", chave_grupo="album:9"
    )
    segundo = _avaliar(
        ambiente.ana, "https://a.example/g2", "duvida", chave_grupo="album:9"
    )
    atualizados = revisao_imagem.reclassificar_grupo(
        ambiente.ana, "album:9", "validado", ambiente.operador
    )
    assert atualizados == 2
    assert db.obter_avaliacao_candidato(primeiro, ambiente.ana)["faixa"] == "validado"
    assert db.obter_avaliacao_candidato(segundo, ambiente.ana)["faixa"] == "validado"

    ignorado = _candidato(ambiente.ana, "https://a.example/menor")
    db.salvar_candidato_imagem(
        ignorado,
        ambiente.ana,
        origem="miniatura",
        hashes={},
        largura=0,
        altura=0,
        estado="ignorada_por_seguranca",
        motivo="Possível conteúdo envolvendo menores; nada foi guardado.",
        miniatura=b"",
    )
    lista = db.listar_ignorados_por_seguranca(ambiente.ana)
    assert [item["candidato_id"] for item in lista] == [ignorado]


def test_card_sem_foto_pede_a_imagem_sozinho(ambiente, monkeypatch):
    candidato = _candidato(ambiente.ana, "https://a.example/sem-foto")
    cliente = TestClient(app)
    token = re.search(r'name="csrf-token" content="([^"]+)"', cliente.get("/login").text).group(1)
    assert cliente.post(
        "/login",
        data={"csrf_token": token, "username": "ana_v5", "senha": SENHA, "next": "/"},
        follow_redirects=False,
    ).status_code == 303

    pagina = cliente.get("/revisao")
    assert pagina.status_code == 200
    # O card pede a foto sozinho e mostra o aviso no lugar da imagem.
    assert "data-previa-form" in pagina.text
    assert "Buscando a foto do site" in pagina.text

    pedidos = []

    def coletar(candidato_id, criadora_id=None):
        pedidos.append((candidato_id, criadora_id))
        return {"estado": "sem_imagem", "motivo": "O site não publica uma foto."}

    monkeypatch.setattr("app.main.candidatos_imagem_core.coletar_candidato", coletar)
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina.text).group(1)
    resposta = cliente.post(
        f"/revisao/{candidato}/foto",
        data={"csrf_token": csrf, "target_user_id": ambiente.ana},
        headers={"Accept": "application/json"},
    )
    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados["ok"] is False
    assert dados["estado"] == "sem_imagem"
    assert dados["imagem_url"] == ""
    assert dados["mensagem"] == "O site não publica uma foto que possamos trazer."
    assert pedidos == [(candidato, ambiente.ana)]


def test_operador_so_ve_criadora_atribuida(ambiente):
    _avaliar(ambiente.ana, "https://a.example/ana", "duvida")
    db.atribuir_operador(ambiente.operador, ambiente.ana)
    operador = TestClient(app)
    token = re.search(r'name="csrf-token" content="([^"]+)"', operador.get("/login").text).group(1)
    operador.post(
        "/login",
        data={"csrf_token": token, "username": "operador_v5", "senha": SENHA, "next": "/"},
        follow_redirects=False,
    )
    antiga = operador.get(
        f"/operador/imagens?criadora_id={ambiente.ana}", follow_redirects=False
    )
    assert antiga.status_code == 303
    assert antiga.headers["location"] == f"/revisao?target_user_id={ambiente.ana}"
    pagina_console = operador.get("/operador").text
    assert "/operador/imagens" not in pagina_console
    assert 'href="/revisao"' in pagina_console
    assert operador.get(f"/operador/imagens?criadora_id={ambiente.ana}").status_code == 200
    assert operador.get(f"/operador/imagens?criadora_id={ambiente.bia}").status_code == 403
