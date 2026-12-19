"""Dominios suspeitos: sinais mensuraveis e revisao humana.

A lista deixou de ser manual. O fluxo de busca registra quais dominios
apareceram em cada execucao; aqui medimos sinais objetivos (nome da criadora,
termos de vazamento, padrao de hospedagem de arquivos) e, quando o dominio
aparece em execucoes/criadoras suficientes, ele vira `sugerido` para revisao.

Nada aqui visita paginas nem baixa midia: os sinais usam somente o titulo, o
trecho e a URL que o provedor de busca ja devolveu. Nenhum dominio e aprovado
automaticamente -- so um humano distingue um site de vazamento de uma empresa
qualquer (ex.: bunkr.net).
"""

import logging
import os
import re
from collections import defaultdict
from pathlib import Path

from app.core import hosts_busca, pontuacao

logger = logging.getLogger(__name__)

CAMINHO_SEED = Path(__file__).with_name("dominios_seed.yaml")

TIPOS = (
    "hospedagem_arquivos",
    "indice_albuns",
    "agregador_vazamento",
    "forum",
    "outro",
)
# `observado` = apareceu em buscas, mas ainda sem sinais suficientes para
# virar sugestao. `aprovado` e a unica decisao que muda a pontuacao.
STATUS = ("observado", "sugerido", "aprovado", "rejeitado")
TIPOS_HOSPEDAGEM = ("hospedagem_arquivos", "indice_albuns")

# Plataformas conhecidas que nunca viram sugestao automatica de vazamento.
# Elas continuam aparecendo na lista de dominios como "vistos nas buscas" e
# so o operador decide se devem ser omitidas das buscas.
IGNORADOS_PADRAO = (
    "instagram.com",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "facebook.com",
    "youtube.com",
    "google.com",
    "wikipedia.org",
    "github.com",
)

TERMOS_VAZAMENTO_PADRAO = (
    "vazado",
    "vazada",
    "leak",
    "leaked",
    "nude",
    "nudes",
    "onlyfans leak",
    "free download",
    "full videos",
)

# Caminhos de album/arquivo e trechos que anunciam hospedagem de arquivos.
PADROES_HOSPEDAGEM_PADRAO = (
    r"/a/[A-Za-z0-9]+",
    r"/album/",
    r"/albums/",
    r"/f/[A-Za-z0-9]+",
    r"\b(?:files?|mb|gb)\b",
)

PESO_NOME = 40
PESO_TERMO = 10
PESO_TERMOS_MAXIMO = 30
PESO_HOSPEDAGEM = 25
LIMIAR_PADRAO = 50
MINIMO_EXECUCOES_PADRAO = 2
MINIMO_CRIADORAS_PADRAO = 2
LIMITE_REVISOES_PADRAO = 10

_TERMO_SEPARADOR = re.compile(r"[\n,;]")


def _env_int(nome: str, padrao: int) -> int:
    try:
        return int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        return padrao


def limiar() -> int:
    return _env_int("DOMINIOS_LIMIAR_SUGESTAO", LIMIAR_PADRAO)


def minimo_execucoes() -> int:
    return max(1, _env_int("DOMINIOS_MIN_EXECUCOES", MINIMO_EXECUCOES_PADRAO))


def minimo_criadoras() -> int:
    return max(1, _env_int("DOMINIOS_MIN_CRIADORAS", MINIMO_CRIADORAS_PADRAO))


def limite_revisoes() -> int:
    return max(1, _env_int("DOMINIOS_LIMITE_REVISOES", LIMITE_REVISOES_PADRAO))


def _lista_env(nome: str) -> list[str]:
    return [
        item.strip()
        for item in _TERMO_SEPARADOR.split(os.getenv(nome, "") or "")
        if item.strip()
    ]


def termos_vazamento() -> list[str]:
    extras = _lista_env("DOMINIOS_TERMOS_VAZAMENTO")
    termos = [termo.lower() for termo in (*TERMOS_VAZAMENTO_PADRAO, *extras)]
    return list(dict.fromkeys(termos))


def padroes_hospedagem() -> list[re.Pattern]:
    padroes = list(PADROES_HOSPEDAGEM_PADRAO) + _lista_env("DOMINIOS_PADROES_HOSPEDAGEM")
    compilados = []
    for padrao in padroes:
        try:
            compilados.append(re.compile(padrao, re.IGNORECASE))
        except re.error as erro:
            logger.warning("Padrao de hospedagem invalido %s: %s", padrao, erro)
    return compilados


