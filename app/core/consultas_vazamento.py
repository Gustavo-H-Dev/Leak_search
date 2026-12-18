import os
import re

from app.core import hosts_busca, variantes_nome
from app.core.dominios_vazamento import DOMINIOS_VAZAMENTO_PADRAO

TERMOS_PADRAO = ("vazado", "vazada", "leaked", "nude", "nudes", "exposed")
SITES_PADRAO = (
    "erome.com",
    "fapello.com",
    "thothub.tv",
    "coomer.su",
    "kemono.su",
)
# Plataformas de conteudo que costumam aparecer nas consultas genericas.
PLATAFORMAS_PADRAO = ("privacy", "onlyfans", "telegram", "pack", "xvideos")
PALAVRAS_NOME_BASE = ("fotos", "videos", "album", "solo")
MAXIMO_TERMOS = 15
MAXIMO_SITES = 20
MAXIMO_MODELOS_M1 = 4
MAXIMO_ARROBAS_CONSULTA = 10
SITES_POR_CONSULTA = 5
MAXIMO_CONSULTAS_SITES = 2
# Modelos antigos (M1 a M5): continuam sendo o conjunto "todos" da busca
# generica. Os modelos do Telegram (M6 e M7) so rodam quando a estrategia os
# escolhe, para nao mudar as consultas de quem ja usa a estrategia padrao.
MODELOS = ("M1", "M2", "M3", "M4", "M5")
MODELOS_TELEGRAM = ("M6", "M7")
MODELOS_TODOS = MODELOS + MODELOS_TELEGRAM
MAXIMO_CANAIS_TELEGRAM = 5
# M1 (o @ com termo) e M2 (nome-base + host aprovado) são os que trazem
# resultado novo; M3 e M5 repetiam buscas e gastavam cota sem retorno.
MODELOS_PADRAO = ("M1", "M2")
# M4 deixou de ser "experimental": virou o bloco único "Busca em site
# específico" (o antigo F dos focos entrou aqui, sem código de fase).
MODELO_SITE_ESPECIFICO = "M4"
MAXIMO_TERMOS_EXCLUSAO = 10
MAXIMO_TERMOS_CONTEXTO = 10
# Consultas longas demais costumam ser cortadas pelo Google sem aviso.
MAXIMO_CARACTERES_CONSULTA = 380
PERIODOS = {
    "": "Qualquer data",
    "d": "Último dia",
    "w": "Última semana",
    "m": "Último mês",
    "y": "Último ano",
}
_DOMINIO = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)+")


def _linhas(texto: str) -> list[str]:
    return [parte.strip() for parte in re.split(r"[\n,;]", texto or "")]


def limpar_termos(texto: str) -> list[str]:
    termos = []
    for item in _linhas(texto):
        item = re.sub(r'["()]', "", item).strip()
        if item and len(item) <= 40 and item.lower() not in {t.lower() for t in termos}:
            termos.append(item)
    return termos[:MAXIMO_TERMOS]


def limpar_sites(texto: str) -> list[str]:
    sites = []
    for item in _linhas(texto):
        dominio = re.sub(r"^[a-z]+://", "", item.lower()).split("/")[0]
        dominio = dominio.removeprefix("www.")
        if _DOMINIO.fullmatch(dominio) and dominio not in sites:
            sites.append(dominio)
    return sites[:MAXIMO_SITES]


def _sites_para_consulta(sites) -> list[str]:
    """Configurados primeiro, completados com os dominios conhecidos."""
    todos = [s for s in sites if s]
    for padrao in SITES_PADRAO:
        if padrao not in todos:
            todos.append(padrao)
    return todos


def _arrobas_limpos(arrobas) -> list[str]:
    """Mantem a grafia informada (M1 depende disso) e remove duplicatas."""
    limpos = []
    for arroba in arrobas or ():
        valor = " ".join(str(arroba or "").split()).lstrip("@")
        if valor and valor.lower() not in {a.lower() for a in limpos}:
            limpos.append(valor)
    return limpos[:MAXIMO_ARROBAS_CONSULTA]


