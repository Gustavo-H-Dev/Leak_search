"""Estratégias de busca: o que cada execução usa, salvo e editável pelo admin.

Uma estratégia guarda os termos, os sites, os blocos de consulta e os limites
de uma busca. O app sempre tem uma estratégia padrão — a que reproduz o
comportamento antigo — e toda conta nova nasce vinculada a ela.

Além da configuração base, a estratégia tem dois conjuntos de parâmetros (a
varredura inicial e o monitoramento contínuo), termos de exclusão e uma regra
de escalada opcional. Os nomes internos dos blocos (M1 a M5) continuam no
código e no banco, mas o admin só vê rótulos humanos.

Este módulo não fala com o banco ao importar: o resolvedor e as consultas de
apoio ficam em `app.db`. Aqui só entra a validação da configuração, a leitura do
formulário e a geração das consultas para a prévia.
"""

import re

from app.core import busca_provedores, consultas_vazamento

PADRAO_NOME = "Padrão"
PADRAO_DESCRICAO = (
    "A busca como ela sempre rodou: os termos e os sites conhecidos, os blocos "
    "de identidade e de site confirmado e até 18 consultas por execução."
)

# Rótulos que o admin vê. Nenhum código de fase (M1, M2, F, Lens) aparece na
# interface: o código continua igual no banco e no fluxo.
MODELOS_ROTULOS = {
    "M1": "@ + termo de vazamento",
    "M2": "Nome + site já confirmado",
    "M3": "Variações de tipo de conteúdo",
    "M4": "Busca em site específico",
    "M5": "Formato antigo (legado)",
    "M6": "Telegram: @ + termo de vazamento",
    "M7": "Telegram: canais conhecidos",
}
MODELOS_CURTOS = {
    "M1": "@ + termo",
    "M2": "nome + site",
    "M3": "tipo de conteúdo",
    "M4": "site específico",
    "M5": "legado",
    "M6": "Telegram @ + termo",
    "M7": "Telegram canais",
}
MODELOS_AJUDA = {
    "M1": "Procura o @ da criadora junto de cada termo de vazamento. É a consulta de identidade.",
    "M2": "Combina o nome com os hosts de arquivos já confirmados e com a lista inicial.",
    "M3": "Combina o nome com fotos, vídeos, álbum e solo. Costuma repetir buscas.",
    "M4": "Busca no nome dentro de um site escolhido: foco, host confirmado ou lista inicial.",
    "M5": "As consultas genéricas que já existiam antes das estratégias. Fica como rede de segurança.",
    "M6": "Procura o @ da criadora com termo de vazamento dentro do Telegram (site:t.me).",
    "M7": "Procura o @ ou o nome-base dentro dos canais do Telegram já cadastrados.",
}
MODELOS_PADRAO = list(consultas_vazamento.MODELOS_PADRAO)
ORIGENS_SITE = {
    "focos": "Sites de foco do operador (até 5)",
    "aprovados": "Hosts confirmados na revisão humana",
    "lista_inicial": "Hosts da lista inicial",
}
ORIGENS_SITE_PADRAO = ["focos"]
PERFIS_NOME = {
    "nao_definido": "Não definido",
    "nome_raro": "Nome raro",
    "nome_comum": "Nome comum",
    "homonimo_famoso": "Homônimo famoso",
}
PERFIS_COM_CONTEXTO = ("nome_comum", "homonimo_famoso")
PROVEDOR_PARALELO = "todos"
PROVEDORES = {
    "": "Automático (TinyFish primeiro; SerpAPI para imagem)",
    "todos": "Todos os provedores configurados, em paralelo (inclui Telegram)",
    "telegram": "Telegram (somente canais monitorados, sem buscador externo)",
    **busca_provedores.PROVEDORES_NOMES,
}
MECANISMOS = {"google": "Google Search API"}
SAFE = {"off": "Desligado", "active": "Ativo"}
MAXIMO_CONSULTAS = 60
MAXIMO_TERMOS_M1 = 10
MAXIMO_PALAVRAS_M3 = 10
MAXIMO_TERMOS_EXCLUSAO = consultas_vazamento.MAXIMO_TERMOS_EXCLUSAO
MAXIMO_LENS = 10
MAXIMO_RETENCAO_BIOMETRIA = 3650

