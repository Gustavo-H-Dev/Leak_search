"""Fase 5B: cadeia do dominio (DNS, CDN, RDAP) sem rede.

As respostas do RDAP e do bootstrap da IANA estao em `tests/dados_rdap/`; o DNS
vem de `cadeia.consultar_dns` substituido. Nenhum teste abre o site do link.
"""

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao, cadeia
from app.main import app

SENHA = "senha-teste-cadeia"
URL_A = "https://site-exemplo.example/a/1"
URL_B = "https://site-exemplo.example/a/2"
DOMINIO = "site-exemplo.example"
DADOS = Path(__file__).parent / "dados_rdap"


def _ler(nome):
    return json.loads((DADOS / nome).read_text(encoding="utf-8"))


DNS_CDN = {
    "ips": ["104.16.5.5"],
    "nameservers": ["gabe.ns.cloudflare.com", "sima.ns.cloudflare.com"],
    "erro": "",
}
DNS_DIRETO = {
    "ips": ["191.6.10.20"],
    "nameservers": ["ns1.hospedagem.example"],
    "erro": "",
}


class RDAPFalso:
    """Responde bootstrap, dominio e IP a partir dos arquivos salvos."""

    def __init__(self, dominio="dominio_com_abuso.json", ip="ip_lacnic.json"):
        self.dominio = _ler(dominio)
        self.ip = _ler(ip) if ip else None
        self.chamadas = []
        self.consultas_ip = 0

    def __call__(self, url, timeout=None):
        self.chamadas.append(url)
        if url.endswith("dns.json"):
            return _ler("bootstrap_dns.json")
        if url.endswith("ipv4.json"):
            return _ler("bootstrap_ipv4.json")
        if url.endswith("ipv6.json"):
            return {"services": []}
        if "/domain/" in url:
            return self.dominio
        if "/ip/" in url:
            self.consultas_ip += 1
            if self.ip is None:
                raise AssertionError("IP não deveria ser consultado atrás de CDN")
            return self.ip
        raise AssertionError(f"URL inesperada no teste: {url}")


@pytest.fixture(autouse=True)
def _limpar_cache():
    cadeia.reiniciar_cache()
    cadeia.reiniciar_limite_rdap()


def _resolver(dominio, dns, rdap, **kwargs):
    with patch.object(cadeia, "consultar_dns", return_value=dns), patch.object(
        cadeia, "obter_json", rdap
    ):
        return cadeia.resolver(dominio, **kwargs)


def test_dominio_atras_de_cdn_nao_consulta_ip_e_marca_hospedagem_desconhecida():
    rdap = RDAPFalso()
    cadeia_1 = _resolver(DOMINIO, DNS_CDN, rdap)

    assert cadeia_1["cdn"] == "Cloudflare"
    assert cadeia_1["host_origem"] == "cdn"
    assert "desconhecida" in cadeia_1["host_nome"]
    assert "a CDN encaminha o aviso" in cadeia_1["host_nome"]
    assert cadeia_1["registrador_nome"] == "Registro Exemplo"
    assert cadeia_1["registrador_abuse_email"] == "abuso@registro.example"
    assert cadeia_1["rdap_bruto"]["dominio_expira_em"] == "2027-01-01"
    assert rdap.consultas_ip == 0

    camadas = cadeia.camadas(cadeia_1)
    assert [item["chave"] for item in camadas] == [
        "site",
        "cdn",
        "hospedagem",
        "registrador",
    ]
    assert camadas[1]["nome"] == "Cloudflare"
    assert camadas[1]["contato"] == ""
    assert camadas[2]["origem"] == "cdn"


def test_dominio_direto_usa_rdap_do_ip_como_hospedagem_provavel():
    rdap = RDAPFalso()
    cadeia_1 = _resolver(DOMINIO, DNS_DIRETO, rdap)

    assert cadeia_1["cdn"] == ""
    assert rdap.consultas_ip == 1
    assert cadeia_1["host_nome"] == "HOSPEDAGEM EXEMPLO LTDA"
    assert cadeia_1["host_abuse_email"] == "abuso@hospedagem.example"
    assert cadeia_1["host_origem"] == "rdap"

    camadas = cadeia.camadas(cadeia_1)
    hospedagem = camadas[2]
    assert hospedagem["nome"] == "HOSPEDAGEM EXEMPLO LTDA"
    assert hospedagem["origem"] == "RDAP"
    assert hospedagem["verificado"] is False


