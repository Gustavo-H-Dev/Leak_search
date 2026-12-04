"""Estratégias de busca: o que cada execução usa, salvo e editável pelo admin.

Uma estratégia guarda os termos, os sites, os modelos de consulta e os limites
de uma busca. O app sempre tem uma estratégia padrão — a que reproduz o
comportamento antigo — e toda conta nova nasce vinculada a ela. O admin pode
criar outras estratégias e trocar o vínculo de cada conta.

Este módulo não fala com o banco ao importar: o resolvedor e as consultas de
apoio ficam em `app.db`. Aqui só entra a validação da configuração, a leitura do
formulário e a geração das consultas para a prévia.
"""

import re

from app.core import busca_provedores, consultas_vazamento

PADRAO_NOME = "Padrão"
PADRAO_DESCRICAO = (
    "A busca como ela sempre rodou: os termos e os sites conhecidos, os modelos "
    "M1 e M2 e até 18 consultas por execução."
)

MODELOS_ROTULOS = {
    "M1": "M1 — @ conhecido + termo de vazamento",
    "M2": "M2 — nome-base + host aprovado",
    "M3": "M3 — variações do tipo de conteúdo",
    "M4": "M4 — nome-base com site: (experimental)",
    "M5": "M5 — consultas genéricas já usadas antes",
}
MODELOS_PADRAO = list(consultas_vazamento.MODELOS_PADRAO)
PROVEDORES = {
    "": "Automático (o primeiro provedor configurado)",
    **busca_provedores.PROVEDORES_NOMES,
}
MECANISMOS = {"google": "Google Search API"}
SAFE = {"off": "Desligado", "active": "Ativo"}
MAXIMO_CONSULTAS = 60
MAXIMO_TERMOS_M1 = 10
MAXIMO_PALAVRAS_M3 = 10
MAXIMO_LENS = 10

CONFIG_PADRAO = {
    "termos": list(consultas_vazamento.TERMOS_PADRAO),
    "sites": list(consultas_vazamento.SITES_PADRAO),
    "modelos": list(MODELOS_PADRAO),
    "maximo_termos_m1": consultas_vazamento.MAXIMO_MODELOS_M1,
    "palavras_m3": list(consultas_vazamento.PALAVRAS_NOME_BASE),
    "site_m4": False,
    "usar_focos": True,
    "usar_hosts_aprovados": True,
    "maximo_consultas": 18,
    "provedor": "",
    "mecanismo": "google",
    "pais": "br",
    "idioma": "pt",
    "safe": "off",
    "periodo": "",
    "busca_imagem": True,
    "busca_imagem_limite": 2,
    "limiar_revisao": 30,
    "limiar_vazamento": 60,
    "pos_busca_imagens": True,
    "pos_busca_validacao": True,
    "pos_busca_reuploads": True,
}


def _inteiro(valor, padrao: int, minimo: int, maximo: int) -> int:
    try:
        numero = int(str(valor).strip())
    except (TypeError, ValueError):
        return padrao
    return max(minimo, min(maximo, numero))


def _booleano(valor, padrao: bool = False) -> bool:
    if valor is None:
        return padrao
    if isinstance(valor, bool):
        return valor
    return str(valor).strip().lower() in {"1", "true", "on", "sim", "yes"}


def _lista(valor) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        partes = re.split(r"[\n,;]", valor)
    else:
        partes = [str(item) for item in valor]
    return [parte.strip() for parte in partes if str(parte).strip()]


def _modelos(valor) -> list[str]:
    escolhidos = [item.upper() for item in _lista(valor)]
    escolhidos = [
        item
        for item in dict.fromkeys(escolhidos)
        if item in consultas_vazamento.MODELOS
    ]
    return escolhidos or list(MODELOS_PADRAO)