CONDICOES_ESCALADA = {
    "candidatos_abaixo": "A busca contínua trouxe menos de X candidatos novos",
    "buscas_sem_novos": "Zero candidatos novos em N buscas seguidas",
}
ACOES_ESCALADA = {
    "varredura_inicial": "Rodar uma vez o conjunto da varredura inicial",
    "outra_estrategia": "Rodar uma vez com outra estratégia",
    "variacoes": "Ligar as variações de tipo de conteúdo só nessa execução",
}

# Campos que a varredura inicial e o monitoramento contínuo podem trocar sem
# duplicar a configuração inteira (card 09).
CAMPOS_MODO = (
    "periodo",
    "maximo_consultas",
    "modelos",
    "busca_imagem",
    "busca_imagem_limite",
    "pos_busca_imagens",
    "pos_busca_validacao",
    "pos_busca_reuploads",
)

CONFIG_PADRAO = {
    "termos": list(consultas_vazamento.TERMOS_PADRAO),
    # `sites` é derivado dos domínios aprovados na página Domínios.
    "sites": [],
    "modelos": list(MODELOS_PADRAO),
    "maximo_termos_m1": consultas_vazamento.MAXIMO_MODELOS_M1,
    "palavras_m3": list(consultas_vazamento.PALAVRAS_NOME_BASE),
    "usar_hosts_aprovados": True,
    "usar_hosts_lista_inicial": True,
    "origens_site": list(ORIGENS_SITE_PADRAO),
    "termos_exclusao": [],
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
    "exigir_validacao_imagem": False,
    "retencao_biometria_dias": 0,
    "pos_busca_imagens": True,
    "pos_busca_validacao": True,
    "pos_busca_reuploads": True,
}
# Vazio significa "herdar os campos acima". A receita só grava o que muda.
CONFIG_PADRAO["varredura_inicial"] = {}
CONFIG_PADRAO["monitoramento"] = {}
CONFIG_PADRAO["escalada"] = {
    "ativo": False,
    "condicao": "candidatos_abaixo",
    "minimo_candidatos": 3,
    "buscas_seguidas": 3,
    "acao": "varredura_inicial",
    "estrategia_id": 0,
    "maximo_semana": 1,
    "maximo_mes": 3,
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
        if item in consultas_vazamento.MODELOS_TODOS
    ]
    return escolhidos or list(MODELOS_PADRAO)


def _origens(valor, padrao=None) -> list[str]:
    escolhidas = [
        item.strip().lower()
        for item in _lista(valor)
        if item.strip().lower() in ORIGENS_SITE
    ]
    if escolhidas:
        return list(dict.fromkeys(escolhidas))
    return list(padrao if padrao is not None else ORIGENS_SITE_PADRAO)


def _origens_do_json(dados) -> list[str]:
    """Origens do bloco de site, migrando as chaves antigas sem perder nada."""
    if "origens_site" in dados:
        return _origens(dados.get("origens_site"))
    origens = []
    if _booleano(dados.get("usar_focos"), True):
        origens.append("focos")
    # O antigo interruptor "site_m4" vira "hosts confirmados" no bloco único.
    if _booleano(dados.get("site_m4"), False):
        origens.append("aprovados")
    return origens


def _normalizar_modo(valor, base: dict) -> dict:
    dados = valor if isinstance(valor, dict) else {}
    if not dados:
        return {campo: (list(base[campo]) if campo == "modelos" else base[campo])
                for campo in CAMPOS_MODO}
    return {
        "periodo": (
            dados.get("periodo")
            if dados.get("periodo") in consultas_vazamento.PERIODOS
            else base["periodo"]
        ),
        "maximo_consultas": _inteiro(
            dados.get("maximo_consultas"),
            base["maximo_consultas"],
            1,
            MAXIMO_CONSULTAS,
        ),
        "modelos": (
            _modelos(dados.get("modelos"))
            if dados.get("modelos") is not None
            else list(base["modelos"])
        ),
        "busca_imagem": _booleano(dados.get("busca_imagem"), base["busca_imagem"]),
        "busca_imagem_limite": _inteiro(
            dados.get("busca_imagem_limite"),
            base["busca_imagem_limite"],
            0,
            MAXIMO_LENS,
        ),
        "pos_busca_imagens": _booleano(
            dados.get("pos_busca_imagens"), base["pos_busca_imagens"]
        ),
        "pos_busca_validacao": _booleano(
            dados.get("pos_busca_validacao"), base["pos_busca_validacao"]
        ),
        "pos_busca_reuploads": _booleano(
            dados.get("pos_busca_reuploads"), base["pos_busca_reuploads"]
        ),
    }