def test_rdap_sem_contato_de_abuso_mostra_cadastre_o_contato():
    rdap = RDAPFalso(dominio="dominio_sem_abuso.json")
    cadeia_1 = _resolver(DOMINIO, DNS_DIRETO, rdap)

    assert cadeia_1["registrador_nome"] == "Registro Sem Abuso"
    assert cadeia_1["registrador_abuse_email"] == ""
    registrador = cadeia.camadas(cadeia_1)[3]
    assert registrador["contato"] == ""
    assert registrador["origem"] == "RDAP"


def test_rdap_bruto_nao_guarda_pessoa_fisica_titular():
    resposta = {
        "objectClassName": "domain",
        "ldhName": DOMINIO,
        "entities": [
            {
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [
                        ["kind", {}, "text", "individual"],
                        ["fn", {}, "text", "Maria Titular"],
                        ["email", {}, "text", "maria@particular.example"],
                    ],
                ],
            },
            {
                "roles": ["registrar"],
                "vcardArray": ["vcard", [["fn", {}, "text", "Registro Exemplo"]]],
                "entities": [
                    {
                        "roles": ["abuse"],
                        "vcardArray": [
                            "vcard",
                            [["email", {}, "text", "abuso@registro.example"]],
                        ],
                    }
                ],
            },
        ],
        "events": [{"eventAction": "expiration", "eventDate": "2027-01-01T00:00:00Z"}],
    }

    def json_falso(url, timeout=None):
        if url.endswith("dns.json"):
            return _ler("bootstrap_dns.json")
        if url.endswith("ipv4.json"):
            return _ler("bootstrap_ipv4.json")
        if "/domain/" in url:
            return resposta
        if "/ip/" in url:
            return _ler("ip_lacnic.json")
        raise AssertionError(url)

    cadeia_1 = _resolver(DOMINIO, DNS_DIRETO, json_falso)
    cru = json.dumps(cadeia_1["rdap_bruto"], ensure_ascii=False)
    assert "Maria Titular" not in cru
    assert "maria@particular.example" not in cru
    assert "abuso@registro.example" in cru
    assert cadeia_1["registrador_nome"] == "Registro Exemplo"


def test_rede_sem_nome_usa_organizacao_registrante_do_rdap():
    dados = {
        "handle": "200.147.0.0/17",
        "name": "31438",
        "startAddress": "200.147.0.0",
        "cidr0_cidrs": [{"length": 17}],
        "entities": [
            {
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [
                        ["kind", {}, "text", "org"],
                        ["fn", {}, "text", "Universo Online S.A."],
                    ],
                ],
            }
        ],
    }
    assert cadeia._normalizar_ip_rdap(dados)["rede_nome"] == "Universo Online S.A."


def test_rede_com_pessoa_fisica_nao_guarda_nome():
    dados = {
        "name": "12345",
        "handle": "NET-1",
        "entities": [
            {
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [
                        ["kind", {}, "text", "individual"],
                        ["fn", {}, "text", "Fulano de Tal"],
                    ],
                ],
            }
        ],
    }
    assert cadeia._normalizar_ip_rdap(dados)["rede_nome"] == "NET-1"


def test_registro_sem_entidade_registradora_mostra_o_servidor_rdap():
    rdap = RDAPFalso(dominio="dominio_sem_registradora.json")
    cadeia_1 = _resolver(DOMINIO, DNS_DIRETO, rdap)

    registrador = cadeia.camadas(cadeia_1)[3]
    assert registrador["nome"] == "não identificado"
    assert registrador["contato"] == ""
    assert "não publicou entidade registradora" in registrador["detalhe"]
    assert "rdap.registro.example" in registrador["detalhe"]


