"""Cards 01 a 11: o que a tela de estratégias passou a fazer.

Testes sem rede: provedores são simulados e as consultas saem do banco SQLite
temporário de cada teste.
"""

import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db, main
from app.core import autenticacao, busca_provedores
from app.core import estrategias_busca as eb
from app.main import app

SENHA = "senha-teste-estrategia-v2"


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
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "estrategias-v2.db"),
        patch.dict(os.environ, {"SERPAPI_API_KEY": "", "TINYFISH_API_KEY": ""}),
    ):
        db.iniciar_banco()
        admin = db.criar_usuario(
            "admin_v2",
            "admin_v2@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Admin",
            public_handle="admin",
        )
        cliente = db.criar_usuario(
            "cliente_v2",
            "cliente_v2@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Mari",
            public_handle="marianax",
        )
        for user_id in (admin, cliente):
            db.confirmar_email(user_id)
        db.atualizar_perfil_usuario(admin, "admin")
        painel = TestClient(app)
        _entrar(painel, "admin_v2")
        yield SimpleNamespace(
            admin=admin, cliente=cliente, painel=painel, caminho=tmp_path
        )


def test_telas_de_admin_nao_mostram_codigos_de_fase(ambiente):
    painel = ambiente.painel
    for caminho in ("/admin/estrategias", "/admin/estrategias/1"):
        html = painel.get(caminho).text
        # Os ícones do menu são SVG e usam comandos como "M4 7h16"; os
        # checkboxes guardam o código no value, que o operador não vê.
        visivel = re.sub(r"<[^>]+>", " ", re.sub(r"<svg.*?</svg>", "", html, flags=re.S))
        for codigo in ("M1", "M2", "M3", "M4", "M5"):
            assert not re.search(
                rf"\b{codigo}\b", visivel
            ), f"{codigo} apareceu em {caminho}"
        assert "site_m4" not in html
        assert "Lens" not in html
        if caminho.endswith("/1"):
            assert "@ + termo de vazamento" in html
            assert "Busca em site específico" in html


def test_bloco_de_site_junta_focos_e_aprovados_sem_duplicar(ambiente):
    config = {
        **eb.config_padrao(),
        "modelos": ["M1", "M4"],
        "maximo_consultas": 20,
        "origens_site": ["focos", "aprovados", "lista_inicial"],
    }
    planos = eb.gerar_planos(config, ["marianax"], "Mari")
    sites = [plano for plano in planos if plano["modelo"] == "M4"]
    consultas = [plano["consulta"] for plano in sites]
    assert consultas == list(dict.fromkeys(consultas))
    origens = [plano["parametros"]["origem_site"] for plano in sites]
    assert origens[0] == "focos"
    assert set(origens) <= {"focos", "aprovados", "lista_inicial"}


def test_site_m4_antigo_vira_origem_de_aprovados():
    config = eb.normalizar_config({"site_m4": True, "usar_focos": True, "modelos": ["M1"]})
    assert config["origens_site"] == ["focos", "aprovados"]
    assert "site_m4" not in config
    assert "usar_focos" not in config


def test_lista_inicial_e_idempotente_e_entra_nas_consultas(ambiente):
    assert db.semear_hosts_lista_inicial() == 0
    hosts = {item["host"] for item in db.hosts_lista_inicial()}
    assert {"bunkr.cr", "pixeldrain.com", "gofile.io", "mega.nz"} <= hosts
    planos = eb.gerar_planos(
        {**eb.config_padrao(), "modelos": ["M1", "M2"]}, ["marianax"], "Mari"
    )
    assert any("mega" in plano["consulta"] for plano in planos)


def test_exclusoes_e_contexto_entram_nas_consultas_de_nome(ambiente):
    planos = eb.gerar_planos(
        {**eb.config_padrao(), "modelos": ["M1", "M2"]},
        ["marianax"],
        "Mari",
        perfil_nome="nome_comum",
        termos_exclusao=["cantor"],
        termos_contexto=["curitiba"],
    )
    nomes = [p["consulta"] for p in planos if p["modelo"] != "M1"]
    assert nomes and all("-cantor" in consulta for consulta in nomes)
    assert any("curitiba" in consulta for consulta in nomes)
    identidade = [p["consulta"] for p in planos if p["modelo"] == "M1"]
    assert identidade and all("-cantor" not in consulta for consulta in identidade)


def test_pontuacao_penaliza_exclusao_e_bonifica_contexto():
    from app.core import pontuacao

    sem = pontuacao.avaliar(
        "https://site.com/mari", "Mari vazado", "", arrobas=["marianax"], nome="Mari"
    )
    com_exclusao = pontuacao.avaliar(
        "https://site.com/mari",
        "Mari vazado - cantor",
        "",
        arrobas=["marianax"],
        nome="Mari",
        termos_exclusao=["cantor"],
    )
    assert com_exclusao["nota"] < sem["nota"]
    com_contexto = pontuacao.avaliar(
        "https://site.com/mari",
        "Mari vazado em Curitiba",
        "",
        arrobas=["marianax"],
        nome="Mari",
        termos_contexto=["curitiba"],
    )
    assert com_contexto["nota"] > sem["nota"]