def normalizar_dominio(valor: str) -> str:
    """Dominio minusculo, sem "www." e sem caminho."""
    dominio = (valor or "").strip().lower()
    dominio = re.sub(r"^[a-z]+://", "", dominio)
    dominio = dominio.split("/")[0].split("?")[0].split("#")[0]
    dominio = dominio.split("@")[-1].split(":")[0]
    return dominio.removeprefix("www.").rstrip(".")


def _arquivo_seed() -> Path:
    caminho = os.getenv("DOMINIOS_SEED_ARQUIVO", "").strip()
    return Path(caminho) if caminho else CAMINHO_SEED


def carregar_seed() -> tuple[list[dict], list[str]]:
    """Le `dominios_seed.yaml` e devolve (dominios, ignorados).

    Arquivo ausente ou invalido nao derruba a aplicacao: apenas nao semeia.
    """
    try:
        import yaml
    except ImportError:
        logger.warning("PyYAML nao instalado; seed de dominios ignorado")
        return [], []
    try:
        dados = yaml.safe_load(_arquivo_seed().read_text(encoding="utf-8")) or {}
    except (OSError, ValueError) as erro:
        logger.warning("Nao foi possivel ler o seed de dominios: %s", erro)
        return [], []

    itens = []
    for entrada in dados.get("seed") or ():
        if not isinstance(entrada, dict):
            continue
        dominio = normalizar_dominio(entrada.get("dominio") or "")
        if not dominio:
            continue
        tipo = (entrada.get("tipo") or "outro").strip().lower()
        status = (entrada.get("status") or "sugerido").strip().lower()
        uso_misto = bool(entrada.get("uso_misto"))
        if uso_misto and status == "aprovado":
            # Uso misto nunca e aprovado automaticamente pelo seed (card K2).
            status = "sugerido"
        itens.append(
            {
                "dominio": dominio,
                "tipo": tipo if tipo in TIPOS else "outro",
                "status": status if status in STATUS else "sugerido",
                "uso_misto": uso_misto,
                "foco": bool(entrada.get("foco")),
                "prioridade": int(entrada.get("prioridade") or 0),
                "observacao": (entrada.get("observacao") or "").strip()[:500],
            }
        )
    ignorados = [
        normalizar_dominio(item)
        for item in dados.get("ignorados") or ()
        if normalizar_dominio(item)
    ]
    return itens, ignorados


def dominios_ignorados() -> set[str]:
    """Dominios omitidos por escolha explicita (DOMINIOS_IGNORADOS).

    A lista antiga de plataformas e a do arquivo de seed nao omitem mais nada
    sozinhas: quem escolhe o que sai da busca e o operador.
    """
    return {
        normalizar_dominio(item)
        for item in _lista_env("DOMINIOS_IGNORADOS")
        if normalizar_dominio(item)
    }


def dominios_nunca_sugeridos() -> set[str]:
    """Plataformas comuns que aparecem, mas nao viram sugestao automatica."""
    _itens, do_arquivo = carregar_seed()
    todos = [*IGNORADOS_PADRAO, *do_arquivo]
    return {normalizar_dominio(item) for item in todos if normalizar_dominio(item)}


def garantir_seed() -> dict:
    """Aplica o seed no banco e limpa omissoes automaticas antigas.

    Versoes anteriores gravavam plataformas como YouTube e Instagram na lista
    de omitidos sem o operador escolher. Elas sao removidas uma vez; daqui em
    diante so a escolha do operador (ou DOMINIOS_IGNORADOS) omite um dominio.
    """
    from app import db

    itens, do_arquivo = carregar_seed()
    explicitos = {
        normalizar_dominio(item)
        for item in _lista_env("DOMINIOS_IGNORADOS")
        if normalizar_dominio(item)
    }
    relatorio = db.semear_dominios(itens, explicitos)
    legados = {
        normalizar_dominio(item)
        for item in (*IGNORADOS_PADRAO, *do_arquivo)
        if normalizar_dominio(item)
    }
    db.limpar_dominios_ignorados(legados - explicitos)
    return relatorio


def _contem(texto: str, nome: str) -> bool:
    nome = " ".join((nome or "").split()).lower()
    if len(nome) < 4 or not texto:
        return False
    return nome in texto.lower()