def test_falha_de_dns_nao_levanta_e_ainda_traz_o_registrador():
    sem_dns = {"ips": [], "nameservers": [], "erro": "A: tempo esgotado"}
    rdap = RDAPFalso()
    cadeia_1 = _resolver(DOMINIO, sem_dns, rdap)

    assert cadeia_1["ips"] == []
    assert "DNS: A: tempo esgotado" in cadeia_1["erro"]
    assert cadeia_1["registrador_nome"] == "Registro Exemplo"
    assert cadeia_1["expira_em"]
    assert rdap.consultas_ip == 0


# --- Integração com a tela Remover -----------------------------------------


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
    with patch.object(db, "CAMINHO_DB", tmp_path / "cadeia.db"):
        db.iniciar_banco()
        criadora = db.criar_usuario(
            "criadora_cadeia",
            "criadora_cadeia@example.com",
            autenticacao.hash_senha(SENHA),
            public_name="Ana",
            public_handle="anaanax",
        )
        db.confirmar_email(criadora)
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
        yield {"criadora": criadora}


def _criar_pedido(cliente) -> int:
    token = _csrf(cliente.get(f"/remocao/novo?url={URL_A}").text)
    resposta = cliente.post(
        "/remocao",
        data={
            "csrf_token": token,
            "target_user_id": 0,
            "url": URL_A,
            "modelo": "pt",
            "nome": "Ana",
            "arroba": "anaanax",
            "descricao": "Conteúdo publicado sem autorização.",
            "urls": [URL_A, URL_B],
        },
        follow_redirects=False,
    )
    assert resposta.status_code == 303, resposta.text
    return int(resposta.headers["location"].split("/remocao/")[1].split("?")[0])


def _cadeia_pronta(**extra):
    dados = {
        "dominio": DOMINIO,
        "resolvido_em": cadeia._agora().isoformat(),
        "expira_em": cadeia.expira_em_iso(7),
        "ips": ["104.16.5.5"],
        "nameservers": ["gabe.ns.cloudflare.com"],
        "cdn": "Cloudflare",
        "host_nome": cadeia.HOST_DESCONHECIDO_CDN,
        "host_abuse_email": "",
        "host_origem": "cdn",
        "registrador_nome": "Registro Exemplo",
        "registrador_abuse_email": "abuso@registro.example",
        "rdap_bruto": {"dominio_expira_em": "2027-01-01"},
        "erro": "",
    }
    dados.update(extra)
    return dados