def _hosts_aprovados() -> list[dict]:
    """Hosts dos tipos de arquivos/indice aprovados na revisao humana.

    Usa a lista do banco e mantem os hosts ja configurados em
    `hosts_busca.json`; sem banco (ou sem tabelas) cai direto no arquivo.
    """
    try:
        from app.core import dominios_suspeitos

        hosts = dominios_suspeitos.hosts_para_consulta()
        if hosts:
            return hosts
    except Exception:
        pass
    return [dict(item) for item in hosts_busca.hosts(hosts_busca.TIPOS_CONSULTA)]


def modelos_ativos(valor=None) -> tuple[str, ...]:
    """Modelos ligados nesta execução.

    `CONSULTAS_MODELOS` ("M1,M2,M3") escolhe; sem a variável valem só M1 e M2.
    Modelo desconhecido é ignorado e lista vazia volta ao padrão.
    """
    if valor is None:
        valor = os.getenv("CONSULTAS_MODELOS", "")
    partes = [
        item.strip().upper()
        for item in str(valor or "").replace(";", ",").split(",")
        if item.strip()
    ]
    escolhidos = [item for item in partes if item in MODELOS_TODOS]
    if not escolhidos:
        return MODELOS_PADRAO
    return tuple(dict.fromkeys(escolhidos))


def _modelos(modelos) -> tuple[str, ...]:
    if modelos is None:
        return modelos_ativos()
    if isinstance(modelos, str):
        return modelos_ativos(modelos)
    escolhidos = [str(item).strip().upper() for item in modelos]
    return tuple(
        item for item in dict.fromkeys(escolhidos) if item in MODELOS_TODOS
    )


def _site_ativo(site_ativo) -> bool:
    if site_ativo is not None:
        return bool(site_ativo)
    return os.getenv("CONSULTAS_SITE_ATIVAS", "0").strip().lower() in {
        "1",
        "true",
        "on",
        "sim",
    }


MAXIMO_FOCOS = 5


def _focos_limpos(focos) -> list[str]:
    """Dominios de foco do operador, sem repetir e com teto de cota."""
    limpos = []
    for item in focos or ():
        dominio = (
            item.get("dominio") if isinstance(item, dict) else str(item or "")
        )
        dominio = (dominio or "").strip().lower().removeprefix("www.")
        if dominio and dominio not in limpos:
            limpos.append(dominio)
    return limpos[:MAXIMO_FOCOS]


def _textos(valores, limite: int) -> list[str]:
    limpos: list[str] = []
    for valor in valores or ():
        texto = " ".join(str(valor or "").split())
        if texto and texto.lower() not in {item.lower() for item in limpos}:
            limpos.append(texto)
    return limpos[:limite]


def _complementar(
    consulta: str,
    *,
    contexto=(),
    exclusoes=(),
    limite: int = MAXIMO_CARACTERES_CONSULTA,
) -> tuple[str, bool]:
    """Acrescenta contexto e exclusões sem passar do limite de tamanho.

    Devolve (consulta, cortada). Cortar é avisado na prévia: preferimos mostrar
    que um termo ficou de fora a deixar o provedor truncar sozinho.
    """
    base = " ".join(str(consulta or "").split())
    extras = [str(item).strip() for item in contexto if str(item).strip()]
    negativos = [f"-{item}" for item in exclusoes]
    cortada = False
    while extras and len(" ".join([base, *extras])) > limite:
        extras.pop()
        cortada = True
    texto = " ".join([base, *extras])
    for negativo in negativos:
        if len(f"{texto} {negativo}") > limite:
            cortada = True
            continue
        texto = f"{texto} {negativo}"
    return texto, cortada


def _blocos_de_site(origens_site, focos, site_ativo, hosts_aprovados, hosts_iniciais):
    """Origens do bloco "Busca em site específico", na ordem de prioridade.

    O bloco junta o antigo F (focos do operador) e o antigo M4 num formato só:
    foco primeiro, depois aprovados na revisão e, por último, a lista inicial.
    """
    if origens_site is None:
        # Chamada antiga (sem origens): mantém F/M4 como antes.
        blocos = []
        if focos:
            blocos.append({"origem": "focos", "dominios": _focos_limpos(focos)})
        if _site_ativo(site_ativo) and hosts_aprovados:
            blocos.append(
                {
                    "origem": "aprovados",
                    "dominios": [item.get("host", "") for item in hosts_aprovados],
                }
            )
        return blocos
    disponiveis = {
        "focos": _focos_limpos(focos),
        "aprovados": [item.get("host", "") for item in hosts_aprovados or ()],
        "lista_inicial": [item.get("host", "") for item in hosts_iniciais or ()],
    }
    blocos = []
    for item in origens_site:
        if isinstance(item, dict):
            origem = str(item.get("origem") or "")
            dominios = item.get("dominios") or disponiveis.get(origem, [])
        else:
            origem = str(item)
            dominios = disponiveis.get(origem, [])
        if origem in disponiveis and dominios:
            blocos.append({"origem": origem, "dominios": list(dominios)})
    return blocos