def sinais_do_dominio(
    candidatos, arrobas=(), variantes=(), nome_base: str = ""
) -> dict:
    """Nota e motivos de UM dominio a partir dos candidatos que o citaram.

    Funcao pura (sem banco e sem rede) para poder ser testada isoladamente.
    """
    nota = 0
    sinais = []

    nomes = {
        " ".join(str(nome).split()).lower()
        for nome in (*arrobas, *variantes, nome_base)
        if str(nome or "").strip()
    }
    nomes = {nome for nome in nomes if len(nome) >= 4}

    achado = ""
    for candidato in candidatos:
        texto = f"{candidato.get('titulo') or ''} {candidato.get('url') or ''}"
        for nome in sorted(nomes, key=len, reverse=True):
            if _contem(texto, nome):
                achado = nome
                break
        if achado:
            break
    if achado:
        nota += PESO_NOME
        sinais.append(f'nome da criadora "{achado}" no título ou na URL')

    termos = termos_vazamento()
    encontrados = []
    for candidato in candidatos:
        texto = f"{candidato.get('titulo') or ''} {candidato.get('trecho') or ''}"
        for termo in termos:
            if termo in texto.lower() and termo not in encontrados:
                encontrados.append(termo)
    if encontrados:
        nota += min(PESO_TERMOS_MAXIMO, PESO_TERMO * len(encontrados))
        sinais.append("termos de vazamento: " + ", ".join(encontrados[:5]))

    padroes = padroes_hospedagem()
    hospedagem = ""
    for candidato in candidatos:
        url = candidato.get("url") or ""
        try:
            caminho = pontuacao.normalizar_url(url).split("?")[0]
        except ValueError:
            caminho = url
        texto = f"{candidato.get('titulo') or ''} {candidato.get('trecho') or ''}"
        for padrao in padroes:
            if padrao.search(caminho) or padrao.search(texto):
                hospedagem = padrao.pattern
                break
        if hospedagem:
            break
    if hospedagem:
        nota += PESO_HOSPEDAGEM
        sinais.append(f"padrão de hospedagem de arquivos ({hospedagem})")

    return {"nota": nota, "sinais": sinais}


def contexto_aprovado() -> dict:
    """Dominios aprovados para pontuacao e hosts aprovados para as consultas.

    Nunca levanta excecao: sem banco (ou sem as tabelas) devolve contexto vazio
    e a pontuacao segue apenas com o que a criadora configurou.
    """
    from app import db

    try:
        aprovados = db.dominios_aprovados()
    except Exception:
        logger.debug("Sem lista de dominios aprovados; seguindo sem ela")
        return {"vazamento": (), "tipos": {}, "hosts": ()}
    return {
        "vazamento": tuple(item["dominio"] for item in aprovados),
        "tipos": {
            item["dominio"]: item["tipo"]
            for item in aprovados
            if item["tipo"] in TIPOS_HOSPEDAGEM
        },
        "hosts": tuple(aprovados),
    }


def hosts_para_consulta() -> list[dict]:
    """Hosts aprovados dos tipos de arquivos/índice para os modelos M2/M4.

    Os hosts já configurados em `hosts_busca.json` continuam valendo (eles
    trazem o termo de consulta e o padrão do ID do álbum); a lista do banco
    acrescenta os novos aprovados e remove os rejeitados.
    """
    from app import db

    aprovados = contexto_aprovado()["hosts"]
    aprovados_hosts = {
        item["dominio"]: item
        for item in aprovados
        if item["tipo"] in TIPOS_HOSPEDAGEM
    }
    try:
        rejeitados = {
            normalizar_dominio(item["dominio"])
            for item in db.listar_dominios_suspeitos("rejeitado")
        }
    except Exception:
        rejeitados = set()

    resultado = []
    vistos = set()

    def adicionar(host, tipo, termo, padroes):
        host = normalizar_dominio(host)
        if not host or host in vistos or host in rejeitados:
            return
        vistos.add(host)
        resultado.append(
            {"host": host, "tipo": tipo, "termo": termo, "padroes": tuple(padroes)}
        )

    for item in aprovados_hosts.values():
        conhecido = next(
            (h for h in hosts_busca.hosts() if h["host"] == item["dominio"]), {}
        )
        adicionar(
            item["dominio"],
            item["tipo"],
            conhecido.get("termo") or item["dominio"].split(".")[0],
            conhecido.get("padroes") or (),
        )
    for item in hosts_busca.hosts(hosts_busca.TIPOS_CONSULTA):
        adicionar(item["host"], item["tipo"], item["termo"], item["padroes"])
    return resultado