def normalizar_config(config) -> dict:
    """Configuração completa e dentro dos limites, a partir de um JSON salvo."""
    dados = config if isinstance(config, dict) else {}
    padrao = CONFIG_PADRAO
    return {
        "termos": consultas_vazamento.limpar_termos(
            "\n".join(_lista(dados.get("termos")) or padrao["termos"])
        ),
        "sites": consultas_vazamento.limpar_sites(
            "\n".join(_lista(dados.get("sites")) or padrao["sites"])
        ),
        "modelos": _modelos(dados.get("modelos", padrao["modelos"])),
        "maximo_termos_m1": _inteiro(
            dados.get("maximo_termos_m1"),
            padrao["maximo_termos_m1"],
            1,
            MAXIMO_TERMOS_M1,
        ),
        "palavras_m3": _lista(dados.get("palavras_m3"))[:MAXIMO_PALAVRAS_M3]
        or list(padrao["palavras_m3"]),
        "site_m4": _booleano(dados.get("site_m4"), padrao["site_m4"]),
        "usar_focos": _booleano(dados.get("usar_focos"), padrao["usar_focos"]),
        "usar_hosts_aprovados": _booleano(
            dados.get("usar_hosts_aprovados"), padrao["usar_hosts_aprovados"]
        ),
        "maximo_consultas": _inteiro(
            dados.get("maximo_consultas"),
            padrao["maximo_consultas"],
            1,
            MAXIMO_CONSULTAS,
        ),
        "provedor": (
            dados.get("provedor")
            if dados.get("provedor") in PROVEDORES
            else padrao["provedor"]
        ),
        "mecanismo": (
            dados.get("mecanismo")
            if dados.get("mecanismo") in MECANISMOS
            else padrao["mecanismo"]
        ),
        "pais": (str(dados.get("pais") or padrao["pais"]).strip().lower()[:2])
        or padrao["pais"],
        "idioma": (str(dados.get("idioma") or padrao["idioma"]).strip().lower()[:2])
        or padrao["idioma"],
        "safe": dados.get("safe") if dados.get("safe") in SAFE else padrao["safe"],
        "periodo": (
            dados.get("periodo")
            if dados.get("periodo") in consultas_vazamento.PERIODOS
            else padrao["periodo"]
        ),
        "busca_imagem": _booleano(dados.get("busca_imagem"), padrao["busca_imagem"]),
        "busca_imagem_limite": _inteiro(
            dados.get("busca_imagem_limite"),
            padrao["busca_imagem_limite"],
            0,
            MAXIMO_LENS,
        ),
        "limiar_revisao": _inteiro(
            dados.get("limiar_revisao"), padrao["limiar_revisao"], 0, 100
        ),
        "limiar_vazamento": _inteiro(
            dados.get("limiar_vazamento"), padrao["limiar_vazamento"], 0, 100
        ),
        "pos_busca_imagens": _booleano(
            dados.get("pos_busca_imagens"), padrao["pos_busca_imagens"]
        ),
        "pos_busca_validacao": _booleano(
            dados.get("pos_busca_validacao"), padrao["pos_busca_validacao"]
        ),
        "pos_busca_reuploads": _booleano(
            dados.get("pos_busca_reuploads"), padrao["pos_busca_reuploads"]
        ),
    }


def config_padrao() -> dict:
    return normalizar_config(CONFIG_PADRAO)


def _valor(form, nome: str) -> str:
    valor = form.get(nome) if hasattr(form, "get") else None
    return " ".join(str(valor or "").split())


def _texto(form, nome: str) -> str:
    """Texto de textarea: preserva as quebras de linha dos termos e sites."""
    valor = form.get(nome) if hasattr(form, "get") else None
    return str(valor or "")


def _valores(form, nome: str) -> list[str]:
    if hasattr(form, "getlist"):
        return list(form.getlist(nome))
    valor = form.get(nome) if hasattr(form, "get") else None
    if valor is None:
        return []
    if isinstance(valor, (list, tuple)):
        return [str(item) for item in valor]
    return [str(valor)]