def gerar_consultas_priorizadas(
    arrobas,
    termos,
    sites,
    limite: int = 18,
    nome: str = "",
    *,
    hosts=None,
    site_ativo=None,
    modelos=None,
    focos=None,
    maximo_termos_m1=None,
    palavras_m3=None,
    termos_exclusao=None,
    termos_contexto=None,
    origens_site=None,
    hosts_lista_inicial=None,
    nome_sozinho=True,
    canais_telegram=None,
) -> list[dict]:
    """Consultas em modelos, na ordem de prioridade M1, M2, M6, M7, M3, M4, M5.

    Cada item traz `modelo`, `consulta` e `parametros` (o que a consulta usou),
    para o log registrar qual modelo achou cada candidato.

    M1  todos os arrobas conhecidos com OR + termo de vazamento
    M2  {nome_base} videos {host} para hospedagem/indice confirmados
    M3  {nome_base} {fotos|videos|album|solo} (desligado por padrao)
    M4  {nome_base} site:{dominio} (focos, aprovados, lista inicial, sites)
    M5  consultas complementares ja usadas antes (desligado por padrao)
    M6  Telegram: @ + termo de vazamento (site:t.me)
    M7  Telegram: canais conhecidos (site:t.me/<canal> + @ ou nome)

    `modelos`/`CONSULTAS_MODELOS` escolhe quais rodam; o padrão é M1, M2.
    Termos de exclusão viram -termo nas consultas de nome; termos de contexto
    entram nelas quando a conta tem nome comum ou homônimo famoso.
    """
    limite = max(1, int(limite))
    ativos = _modelos(modelos)
    arrobas = _arrobas_limpos(arrobas)
    termos_limpos = []
    for termo in termos or ():
        termo = " ".join(str(termo or "").split())
        if termo and termo.lower() not in {t.lower() for t in termos_limpos}:
            termos_limpos.append(termo)
    nome = " ".join((nome or "").split())

    base = variantes_nome.nome_base(arrobas)
    hosts_aprovados = (
        [dict(item) for item in hosts] if hosts is not None else _hosts_aprovados()
    )
    hosts_iniciais = (
        [dict(item) for item in hosts_lista_inicial]
        if hosts_lista_inicial is not None
        else []
    )
    exclusoes = _textos(termos_exclusao, MAXIMO_TERMOS_EXCLUSAO)
    contexto = _textos(termos_contexto, MAXIMO_TERMOS_CONTEXTO)

    planos: list[dict] = []
    vistos: set[str] = set()
    cortadas = 0

    def adicionar(modelo: str, consulta: str, parametros: dict | None = None) -> None:
        nonlocal cortadas
        consulta = " ".join(consulta.split())
        chave = consulta.lower()
        if not consulta or chave in vistos or len(planos) >= limite:
            return
        vistos.add(chave)
        dados = dict(parametros or {})
        if dados.pop("cortada", False):
            cortadas += 1
            dados["termos_cortados"] = True
        planos.append(
            {
                "modelo": modelo,
                "consulta": consulta,
                "parametros": dados,
            }
        )

    def adicionar_nome(
        modelo: str, consulta: str, parametros: dict | None = None, com_contexto=True
    ) -> None:
        texto, cortada = _complementar(
            consulta,
            contexto=contexto if com_contexto else (),
            exclusoes=exclusoes,
        )
        dados = dict(parametros or {})
        if cortada:
            dados["cortada"] = True
        adicionar(modelo, texto, dados)

    # M1: o arroba completo citado por inteiro costuma ser o unico jeito de
    # achar paginas que usam o @ como titulo. O OR junta as grafias conhecidas.
    teto_m1 = (
        MAXIMO_MODELOS_M1
        if maximo_termos_m1 is None
        else max(1, int(maximo_termos_m1))
    )
    if "M1" in ativos and arrobas:
        grupo = " OR ".join(arrobas)
        for termo in termos_limpos[:teto_m1]:
            adicionar(
                "M1",
                f"{grupo} {termo}",
                {"arrobas": list(arrobas), "termo": termo},
            )

    # M6: Telegram pelo buscador externo: o @ da criadora com termo de
    # vazamento dentro de t.me. Independe dos canais monitorados no site.
    if "M6" in ativos and arrobas:
        for arroba in arrobas[:2]:
            for termo in termos_limpos[:3]:
                adicionar_nome(
                    "M6",
                    f'site:t.me "@{arroba}" {termo}',
                    {"arroba": arroba, "termo": termo},
                )

    # M7: Telegram nos canais ja conhecidos (lista de sites de vazamento).
    if "M7" in ativos:
        canais_limpos: list[str] = []
        for canal in canais_telegram or ():
            usuario = str(canal or "").strip().lower().lstrip("@")
            if re.fullmatch(r"[a-z0-9_]{3,64}", usuario) and usuario not in canais_limpos:
                canais_limpos.append(usuario)
        for canal in canais_limpos[:MAXIMO_CANAIS_TELEGRAM]:
            for arroba in arrobas[:2]:
                adicionar(
                    "M7",
                    f'site:t.me/{canal} "@{arroba}"',
                    {"canal": canal, "arroba": arroba, "forma": "canal_arroba"},
                )
            if base:
                adicionar_nome(
                    "M7",
                    f'site:t.me/{canal} "{base}"',
                    {"canal": canal, "nome_base": base, "forma": "canal_nome"},
                )

    # M4: bloco único "Busca em site específico". O foco do operador continua
    # na frente (card K1); aprovados, lista inicial e sites de vazamento vêm
    # depois. Domínio repetido entre origens entra uma vez só.
    if base:
        for bloco in _blocos_de_site(
            origens_site, focos, site_ativo, hosts_aprovados, hosts_iniciais
        ):
            # O foco do operador sempre entrou na busca (card K1); o bloco de
            # site específico é que liga as outras origens.
            if "M4" not in ativos and bloco["origem"] != "focos":
                continue
            for dominio in bloco["dominios"]:
                dominio = (dominio or "").strip().lower().removeprefix("www.")
                if not dominio:
                    continue
                adicionar_nome(
                    MODELO_SITE_ESPECIFICO,
                    f"{base} site:{dominio}",
                    {
                        "nome_base": base,
                        "site": dominio,
                        "origem_site": bloco["origem"],
                        "foco": bloco["origem"] == "focos",
                    },
                )

    # M2: o titulo do album costuma usar o nome-base, e o indice do host e
    # encontravel pelo nome do host ("bunkr") junto de "videos". Os hosts da
    # lista inicial entram aqui sem precisar de aprovação prévia.
    if "M2" in ativos and base:
        vistos_host = set()
        for origem_site, hostes in (
            ("aprovados", hosts_aprovados),
            ("lista_inicial", hosts_iniciais),
        ):
            for host in hostes:
                termo_host = (host.get("termo") or "").strip()
                chave_host = (host.get("host") or "").strip().lower()
                if not termo_host or not chave_host or chave_host in vistos_host:
                    continue
                vistos_host.add(chave_host)
                adicionar_nome(
                    "M2",
                    f"{base} videos {termo_host}",
                    {
                        "nome_base": base,
                        "host": host.get("host", ""),
                        "host_tipo": host.get("tipo", ""),
                        "origem_site": origem_site,
                    },
                )

    # M3: variacoes simples do tipo de conteudo do album.
    if "M3" in ativos and base:
        palavras = (
            PALAVRAS_NOME_BASE
            if palavras_m3 is None
            else [str(item).strip() for item in palavras_m3 if str(item).strip()]
        )
        for palavra in palavras:
            adicionar_nome(
                "M3",
                f"{base} {palavra}",
                {"nome_base": base, "termo": palavra},
            )

    # M5: rede de seguranca com as consultas genericas que ja existiam.
    if "M5" in ativos:
        _adicionar_complementares(
            adicionar,
            adicionar_nome,
            arrobas,
            termos_limpos,
            sites,
            nome,
            nome_sozinho=nome_sozinho,
            contexto=contexto,
        )

    return planos