def _registrar_por_dominio(
    execucao_id: int,
    criadora_id: int,
    por_dominio: dict[str, list[dict]],
    *,
    arrobas=(),
    variantes=(),
    nome_base: str = "",
) -> list[dict]:
    """Registra cada dominio visto e devolve os que viraram sugestao."""
    from app import db

    conhecidos = {
        item["dominio"]: item["status"] for item in db.listar_dominios_suspeitos()
    }
    familias = {
        item["dominio"].split(".")[0]: item["dominio"]
        for item in db.dominios_aprovados()
    }
    nunca_sugerir = dominios_nunca_sugeridos()
    sugestoes = []
    for dominio, lista in sorted(por_dominio.items()):
        if conhecidos.get(dominio) in {"aprovado", "rejeitado"}:
            continue
        avaliacao = sinais_do_dominio(
            lista, arrobas=arrobas, variantes=variantes, nome_base=nome_base
        )
        # Toda aparicao conta, mesmo sem sinal forte ou mesmo que o operador
        # tenha omitido o dominio: e o que a tela de dominios mostra.
        db.registrar_execucao_dominio(
            dominio, execucao_id, criadora_id, len(lista), avaliacao["nota"]
        )
        contagens = db.contagens_do_dominio(dominio)
        maduro = (
            dominio not in nunca_sugerir
            and avaliacao["nota"] >= limiar()
            and (
                contagens["execucoes"] >= minimo_execucoes()
                or contagens["criadoras"] >= minimo_criadoras()
            )
        )

        observacao = ""
        familia = familias.get(dominio.split(".")[0])
        if maduro and familia and familia != dominio:
            observacao = f"possível mesma família de {familia}"

        exemplo = next(
            (
                candidato.get("url")
                for candidato in lista
                if candidato.get("url")
            ),
            "",
        )
        virou_sugestao = db.registrar_sugestao_dominio(
            dominio,
            avaliacao["nota"],
            avaliacao["sinais"],
            exemplo,
            contagens,
            observacao,
            status="sugerido" if maduro else "observado",
        )
        if virou_sugestao and conhecidos.get(dominio) != "sugerido":
            sugestoes.append(
                {
                    "dominio": dominio,
                    "nota": avaliacao["nota"],
                    "sinais": avaliacao["sinais"],
                    **contagens,
                }
            )
    return sugestoes


def registrar_dominios_resultados(
    execucao_id: int, itens, *, arrobas=(), variantes=(), nome_base: str = ""
) -> list[dict]:
    """Registra TODOS os dominios que vieram nos resultados da busca.

    Vale para resultado salvo, oficial, descartado ou omitido: a lista de
    dominios mostra tudo o que apareceu. O operador decide depois o que
    omitir das proximas buscas.
    """
    from app import db

    execucao = db.obter_busca_execucao(execucao_id)
    if not execucao:
        return []
    por_dominio: dict[str, list[dict]] = defaultdict(list)
    for item in itens or ():
        dados = dict(item)
        dominio = normalizar_dominio(
            dados.get("dominio") or pontuacao.dominio_de(dados.get("url") or "")
        )
        if dominio:
            por_dominio[dominio].append(dados)
    if not por_dominio:
        return []
    return _registrar_por_dominio(
        execucao_id,
        execucao["criadora_id"],
        por_dominio,
        arrobas=arrobas,
        variantes=variantes,
        nome_base=nome_base,
    )


def avaliar_dominios(
    execucao_id: int, *, arrobas=(), variantes=(), nome_base: str = ""
) -> list[dict]:
    """Registra os domínios dos candidatos salvos e sugere os maduros.

    Todo domínio entra na lista como `observado` (é o que a tela /dominios
    mostra). A sugestão exige sinais acima do limite E aparição em pelo menos
    2 execuções distintas (ou 2 criadoras distintas). Domínio já aprovado ou
    rejeitado não é tocado; nada é aprovado automaticamente.
    """
    from app import db

    execucao = db.obter_busca_execucao(execucao_id)
    if not execucao:
        return []
    candidatos = db.listar_candidatos_da_execucao(execucao_id)
    if not candidatos:
        return []
    por_dominio: dict[str, list[dict]] = defaultdict(list)
    for candidato in candidatos:
        dominio = normalizar_dominio(
            candidato.get("dominio") or pontuacao.dominio_de(candidato.get("url") or "")
        )
        if dominio:
            por_dominio[dominio].append(dict(candidato))
    return _registrar_por_dominio(
        execucao_id,
        execucao["criadora_id"],
        por_dominio,
        arrobas=arrobas,
        variantes=variantes,
        nome_base=nome_base,
    )