def test_tela_mostra_as_camadas_e_texto_por_camada(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_cadeia")
    pedido_id = _criar_pedido(cliente)

    with patch.object(cadeia, "resolver", return_value=_cadeia_pronta()):
        pagina = cliente.get(f"/remocao/{pedido_id}")
        assert pagina.status_code == 200
        corpo = pagina.text
        assert "Quem pode agir sobre este site" in corpo
        assert "Cloudflare" in corpo
        assert "Registro Exemplo" in corpo
        assert "Origem: RDAP" in corpo
        assert "não verificado" in corpo
        assert "Gerar texto para esta camada" in corpo

        texto = cliente.get(f"/remocao/{pedido_id}?camada=registrador")
        assert texto.status_code == 200
        corpo = texto.text
        assert "Texto para Registrador" in corpo
        assert "Enviado para: Registrador" in corpo
        assert "abuso@registro.example" in corpo
        assert URL_A in corpo
        assert "{{" not in corpo


def test_segunda_consulta_usa_cache_e_nao_chama_rede(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_cadeia")
    pedido_id = _criar_pedido(cliente)

    chamadas = {"n": 0}

    def resolver_falso(dominio, **kwargs):
        chamadas["n"] += 1
        return _cadeia_pronta()

    with patch.object(cadeia, "resolver", resolver_falso):
        assert cliente.get(f"/remocao/{pedido_id}").status_code == 200
        assert cliente.get(f"/remocao/{pedido_id}").status_code == 200

    assert chamadas["n"] == 1
    guardado = db.obter_cadeia_dominio(DOMINIO)
    assert guardado["cdn"] == "Cloudflare"
    assert guardado["ips"] == ["104.16.5.5"]
    assert len(db.listar_historico_cadeia(DOMINIO)) == 1


def test_troca_de_hospedagem_entra_no_historico(ambiente):
    primeira = db.salvar_cadeia_dominio(
        DOMINIO,
        _cadeia_pronta(
            cdn="",
            host_nome="HOSPEDAGEM A",
            host_origem="rdap",
            host_abuse_email="abuso@a.example",
        ),
    )
    assert primeira["host_nome"] == "HOSPEDAGEM A"

    db.salvar_cadeia_dominio(
        DOMINIO,
        _cadeia_pronta(
            cdn="",
            host_nome="HOSPEDAGEM B",
            host_origem="rdap",
            host_abuse_email="abuso@b.example",
        ),
    )
    historico = db.listar_historico_cadeia(DOMINIO)
    assert len(historico) == 2
    assert historico[0]["resumo"]["host_nome"] == "HOSPEDAGEM B"
    assert historico[1]["resumo"]["host_nome"] == "HOSPEDAGEM A"
    assert cadeia.mudancas_entre(
        historico[1]["resumo"], historico[0]["resumo"]
    ) == ["hospedagem"]


def test_host_informado_pela_cdn_vira_hospedagem(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_cadeia")
    pedido_id = _criar_pedido(cliente)

    with patch.object(cadeia, "resolver", return_value=_cadeia_pronta()):
        pagina = cliente.get(f"/remocao/{pedido_id}")
        token = _csrf(pagina.text)
        resposta = cliente.post(
            f"/remocao/{pedido_id}/cadeia/host",
            data={
                "csrf_token": token,
                "target_user_id": 0,
                "host": "Empresa que hospeda (informada pela Cloudflare)",
            },
            follow_redirects=True,
        )
    assert resposta.status_code == 200
    assert "Empresa que hospeda (informada pela Cloudflare)" in resposta.text
    assert "informado pela CDN" in resposta.text

    guardado = db.obter_cadeia_dominio(DOMINIO)
    assert guardado["host_informado_pela_cdn"].startswith("Empresa que hospeda")
    assert guardado["host_informado_em"]
    hospedagem = cadeia.camadas(guardado)[2]
    assert hospedagem["origem"] == "informado pela CDN"


def test_consulta_manual_vale_mais_que_rdap_quando_divergem(ambiente):
    db.salvar_contato_abuso(
        DOMINIO, email="abuso@manual.example"
    )
    cadeia_1 = db.salvar_cadeia_dominio(
        DOMINIO,
        _cadeia_pronta(
            cdn="",
            host_nome="HOSPEDAGEM RDAP",
            host_origem="rdap",
            host_abuse_email="abuso@rdap.example",
        ),
    )
    camadas = cadeia.camadas(cadeia_1, db.obter_contato_abuso(DOMINIO))
    site, _cdn, hospedagem, registrador = camadas
    assert site["origem"] == "cadastrado manualmente"
    assert site["contato_email"] == "abuso@manual.example"
    assert hospedagem["contato_email"] == "abuso@manual.example"
    assert hospedagem["origem"] == "cadastrado manualmente"
    assert "abuso@rdap.example" in hospedagem["divergencia"]
    assert "abuso@manual.example" in registrador["divergencia"]


def test_falha_de_dns_nao_bloqueia_a_tela(ambiente):
    cliente = TestClient(app)
    _entrar(cliente, "criadora_cadeia")
    pedido_id = _criar_pedido(cliente)
    sem_dns = {"ips": [], "nameservers": [], "erro": "A: tempo esgotado"}
    rdap = RDAPFalso()

    with patch.object(cadeia, "consultar_dns", return_value=sem_dns), patch.object(
        cadeia, "obter_json", rdap
    ):
        pagina = cliente.get(f"/remocao/{pedido_id}")

    assert pagina.status_code == 200
    assert "Pendência na consulta" in pagina.text
    assert "Registro Exemplo" in pagina.text
