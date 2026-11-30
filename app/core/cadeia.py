"""Fase 5B: quem pode agir sobre um dominio — CDN, hospedagem e registrador.

A unica coisa que este modulo faz na rede e DNS e RDAP, os dois de
infraestrutura. Ele nunca abre o site do link: nada de HTTP ao site, nada de
baixar pagina, nada de imagem.

- DNS: registros A/AAAA e NS, com timeout e falha tratada (dnspython).
- CDN: regras em `app/core/cdn_regras.yaml` (nameservers e faixas de IP que o
  proprio provedor publica). As faixas oficiais so sao relidas no botao
  "Atualizar" da tela Remover; o arquivo ja traz uma copia para funcionar sem
  rede.
- RDAP: bootstrap oficial da IANA (dns.json, ipv4.json, ipv6.json). Nome de
  registrador, nome da rede e contato de abuso saem so do que o RDAP devolver,
  sempre marcados como "nao verificado" na tela.

Nada de dado pessoal do titular: o modulo le apenas o nome da organizacao, o
nome do registrador/hospedagem e os e-mails de abuso.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

try:  # dnspython e a unica dependencia nova; sem ela o resto continua de pe.
    import dns.exception
    import dns.resolver
except ImportError:  # pragma: no cover - instalacao incompleta
    dns = None

logger = logging.getLogger(__name__)

ARQUIVO_REGRAS = Path("app/core/cdn_regras.yaml")

BOOTSTRAP = {
    "dns": "https://data.iana.org/rdap/dns.json",
    "ipv4": "https://data.iana.org/rdap/ipv4.json",
    "ipv6": "https://data.iana.org/rdap/ipv6.json",
}

DIAS_CACHE_PADRAO = 7
HORAS_CACHE_FALHA = 1
RDAP_POR_MINUTO_PADRAO = 20
TIMEOUT_DNS_PADRAO = 2.5
TIMEOUT_RDAP_PADRAO = 5.0
VALIDADE_BOOTSTRAP_SEGUNDOS = 24 * 60 * 60

HOST_DESCONHECIDO_CDN = (
    "desconhecida; a CDN encaminha o aviso e informa a hospedagem"
)
SITE_DESCONHECIDO = "não identificado"

CAMADAS = ("site", "cdn", "hospedagem", "registrador")
ROTULOS_CAMADA = {
    "site": "Site",
    "cdn": "CDN",
    "hospedagem": "Hospedagem",
    "registrador": "Registrador",
}

_CACHE_BOOTSTRAP: dict[str, tuple[float, dict]] = {}
_CACHE_REGRAS: dict[str, object] = {"chave": None, "regras": []}
_vagas_rdap: deque[float] = deque()
_trava_rdap = threading.Lock()


# --- Configuracao ----------------------------------------------------------


def _env_inteiro(nome: str, padrao: int) -> int:
    try:
        return max(1, int(os.getenv(nome, "").strip()))
    except (TypeError, ValueError):
        return padrao


def _configuracao_db(nome: str) -> str:
    try:
        from app import db

        return (db.obter_configuracao(nome, "") or "").strip()
    except Exception:  # banco fora do ar nao derruba a tela
        return ""


def dias_cache() -> int:
    """Dias ate reconferir: ambiente, app_settings, depois 7."""
    do_ambiente = os.getenv("CADEIA_DIAS_CACHE", "").strip()
    if do_ambiente:
        return _env_inteiro("CADEIA_DIAS_CACHE", DIAS_CACHE_PADRAO)
    do_banco = _configuracao_db("cadeia_dias_cache")
    if do_banco:
        try:
            return max(1, int(do_banco))
        except ValueError:
            pass
    return DIAS_CACHE_PADRAO


def rdap_por_minuto() -> int:
    do_ambiente = os.getenv("CADEIA_RDAP_POR_MINUTO", "").strip()
    if do_ambiente:
        return _env_inteiro("CADEIA_RDAP_POR_MINUTO", RDAP_POR_MINUTO_PADRAO)
    do_banco = _configuracao_db("cadeia_rdap_por_minuto")
    if do_banco:
        try:
            return max(1, int(do_banco))
        except ValueError:
            pass
    return RDAP_POR_MINUTO_PADRAO


def consulta_automatica() -> bool:
    """Primeira consulta ao abrir a tela; `0` desliga e deixa so o botao."""
    return os.getenv("CADEIA_CONSULTA_AUTOMATICA", "1").strip() != "0"


def timeout_dns() -> float:
    return _env_inteiro("CADEIA_TIMEOUT_DNS", int(TIMEOUT_DNS_PADRAO * 10)) / 10


def timeout_rdap() -> float:
    return _env_inteiro("CADEIA_TIMEOUT_RDAP", int(TIMEOUT_RDAP_PADRAO * 10)) / 10


# --- Utilidades ------------------------------------------------------------


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def normalizar_dominio(dominio) -> str:
    valor = (dominio or "").strip().lower().rstrip(".")
    if valor.startswith("www."):
        valor = valor[len("www.") :]
    if not valor or " " in valor or "/" in valor:
        return ""
    try:
        valor.encode("ascii")
    except UnicodeEncodeError:
        try:
            valor = valor.encode("idna").decode("ascii")
        except UnicodeError:
            return ""
    return valor


def dominio_de_url(url) -> str:
    from urllib.parse import urlsplit

    try:
        host = urlsplit((url or "").strip()).hostname or ""
    except ValueError:
        return ""
    return normalizar_dominio(host)


def expira_em_iso(dias: int | None = None, *, horas: int | None = None) -> str:
    if horas is not None:
        quando = _agora() + timedelta(hours=max(1, horas))
    else:
        quando = _agora() + timedelta(days=max(1, dias or dias_cache()))
    return quando.isoformat()


def cache_vencido(iso) -> bool:
    if not iso:
        return True
    try:
        quando = datetime.fromisoformat(str(iso))
    except ValueError:
        return True
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=timezone.utc)
    return quando <= _agora()


# --- Regras de CDN ---------------------------------------------------------


def _carregar_redes(faixas) -> list:
    redes = []
    for faixa in faixas or []:
        try:
            redes.append(ipaddress.ip_network(str(faixa).strip(), strict=False))
        except ValueError:
            logger.warning("Faixa de CDN inválida ignorada: %s", faixa)
    return redes


def carregar_regras(caminho=None) -> list[dict]:
    """Le as regras do YAML, com cache por data de modificacao."""
    caminho = Path(
        caminho or os.getenv("CADEIA_REGRAS_ARQUIVO", "").strip() or ARQUIVO_REGRAS
    )
    try:
        marca = caminho.stat().st_mtime
    except OSError:
        logger.warning("Arquivo de regras de CDN não encontrado: %s", caminho)
        return []
    chave = (str(caminho), marca)
    if _CACHE_REGRAS.get("chave") == chave:
        return _CACHE_REGRAS["regras"]  # type: ignore[return-value]
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as falha:
        logger.warning("Não foi possível ler %s: %s", caminho, falha)
        return []
    regras = []
    for item in dados.get("cdn") or []:
        if not isinstance(item, dict):
            continue
        nome = str(item.get("nome") or "").strip()
        nameservers = [
            str(valor).strip().lower().rstrip(".")
            for valor in item.get("nameservers") or []
            if str(valor).strip()
        ]
        if not nome or not nameservers:
            continue
        regras.append(
            {
                "slug": str(item.get("slug") or nome).strip().lower(),
                "nome": nome,
                "nameservers": nameservers,
                "faixas": [str(f).strip() for f in item.get("faixas") or []],
                "redes": _carregar_redes(item.get("faixas")),
                "faixas_urls": [str(u).strip() for u in item.get("faixas_urls") or []],
                "fonte": str(item.get("fonte") or "").strip(),
            }
        )
    _CACHE_REGRAS["chave"] = chave
    _CACHE_REGRAS["regras"] = regras
    return regras


def _casa_nameserver(nameserver: str, padroes) -> bool:
    valor = (nameserver or "").strip().lower().rstrip(".")
    for padrao in padroes:
        if padrao.startswith("*."):
            sufixo = padrao[2:]
            if valor.endswith("." + sufixo) and valor != sufixo:
                return True
        elif valor == padrao:
            return True
    return False


def _ip_nas_redes(ip: str, redes) -> bool:
    try:
        endereco = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    for rede in redes:
        if endereco.version == rede.version and endereco in rede:
            return True
    return False


def detectar_cdn(
    nameservers, ips, regras=None, *, atualizar_faixas: bool = False
) -> dict:
    """Devolve {"cdn", "evidencia", "fonte"} ou vazio quando nao ha CDN."""
    regras = regras if regras is not None else carregar_regras()
    if atualizar_faixas:
        _reler_faixas(regras)
    for regra in regras:
        for nameserver in nameservers or []:
            if _casa_nameserver(nameserver, regra["nameservers"]):
                return {
                    "cdn": regra["nome"],
                    "evidencia": f"nameserver {nameserver}",
                    "fonte": regra["fonte"],
                }
    for regra in regras:
        for ip in ips or []:
            if _ip_nas_redes(ip, regra["redes"]):
                return {
                    "cdn": regra["nome"],
                    "evidencia": f"IP {ip} em faixa publicada pela CDN",
                    "fonte": regra["fonte"],
                }
    return {"cdn": "", "evidencia": "", "fonte": ""}


def _reler_faixas(regras) -> None:
    """Rele as faixas oficiais de cada CDN. Falha mantem a copia do arquivo."""
    for regra in regras:
        novas = []
        for url in regra.get("faixas_urls") or []:
            try:
                texto = obter_texto(url)
            except Exception as falha:  # noqa: BLE001 - rede nao bloqueia a tela
                logger.warning("Faixas de %s indisponíveis em %s: %s", regra["nome"], url, falha)
                continue
            for linha in (texto or "").splitlines():
                linha = linha.strip()
                if linha and not linha.startswith("#"):
                    novas.append(linha)
        if novas:
            regra["faixas"] = novas
            regra["redes"] = _carregar_redes(novas)


# --- DNS -------------------------------------------------------------------


def consultar_dns(dominio) -> dict:
    """A/AAAA e NS. Devolve sempre um dicionario; nunca levanta excecao."""
    dominio = normalizar_dominio(dominio)
    if not dominio:
        return {"ips": [], "nameservers": [], "erro": "domínio inválido"}
    if dns is None:
        return {
            "ips": [],
            "nameservers": [],
            "erro": "biblioteca dnspython não instalada",
        }
    resolutor = dns.resolver.Resolver()
    resolutor.lifetime = timeout_dns()
    resolutor.timeout = timeout_dns()
    ips: list[str] = []
    nameservers: list[str] = []
    erros = []
    for tipo in ("A", "AAAA"):
        try:
            resposta = resolutor.resolve(dominio, tipo)
            ips.extend(str(item).strip() for item in resposta)
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            continue
        except dns.resolver.NoNameservers as falha:
            erros.append(f"{tipo}: sem servidor de nomes respondeu ({falha})")
        except dns.exception.Timeout:
            erros.append(f"{tipo}: tempo esgotado")
        except Exception as falha:  # noqa: BLE001 - DNS quebrado nao derruba a tela
            erros.append(f"{tipo}: {falha}")
    try:
        resposta = resolutor.resolve(dominio, "NS")
        nameservers = [str(item).lower().rstrip(".") for item in resposta]
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        pass
    except dns.exception.Timeout:
        erros.append("NS: tempo esgotado")
    except Exception as falha:  # noqa: BLE001
        erros.append(f"NS: {falha}")
    if not ips and not nameservers and not erros:
        erros.append("nenhum registro A/AAAA ou NS")
    return {"ips": ips, "nameservers": nameservers, "erro": "; ".join(erros)}


# --- RDAP ------------------------------------------------------------------


def obter_json(url: str, timeout: float | None = None) -> dict:
    with httpx.Client(timeout=timeout or timeout_rdap(), follow_redirects=True) as cliente:
        resposta = cliente.get(
            url, headers={"Accept": "application/rdap+json, application/json"}
        )
        resposta.raise_for_status()
        return resposta.json()


def obter_texto(url: str, timeout: float | None = None) -> str:
    with httpx.Client(timeout=timeout or timeout_rdap(), follow_redirects=True) as cliente:
        resposta = cliente.get(url)
        resposta.raise_for_status()
        return resposta.text


def bootstrap(nome: str) -> dict:
    agora = time.monotonic()
    guardado = _CACHE_BOOTSTRAP.get(nome)
    if guardado and agora - guardado[0] < VALIDADE_BOOTSTRAP_SEGUNDOS:
        return guardado[1]
    dados = obter_json(BOOTSTRAP[nome])
    if not isinstance(dados, dict):
        raise ValueError(f"bootstrap RDAP inesperado: {nome}")
    _CACHE_BOOTSTRAP[nome] = (agora, dados)
    return dados


def reiniciar_cache() -> None:
    """Usado pelos testes e pelo botao Atualizar quando o bootstrap muda."""
    _CACHE_BOOTSTRAP.clear()


def _base_rdap(urls) -> str:
    candidatas = [str(url).strip() for url in urls or [] if str(url).strip()]
    for url in candidatas:
        if url.startswith("https://"):
            return url.rstrip("/") + "/"
    if candidatas:
        return "https://" + candidatas[0].rstrip("/") + "/"
    return ""


def servidor_rdap_dominio(dominio: str) -> str:
    dominio = normalizar_dominio(dominio)
    if not dominio or "." not in dominio:
        return ""
    tld = dominio.rsplit(".", 1)[-1].lower()
    try:
        dados = bootstrap("dns")
    except Exception as falha:  # noqa: BLE001
        logger.warning("Bootstrap RDAP de domínios indisponível: %s", falha)
        return ""
    for chaves, urls in dados.get("services") or []:
        if tld in [str(chave).strip().lower() for chave in chaves or []]:
            return _base_rdap(urls)
    return ""


def servidor_rdap_ip(ip: str) -> str:
    try:
        endereco = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return ""
    try:
        dados = bootstrap(f"ipv{endereco.version}")
    except Exception as falha:  # noqa: BLE001
        logger.warning("Bootstrap RDAP de IPs indisponível: %s", falha)
        return ""
    for prefixos, urls in dados.get("services") or []:
        for prefixo in prefixos or []:
            try:
                rede = ipaddress.ip_network(str(prefixo).strip(), strict=False)
            except ValueError:
                continue
            if endereco.version == rede.version and endereco in rede:
                return _base_rdap(urls)
    return ""


def _reservar_vaga_rdap() -> float:
    """0 quando pode consultar; senao, quantos segundos faltam."""
    limite = rdap_por_minuto()
    agora = time.monotonic()
    with _trava_rdap:
        while _vagas_rdap and agora - _vagas_rdap[0] >= 60:
            _vagas_rdap.popleft()
        if len(_vagas_rdap) < limite:
            _vagas_rdap.append(agora)
            return 0.0
        return max(0.01, _vagas_rdap[0] + 60 - agora)


def reiniciar_limite_rdap() -> None:
    with _trava_rdap:
        _vagas_rdap.clear()


def _papeis(entidade) -> list[str]:
    return [str(papel).strip().lower() for papel in entidade.get("roles") or []]


def _todas_entidades(dados) -> list[dict]:
    saida: list[dict] = []
    fila = list((dados or {}).get("entities") or [])
    while fila:
        entidade = fila.pop(0)
        if not isinstance(entidade, dict):
            continue
        saida.append(entidade)
        fila.extend(entidade.get("entities") or [])
    return saida


def _vcard_valor(entidade, campo: str) -> str:
    vcard = entidade.get("vcardArray") or []
    if len(vcard) < 2 or not isinstance(vcard[1], list):
        return ""
    for item in vcard[1]:
        if not isinstance(item, list) or len(item) < 4 or item[0] != campo:
            continue
        valor = item[3]
        if isinstance(valor, list):
            escolhido = next(
                (parte for parte in valor if isinstance(parte, str) and "@" in parte),
                next((parte for parte in valor if isinstance(parte, str)), ""),
            )
            valor = escolhido
        return str(valor).strip()
    return ""


def _emails_da_entidade(entidade) -> list[str]:
    emails = []
    for campo in ("email",):
        valor = _vcard_valor(entidade, campo)
        if valor:
            emails.append(valor)
    vcard = entidade.get("vcardArray") or []
    if len(vcard) >= 2 and isinstance(vcard[1], list):
        for item in vcard[1]:
            if not isinstance(item, list) or len(item) < 4 or item[0] != "email":
                continue
            valor = item[3]
            if isinstance(valor, list):
                for parte in valor:
                    if isinstance(parte, str) and "@" in parte:
                        emails.append(parte.strip())
            elif isinstance(valor, str) and "@" in valor:
                emails.append(valor.strip())
    return emails


def _unicos(valores) -> list[str]:
    vistos, saida = set(), []
    for valor in valores:
        chave = valor.strip().lower()
        if chave and chave not in vistos:
            vistos.add(chave)
            saida.append(valor.strip())
    return saida


def _evento(dados, acao: str) -> str:
    for evento in (dados or {}).get("events") or []:
        if str(evento.get("eventAction") or "").strip().lower() == acao:
            return str(evento.get("eventDate") or "").strip()
    return ""


def _normalizar_dominio_rdap(dados) -> dict:
    entidades = _todas_entidades(dados)
    registrador = next(
        (entidade for entidade in entidades if "registrar" in _papeis(entidade)), None
    )
    registrador_nome = ""
    if registrador:
        registrador_nome = (
            _vcard_valor(registrador, "fn")
            or str(registrador.get("handle") or "").strip()
        )
    emails = []
    for entidade in _todas_entidades(registrador) if registrador else []:
        if "abuse" in _papeis(entidade):
            emails.extend(_emails_da_entidade(entidade))
    if not emails:
        for entidade in entidades:
            if "abuse" in _papeis(entidade):
                emails.extend(_emails_da_entidade(entidade))
    return {
        "registrador_nome": registrador_nome,
        "registrador_abuse_email": ", ".join(_unicos(emails)),
        "dominio_expira_em": _evento(dados, "expiration")[:10],
        "dominio_registrado_em": _evento(dados, "registration")[:10],
        "dominio_status": ", ".join(str(s) for s in (dados or {}).get("status") or []),
    }


def _sanear_entidades(entidades) -> list[dict]:
    """Remove pessoa fisica titular antes de guardar a resposta crua.

    A regra da fase e clara: so nome de organizacao, nome de
    registrador/hospedagem e contato de abuso. Entidade `registrant` de pessoa
    fisica sai inteira; de organizacao fica so `kind` e `fn`.
    """
    saida = []
    for entidade in entidades or []:
        if not isinstance(entidade, dict):
            continue
        if "registrant" in _papeis(entidade):
            if _vcard_valor(entidade, "kind").strip().lower() != "org":
                continue
            vcard = [
                item
                for item in ((entidade.get("vcardArray") or [None, []])[1] or [])
                if isinstance(item, list) and item and item[0] in ("kind", "fn")
            ]
            saida.append(
                {
                    "objectClassName": entidade.get("objectClassName", "entity"),
                    "roles": entidade.get("roles"),
                    "vcardArray": ["vcard", vcard],
                }
            )
            continue
        copia = dict(entidade)
        if copia.get("entities"):
            copia["entities"] = _sanear_entidades(copia["entities"])
        saida.append(copia)
    return saida


def sanear_rdap(dados) -> dict:
    """Copia da resposta RDAP sem o titular pessoa fisica."""
    if not isinstance(dados, dict):
        return {}
    copia = dict(dados)
    copia["entities"] = _sanear_entidades(dados.get("entities"))
    return copia


def _nome_da_rede(dados, entidades) -> str:
    """Nome da organizacao dona do IP, sem nome de pessoa fisica.

    Prefere a entidade `registrant` do tipo organizacao; o campo `name` de
    alguns RIRs e so um numero de registro; por ultimo, o handle.
    """
    for entidade in entidades:
        if "registrant" not in _papeis(entidade):
            continue
        if _vcard_valor(entidade, "kind").strip().lower() != "org":
            continue
        nome = _vcard_valor(entidade, "fn")
        if nome:
            return nome
    nome = str((dados or {}).get("name") or "").strip()
    if nome and not nome.isdigit():
        return nome
    handle = str((dados or {}).get("handle") or "").strip()
    return "" if handle.isdigit() else handle


def _normalizar_ip_rdap(dados) -> dict:
    entidades = _todas_entidades(dados)
    emails = []
    for entidade in entidades:
        if "abuse" in _papeis(entidade):
            emails.extend(_emails_da_entidade(entidade))
    faixa = ""
    cidrs = (dados or {}).get("cidr0_cidrs") or []
    if cidrs and isinstance(cidrs[0], dict):
        faixa = f"/{cidrs[0].get('length')}" if cidrs[0].get("length") else ""
        faixa = f"{dados.get('startAddress') or ''}{faixa}"
    return {
        "rede_nome": _nome_da_rede(dados, entidades),
        "rede_faixa": faixa,
        "host_abuse_email": ", ".join(_unicos(emails)),
    }


def consultar_rdap_dominio(dominio) -> dict:
    base = servidor_rdap_dominio(dominio)
    if not base:
        return {"erro": "RDAP sem servidor publicado para este domínio"}
    espera = _reservar_vaga_rdap()
    if espera:
        return {"erro": f"limite de consultas RDAP por minuto atingido; tente em {int(espera) + 1}s"}
    try:
        dados = obter_json(base + "domain/" + normalizar_dominio(dominio))
    except Exception as falha:  # noqa: BLE001 - RDAP fora do ar nao bloqueia
        logger.warning("RDAP de domínio falhou para %s: %s", dominio, falha)
        return {"erro": f"RDAP do domínio falhou: {str(falha)[:200]}"}
    if not isinstance(dados, dict):
        return {"erro": "RDAP do domínio devolveu resposta inesperada"}
    return {"dados": dados, "servidor": base, **_normalizar_dominio_rdap(dados)}


def consultar_rdap_ip(ip) -> dict:
    base = servidor_rdap_ip(ip)
    if not base:
        return {"erro": "RDAP sem servidor publicado para este IP"}
    espera = _reservar_vaga_rdap()
    if espera:
        return {"erro": f"limite de consultas RDAP por minuto atingido; tente em {int(espera) + 1}s"}
    try:
        dados = obter_json(base + "ip/" + str(ip).strip())
    except Exception as falha:  # noqa: BLE001
        logger.warning("RDAP de IP falhou para %s: %s", ip, falha)
        return {"erro": f"RDAP do IP falhou: {str(falha)[:200]}"}
    if not isinstance(dados, dict):
        return {"erro": "RDAP do IP devolveu resposta inesperada"}
    return {"dados": dados, **_normalizar_ip_rdap(dados)}


# --- Resolucao completa ----------------------------------------------------


def resolver(
    dominio,
    *,
    atualizar_faixas: bool = False,
    contato_manual: dict | None = None,
) -> dict:
    """Monta a cadeia do dominio usando apenas DNS e RDAP.

    Nunca levanta excecao por falha de rede: o que falhar entra em `erros` e a
    tela continua mostrando o que existe. `rdap_bruto` guarda a resposta crua
    de dominio e de IP; nada de dados pessoais do titular e extraido dela.
    """
    dominio = normalizar_dominio(dominio)
    resultado = {
        "dominio": dominio,
        "resolvido_em": _agora().isoformat(),
        "ips": [],
        "nameservers": [],
        "cdn": "",
        "host_nome": "",
        "host_abuse_email": "",
        "host_origem": "",
        "registrador_nome": "",
        "registrador_abuse_email": "",
        "rdap_bruto": {},
        "erro": "",
        "erros": [],
    }
    if not dominio:
        resultado["erros"].append("domínio inválido")
        resultado["erro"] = "; ".join(resultado["erros"])
        resultado["expira_em"] = expira_em_iso(horas=HORAS_CACHE_FALHA)
        return resultado

    dns_dados = consultar_dns(dominio)
    resultado["ips"] = list(dns_dados.get("ips") or [])
    resultado["nameservers"] = list(dns_dados.get("nameservers") or [])
    if dns_dados.get("erro"):
        resultado["erros"].append(f"DNS: {dns_dados['erro']}")

    regras = carregar_regras()
    achado = detectar_cdn(
        resultado["nameservers"],
        resultado["ips"],
        regras,
        atualizar_faixas=atualizar_faixas,
    )
    resultado["cdn"] = achado.get("cdn", "")

    rdap_dominio = consultar_rdap_dominio(dominio)
    if rdap_dominio.get("erro"):
        resultado["erros"].append(rdap_dominio["erro"])
    else:
        resultado["registrador_nome"] = rdap_dominio.get("registrador_nome", "")
        resultado["registrador_abuse_email"] = rdap_dominio.get(
            "registrador_abuse_email", ""
        )
        resultado["rdap_bruto"]["dominio"] = sanear_rdap(rdap_dominio.get("dados"))

    resultado["rdap_bruto"]["servidor_dominio"] = rdap_dominio.get("servidor", "")
    resultado["rdap_bruto"]["cdn_evidencia"] = achado.get("evidencia", "")
    resultado["rdap_bruto"]["cdn_fonte"] = achado.get("fonte", "")
    resultado["rdap_bruto"]["dominio_expira_em"] = rdap_dominio.get(
        "dominio_expira_em", ""
    )
    resultado["rdap_bruto"]["dominio_registrado_em"] = rdap_dominio.get(
        "dominio_registrado_em", ""
    )
    resultado["rdap_bruto"]["consultado_em"] = resultado["resolvido_em"]

    if resultado["cdn"]:
        resultado["host_nome"] = HOST_DESCONHECIDO_CDN
        resultado["host_origem"] = "cdn"
    else:
        for ip in resultado["ips"]:
            rdap_ip = consultar_rdap_ip(ip)
            if rdap_ip.get("erro"):
                resultado["erros"].append(rdap_ip["erro"])
                continue
            resultado["rdap_bruto"]["ip"] = sanear_rdap(rdap_ip.get("dados"))
            resultado["rdap_bruto"]["ip_consultado"] = ip
            if rdap_ip.get("rede_nome") or rdap_ip.get("host_abuse_email"):
                resultado["host_nome"] = rdap_ip.get("rede_nome", "")
                resultado["host_abuse_email"] = rdap_ip.get("host_abuse_email", "")
                resultado["host_origem"] = "rdap"
                resultado["rdap_bruto"]["rede_faixa"] = rdap_ip.get("rede_faixa", "")
                break

    resultado["erro"] = "; ".join(resultado["erros"])
    sem_dado = not (
        resultado["ips"]
        or resultado["registrador_nome"]
        or resultado["registrador_abuse_email"]
    )
    resultado["expira_em"] = (
        expira_em_iso(horas=HORAS_CACHE_FALHA)
        if sem_dado
        else expira_em_iso(dias_cache())
    )
    return resultado


# --- Camadas para a tela ---------------------------------------------------


def _texto_contato(email: str, url: str) -> str:
    if email and url:
        return f"{email} · {url}"
    return email or url or ""


def camadas(cadeia: dict | None, contato_manual: dict | None = None) -> list[dict]:
    """Lista vertical Site -> CDN -> Hospedagem -> Registrador.

    Cada camada traz nome, contato, origem do dado e se o contato e verificado.
    Contato manual (`contato_abuso_dominio`) tem prioridade sobre o RDAP; quando
    os dois divergem, o da outra origem aparece em `divergencia`.
    """
    cadeia = dict(cadeia or {})
    contato_manual = dict(contato_manual or {})
    manual_email = (contato_manual.get("email") or "").strip()
    manual_url = (contato_manual.get("url_formulario") or "").strip()
    manual_obs = (contato_manual.get("observacao") or "").strip()
    dominio = cadeia.get("dominio") or ""
    cdn = (cadeia.get("cdn") or "").strip()
    host_manual = (cadeia.get("host_informado_pela_cdn") or "").strip()
    rdap_bruto = cadeia.get("rdap_bruto") or {}

    lista = []

    lista.append(
        {
            "chave": "site",
            "rotulo": ROTULOS_CAMADA["site"],
            "nome": dominio or "—",
            "contato_email": manual_email,
            "contato_url": manual_url,
            "contato": _texto_contato(manual_email, manual_url),
            "origem": "cadastrado manualmente" if (manual_email or manual_url) else "",
            "verificado": bool(manual_email or manual_url),
            "divergencia": "",
            "observacao": manual_obs,
            "detalhe": "Quem publica o conteúdo e o primeiro aviso.",
        }
    )

    lista.append(
        {
            "chave": "cdn",
            "rotulo": ROTULOS_CAMADA["cdn"],
            "nome": cdn or "Nenhuma CDN identificada",
            "contato_email": "",
            "contato_url": "",
            "contato": "",
            "origem": "regra local (nameservers/faixas)" if cdn else "",
            "verificado": False,
            "divergencia": "",
            "observacao": "",
            "detalhe": (
                rdap_bruto.get("cdn_evidencia")
                if cdn
                else "O site responde direto; a hospedagem vem do RDAP do IP."
            ),
        }
    )

    hospedagem = {
        "chave": "hospedagem",
        "rotulo": ROTULOS_CAMADA["hospedagem"],
        "nome": "",
        "contato_email": "",
        "contato_url": "",
        "contato": "",
        "origem": "",
        "verificado": False,
        "divergencia": "",
        "observacao": "",
        "detalhe": "",
    }
    if host_manual:
        hospedagem["nome"] = host_manual
        hospedagem["origem"] = "informado pela CDN"
        hospedagem["detalhe"] = (
            f"Informado em {(cadeia.get('host_informado_em') or '')[:10]} "
            "depois da resposta da CDN."
        ).strip()
        if manual_email:
            hospedagem.update(
                contato_email=manual_email,
                contato_url=manual_url,
                contato=_texto_contato(manual_email, manual_url),
                verificado=True,
            )
    elif cdn:
        hospedagem["nome"] = HOST_DESCONHECIDO_CDN
        hospedagem["origem"] = "cdn"
        hospedagem["detalhe"] = "A CDN encaminha o aviso e informa quem hospeda."
        if manual_email:
            hospedagem.update(
                contato_email=manual_email,
                contato_url=manual_url,
                contato=_texto_contato(manual_email, manual_url),
                verificado=True,
            )
    elif cadeia.get("host_nome"):
        hospedagem["nome"] = cadeia["host_nome"]
        hospedagem["contato_email"] = (cadeia.get("host_abuse_email") or "").strip()
        hospedagem["contato"] = hospedagem["contato_email"]
        hospedagem["origem"] = "RDAP"
        hospedagem["detalhe"] = "Rede dona do IP, sem CDN na frente."
        if manual_email and manual_email.lower() not in hospedagem["contato_email"].lower():
            hospedagem["divergencia"] = (
                f"RDAP: {hospedagem['contato_email'] or 'sem contato'}"
            )
            hospedagem["contato_email"] = manual_email
            hospedagem["contato_url"] = manual_url
            hospedagem["contato"] = _texto_contato(manual_email, manual_url)
            hospedagem["verificado"] = True
            hospedagem["origem"] = "cadastrado manualmente"
    else:
        hospedagem["nome"] = "não identificada"
        hospedagem["detalhe"] = (
            "Sem CDN e sem resposta do RDAP do IP. "
            "A consulta pode ser repetida em Atualizar."
        )
    lista.append(hospedagem)

    registrador_emails = (cadeia.get("registrador_abuse_email") or "").strip()
    registrador = {
        "chave": "registrador",
        "rotulo": ROTULOS_CAMADA["registrador"],
        "nome": (cadeia.get("registrador_nome") or "").strip() or SITE_DESCONHECIDO,
        "contato_email": registrador_emails,
        "contato_url": "",
        "contato": registrador_emails,
        "origem": "RDAP" if (cadeia.get("registrador_nome") or registrador_emails) else "",
        "verificado": False,
        "divergencia": "",
        "observacao": "",
        "detalhe": (
            f"Domínio expira em {rdap_bruto.get('dominio_expira_em')}."
            if rdap_bruto.get("dominio_expira_em")
            else "Registro do domínio."
        )
        + (
            ""
            if cadeia.get("registrador_nome") or not rdap_bruto.get("servidor_dominio")
            else (
                " O RDAP deste TLD não publicou entidade registradora; "
                f"consultado em {rdap_bruto['servidor_dominio']}."
            )
        ),
    }
    if manual_email and registrador_emails and (
        manual_email.lower() not in registrador_emails.lower()
    ):
        registrador["divergencia"] = f"cadastrado manualmente: {manual_email}"
    lista.append(registrador)
    return lista


def camada_por_chave(chave: str) -> dict | None:
    chave = (chave or "").strip().lower()
    if chave not in CAMADAS:
        return None
    return {"chave": chave, "rotulo": ROTULOS_CAMADA[chave]}


def resumo_historico(cadeia: dict | None) -> dict:
    """Resumo enxuto guardado no historico para detectar troca de camada."""
    cadeia = dict(cadeia or {})
    rdap_bruto = cadeia.get("rdap_bruto") or {}
    return {
        "cdn": (cadeia.get("cdn") or "").strip(),
        "host_nome": (cadeia.get("host_nome") or "").strip(),
        "host_origem": (cadeia.get("host_origem") or "").strip(),
        "registrador_nome": (cadeia.get("registrador_nome") or "").strip(),
        "ips": list(cadeia.get("ips") or []),
        "nameservers": list(cadeia.get("nameservers") or []),
        "erro": (cadeia.get("erro") or "").strip(),
        "dominio_expira_em": rdap_bruto.get("dominio_expira_em", ""),
    }


def mudancas_entre(anterior: dict | None, atual: dict) -> list[str]:
    """Rotulos das camadas que mudaram desde a consulta anterior."""
    if not anterior:
        return []
    mudancas = []
    if (anterior.get("cdn") or "") != (atual.get("cdn") or ""):
        mudancas.append("CDN")
    if (anterior.get("host_nome") or "") != (atual.get("host_nome") or ""):
        mudancas.append("hospedagem")
    if (anterior.get("registrador_nome") or "") != (atual.get("registrador_nome") or ""):
        mudancas.append("registrador")
    if sorted(anterior.get("ips") or []) != sorted(atual.get("ips") or []):
        mudancas.append("IPs")
    return mudancas