def reconstruir_dominios_vistos() -> int:
    """Completa a lista de domínios a partir das buscas já salvas.

    Sem isso a tela /dominios só mostraria domínios das execuções novas: quem
    já buscou antes da mudança continuaria com a página vazia. É idempotente
    (as contagens usam ON CONFLICT) e nunca altera aprovado ou rejeitado.
    Devolve quantos domínios ficaram visíveis.
    """
    from app import db

    try:
        linhas = db.listar_candidatos_para_dominios()
    except Exception:
        logger.exception("Falha ao ler candidatos para reconstruir dominios")
        return 0
    if not linhas:
        return 0

    conhecidos = {
        item["dominio"]: item["status"] for item in db.listar_dominios_suspeitos()
    }
    familias = {
        item["dominio"].split(".")[0]: item["dominio"]
        for item in db.dominios_aprovados()
    }

    agrupados: dict[tuple, dict] = {}
    for linha in linhas:
        dominio = normalizar_dominio(linha.get("dominio") or "")
        if not dominio:
            continue
        if conhecidos.get(dominio) in {"aprovado", "rejeitado"}:
            continue
        chave = (dominio, linha.get("execucao_id"), linha.get("criadora_id"))
        grupo = agrupados.setdefault(
            chave,
            {
                "nome": linha.get("nome_publico") or "",
                "arroba": linha.get("arroba") or "",
                "candidatos": [],
            },
        )
        grupo["candidatos"].append(
            {
                "url": linha.get("url") or "",
                "titulo": linha.get("titulo") or "",
                "trecho": linha.get("trecho") or "",
            }
        )

    por_dominio: dict[str, list[dict]] = defaultdict(list)
    for (dominio, execucao_id, criadora_id), grupo in agrupados.items():
        if not execucao_id:
            continue
        avaliacao = sinais_do_dominio(
            grupo["candidatos"],
            arrobas=(grupo["arroba"],),
            nome_base=grupo["nome"],
        )
        db.registrar_execucao_dominio(
            dominio,
            execucao_id,
            criadora_id,
            len(grupo["candidatos"]),
            avaliacao["nota"],
        )
        por_dominio[dominio].append(
            {"candidatos": grupo["candidatos"], "avaliacao": avaliacao}
        )

    total = 0
    for dominio, entradas in por_dominio.items():
        # A nota do dominio e a maior entre as execucoes; os sinais vem da
        # execucao que mais pontuou.
        melhor = max(entradas, key=lambda item: item["avaliacao"]["nota"])
        contagens = db.contagens_do_dominio(dominio)
        maduro = melhor["avaliacao"]["nota"] >= limiar() and (
            contagens["execucoes"] >= minimo_execucoes()
            or contagens["criadoras"] >= minimo_criadoras()
        )
        observacao = ""
        familia = familias.get(dominio.split(".")[0])
        if maduro and familia and familia != dominio:
            observacao = f"possível mesma família de {familia}"
        exemplo = next(
            (item["url"] for item in melhor["candidatos"] if item["url"]), ""
        )
        db.registrar_sugestao_dominio(
            dominio,
            melhor["avaliacao"]["nota"],
            melhor["avaliacao"]["sinais"],
            exemplo,
            contagens,
            observacao,
            status="sugerido" if maduro else "observado",
        )
        total += 1
    return total


def ajustar_feedback(url: str, confirmados: int, falsos: int) -> bool:
    """Desfaz (ou refaz) o feedback do dominio quando a revisao e revertida."""
    from app import db

    dominio = normalizar_dominio(pontuacao.dominio_de(url))
    if not dominio:
        return False
    return db.ajustar_feedback_dominio(dominio, confirmados, falsos)


def registrar_feedback(url: str, status: str) -> bool:
    """Conta confirmados/falsos do domínio quando a revisão decide um candidato.

    `leaked` confirma; `not_me` e `official` contam como falso positivo do
    domínio. O domínio aprovado com mais falsos que confirmados (após o limite
    de revisões) recebe `observacao = "revisar"`; nada é removido.
    """
    from app import db

    confirmado = {"leaked": True, "not_me": False, "official": False}.get(status)
    if confirmado is None:
        return False
    dominio = normalizar_dominio(pontuacao.dominio_de(url))
    if not dominio:
        return False
    return db.registrar_feedback_dominio(
        dominio, confirmado, limite=limite_revisoes()
    )