def _adicionar_complementares(
    adicionar,
    adicionar_nome,
    arrobas,
    termos,
    sites,
    nome,
    *,
    nome_sozinho=True,
    contexto=(),
) -> None:
    """Formas genericas: @ com termos, @ sozinho, plataformas, nome e sites.

    Com perfil de homônimo famoso o nome sozinho nunca vira consulta: só
    combinado com o @ ou com um termo de contexto (card 06).
    """
    teto_termos = max(1, len(termos))
    for termo in termos[:teto_termos]:
        for arroba in arrobas:
            adicionar(
                "M5",
                f'"@{arroba}" "{termo}"',
                {"arroba": arroba, "termo": termo, "forma": "arroba_termo"},
            )

    for arroba in arrobas:
        adicionar(
            "M5", f'"@{arroba}"', {"arroba": arroba, "forma": "arroba_sozinho"}
        )

    grupo_plataformas = " OR ".join(PLATAFORMAS_PADRAO)
    for arroba in arrobas:
        adicionar(
            "M5",
            f'"@{arroba}" ({grupo_plataformas})',
            {"arroba": arroba, "forma": "arroba_plataformas"},
        )

    nome_limpo = re.sub(r'["()]', "", nome or "").strip()
    if nome_limpo and nome_sozinho:
        adicionar("M5", f'"{nome_limpo}"', {"forma": "nome"})
    if nome_limpo:
        adicionar_nome("M5", f'"{nome_limpo}" vazado', {"forma": "nome_vazado"})
        if contexto:
            adicionar_nome(
                "M5",
                f'"{nome_limpo}" {contexto[0]}',
                {"forma": "nome_contexto"},
            )
        for arroba in arrobas[:2]:
            adicionar(
                "M5",
                f'"{nome_limpo}" "@{arroba}"',
                {"arroba": arroba, "forma": "nome_arroba"},
            )

    for site in _sites_para_consulta(sites):
        for arroba in arrobas:
            adicionar(
                "M5",
                f'"@{arroba}" site:{site}',
                {"arroba": arroba, "site": site, "forma": "site"},
            )


