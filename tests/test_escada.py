"""Fase 5C: escada de escalonamento, prazos, transicoes e rotina diária."""

import re
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, busca_provedores, escada
from app.main import app

SENHA = "senha-teste-escada"
URL_A = "https://site-exemplo.example/a/1"
URL_B = "https://site-exemplo.example/a/2"
URL_TELEGRAM = "https://t.me/canal-exemplo/42"
DOMINIO = "site-exemplo.example"
CADEIA = {
    "dominio": DOMINIO,
    "host_nome": "HOSPEDAGEM EXEMPLO LTDA",
    "host_abuse_email": "abuso@hospedagem.example",
    "host_origem": "rdap",
    "registrador_nome": "Registro Exemplo",
    "registrador_abuse_email": "abuso@registro.example",
}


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


@pytest.fixture()
def ambiente(tmp_path):
    with patch.object(db, "CAMINHO_DB", tmp_path / "escada.db"):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_escada",
            "criadora_escada@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        outra = db.criar_usuario(
            "outra_escada",
            "outra_escada@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Bia",
            public_handle="bia",
        )
        for usuario in (criadora, outra):
            db.confirmar_email(usuario)
        for url, titulo in ((URL_A, "Ana album 1"), (URL_B, "Ana album 2")):
            db.adicionar_site_vazado(
                criadora,
                criadora,
                url,
                titulo,
                DOMINIO,
                "trecho",
                "",
                "tinyfish",
                {},
            )
        yield {"criadora": criadora, "outra": outra}


def _criar_pedido(ambiente, urls=(URL_A, URL_B), criado_em=None):
    pedido_id = db.criar_pedido_remocao(
        ambiente["criadora"],
        DOMINIO,
        "pt",
        "texto do pedido",
        "abuso@site-exemplo.example",
        "",
        "serpapi",
        [{"url": url, "titulo": "titulo"} for url in urls],
    )
    if criado_em:
        with db.conexao() as conn:
            conn.execute(
                "UPDATE pedido_remocao SET criado_em = ? WHERE id = ?",
                (criado_em, pedido_id),
            )
    return db.obter_pedido_remocao(ambiente["criadora"], pedido_id)


def _acoes(ambiente, pedido_id):
    return db.listar_acoes_remocao(ambiente["criadora"], pedido_id=pedido_id)


# --- Prazos e configuracao -------------------------------------------------


def test_prazos_calculados_a_partir_da_configuracao():
    regras = escada.carregar_regras()
    assert regras["degraus"], "regras da escada não carregaram"
    pedido = {"criado_em": "2026-12-01T10:00:00+00:00", "status": "a_enviar"}
    prazos = {item["chave"]: item for item in escada.calcular_prazos(pedido, regras, date(2026, 12, 1))}

    assert prazos["site"]["vence_em"] == "2026-12-01"
    assert prazos["site"]["prazo_dias"] == 4
    assert prazos["hospedagem_reenvio"]["vence_em"] == "2026-12-05"
    assert prazos["registrador"]["vence_em"] == "2026-12-09"
    assert prazos["registrador"]["prazo_dias"] == 7
    assert prazos["site"]["disponivel"] is True
    assert prazos["registrador"]["disponivel"] is False


def test_prazos_mudam_quando_o_arquivo_muda(tmp_path):
    caminho = tmp_path / "escada.yaml"
    caminho.write_text(
        "degraus:\n"
        "  - chave: site\n"
        "    camada: site\n"
        "    dia: 0\n"
        "    prazo_dias: 2\n"
        "  - chave: registrador\n"
        "    camada: registrador\n"
        "    dia: 2\n"
        "    prazo_dias: 3\n"
        "limiar_dominio: 2\n",
        encoding="utf-8",
    )
    regras = escada.carregar_regras(caminho)
    pedido = {"criado_em": "2026-12-01", "status": "a_enviar"}
    prazos = {item["chave"]: item for item in escada.calcular_prazos(pedido, regras, date(2026, 12, 1))}
    assert prazos["registrador"]["vence_em"] == "2026-12-03"
    assert prazos["site"]["prazo_dias"] == 2


# --- Criacao dos degraus e "nada e enviado" --------------------------------


def test_nada_e_enviado_automaticamente(ambiente):
    pedido = _criar_pedido(ambiente)
    with patch.object(busca_provedores, "buscar", return_value=[]) as busca:
        criadas = escada.garantir_degras(
            pedido, CADEIA, {"id": 1, "email": "abuso@site.example"}, agora=escada.hoje()
        )
        escada.rotina_diaria(limite_checagens=2)

    acoes = _acoes(ambiente, pedido["id"])
    assert len(acoes) == len(criadas) > 0
    assert {acao["status"] for acao in acoes} == {"a_enviar"}
    assert all(acao["enviado_em"] is None for acao in acoes)
    # Nenhum degrau foi enviado e nenhum aviso saiu (nada ativo para checar).
    assert not busca.called
    assert db.listar_avisos_usuario(ambiente["criadora"]) == []
    assert all(acao["status"] == "a_enviar" for acao in _acoes(ambiente, pedido["id"]))