def _normalizar_escalada(valor) -> dict:
    dados = valor if isinstance(valor, dict) else {}
    padrao = CONFIG_PADRAO["escalada"]
    return {
        "ativo": _booleano(dados.get("ativo"), padrao["ativo"]),
        "condicao": (
            dados.get("condicao")
            if dados.get("condicao") in CONDICOES_ESCALADA
            else padrao["condicao"]
        ),
        "minimo_candidatos": _inteiro(
            dados.get("minimo_candidatos"), padrao["minimo_candidatos"], 1, 100
        ),
        "buscas_seguidas": _inteiro(
            dados.get("buscas_seguidas"), padrao["buscas_seguidas"], 1, 30
        ),
        "acao": (
            dados.get("acao")
            if dados.get("acao") in ACOES_ESCALADA
            else padrao["acao"]
        ),
        "estrategia_id": _inteiro(dados.get("estrategia_id"), 0, 0, 10**9),
        "maximo_semana": _inteiro(
            dados.get("maximo_semana"), padrao["maximo_semana"], 1, 10
        ),
        "maximo_mes": _inteiro(
            dados.get("maximo_mes"), padrao["maximo_mes"], 1, 60
        ),
    }


def sites_da_pagina() -> list[str]:
    """Sites de vazamento da busca: só os aprovados na página Domínios.

    A estratégia não guarda mais uma lista própria de sites. Sem banco (ou sem
    a tabela), devolve lista vazia e a busca segue com as outras origens.
    """
    try:
        from app import db

        aprovados = db.dominios_aprovados()
    except Exception:
        return []
    return [item["dominio"] for item in aprovados if item.get("dominio")]