def test_perfil_do_nome_sugere_e_so_troca_com_confirmacao(ambiente):
    painel = ambiente.painel
    atual = db.obter_estrategia_do_usuario(ambiente.cliente)
    token = _csrf(painel.get(f"/usuarios/{ambiente.cliente}/editar").text)
    resposta = painel.post(
        f"/usuarios/{ambiente.cliente}/editar",
        data={
            "csrf_token": token,
            "username": "cliente_v2",
            "email": "cliente_v2@example.com",
            "nome_publico": "Mari",
            "arroba": "marianax",
            "role": "cliente",
            "plano": "gratis",
            "senha": "",
            "confirmar_senha": "",
            "estrategia_busca_id": str(atual),
            "perfil_nome": "nome_comum",
            "termos_exclusao": "cantor",
            "termos_contexto": "curitiba",
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    # O perfil só sugere: a estratégia continua a mesma.
    assert db.obter_estrategia_do_usuario(ambiente.cliente) == atual
    sugestao = db.sugestao_estrategia(ambiente.cliente)
    assert sugestao and sugestao["estrategia_nome"] == "Nome comum"
    dados = db.dados_estrategia_do_usuario(ambiente.cliente)
    assert dados["termos_exclusao"] == ["cantor"]
    assert dados["termos_contexto"] == ["curitiba"]

    aceita = painel.post(
        f"/usuarios/{ambiente.cliente}/estrategia-sugerida",
        data={"csrf_token": _csrf(painel.get("/usuarios").text)},
        follow_redirects=False,
    )
    assert aceita.status_code == 303
    assert db.obter_estrategia_do_usuario(ambiente.cliente) == sugestao["estrategia_id"]
    assert (
        db.dados_estrategia_do_usuario(ambiente.cliente)["estrategia_origem"]
        == "sugerida_aceita"
    )


def test_modos_inicial_e_continuo(ambiente):
    assert db.modo_busca_da_conta(ambiente.cliente) == "inicial"
    db.concluir_varredura_inicial(ambiente.cliente, execucao_id=None)
    assert db.modo_busca_da_conta(ambiente.cliente) == "continuo"
    db.reabrir_varredura_inicial(ambiente.cliente)
    assert db.modo_busca_da_conta(ambiente.cliente) == "inicial"

    previa = eb.previa(eb.config_padrao())
    assert "inicial" in previa and "continuo" in previa


def test_provedores_em_paralelo_juntam_sem_repetir(monkeypatch):
    def serpapi_falsa(query, **kwargs):
        return [
            busca_provedores.Candidato(
                url="https://a.com/1",
                dominio="a.com",
                titulo="A",
                trecho="",
                provedor="serpapi",
                provedores=("serpapi",),
            ),
            busca_provedores.Candidato(
                url="https://b.com/2",
                dominio="b.com",
                titulo="B",
                trecho="",
                provedor="serpapi",
                provedores=("serpapi",),
            ),
        ]

    def tinyfish_falsa(query, **kwargs):
        return [
            busca_provedores.Candidato(
                url="https://a.com/1",
                dominio="a.com",
                titulo="A",
                trecho="",
                provedor="tinyfish",
                provedores=("tinyfish",),
            )
        ]

    monkeypatch.setattr(busca_provedores, "buscar_serpapi", serpapi_falsa)
    monkeypatch.setattr(busca_provedores, "buscar_tinyfish", tinyfish_falsa)
    resultados, erros = busca_provedores.buscar_paralelo(
        "mari vazado", ["serpapi", "tinyfish"]
    )
    assert not erros
    assert len(resultados) == 2
    repetido = next(item for item in resultados if item.url == "https://a.com/1")
    assert set(repetido.provedores) == {"serpapi", "tinyfish"}


def test_provedor_paralelo_nao_derruba_a_busca_quando_um_falha(monkeypatch):
    def tinyfish_quebrada(query, **kwargs):
        raise RuntimeError("sem rede")

    monkeypatch.setattr(
        busca_provedores,
        "buscar_serpapi",
        lambda query, **kwargs: [
            busca_provedores.Candidato(
                url="https://a.com/1",
                dominio="a.com",
                titulo="A",
                trecho="",
                provedor="serpapi",
                provedores=("serpapi",),
            )
        ],
    )
    monkeypatch.setattr(busca_provedores, "buscar_tinyfish", tinyfish_quebrada)
    resultados, erros = busca_provedores.buscar_paralelo(
        "mari vazado", ["serpapi", "tinyfish"]
    )
    assert len(resultados) == 1
    assert erros and "tinyfish" in erros[0]


def test_escalada_agenda_uma_execucao_e_nao_encadeia(ambiente):
    from app.core import escalada_busca

    config = {
        **eb.config_padrao(),
        "escalada": {
            "ativo": True,
            "condicao": "candidatos_abaixo",
            "minimo_candidatos": 3,
            "acao": "varredura_inicial",
            "maximo_semana": 1,
            "maximo_mes": 3,
        },
    }
    decisao = escalada_busca.decidir(
        ambiente.cliente, {"novos": 0}, config, modo="continuo"
    )
    assert decisao and decisao["acao"] == "varredura_inicial"
    escalada_busca.registrar(ambiente.cliente, None, decisao)
    pendente = db.consumir_escalada_pendente(ambiente.cliente)
    assert pendente["acao"] == "varredura_inicial"
    assert db.consumir_escalada_pendente(ambiente.cliente) == {}
    # Já gastou o limite da semana: não agenda de novo.
    assert escalada_busca.decidir(
        ambiente.cliente, {"novos": 0}, config, modo="continuo"
    ) is None
    # Execução escalada nunca encadeia.
    assert escalada_busca.decidir(
        ambiente.cliente, {"novos": 0}, config, modo="continuo", escalada=True
    ) is None


def test_rendimento_e_csv(ambiente):
    execucao = db.criar_busca_execucao(ambiente.cliente, "serpapi", ["vazado"])
    db.registrar_consulta_log(
        execucao,
        "M1",
        "marianax vazado",
        provedor="serpapi",
        modo="continuo",
        chamadas=1,
        resultados=4,
        estrategia_id=1,
        estrategia_nome="Padrão",
    )
    linhas = db.rendimento_consultas()
    assert linhas and int(linhas[0]["chamadas"]) == 1
    assert int(linhas[0]["resultados"]) == 4

    painel = ambiente.painel
    pagina = painel.get("/admin/estrategias/rendimento")
    assert pagina.status_code == 200
    assert "@ + termo de vazamento" in pagina.text
    assert "Calibração dos cortes" in pagina.text
    csv = painel.get("/admin/estrategias/rendimento.csv")
    assert csv.status_code == 200
    assert "text/csv" in csv.headers["content-type"]
    assert "estrategia,bloco,provedor,modo" in csv.text


def test_receitas_nao_duplicam(ambiente):
    antes = len(db.listar_estrategias_busca())
    assert db.semear_receitas_estrategia() == 0
    assert len(db.listar_estrategias_busca()) == antes


def test_configuracao_de_retencao_e_validacao_por_imagem(ambiente):
    painel = ambiente.painel
    token = _csrf(painel.get("/admin/estrategias/1").text)
    resposta = painel.post(
        "/admin/estrategias/1",
        data={
            "csrf_token": token,
            "nome": "Padrão",
            "descricao": "",
            "termos": "vazado",
            "sites": "erome.com",
            "modelos": ["M1", "M2"],
            "maximo_consultas": "10",
            "maximo_termos_m1": "2",
            "origens_site": ["focos"],
            "usar_hosts_aprovados": "1",
            "usar_hosts_lista_inicial": "1",
            "exigir_validacao_imagem": "1",
            "retencao_biometria_dias": "180",
            "inicial_modo": "1",
            "inicial_maximo_consultas": "10",
            "inicial_modelos": ["M1"],
            "continuo_modo": "1",
            "continuo_maximo_consultas": "5",
            "continuo_modelos": ["M1"],
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    config = db.obter_estrategia_busca(1)["config"]
    assert config["exigir_validacao_imagem"] is True
    assert config["retencao_biometria_dias"] == 180
    assert config["varredura_inicial"]["maximo_consultas"] == 10
    assert config["monitoramento"]["maximo_consultas"] == 5


def test_previa_mostra_origem_do_site_e_total_de_chamadas(ambiente):
    painel = ambiente.painel
    html = painel.get("/admin/estrategias/1").text
    token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    form = {
        "csrf_token": token,
        "amostra_arroba": "exemplo",
        "amostra_nome": "Exemplo",
        "modelos": ["M4"],
        "origens_site": ["lista_inicial", "vazamento"],
        "usar_hosts_lista_inicial": "on",
        "sites": "site-vazamento.example",
        "maximo_consultas": "12",
        "termos": "vazado\nleaked",
    }
    resposta = painel.post("/admin/estrategias/previa", data=form)
    assert resposta.status_code == 200
    dados = resposta.json()
    origens = {item["origem"] for item in dados["modos"]["inicial"] if item["origem"]}
    assert "Hosts da lista inicial" in origens
    assert "Sites de vazamento conhecidos da estratégia" in origens
    # Cada consulta roda em um provedor por vez quando não há chave configurada.
    assert dados["chamadas"]["inicial"] >= len(dados["modos"]["inicial"])
    assert dados["provedores"] == []


def test_rendimento_separa_execucoes_escaladas(ambiente):
    execucao_id = db.criar_busca_execucao(
        ambiente.cliente, "serpapi", ["vazado"]
    )
    db.registrar_consulta_log(
        execucao_id,
        "M1",
        "@cliente vazado",
        {},
        [],
        {},
        estrategia_id=1,
        estrategia_nome="Equilibrada",
        provedor="serpapi",
        modo="continuo",
        chamadas=12,
        resultados=0,
        candidatos=0,
        escalada="varredura_inicial",
    )
    html = ambiente.painel.get("/admin/estrategias/rendimento").text
    assert "Escalada" in html
    assert "varredura inicial" in html
    # Bloco que gastou cota sem confirmar nada ganha aviso.
    assert "nenhum vazamento confirmado" in html