def test_dia_zero_traz_site_google_bing_e_hospedagem_quando_conhecida(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(
        pedido, CADEIA, {"id": 1, "email": "abuso@site.example"}, agora=escada.hoje()
    )
    acoes = {acao["degrau"]: acao for acao in _acoes(ambiente, pedido["id"])}
    assert {"site", "google", "bing", "hospedagem"} <= set(acoes)
    assert acoes["site"]["destino"] == "abuso@site.example"
    assert acoes["hospedagem"]["destino"] == "abuso@hospedagem.example"
    assert "Enviado" not in acoes["site"]["texto"]  # sem marcador estranho
    assert acoes["site"]["texto"] == ""  # texto so depois da declaracao
    assert acoes["site"]["declaracao_em"] is None


def test_hospedagem_desconhecida_atras_de_cdn_nao_entra(ambiente):
    pedido = _criar_pedido(ambiente)
    cadeia_cdn = {
        "dominio": DOMINIO,
        "host_nome": "desconhecida; a CDN encaminha o aviso e informa a hospedagem",
        "host_origem": "cdn",
    }
    escada.garantir_degras(pedido, cadeia_cdn, None, agora=escada.hoje())
    degraus = {acao["degrau"] for acao in _acoes(ambiente, pedido["id"])}
    assert "hospedagem" not in degraus


def test_telegram_so_quando_ha_link_tme(ambiente):
    pedido = _criar_pedido(ambiente, criado_em="2026-12-01T10:00:00+00:00")
    for dia in (date(2026, 12, 1), date(2026, 12, 9), date(2026, 12, 9)):
        escada.garantir_degras(pedido, CADEIA, None, agora=dia)
    degraus = {acao["degrau"] for acao in _acoes(ambiente, pedido["id"])}
    assert "registrador" in degraus
    assert "telegram" not in degraus

    pedido_tg = _criar_pedido(
        ambiente, urls=(URL_TELEGRAM,), criado_em="2026-12-01T10:00:00+00:00"
    )
    for dia in (date(2026, 12, 1), date(2026, 12, 9), date(2026, 12, 9)):
        escada.garantir_degras(pedido_tg, CADEIA, None, agora=dia)
    degraus_tg = {acao["degrau"] for acao in _acoes(ambiente, pedido_tg["id"])}
    assert "telegram" in degraus_tg
    telegram = next(
        acao for acao in _acoes(ambiente, pedido_tg["id"]) if acao["degrau"] == "telegram"
    )
    assert telegram["destino"] == "dmca@telegram.org"
    declarada = escada.declarar_titularidade(
        pedido_tg, telegram, "criadora_escada"
    )
    assert URL_TELEGRAM in declarada["texto"]


# --- Transicoes ------------------------------------------------------------


def test_transicoes_validas_e_invalidas(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == "site")

    with pytest.raises(ValueError):
        db.atualizar_status_acao(ambiente["criadora"], acao["id"], "removido")

    enviada = db.atualizar_status_acao(ambiente["criadora"], acao["id"], "enviado")
    assert enviada["status"] == "enviado"
    assert enviada["enviado_em"]
    assert enviada["proximo_passo_em"]

    aguardando = db.atualizar_status_acao(
        ambiente["criadora"], acao["id"], "aguardando", nota="sem resposta ainda"
    )
    assert aguardando["status"] == "aguardando"
    assert "sem resposta ainda" in aguardando["anotacoes"]

    removida = db.atualizar_status_acao(ambiente["criadora"], acao["id"], "removido")
    assert removida["removido_em"]
    assert removida["proximo_passo_em"] is None
    with pytest.raises(ValueError):
        db.atualizar_status_acao(ambiente["criadora"], acao["id"], "enviado")

    eventos = db.listar_acoes_evento(acao["id"])
    assert [evento["status"] for evento in eventos] == [
        "criado",
        "enviado",
        "aguardando",
        "removido",
    ]


# --- Rotina diaria e vencimento -------------------------------------------


def test_vencimento_cria_uma_unica_tarefa(ambiente):
    pedido = _criar_pedido(ambiente, criado_em="2026-11-25T10:00:00+00:00")
    db.salvar_cadeia_dominio(
        DOMINIO, {**CADEIA, "expira_em": escada.hoje().isoformat()}
    )
    hoje = date(2026, 11, 25)
    escada.garantir_degras(pedido, CADEIA, None, agora=hoje)
    assert len(_acoes(ambiente, pedido["id"])) == 4

    # Prazos do dia 0 vencem e o link continua no ar.
    with db.conexao() as conn:
        conn.execute(
            "UPDATE acao_remocao SET status = 'aguardando', enviado_em = ?,"
            " proximo_passo_em = ? WHERE pedido_id = ?",
            ("2026-11-25T10:00:00+00:00", "2026-11-29", pedido["id"]),
        )
    primeira = escada.escalar_vencidas(date(2026, 12, 1))
    segunda = escada.escalar_vencidas(date(2026, 12, 1))
    assert primeira and not segunda
    degraus = [acao["degrau"] for acao in _acoes(ambiente, pedido["id"])]
    assert degraus.count("hospedagem_reenvio") == 1
    assert degraus.count("dmca") == 1
    assert len(degraus) == 6


def test_checagem_ausente_sugere_removido_sem_mudar_status(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == "site")
    db.atualizar_status_acao(ambiente["criadora"], acao["id"], "enviado")

    with patch.object(busca_provedores, "buscar", return_value=[]):
        consultas = escada.verificar_presenca(agora=escada.hoje(), limite=2)

    assert consultas >= 1
    atualizada = db.obter_acao_remocao(ambiente["criadora"], acao["id"])
    assert atualizada["status"] == "enviado"
    assert atualizada["checagem_resultado"] == "ausente"
    assert atualizada["sugestao_removido"] == 1


def test_rotina_diaria_roda_uma_vez_por_dia(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    with patch.object(busca_provedores, "buscar", return_value=[]) as busca:
        primeira = escada.rotina_diaria()
        segunda = escada.rotina_diaria()
    assert primeira["executada"] is True
    assert segunda["executada"] is False
    assert busca.call_count <= 2


# --- Agregacao e metricas --------------------------------------------------


def test_agregacao_por_dominio(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    outro = _criar_pedido(ambiente, urls=(URL_B,))
    with db.conexao() as conn:
        conn.execute(
            "UPDATE pedido_remocao SET dominio = 'outro-site.example' WHERE id = ?",
            (outro["id"],),
        )
    escada.garantir_degras(
        db.obter_pedido_remocao(ambiente["criadora"], outro["id"]),
        {**CADEIA, "dominio": "outro-site.example"},
        None,
        agora=escada.hoje(),
    )

    acoes = db.listar_acoes_remocao(ambiente["criadora"])
    metricas = escada.metricas(acoes)
    por_dominio = {item["dominio"]: item for item in metricas["dominios"]}
    assert por_dominio[DOMINIO]["criadas"] == 4
    assert por_dominio["outro-site.example"]["criadas"] == 4
    assert por_dominio[DOMINIO]["pendentes"] == 4
    sugestoes = escada.sugerir_dominio(metricas["dominios"], limiar=3)
    assert {item["dominio"] for item in sugestoes} == {DOMINIO, "outro-site.example"}


def test_metricas_por_camada_e_buscadores(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acoes = {acao["degrau"]: acao for acao in _acoes(ambiente, pedido["id"])}
    for degrau in ("google", "bing"):
        db.atualizar_status_acao(ambiente["criadora"], acoes[degrau]["id"], "enviado")
        db.atualizar_status_acao(ambiente["criadora"], acoes[degrau]["id"], "removido")
    db.atualizar_status_acao(ambiente["criadora"], acoes["site"]["id"], "enviado")
    db.atualizar_status_acao(ambiente["criadora"], acoes["site"]["id"], "recusado")

    metricas = escada.metricas(db.listar_acoes_remocao(ambiente["criadora"]))
    por_camada = {item["camada"]: item for item in metricas["camadas"]}
    assert por_camada["google"]["removidas"] == 1
    assert por_camada["google"]["taxa_remocao"] == 1.0
    assert por_camada["site"]["recusadas"] == 1
    assert metricas["buscadores"]["google"]["taxa_remocao"] == 1.0
    assert metricas["buscadores"]["bing"]["taxa_remocao"] == 1.0


# --- Tela e permissoes -----------------------------------------------------


def test_tela_do_pedido_mostra_escada_e_tarefas(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_escada")
    pedido = _criar_pedido(ambiente)

    with patch("app.core.cadeia.resolver", return_value=CADEIA):
        pagina = cliente.get(f"/remocao/{pedido['id']}")

    assert pagina.status_code == 200
    corpo = pagina.text
    assert "Escada de escalonamento" in corpo
    assert "Este aviso pode ser repassado ao operador do site" in corpo
    assert "Aviso ao site" in corpo
    assert "Dia 8" in corpo
    # A criadora acompanha o pedido; as ações ficam com a equipe.
    assert "Adicionar camada na mão" not in corpo
    assert "Ainda está no ar" not in corpo
    assert "Esta é a sua visão do pedido" in corpo


def test_declaracao_de_titularidade_libera_o_texto(ambiente):
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == "google")
    assert acao["texto"] == ""
    assert acao["declaracao_em"] is None

    declarada = escada.declarar_titularidade(pedido, acao, "criadora_escada")
    assert declarada["texto"]
    assert declarada["declaracao_em"]
    assert declarada["declaracao_usuario"] == "criadora_escada"
    evento = db.listar_acoes_evento(acao["id"])[-1]
    assert "Declaração de titularidade aceita" in evento["nota"]
    assert "criadora_escada" in evento["nota"]


@pytest.mark.parametrize("degrau", ["site", "hospedagem", "google", "bing", "registrador"])
def test_declaracao_gera_texto_para_cada_modelo(ambiente, degrau):
    pedido = _criar_pedido(ambiente, criado_em="2026-12-01T10:00:00+00:00")
    for dia in (date(2026, 12, 1), date(2026, 12, 9), date(2026, 12, 9)):
        escada.garantir_degras(pedido, CADEIA, None, agora=dia)
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == degrau)
    declarada = escada.declarar_titularidade(pedido, acao, "criadora_escada")
    assert declarada["texto"].strip()
    assert "Ana" in declarada["texto"]


def test_web_so_gera_texto_depois_do_checkbox(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_escada")
    pedido = _criar_pedido(ambiente)
    with patch("app.core.cadeia.resolver", return_value=CADEIA):
        cliente.get(f"/remocao/{pedido['id']}")
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == "site")
    pagina = cliente.get(
        f"/remocao/{pedido['id']}?degrau={acao['id']}"
    )
    assert "Declaro e gerar texto" in pagina.text
    assert "texto-degrau-area" not in pagina.text
    token = _csrf(pagina.text)

    sem_checkbox = cliente.post(
        f"/remocao/{pedido['id']}/escada/{acao['id']}/declarar",
        data={"csrf_token": token, "target_user_id": 0},
        follow_redirects=False,
    )
    assert sem_checkbox.status_code == 303
    assert "erro=" in sem_checkbox.headers["location"]
    assert db.obter_acao_remocao(ambiente["criadora"], acao["id"])["texto"] == ""

    com_checkbox = cliente.post(
        f"/remocao/{pedido['id']}/escada/{acao['id']}/declarar",
        data={"csrf_token": token, "target_user_id": 0, "declarar": "1"},
        follow_redirects=False,
    )
    assert com_checkbox.status_code == 303
    assert "mensagem=" in com_checkbox.headers["location"]
    atual = db.obter_acao_remocao(ambiente["criadora"], acao["id"])
    assert URL_A in atual["texto"]
    assert atual["declaracao_usuario"] == "criadora_escada"

    depois = cliente.get(f"/remocao/{pedido['id']}?degrau={acao['id']}")
    assert "texto-degrau-area" in depois.text
    assert "Declaração de titularidade aceita por" in depois.text


def test_cada_criadora_so_ve_as_proprias_acoes(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_escada")
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acao = _acoes(ambiente, pedido["id"])[0]
    token = _csrf(cliente.get(f"/remocao/{pedido['id']}").text)

    outra = TestClient(app)
    _entrar(outra, "outra_escada")
    token_outra = _csrf(outra.get("/remocao").text)
    assert outra.get(f"/remocao/{pedido['id']}").status_code == 404
    resposta = outra.post(
        f"/remocao/{pedido['id']}/escada/{acao['id']}/status",
        data={"csrf_token": token_outra, "target_user_id": 0, "status": "enviado"},
        follow_redirects=False,
    )
    assert resposta.status_code == 404
    assert db.obter_acao_remocao(ambiente["criadora"], acao["id"])["status"] == "a_enviar"


def test_status_invalido_pela_web_volta_com_erro(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_escada")
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())
    acao = next(a for a in _acoes(ambiente, pedido["id"]) if a["degrau"] == "site")
    token = _csrf(cliente.get(f"/remocao/{pedido['id']}").text)

    resposta = cliente.post(
        f"/remocao/{pedido['id']}/escada/{acao['id']}/status",
        data={"csrf_token": token, "target_user_id": 0, "status": "removido"},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert "erro=" in resposta.headers["location"]
    assert db.obter_acao_remocao(ambiente["criadora"], acao["id"])["status"] == "a_enviar"


def test_csv_da_escada_so_com_metadados(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_escada")
    pedido = _criar_pedido(ambiente)
    escada.garantir_degras(pedido, CADEIA, None, agora=escada.hoje())

    resposta = cliente.get("/remocao-metricas.csv")
    assert resposta.status_code == 200
    assert resposta.headers["content-type"].startswith("text/csv")
    corpo = resposta.content.decode("utf-8")
    assert "dominio;camada;degrau;status" in corpo
    assert DOMINIO in corpo
    assert "http" not in corpo
    assert URL_A not in corpo
