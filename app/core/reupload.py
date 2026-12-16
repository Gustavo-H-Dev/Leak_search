"""Fase 5D: monitor de reupload e dominios reincidentes.

Depois que um link e marcado como removido, a vigilancia consulta de novo os
modelos que acharam o item (M1 e M2 do `consulta_log`) e compara apenas
metadados dos candidatos novos com os itens ja confirmados ou removidos da
mesma criadora.

Nada aqui abre a pagina do site, baixa midia ou compara imagem/hash. O sistema
nao envia pedido nenhum sozinho: um possivel reupload vira uma linha na fila de
revisao e quem decide e a criadora.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml

logger = logging.getLogger(__name__)

ARQUIVO_REGRAS = Path("app/core/reupload_regras.yaml")
FUSO = ZoneInfo("America/Sao_Paulo")

STATUS = {
    "novo": "Novo",
    "confirmado": "É reupload",
    "descartado": "Não é",
    "nao_sei": "Não sei",
}
STATUS_ABERTOS = ("novo", "nao_sei")
DECISOES = (
    ("confirmado", "É reupload", "primario"),
    ("descartado", "Não é", "secundario"),
    ("nao_sei", "Não sei", "fantasma"),
)
TRANSICOES = {
    "novo": {"confirmado", "descartado", "nao_sei"},
    "nao_sei": {"confirmado", "descartado"},
    "confirmado": set(),
    "descartado": set(),
}

LIMITE_VERIFICACOES = 10
TIMEOUT_VERIFICACAO = 4.0

AVISO_SEM_TRECHO = (
    "O aviso leva apenas dominio, titulo e a contagem de possiveis reuploads. "
    "Nenhum trecho, imagem ou endereco do site vai no e-mail."
)

_CACHE_REGRAS: dict[str, object] = {"chave": None, "regras": {}}

_PADRAO_ARQUIVOS = re.compile(
    r"\b(\d{1,7})\s*(?:files?|arquivos?|fotos?|photos?|imagens?|images?"
    r"|v[ií]deos?|videos?|items?|itens?|m[ií]dias?|clipes?)\b",
    re.IGNORECASE,
)
_PADRAO_TAMANHO = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(b|kb|mb|gb|tb)\b", re.IGNORECASE
)
_UNIDADES = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4}
_DOMINIO_NO_FIM = re.compile(r"\s*[-|–—:•·]\s*[a-z0-9.-]+\s*$")


# --- Configuracao ----------------------------------------------------------


def carregar_regras(caminho=None) -> dict:
    caminho = Path(caminho or ARQUIVO_REGRAS)
    try:
        marca = caminho.stat().st_mtime
    except OSError:
        logger.warning("Arquivo do reupload não encontrado: %s", caminho)
        return _regras_padrao()
    chave = (str(caminho), marca)
    if _CACHE_REGRAS.get("chave") == chave:
        return _CACHE_REGRAS["regras"]  # type: ignore[return-value]
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as falha:
        logger.warning("Não foi possível ler %s: %s", caminho, falha)
        return _regras_padrao()

    titulo = dados.get("titulo") or {}
    vigilancia = dados.get("vigilancia") or {}
    reincidencia = dados.get("reincidencia") or {}
    regras = {
        "titulo": {
            "minimo_caracteres": max(0, int(titulo.get("minimo_caracteres") or 12)),
            "alta": float(titulo.get("alta") or 0.80),
            "media": float(titulo.get("media") or 0.50),
            "baixa": float(titulo.get("baixa") or 0.30),
            "tolerancia_tamanho": max(
                0.0, float(titulo.get("tolerancia_tamanho") or 0.10)
            ),
        },
        "genericas": [
            normalizar_texto(str(item))
            for item in (dados.get("genericas") or [])
            if str(item).strip()
        ],
        "tipos_pagina": {
            str(tipo).strip().lower(): [
                str(padrao)
                for padrao in (padroes or [])
                if str(padrao).strip()
            ]
            for tipo, padroes in (dados.get("tipos_pagina") or {}).items()
        },
        "vigilancia": {
            "semanas": max(1, int(vigilancia.get("semanas") or 8)),
            "frequencia_dias": max(1, int(vigilancia.get("frequencia_dias") or 7)),
            "limite_consultas": max(1, int(vigilancia.get("limite_consultas") or 6)),
            "modelos": [
                str(item).strip().upper()
                for item in (vigilancia.get("modelos") or ["M1", "M2"])
                if str(item).strip()
            ],
        },
        "reincidencia": {
            "ocasioes": max(1, int(reincidencia.get("ocasioes") or 3)),
            "dias": max(1, int(reincidencia.get("dias") or 30)),
            "degrau": str(reincidencia.get("degrau") or "hospedagem_reenvio")
            .strip()
            .lower(),
        },
        "provedores_sem_cota": [
            str(item).strip().lower()
            for item in (dados.get("provedores_sem_cota") or [])
            if str(item).strip()
        ],
    }
    _CACHE_REGRAS["chave"] = chave
    _CACHE_REGRAS["regras"] = regras
    return regras


def _regras_padrao() -> dict:
    return {
        "titulo": {
            "minimo_caracteres": 12,
            "alta": 0.80,
            "media": 0.50,
            "baixa": 0.30,
            "tolerancia_tamanho": 0.10,
        },
        "genericas": [
            "videos",
            "fotos",
            "album",
            "solo",
            "leaked",
            "download",
        ],
        "tipos_pagina": {
            "album": [r"/a/[A-Za-z0-9_-]+", "/album/", "/albums/"],
            "pasta": [r"/folder/", r"/f/[A-Za-z0-9_-]+"],
            "arquivo": [r"\.(?:jpe?g|png|webp|mp4|mov|mkv|zip|rar|7z)$"],
        },
        "vigilancia": {
            "semanas": 8,
            "frequencia_dias": 7,
            "limite_consultas": 6,
            "modelos": ["M1", "M2"],
        },
        "reincidencia": {
            "ocasioes": 3,
            "dias": 30,
            "degrau": "hospedagem_reenvio",
        },
        "provedores_sem_cota": [],
    }


# --- Metadados -------------------------------------------------------------


def hoje() -> date:
    return datetime.now(timezone.utc).astimezone(FUSO).date()


def normalizar_texto(texto) -> str:
    """Minusculas, sem acentos e sem pontuacao."""
    sem_acento = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", str(texto or ""))
        if not unicodedata.combining(caractere)
    )
    limpo = re.sub(r"[^a-z0-9]+", " ", sem_acento.lower())
    return " ".join(limpo.split())


def normalizar_titulo(titulo, dominio="") -> str:
    """Titulo comparavel, sem o nome do site no final."""
    texto = " ".join(str(titulo or "").lower().split())
    dominio = (dominio or "").strip().lower().removeprefix("www.")
    if dominio:
        nome_site = dominio.split(".")[0]
        for alvo in (dominio, nome_site):
            if not alvo:
                continue
            texto = re.sub(
                rf"\s*[-|–—:•·]\s*{re.escape(alvo)}\s*$", "", texto
            )
            texto = re.sub(rf"\s+{re.escape(alvo)}\s*$", "", texto)
    else:
        texto = _DOMINIO_NO_FIM.sub("", texto)
    return normalizar_texto(texto)


def tokens_do_titulo(titulo_normalizado: str) -> list[str]:
    return [token for token in titulo_normalizado.split() if len(token) > 1]


def extrair_metadados(*textos) -> dict:
    """Numero de arquivos e tamanho a partir do titulo/trecho, quando houver."""
    n_arquivos = None
    tamanho = None
    for texto in textos:
        texto = str(texto or "")
        if not texto:
            continue
        if n_arquivos is None:
            achado = _PADRAO_ARQUIVOS.search(texto)
            if achado:
                try:
                    n_arquivos = int(achado.group(1))
                except ValueError:
                    n_arquivos = None
        if tamanho is None:
            achado = _PADRAO_TAMANHO.search(texto)
            if achado:
                try:
                    valor = float(achado.group(1).replace(",", "."))
                except ValueError:
                    valor = 0.0
                unidade = achado.group(2).lower()
                if valor > 0:
                    tamanho = int(valor * _UNIDADES.get(unidade, 1))
        if n_arquivos is not None and tamanho is not None:
            break
    return {"n_arquivos": n_arquivos, "tamanho_bytes": tamanho}


def tipo_pagina(url: str, regras: dict | None = None) -> str:
    regras = regras or carregar_regras()
    try:
        caminho = urlsplit(url or "").path.lower()
    except ValueError:
        caminho = ""
    for tipo, padroes in (regras.get("tipos_pagina") or {}).items():
        for padrao in padroes:
            try:
                if re.search(padrao, caminho, re.IGNORECASE):
                    return tipo
            except re.error:
                continue
    return "pagina"


def similaridade_titulo(primeiro: str, segundo: str) -> float:
    """Similaridade 0-1. difflib: sem dependencia nova e sem pg_trgm."""
    if not primeiro or not segundo:
        return 0.0
    return difflib.SequenceMatcher(None, primeiro, segundo).ratio()


def _tamanho_aproximado(primeiro, segundo, tolerancia: float) -> bool:
    if not primeiro or not segundo:
        return False
    maior = max(int(primeiro), int(segundo))
    if maior <= 0:
        return False
    return abs(int(primeiro) - int(segundo)) / maior <= tolerancia


def nomes_da_criadora(criadora_id: int) -> list[str]:
    """Nome-base, variantes do arroba e nome publico, normalizados."""
    from app import db
    from app.core import variantes_nome

    usuario = dict(db.obter_usuario_por_id(criadora_id) or {})
    nomes: list[str] = []
    for variante in db.listar_variantes_nome(criadora_id):
        if int(variante.get("ativo") or 0):
            nomes.append(variante.get("texto") or "")
    arrobas = [usuario.get("public_handle") or ""]
    for variante in variantes_nome.variantes_dos_arrobas(arrobas):
        nomes.append(variante)
    nome_publico = (usuario.get("public_name") or "").strip()
    if nome_publico:
        nomes.append(nome_publico)
        nomes.extend(
            parte for parte in nome_publico.split() if len(parte) >= 4
        )
    limpos = [normalizar_texto(item) for item in nomes]
    return [item for item in dict.fromkeys(limpos) if item]


def nome_no_titulo(titulo_normalizado: str, nomes) -> str:
    for nome in nomes or ():
        if nome and re.search(rf"(?<!\w){re.escape(nome)}(?!\w)", titulo_normalizado):
            return nome
    return ""


def montar_impressao(candidato, nomes=None, regras=None) -> dict:
    """Impressao digital apenas de metadados para um candidato."""
    regras = regras or carregar_regras()
    candidato = dict(candidato)
    titulo = candidato.get("title") or candidato.get("titulo") or ""
    trecho = candidato.get("snippet") or candidato.get("trecho") or ""
    url = candidato.get("url") or candidato.get("url_normalizada") or ""
    dominio = candidato.get("dominio") or ""
    normalizado = normalizar_titulo(titulo, dominio)
    metadados = extrair_metadados(titulo, trecho)
    return {
        "titulo_normalizado": normalizado,
        "tokens": tokens_do_titulo(normalizado),
        "tipo_pagina": tipo_pagina(url, regras),
        "n_arquivos": metadados["n_arquivos"],
        "tamanho_bytes": metadados["tamanho_bytes"],
        "dominio": dominio,
        "nome_base_casado": nome_no_titulo(normalizado, nomes or ()),
    }


def garantir_impressao(candidato, criadora_id=None, nomes=None, regras=None) -> dict:
    """Grava a impressao do candidato se ainda nao existir; devolve os dados."""
    from app import db

    candidato = dict(candidato)
    criadora_id = criadora_id or candidato.get("user_id") or candidato.get("criadora_id")
    impressao = db.obter_impressao_candidato(candidato["id"])
    if impressao:
        return impressao
    dados = montar_impressao(candidato, nomes, regras)
    db.salvar_impressao_candidato(criadora_id, candidato["id"], **dados)
    return {**dados, "candidato_id": candidato["id"], "criadora_id": criadora_id}


def situacao_da_url(url: str, timeout: float | None = None) -> str:
    """Confere se o link novo ainda responde, sem baixar mídia.

    - "no_ar": respondeu (2xx/3xx);
    - "barrada": o site está no ar, só recusa o nosso pedido (401/403/429...);
    - "sumiu": 404/410;
    - "erro": rede, tempo esgotado ou resposta inesperada.

    Só as duas primeiras provam que o conteúdo voltou a aparecer.
    """
    import httpx

    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return "erro"
    cabecalhos = {
        "User-Agent": "Mozilla/5.0 (compatible; LSMonitoramento/1.0)",
        "Accept": "text/html,*/*",
    }
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=timeout or TIMEOUT_VERIFICACAO,
            headers=cabecalhos,
        ) as cliente:
            resposta = cliente.head(url)
            if resposta.status_code in {405, 501}:
                # Alguns sites recusam HEAD; aí sim abrimos só o começo da página.
                with cliente.stream("GET", url) as resposta:
                    codigo = resposta.status_code
            else:
                codigo = resposta.status_code
    except Exception:
        return "erro"
    if 200 <= codigo < 400:
        return "no_ar"
    if codigo in {401, 403, 405, 429, 451, 503}:
        return "barrada"
    if codigo in {404, 410}:
        return "sumiu"
    return "erro"


def _link_no_ar(url: str, verificar=None) -> bool:
    if verificar is not None:
        return bool(verificar(url))
    return situacao_da_url(url) in {"no_ar", "barrada"}


def _chave_impressao(impressao: dict) -> str:
    """Agrupa o mesmo álbum pelo nome-base + contagem de arquivos + tamanho."""
    nome = (impressao.get("nome_base_casado") or "").strip()
    n_arquivos = impressao.get("n_arquivos")
    tamanho = impressao.get("tamanho_bytes")
    if not nome or not n_arquivos or not tamanho:
        return ""
    return f"nome:{nome}|n:{int(n_arquivos)}|t:{int(tamanho)}"


def garantir_impressoes(criadora_id, candidato_ids=None, execucao_id=None) -> int:
    """Gera as impressoes que faltam para uma execucao/lista de candidatos."""
    from app import db

    if candidato_ids:
        candidatos = [
            linha
            for linha in (
                db.obter_candidato(int(item), criadora_id) for item in candidato_ids
            )
            if linha
        ]
    else:
        candidatos = db.listar_candidatos_completos_da_execucao(execucao_id)
        candidatos = [
            linha
            for linha in candidatos
            if int(linha.get("user_id") or 0) == int(criadora_id)
        ]
    if not candidatos:
        return 0
    nomes = nomes_da_criadora(criadora_id)
    regras = carregar_regras()
    total = 0
    for candidato in candidatos:
        # Atualiza a impressao sempre: o titulo/trecho do candidato pode ter
        # mudado entre execucoes.
        dados = montar_impressao(candidato, nomes, regras)
        db.salvar_impressao_candidato(criadora_id, candidato["id"], **dados)
        total += 1
    return total


# --- Casamento -------------------------------------------------------------


def comparar(nova: dict, origem: dict, nomes, regras=None) -> dict | None:
    """Nivel, nota e motivos entre um candidato novo e um item confirmado."""
    regras = regras or carregar_regras()
    titulo_novo = nova.get("titulo_normalizado") or ""
    titulo_origem = origem.get("titulo_normalizado") or ""
    parametros = regras["titulo"]
    if len(titulo_novo) < parametros["minimo_caracteres"]:
        return None
    tokens = set(nova.get("tokens") or [])
    genericas = set(regras.get("genericas") or [])
    if not tokens or tokens <= genericas:
        return None
    nome = nome_no_titulo(titulo_novo, nomes)
    if not nome:
        return None

    simulacao = similaridade_titulo(titulo_novo, titulo_origem)
    mesma_contagem = (
        nova.get("n_arquivos") is not None
        and origem.get("n_arquivos") is not None
        and int(nova["n_arquivos"]) == int(origem["n_arquivos"])
    )
    mesmo_tamanho = _tamanho_aproximado(
        nova.get("tamanho_bytes"),
        origem.get("tamanho_bytes"),
        parametros["tolerancia_tamanho"],
    )
    mesmo_tipo = bool(
        nova.get("tipo_pagina")
        and nova.get("tipo_pagina") == origem.get("tipo_pagina")
    )
    outro_dominio = bool(
        nova.get("dominio")
        and origem.get("dominio")
        and nova["dominio"] != origem["dominio"]
    )
    mesmo_dominio_outro_id = bool(
        nova.get("dominio")
        and nova.get("dominio") == origem.get("dominio")
        and nova.get("candidato_id") != origem.get("candidato_id")
    )

    motivos = [f'nome "{nome}" aparece no título']
    nota = 15
    if simulacao >= parametros["alta"]:
        nota += 40
        motivos.append(f"título muito parecido ({simulacao:.0%})")
    elif simulacao >= parametros["media"]:
        nota += 22
        motivos.append(f"título parecido ({simulacao:.0%})")
    elif simulacao >= parametros["baixa"]:
        nota += 10
        motivos.append(f"título com alguma semelhança ({simulacao:.0%})")
    if mesma_contagem:
        nota += 25
        motivos.append(f"mesma contagem de arquivos ({nova['n_arquivos']})")
    if mesmo_tamanho:
        nota += 20
        motivos.append(
            "tamanho aproximado ({} e {})".format(
                _formatar_tamanho(nova.get("tamanho_bytes")),
                _formatar_tamanho(origem.get("tamanho_bytes")),
            )
        )
    if mesmo_tipo:
        nota += 5
        motivos.append(f"mesma família de página ({nova['tipo_pagina']})")
    if outro_dominio:
        nota += 10
        motivos.append(f"outro domínio ({origem.get('dominio')})")
    elif mesmo_dominio_outro_id:
        nota += 8
        motivos.append("mesmo domínio, outro ID/álbum")
    nota = min(100, nota)

    # O sinal mais forte de reupload e a combinacao contagem + tamanho. Um
    # titulo parecido sozinho nao passa de media; sem os dois, fica baixa.
    if mesma_contagem and mesmo_tamanho:
        nivel = "alta" if simulacao >= parametros["media"] else "media"
    elif simulacao >= parametros["alta"]:
        nivel = "media"
    elif (mesma_contagem or mesmo_tamanho) and simulacao >= parametros["baixa"]:
        nivel = "media"
    elif simulacao >= parametros["baixa"] or mesma_contagem:
        nivel = "baixa"
    else:
        return None
    return {"nivel": nivel, "nota": nota, "motivos": motivos}


def _formatar_tamanho(valor) -> str:
    if not valor:
        return "—"
    valor = float(valor)
    for unidade, fator in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if valor >= fator:
            return f"{valor / fator:.1f} {unidade}"
    return f"{int(valor)} B"


def detectar_reuploads(execucao_id=None, candidato_ids=None, verificar=None) -> int:
    """Compara candidatos novos com itens removidos da criadora.

    Só entra na comparação o que ela confirmou **e** já foi removido: sem isso
    o alerta seria "parecido com algo que talvez seja seu". Além dos metadados,
    confere se o link novo responde (`verificar` permite trocar a checagem nos
    testes) — link que sumiu não é reupload.

    Chamado ao fim de cada execucao de busca. Cria no maximo um alerta por
    álbum (chave_grupo ou nome-base + arquivos + tamanho) e nunca compara
    criadoras diferentes.
    """
    from app import db

    if candidato_ids:
        candidatos = [
            linha
            for linha in (
                db.obter_candidato_por_id(int(item)) for item in candidato_ids
            )
            if linha
        ]
    else:
        candidatos = db.listar_candidatos_novos_da_execucao(execucao_id)
    if not candidatos:
        return 0

    regras = carregar_regras()
    criados = 0
    verificacoes = 0
    por_criadora: dict[int, list] = {}
    for candidato in candidatos:
        por_criadora.setdefault(int(candidato["user_id"]), []).append(candidato)

    for criadora_id, linhas in por_criadora.items():
        nomes = nomes_da_criadora(criadora_id)
        origens = []
        for origem in db.listar_candidatos_origem(criadora_id):
            impressao = garantir_impressao(origem, criadora_id, nomes, regras)
            origens.append({**impressao, **dict(origem)})
        if not origens:
            continue
        for candidato in linhas:
            nova = garantir_impressao(candidato, criadora_id, nomes, regras)
            nova = {**nova, **dict(candidato)}
            melhor = None
            melhor_nota = -1
            for origem in origens:
                if int(origem["candidato_id"]) == int(candidato["id"]):
                    continue
                resultado = comparar(nova, origem, nomes, regras)
                if not resultado:
                    continue
                if resultado["nota"] > melhor_nota:
                    melhor = {**resultado, "candidato_origem_id": origem["candidato_id"]}
                    melhor_nota = resultado["nota"]
            if not melhor:
                continue
            if verificacoes >= LIMITE_VERIFICACOES:
                continue
            verificacoes += 1
            if not _link_no_ar(candidato.get("url") or "", verificar):
                logger.info(
                    "Possível reupload ignorado: link sem resposta (%s)",
                    candidato.get("url"),
                )
                continue
            chave = (
                (candidato.get("chave_grupo") or "").strip()
                or _chave_impressao(nova)
                or f"url:{candidato['id']}"
            )
            if db.existe_alerta_reupload(criadora_id, chave):
                continue
            novo_id = db.criar_possivel_reupload(
                criadora_id,
                candidato["id"],
                melhor["candidato_origem_id"],
                melhor["nivel"],
                melhor["nota"],
                melhor["motivos"],
                chave,
                dominio=candidato.get("dominio") or "",
            )
            if novo_id:
                criados += 1
    if criados:
        try:
            from app.core import avisos

            for criadora_id in por_criadora:
                avisos.notificar_reuploads(criadora_id)
        except Exception:
            logger.exception("Falha ao avisar sobre possiveis reuploads")
    return criados


# --- Vigilancia ------------------------------------------------------------


def _data(valor) -> date | None:
    if isinstance(valor, datetime):
        return valor.astimezone(timezone.utc).date()
    if isinstance(valor, date):
        return valor
    texto = str(valor or "").strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        return None


def iniciar_vigilancia(criadora_id: int, acao_id: int, agora: date | None = None):
    """Abre a vigilancia de uma acao removida. Devolve a linha existente/criada."""
    from app import db

    existente = db.obter_vigilancia_da_acao(criadora_id, acao_id)
    if existente:
        return existente
    acao = db.obter_acao_remocao(criadora_id, acao_id)
    if acao is None or acao.get("status") != "removido":
        return None
    regras = carregar_regras()["vigilancia"]
    base = agora or hoje()
    termina = base + timedelta(days=7 * int(regras["semanas"]))
    proxima = base + timedelta(days=int(regras["frequencia_dias"]))
    db.criar_vigilancia(
        criadora_id,
        acao_id,
        acao.get("pedido_id"),
        acao.get("dominio") or "",
        acao.get("url") or "",
        base.isoformat(),
        termina.isoformat(),
        int(regras["frequencia_dias"]),
        proxima.isoformat(),
    )
    return db.obter_vigilancia_da_acao(criadora_id, acao_id)


def garantir_vigilancias() -> int:
    from app import db

    total = 0
    for acao in db.listar_acoes_removidas_sem_vigilancia():
        if iniciar_vigilancia(acao["criadora_id"], acao["id"]):
            total += 1
    return total


def provedor_sem_cota(provedor: str) -> str:
    from app.core import busca_provedores

    if not busca_provedores.configurado(provedor):
        return "chave do provedor não configurada"
    regras = carregar_regras()
    lista = {
        item.strip().lower()
        for item in os.getenv("REUPLOAD_PROVEDORES_SEM_COTA", "").split(",")
        if item.strip()
    } | set(regras.get("provedores_sem_cota") or [])
    if (provedor or "").strip().lower() in lista:
        return "provedor sem cota"
    return ""


def executar_vigilancia(vigilancia_id: int, agora: date | None = None, buscar=None) -> dict:
    """Executa as consultas de origem de uma vigilancia, respeitando cotas."""
    from app import db
    from app.core import busca_provedores, limite_taxa, pontuacao

    vigilancia = db.obter_vigilancia(vigilancia_id)
    if vigilancia is None:
        return {"executada": False, "motivo": "vigilância inexistente"}
    base = agora or hoje()
    if vigilancia["status"] != "ativa":
        return {"executada": False, "motivo": "vigilância encerrada"}
    if _data(vigilancia.get("termina_em")) and base > _data(vigilancia["termina_em"]):
        db.encerrar_vigilancia(vigilancia_id)
        return {"executada": False, "motivo": "vigilância encerrada"}
    if _data(vigilancia.get("proxima_em")) and base < _data(vigilancia["proxima_em"]):
        return {"executada": False, "motivo": "ainda não é hora"}

    regras = carregar_regras()["vigilancia"]
    consultas = db.consultas_origem_vigilancia(
        vigilancia["criadora_id"],
        vigilancia.get("url") or "",
        regras.get("modelos") or ("M1", "M2"),
    )
    consultas = consultas[: int(regras["limite_consultas"])]
    if buscar is None:
        buscar = busca_provedores.buscar

    executadas = puladas = erros = 0
    candidatos = []
    for item in consultas:
        provedor = (item.get("provedor") or "").strip().lower()
        motivo = provedor_sem_cota(provedor)
        if motivo:
            puladas += 1
            db.registrar_vigilancia_consulta(
                vigilancia_id,
                provedor,
                item.get("modelo") or "",
                item.get("consulta_exata") or "",
                "pulada",
                0,
                motivo,
            )
            continue
        if provedor == "tinyfish":
            limite_taxa.aguardar_tinyfish()
        try:
            achados = buscar(provedor, item.get("consulta_exata") or "")
        except Exception as falha:
            erros += 1
            logger.warning(
                "Consulta da vigilância falhou (%s): %s", provedor, falha
            )
            db.registrar_vigilancia_consulta(
                vigilancia_id,
                provedor,
                item.get("modelo") or "",
                item.get("consulta_exata") or "",
                "erro",
                0,
                str(falha)[:300],
            )
            continue
        executadas += 1
        db.registrar_vigilancia_consulta(
            vigilancia_id,
            provedor,
            item.get("modelo") or "",
            item.get("consulta_exata") or "",
            "executada",
            len(achados),
            "",
        )
        candidatos.extend(
            _candidatos_para_salvar(vigilancia["criadora_id"], achados)
        )

    ids = []
    if candidatos:
        conhecidas = db.urls_conhecidas(vigilancia["criadora_id"])
        novos = [
            item["url_normalizada"]
            for item in candidatos
            if item["url_normalizada"] not in conhecidas
        ]
        db.salvar_candidatos_busca(vigilancia["criadora_id"], None, candidatos)
        ids = db.ids_candidatos_por_urls(vigilancia["criadora_id"], novos)
        if ids:
            garantir_impressoes(vigilancia["criadora_id"], candidato_ids=ids)
            detectar_reuploads(candidato_ids=ids)

    proxima = base + timedelta(days=int(vigilancia["frequencia_dias"]))
    termina = _data(vigilancia.get("termina_em"))
    if termina and proxima > termina:
        db.encerrar_vigilancia(vigilancia_id)
    else:
        db.agendar_vigilancia(vigilancia_id, proxima.isoformat())
    return {
        "executada": True,
        "consultas": executadas,
        "puladas": puladas,
        "erros": erros,
        "candidatos": len(ids),
    }


def _candidatos_para_salvar(criadora_id, achados) -> list[dict]:
    from app import db
    from app.core import pontuacao

    usuario = dict(db.obter_usuario_por_id(criadora_id) or {})
    arrobas = [usuario.get("public_handle") or ""]
    arrobas = [item.lstrip("@") for item in arrobas if item]
    itens = []
    for candidato in achados:
        aval = pontuacao.avaliar(
            candidato.url,
            candidato.titulo,
            candidato.trecho,
            arrobas=arrobas,
            nome=usuario.get("public_name") or "",
        )
        if aval["classificacao"] == "oficial":
            continue
        # Mesma regra do fluxo de busca: sem nome, @, variante ou imagem da
        # criadora o resultado nao entra na fila.
        if not aval.get("sinal_identidade"):
            continue
        itens.append(
            {
                "url_normalizada": candidato.url,
                "dominio": candidato.dominio,
                "titulo": candidato.titulo,
                "trecho": candidato.trecho,
                "miniatura_url": candidato.miniatura_url,
                "provedor": candidato.provedor,
                "origem": candidato.dominio,
                "nota": aval["nota"],
                "motivos": aval["motivos"],
                "classificacao": aval["classificacao"],
                "resposta_bruta": candidato.resposta_bruta,
                "chave_grupo": pontuacao.chave_grupo(candidato.url),
                "consulta_log_id": None,
                "posicao_busca": 0,
            }
        )
    return itens


def rotina_diaria(agora: date | None = None) -> dict:
    """Uma execucao por dia: abre vigilâncias vencidas e encerra as expiradas."""
    from app import db

    dia = (agora or hoje()).isoformat()
    if not db.reservar_rotina_diaria("reupload_rotina_dia", dia):
        return {"executada": False, "abertas": 0, "consultas": 0}
    abertas = garantir_vigilancias()
    executadas = 0
    for vigilancia in db.listar_vigilancias_ativas():
        termina = _data(vigilancia.get("termina_em"))
        if termina and (agora or hoje()) > termina:
            db.encerrar_vigilancia(vigilancia["id"])
            continue
        if _data(vigilancia.get("proxima_em")) and (agora or hoje()) < _data(
            vigilancia["proxima_em"]
        ):
            continue
        from app.core import fila_buscas

        if fila_buscas.configurada():
            if fila_buscas.enfileirar_vigilancia(vigilancia["id"]):
                executadas += 1
            continue
        resultado = executar_vigilancia(vigilancia["id"], agora)
        executadas += 1 if resultado.get("executada") else 0
    return {"executada": True, "abertas": abertas, "consultas": executadas}


# --- Revisao ---------------------------------------------------------------


def pode_decidir(status: str, decisao: str) -> bool:
    return (decisao or "") in TRANSICOES.get((status or "").strip(), set())


def revisar_reupload(
    criadora_id: int,
    reupload_id: int,
    decisao: str,
    autor_id: int,
    agora: date | None = None,
) -> dict:
    """Aplica a decisao da criadora. Só "É reupload" cria pedido e ação."""
    from app import db
    from app.core import escada

    if decisao not in {"confirmado", "descartado", "nao_sei"}:
        raise ValueError("Decisão inválida.")
    reupload = db.obter_possivel_reupload_detalhado(criadora_id, reupload_id)
    if reupload is None:
        raise LookupError("Possível reupload não encontrado.")
    if not pode_decidir(reupload["status"], decisao):
        raise ValueError("Este alerta já foi revisado.")
    if decisao != "confirmado":
        db.revisar_possivel_reupload(
            criadora_id, reupload_id, decisao, autor_id
        )
        return {"reupload": db.obter_possivel_reupload(criadora_id, reupload_id)}

    candidato = db.obter_candidato(reupload["candidato_novo_id"], criadora_id)
    if candidato is None:
        raise LookupError("Candidato do reupload não encontrado.")
    candidato = dict(candidato)
    if candidato["status"] in {"not_me", "official"}:
        raise ValueError("O candidato foi marcado como falso positivo.")

    db.atualizar_status_candidato(candidato["id"], criadora_id, "leaked")
    if not db.site_vazado_existe(criadora_id, candidato["url"]):
        db.adicionar_site_vazado(
            criadora_id,
            autor_id,
            candidato["url"],
            candidato["title"],
            candidato["source"],
            candidato["snippet"],
            candidato["thumbnail"],
            candidato["engine"],
            {"origem": "reupload", "possivel_reupload_id": reupload_id},
        )

    regras = carregar_regras()["reincidencia"]
    degrau = escada.degrau_por_chave(regras["degrau"])
    if degrau is None:
        degrau = next(
            (item for item in escada.carregar_regras()["degraus"] if item["dia"] >= 4),
            (escada.carregar_regras()["degraus"] or [None])[0],
        )
    if degrau is None:
        raise ValueError("Nenhum degrau configurado para a reincidência.")

    dominio = candidato.get("dominio") or ""
    contato = db.obter_contato_abuso(dominio)
    pedido_id = db.criar_pedido_remocao(
        criadora_id,
        dominio,
        "pt",
        "",
        contato["email"] if contato else "",
        contato["url_formulario"] if contato else "",
        "serpapi",
        [{"url": candidato["url"], "titulo": candidato["title"]}],
        notas="reincidência: possível reupload de item removido",
        degrau_inicial=degrau["chave"],
    )
    pedido = db.obter_pedido_remocao(criadora_id, pedido_id)
    cadeia = db.obter_cadeia_dominio(dominio)
    destino = escada.destino_do_degrau(degrau, pedido, cadeia, contato)
    acao_id = db.criar_acao_remocao(
        criadora_id,
        pedido_id,
        dominio,
        degrau["camada"],
        degrau["chave"],
        url=candidato["url"],
        destino=destino,
        canal=degrau["canal"],
        prazo_dias=degrau["prazo_dias"],
        contato_id=(contato or {}).get("id"),
        proximo_passo_em=(agora or hoje()).isoformat(),
        anotacoes="reincidência",
    )
    db.revisar_possivel_reupload(
        criadora_id, reupload_id, "confirmado", autor_id, acao_id=acao_id
    )
    reincidente = db.registrar_reupload_confirmado(
        criadora_id,
        dominio,
        (agora or hoje()).isoformat(),
        int(regras["ocasioes"]),
        int(regras["dias"]),
    )
    return {
        "reupload": db.obter_possivel_reupload(criadora_id, reupload_id),
        "pedido_id": pedido_id,
        "acao_id": acao_id,
        "reincidente": reincidente,
    }


# --- Metricas --------------------------------------------------------------


def metricas(criadora_id: int) -> dict:
    """Reaparecimento por dominio/hospedagem, dias e cota gasta por provedor."""
    from app import db

    acoes = db.listar_acoes_remocao(criadora_id)
    removidas_por_dominio: dict[str, int] = {}
    for acao in acoes:
        if acao.get("status") == "removido":
            dominio = acao.get("dominio") or ""
            removidas_por_dominio[dominio] = removidas_por_dominio.get(dominio, 0) + 1
    confirmados = db.listar_reuploads_confirmados(criadora_id)
    por_dominio: dict[str, dict] = {}
    dias = []
    for item in confirmados:
        # A taxa olha o dominio de origem (onde o item foi removido); o
        # dominio novo aparece no cartao da revisao.
        dominio = item.get("origem_dominio") or item.get("dominio") or ""
        registro = por_dominio.setdefault(
            dominio, {"dominio": dominio, "confirmados": 0, "dias": []}
        )
        registro["confirmados"] += 1
        origem = _data(item.get("removido_em") or item.get("origem_removido_em"))
        quando = _data(item.get("criado_em"))
        if origem and quando and quando >= origem:
            diferenca = (quando - origem).days
            registro["dias"].append(diferenca)
            dias.append(diferenca)
    dominios = []
    hospedagens: dict[str, dict] = {}
    for dominio, total_removidas in removidas_por_dominio.items():
        registro = por_dominio.get(dominio, {})
        confirmados_dominio = int(registro.get("confirmados") or 0)
        linha = {
            "dominio": dominio,
            "removidos": total_removidas,
            "confirmados": confirmados_dominio,
            "taxa": (
                confirmados_dominio / total_removidas if total_removidas else 0.0
            ),
            "dias_medio": _media(registro.get("dias") or []),
        }
        dominios.append(linha)
        cadeia = db.obter_cadeia_dominio(dominio) or {}
        host = (cadeia.get("host_nome") or "").strip() or "desconhecida"
        grupo = hospedagens.setdefault(
            host, {"hospedagem": host, "removidos": 0, "confirmados": 0, "dias": []}
        )
        grupo["removidos"] += total_removidas
        grupo["confirmados"] += confirmados_dominio
        grupo["dias"].extend(registro.get("dias") or [])
    for dominio in por_dominio:
        if dominio in removidas_por_dominio:
            continue
        registro = por_dominio[dominio]
        dominios.append(
            {
                "dominio": dominio,
                "removidos": 0,
                "confirmados": int(registro.get("confirmados") or 0),
                "taxa": 0.0,
                "dias_medio": _media(registro.get("dias") or []),
            }
        )
        cadeia = db.obter_cadeia_dominio(dominio) or {}
        host = (cadeia.get("host_nome") or "").strip() or "desconhecida"
        grupo = hospedagens.setdefault(
            host, {"hospedagem": host, "removidos": 0, "confirmados": 0, "dias": []}
        )
        grupo["confirmados"] += int(registro.get("confirmados") or 0)
        grupo["dias"].extend(registro.get("dias") or [])
    lista_hospedagens = [
        {
            **item,
            "taxa": (
                item["confirmados"] / item["removidos"] if item["removidos"] else 0.0
            ),
            "dias_medio": _media(item["dias"]),
        }
        for item in hospedagens.values()
    ]
    return {
        "confirmados": len(confirmados),
        "dias_medio": _media(dias),
        "dominios": sorted(dominios, key=lambda item: (-item["confirmados"], item["dominio"])),
        "hospedagens": sorted(
            lista_hospedagens, key=lambda item: (-item["confirmados"], item["hospedagem"])
        ),
        "cota": db.contar_consultas_vigilancia(criadora_id),
    }


def _media(valores) -> float | None:
    valores = [valor for valor in valores if valor is not None]
    return (sum(valores) / len(valores)) if valores else None


def decodificar_lista(valor) -> list:
    if isinstance(valor, list):
        return valor
    try:
        dados = json.loads(valor or "[]")
    except (TypeError, ValueError):
        return []
    return dados if isinstance(dados, list) else []


def resumo_alerta(reupload: dict) -> dict:
    """Campos prontos para o cartao da tela de revisao."""
    item = dict(reupload)
    item["motivos"] = decodificar_lista(item.get("motivos"))
    item["status_nome"] = STATUS.get(item.get("status"), item.get("status") or "")
    return item