def config_do_formulario(form) -> dict:
    """Lê o formulário do admin e devolve a configuração já normalizada."""
    dados = {
        "termos": _texto(form, "termos"),
        "sites": _texto(form, "sites"),
        "modelos": _valores(form, "modelos"),
        "maximo_termos_m1": _valor(form, "maximo_termos_m1"),
        "palavras_m3": _texto(form, "palavras_m3"),
        "site_m4": _valor(form, "site_m4"),
        "usar_focos": _valor(form, "usar_focos"),
        "usar_hosts_aprovados": _valor(form, "usar_hosts_aprovados"),
        "maximo_consultas": _valor(form, "maximo_consultas"),
        "provedor": _valor(form, "provedor"),
        "mecanismo": _valor(form, "mecanismo"),
        "pais": _valor(form, "pais"),
        "idioma": _valor(form, "idioma"),
        "safe": _valor(form, "safe"),
        "periodo": _valor(form, "periodo"),
        "busca_imagem": _valor(form, "busca_imagem"),
        "busca_imagem_limite": _valor(form, "busca_imagem_limite"),
        "limiar_revisao": _valor(form, "limiar_revisao"),
        "limiar_vazamento": _valor(form, "limiar_vazamento"),
        "pos_busca_imagens": _valor(form, "pos_busca_imagens"),
        "pos_busca_validacao": _valor(form, "pos_busca_validacao"),
        "pos_busca_reuploads": _valor(form, "pos_busca_reuploads"),
    }
    return normalizar_config(dados)


def termo_periodo(config) -> str:
    return consultas_vazamento.PERIODOS.get(config.get("periodo", ""), "Qualquer data")


def resumo_curto(config) -> list[str]:
    """Etiquetas curtas para o cartão da lista, sem jargão de configuração."""
    config = normalizar_config(config)
    rotulos = [
        "modelos " + ", ".join(config["modelos"]),
        f"até {config['maximo_consultas']} consultas por busca",
        f"período: {termo_periodo(config).lower()}",
    ]
    if config["busca_imagem"] and config["busca_imagem_limite"]:
        rotulos.append(f"busca por imagem: {config['busca_imagem_limite']}")
    else:
        rotulos.append("busca por imagem desligada")
    ligados = sum(
        1
        for chave in ("pos_busca_imagens", "pos_busca_validacao", "pos_busca_reuploads")
        if config[chave]
    )
    rotulos.append(f"pós-busca: {ligados} de 3")
    return rotulos


def parametros_busca(config) -> dict:
    """Parâmetros do provedor (país, idioma, safe search e período)."""
    config = normalizar_config(config)
    parametros = {
        "gl": config["pais"],
        "hl": config["idioma"],
        "safe": config["safe"],
    }
    if config["periodo"]:
        parametros["tbs"] = f"qdr:{config['periodo']}"
    return parametros


def gerar_planos(config, arrobas, nome: str = "") -> list[dict]:
    """Consultas que a estratégia gera para uma criadora, na ordem dos modelos."""
    from app import db

    config = normalizar_config(config)
    return consultas_vazamento.gerar_consultas_priorizadas(
        list(arrobas or ()),
        config["termos"],
        config["sites"],
        config["maximo_consultas"],
        nome=nome,
        hosts=None if config["usar_hosts_aprovados"] else [],
        site_ativo=config["site_m4"],
        modelos=config["modelos"],
        focos=db.dominios_foco() if config["usar_focos"] else [],
        maximo_termos_m1=config["maximo_termos_m1"],
        palavras_m3=config["palavras_m3"],
    )


def previa(config, arroba: str = "exemplo", nome: str = "Exemplo") -> list[dict]:
    """Prévia das consultas para a tela do admin.

    Usa um @ e um nome de exemplo; os hosts e focos saem do banco, como em uma
    execução real, para a prévia mostrar exatamente o que a busca montaria.
    """
    arroba = " ".join((arroba or "").split()).lstrip("@") or "exemplo"
    nome = " ".join((nome or "").split()) or "Exemplo"
    return gerar_planos(config, [arroba], nome)