def gerar_consultas_busca(
    arrobas,
    termos,
    sites,
    limite: int = 18,
    nome: str = "",
    *,
    modelos=None,
    hosts=None,
    site_ativo=None,
    focos=None,
    maximo_termos_m1=None,
    palavras_m3=None,
    termos_exclusao=None,
    termos_contexto=None,
    origens_site=None,
    hosts_lista_inicial=None,
    nome_sozinho=True,
):
    """Lista de consultas (texto) na ordem priorizada dos modelos."""
    return [
        plano["consulta"]
        for plano in gerar_consultas_priorizadas(
            arrobas,
            termos,
            sites,
            limite,
            nome=nome,
            hosts=hosts,
            site_ativo=site_ativo,
            modelos=modelos,
            focos=focos,
            maximo_termos_m1=maximo_termos_m1,
            palavras_m3=palavras_m3,
            termos_exclusao=termos_exclusao,
            termos_contexto=termos_contexto,
            origens_site=origens_site,
            hosts_lista_inicial=hosts_lista_inicial,
            nome_sozinho=nome_sozinho,
        )
    ]


def montar_consultas(nome: str, handle: str, termos, sites) -> list[str]:
    """Agrupa tudo em poucas consultas: uma de termos e até duas de sites."""
    nome = nome.replace('"', "").strip()
    handle = handle.replace('"', "").strip().removeprefix("@")
    base = f'("{nome}" OR "@{handle}")'
    consultas = []
    if termos:
        grupo = " OR ".join(f'"{t}"' if " " in t else t for t in termos)
        consultas.append(f"{base} ({grupo})")
    limite = SITES_POR_CONSULTA * MAXIMO_CONSULTAS_SITES
    sites = list(sites)[:limite]
    for inicio in range(0, len(sites), SITES_POR_CONSULTA):
        grupo = " OR ".join(f"site:{s}" for s in sites[inicio : inicio + SITES_POR_CONSULTA])
        consultas.append(f"{base} ({grupo})")
    return consultas