def normalizar_config(config) -> dict:
    """Configuração completa e dentro dos limites, a partir de um JSON salvo."""
    dados = config if isinstance(config, dict) else {}
    padrao = CONFIG_PADRAO
    base = {
        "termos": consultas_vazamento.limpar_termos(
            "\n".join(_lista(dados.get("termos")) or padrao["termos"])
        ),
        "sites": sites_da_pagina(),
        "modelos": _modelos(dados.get("modelos", padrao["modelos"])),
        "maximo_termos_m1": _inteiro(
            dados.get("maximo_termos_m1"),
            padrao["maximo_termos_m1"],
            1,
            MAXIMO_TERMOS_M1,
        ),
        "palavras_m3": _lista(dados.get("palavras_m3"))[:MAXIMO_PALAVRAS_M3]
        or list(padrao["palavras_m3"]),
        "usar_hosts_aprovados": _booleano(
            dados.get("usar_hosts_aprovados"), padrao["usar_hosts_aprovados"]
        ),
        "usar_hosts_lista_inicial": _booleano(
            dados.get("usar_hosts_lista_inicial"),
            padrao["usar_hosts_lista_inicial"],
        ),
        "origens_site": _origens_do_json(dados),
        "termos_exclusao": _lista(dados.get("termos_exclusao"))[
            :MAXIMO_TERMOS_EXCLUSAO
        ],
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
        "exigir_validacao_imagem": _booleano(
            dados.get("exigir_validacao_imagem"), padrao["exigir_validacao_imagem"]
        ),
        "retencao_biometria_dias": _inteiro(
            dados.get("retencao_biometria_dias"),
            padrao["retencao_biometria_dias"],
            0,
            MAXIMO_RETENCAO_BIOMETRIA,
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
    base["varredura_inicial"] = _normalizar_modo(
        dados.get("varredura_inicial"), base
    )
    base["monitoramento"] = _normalizar_modo(dados.get("monitoramento"), base)
    base["escalada"] = _normalizar_escalada(dados.get("escalada"))
    return base


def config_padrao() -> dict:
    return normalizar_config(CONFIG_PADRAO)


def config_efetiva(config, modo: str | None = None) -> dict:
    """Configuração já com o conjunto do modo aplicado por cima da base.

    `modo` é "inicial" ou "continuo"; sem modo, devolve a base (o que a prévia
    da configuração geral mostra). Nunca altera o dicionário recebido.
    """
    config = normalizar_config(config)
    if not modo:
        return config
    chave = "varredura_inicial" if str(modo).startswith("inicial") else "monitoramento"
    efetiva = dict(config)
    efetiva.update(config.get(chave) or {})
    return efetiva


config_modo = config_efetiva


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


def _tem_campo(form, prefixo: str) -> bool:
    chaves = getattr(form, "keys", None)
    if not callable(chaves):
        return False
    try:
        return any(str(chave).startswith(prefixo) for chave in chaves())
    except Exception:
        return False


def _modo_do_formulario(form, prefixo: str) -> dict | None:
    if not _tem_campo(form, prefixo):
        return None
    return {
        "periodo": _valor(form, f"{prefixo}periodo"),
        "maximo_consultas": _valor(form, f"{prefixo}maximo_consultas"),
        "modelos": _valores(form, f"{prefixo}modelos"),
        "busca_imagem": _valor(form, f"{prefixo}busca_imagem"),
        "busca_imagem_limite": _valor(form, f"{prefixo}busca_imagem_limite"),
        "pos_busca_imagens": _valor(form, f"{prefixo}pos_busca_imagens"),
        "pos_busca_validacao": _valor(form, f"{prefixo}pos_busca_validacao"),
        "pos_busca_reuploads": _valor(form, f"{prefixo}pos_busca_reuploads"),
    }


def config_do_formulario(form) -> dict:
    """Lê o formulário do admin e devolve a configuração já normalizada."""
    dados = {
        "termos": _texto(form, "termos"),
        "modelos": _valores(form, "modelos"),
        "maximo_termos_m1": _valor(form, "maximo_termos_m1"),
        "palavras_m3": _texto(form, "palavras_m3"),
        "usar_hosts_aprovados": _valor(form, "usar_hosts_aprovados"),
        "usar_hosts_lista_inicial": _valor(form, "usar_hosts_lista_inicial"),
        "origens_site": _valores(form, "origens_site"),
        "termos_exclusao": _texto(form, "termos_exclusao"),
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
        "exigir_validacao_imagem": _valor(form, "exigir_validacao_imagem"),
        "retencao_biometria_dias": _valor(form, "retencao_biometria_dias"),
        "pos_busca_imagens": _valor(form, "pos_busca_imagens"),
        "pos_busca_validacao": _valor(form, "pos_busca_validacao"),
        "pos_busca_reuploads": _valor(form, "pos_busca_reuploads"),
        "escalada": {
            "ativo": _valor(form, "escalada_ativo"),
            "condicao": _valor(form, "escalada_condicao"),
            "minimo_candidatos": _valor(form, "escalada_minimo_candidatos"),
            "buscas_seguidas": _valor(form, "escalada_buscas_seguidas"),
            "acao": _valor(form, "escalada_acao"),
            "estrategia_id": _valor(form, "escalada_estrategia_id"),
            "maximo_semana": _valor(form, "escalada_maximo_semana"),
            "maximo_mes": _valor(form, "escalada_maximo_mes"),
        },
    }
    inicial = _modo_do_formulario(form, "inicial_")
    continuo = _modo_do_formulario(form, "continuo_")
    if inicial is not None:
        dados["varredura_inicial"] = inicial
    if continuo is not None:
        dados["monitoramento"] = continuo
    return normalizar_config(dados)


def termo_periodo(config) -> str:
    return consultas_vazamento.PERIODOS.get(config.get("periodo", ""), "Qualquer data")


def resumo_curto(config) -> list[str]:
    """Etiquetas curtas para o cartão da lista, sem jargão de configuração."""
    config = normalizar_config(config)
    rotulos = [
        "blocos: "
        + ", ".join(MODELOS_CURTOS.get(codigo, codigo) for codigo in config["modelos"]),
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
    if config["escalada"]["ativo"]:
        rotulos.append("escalada ligada")
    return rotulos


def parametros_busca(config, modo: str | None = None) -> dict:
    """Parâmetros do provedor (país, idioma, safe search e período)."""
    config = config_efetiva(config, modo)
    parametros = {
        "gl": config["pais"],
        "hl": config["idioma"],
        "safe": config["safe"],
    }
    if config["periodo"]:
        parametros["tbs"] = f"qdr:{config['periodo']}"
    return parametros


def provedores_da_estrategia(config) -> list[str]:
    """Provedores de texto que a estratégia manda rodar."""
    config = normalizar_config(config)
    if config["provedor"] == PROVEDOR_PARALELO:
        return [
            nome
            for nome in busca_provedores.PROVEDORES_TEXTO
            if busca_provedores.configurado(nome)
        ]
    if config["provedor"]:
        return [config["provedor"]]
    for nome in busca_provedores.PROVEDORES_TEXTO:
        if busca_provedores.configurado(nome):
            return [nome]
    return []


def gerar_planos(
    config,
    arrobas,
    nome: str = "",
    *,
    modo: str | None = None,
    perfil_nome: str = "nao_definido",
    termos_exclusao=(),
    termos_contexto=(),
) -> list[dict]:
    """Consultas que a estratégia gera para uma criadora, na ordem dos blocos."""
    from app import db
    from app.core import dominios_suspeitos

    config = config_efetiva(config, modo)
    perfil_nome = perfil_nome if perfil_nome in PERFIS_NOME else "nao_definido"

    hosts_aprovados = (
        dominios_suspeitos.hosts_para_consulta()
        if config["usar_hosts_aprovados"]
        else []
    )
    hosts_iniciais = (
        db.hosts_lista_inicial() if config["usar_hosts_lista_inicial"] else []
    )

    origens = []
    for origem in config["origens_site"]:
        if origem == "focos":
            dominios = [item["dominio"] for item in db.dominios_foco()]
        elif origem == "aprovados":
            dominios = [item.get("host", "") for item in hosts_aprovados]
        elif origem == "lista_inicial":
            dominios = [item.get("host", "") for item in hosts_iniciais]
        else:
            dominios = []
        origens.append({"origem": origem, "dominios": dominios})

    contexto = (
        [*termos_contexto]
        if perfil_nome in PERFIS_COM_CONTEXTO or termos_contexto
        else []
    )
    exclusoes = [*config["termos_exclusao"], *termos_exclusao]
    canais_telegram = []
    if "M7" in config["modelos"]:
        try:
            canais_telegram = [
                item["username"]
                for item in db.listar_canais_telegram()
                if item.get("status") != "ignorado"
            ]
        except Exception:
            canais_telegram = []

    return consultas_vazamento.gerar_consultas_priorizadas(
        list(arrobas or ()),
        config["termos"],
        config["sites"],
        config["maximo_consultas"],
        nome=nome,
        hosts=hosts_aprovados,
        site_ativo=True,
        modelos=config["modelos"],
        focos=[item["dominio"] for item in db.dominios_foco()],
        maximo_termos_m1=config["maximo_termos_m1"],
        palavras_m3=config["palavras_m3"],
        termos_exclusao=exclusoes,
        termos_contexto=contexto,
        origens_site=origens,
        hosts_lista_inicial=hosts_iniciais,
        nome_sozinho=perfil_nome != "homonimo_famoso",
        canais_telegram=canais_telegram,
    )


def previa(
    config,
    arroba: str = "exemplo",
    nome: str = "Exemplo",
    *,
    perfil_nome: str = "nao_definido",
    termos_exclusao=(),
    termos_contexto=(),
) -> dict:
    """Prévia das consultas nos dois modos, para a tela do admin.

    Usa um @ e um nome de exemplo; os hosts e focos saem do banco, como em uma
    execução real, para a prévia mostrar exatamente o que a busca montaria.
    """
    arroba = " ".join((arroba or "").split()).lstrip("@") or "exemplo"
    nome = " ".join((nome or "").split()) or "Exemplo"
    config = normalizar_config(config)
    inicial = gerar_planos(
        config,
        [arroba],
        nome,
        modo="inicial",
        perfil_nome=perfil_nome,
        termos_exclusao=termos_exclusao,
        termos_contexto=termos_contexto,
    )
    continuo = gerar_planos(
        config,
        [arroba],
        nome,
        modo="continuo",
        perfil_nome=perfil_nome,
        termos_exclusao=termos_exclusao,
        termos_contexto=termos_contexto,
    )
    avisos = []
    if any(plano["parametros"].get("termos_cortados") for plano in inicial + continuo):
        avisos.append(
            "Algumas consultas ficaram longas demais e perderam termos no fim. "
            "Diminua os termos de contexto ou de exclusão."
        )
    if not inicial and not continuo:
        avisos.append("Nenhuma consulta com esta configuração.")
    # Chamadas contadas por provedor: no modo paralelo, cada consulta roda em
    # todos os configurados (card 07), então o custo é consultas × provedores.
    provedores = provedores_da_estrategia(config)
    chamadas = {
        modo: len(planos) * max(1, len(provedores))
        for modo, planos in (("inicial", inicial), ("continuo", continuo))
    }
    return {
        "inicial": inicial,
        "continuo": continuo,
        "avisos": avisos,
        "provedores": provedores,
        "chamadas": chamadas,
    }
