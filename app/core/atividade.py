"""Sinais de atividade em links que nao caem (forum), card K3.

O coletor (K0) existe, mas a ligacao da leitura direta nesta rotina pertence ao
card do K3; por enquanto a coleta usa o plano B previsto no card: busca
direcionada (titulo + dominio) nos provedores ativos, lendo SO numeros e datas
que aparecem no titulo e no trecho.

Nunca guardamos texto de comentario, nome de autor, HTML bruto nem midia.
`None` (sem dados) e diferente de zero: forum que nao mostra o contador nao
vira "zero respostas".
"""

import logging
import re
from datetime import datetime, timezone

from app import db
from app.core import busca_provedores

logger = logging.getLogger(__name__)

NIVEIS = ("sem_dados", "estavel", "crescendo")
FONTES = ("coletor", "busca")

# Padroes de pedido de link (PT e EN). So contamos; o texto nao e guardado.
PADROES_PEDIDO = (
    "link",
    "mega",
    "download",
    "anyone have",
    "alguém tem",
    "alguem tem",
    "re-up",
    "reup",
    "dead link",
    "pm",
    "dm",
    "who has",
    "quem tem",
)

_NUMERO = r"(\d[\d.,]*)\s*"
_CONTADORES = {
    "respostas": (
        _NUMERO + r"(?:respostas?|replies|comments|comentários|comentarios)\b",
        _NUMERO + r"(?:posts?|mensagens)\b",
    ),
    "visualizacoes": (
        _NUMERO + r"(?:visualizações|visualizacoes|views|exibições|exibicoes)\b",
    ),
    "curtidas": (
        _NUMERO + r"(?:curtidas|likes|reações|reacoes|reactions)\b",
    ),
}
_DATA_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATA_BR = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_RELATIVO = re.compile(
    r"h[áa]\s+(\d+)\s+(minuto|hora|dia|semana|m[êe]s|mes|ano)s?", re.IGNORECASE
)
_RELATIVO_EN = re.compile(
    r"(\d+)\s+(minute|hour|day|week|month|year)s?\s+ago", re.IGNORECASE
)


def _env_int(nome: str, padrao: int) -> int:
    import os

    try:
        return int(os.getenv(nome, str(padrao)).strip())
    except (TypeError, ValueError):
        return padrao


def limite_crescimento() -> int:
    """Quantas respostas/curtidas novas ja contam como "crescendo"."""
    return max(1, _env_int("ATIVIDADE_LIMITE_CRESCIMENTO", 3))


def limite_pedidos() -> int:
    return max(1, _env_int("ATIVIDADE_LIMITE_PEDIDOS", 2))


def _numero_bruto(texto: str):
    valor = (texto or "").strip().replace(".", "").replace(",", ".")
    if not valor:
        return None
    multiplicador = 1
    baixo = valor.lower()
    if baixo.endswith("mil"):
        multiplicador = 1000
        valor = baixo[:-3].strip().replace(".", "").replace(",", ".")
    elif baixo.endswith("k"):
        multiplicador = 1000
        valor = baixo[:-1].strip()
    try:
        numero = float(valor)
    except ValueError:
        return None
    return int(round(numero * multiplicador))


def extrair_sinais(titulo: str = "", trecho: str = "") -> dict:
    """Numeros e datas presentes no texto; ausente vira None, nunca 0."""
    texto = f"{titulo or ''} {trecho or ''}".lower()
    sinais = {
        "respostas": None,
        "visualizacoes": None,
        "curtidas": None,
        "ultima_atividade": "",
        "posts_com_pedido": _contar_pedidos(texto),
    }
    for campo, padroes in _CONTADORES.items():
        for padrao in padroes:
            achado = re.search(padrao, texto)
            if achado:
                sinais[campo] = _numero_bruto(achado.group(1))
                break
    sinais["ultima_atividade"] = _extrair_data(texto)
    return sinais


def _contar_pedidos(texto: str) -> int:
    """Conta quantos padroes de pedido apareceram (nao quantas ocorrencias)."""
    total = 0
    for padrao in PADROES_PEDIDO:
        if re.search(rf"(?<!\w){re.escape(padrao)}(?!\w)", texto):
            total += 1
    return total


def _extrair_data(texto: str) -> str:
    iso = _DATA_ISO.search(texto)
    if iso:
        return f"{iso.group(1)}-{iso.group(2)}-{iso.group(3)}"
    br = _DATA_BR.search(texto)
    if br:
        return f"{br.group(3)}-{int(br.group(2)):02d}-{int(br.group(1)):02d}"
    relativo = _RELATIVO.search(texto) or _RELATIVO_EN.search(texto)
    if relativo:
        quantidade = int(relativo.group(1))
        unidade = relativo.group(2).lower()
        dias = {
            "minuto": 0,
            "hour": 0,
            "hora": 0,
            "day": 1,
            "dia": 1,
            "week": 7,
            "semana": 7,
            "month": 30,
            "mês": 30,
            "mes": 30,
            "year": 365,
            "ano": 365,
        }.get(unidade, 0)
        quando = datetime.now(timezone.utc)
        if dias:
            from datetime import timedelta

            quando = quando - timedelta(days=quantidade * dias)
        return quando.date().isoformat()
    return ""


def _delta(atual, anterior) -> int | None:
    if atual is None or anterior is None:
        return None
    return int(atual) - int(anterior)


def comparar(anterior: dict | None, atual: dict) -> dict:
    """`sem_dados`, `estavel` ou `crescendo` entre duas leituras."""
    anterior = anterior or {}
    campos = ("respostas", "visualizacoes", "curtidas")
    if all(atual.get(campo) is None for campo in campos) and not atual.get(
        "ultima_atividade"
    ):
        return {
            "nivel": "sem_dados",
            "motivos": ["a página não mostrou números nem data de atividade"],
            "posts_novos": None,
            "alertar": False,
        }
    deltas = {campo: _delta(atual.get(campo), anterior.get(campo)) for campo in campos}
    posts_novos = atual.get("posts_novos")
    if posts_novos is None:
        posts_novos = deltas.get("respostas")
    motivos = []
    cresceu = False
    for campo, variacao in deltas.items():
        if variacao and variacao > 0:
            motivos.append(f"{campo} +{variacao} desde a leitura anterior")
            if variacao >= limite_crescimento():
                cresceu = True
    pedidos = int(atual.get("posts_com_pedido") or 0)
    if pedidos >= limite_pedidos():
        cresceu = True
        motivos.append(f"{pedidos} pedido(s) de link no resultado")
    if posts_novos and posts_novos >= limite_crescimento():
        cresceu = True
        motivos.append(f"{posts_novos} post(s) novo(s)")
    if not motivos:
        motivos.append("sem aumento desde a leitura anterior")
    return {
        "nivel": "crescendo" if cresceu else "estavel",
        "motivos": motivos,
        "posts_novos": posts_novos,
        "alertar": bool(cresceu),
    }


def _consulta(link: dict) -> str:
    titulo = " ".join((link.get("titulo") or "").split())[:90]
    dominio = link.get("dominio") or ""
    return f'"{titulo}" {dominio}'.strip()


def coletar_por_busca(link: dict) -> dict:
    """Plano B: le numeros e datas do titulo/trecho de uma busca direcionada."""
    consulta = _consulta(link)
    erros = []
    for provedor in ("serpapi", "tinyfish"):
        if not busca_provedores.configurado(provedor):
            continue
        try:
            resultados = busca_provedores.buscar(provedor, consulta)
        except Exception as erro:
            erros.append(f"{provedor}: {erro}")
            continue
        alvo = link.get("url") or ""
        escolhido = next(
            (item for item in resultados if item.url == alvo),
            resultados[0] if resultados else None,
        )
        if escolhido is None:
            return {
                "estado": "sem_dados",
                "fonte": "busca",
                "provedor": provedor,
                "consulta": consulta,
                "sinais": {},
                "motivo": "a busca não devolveu este link",
            }
        sinais = extrair_sinais(escolhido.titulo, escolhido.trecho)
        if all(sinais.get(campo) is None for campo in ("respostas", "visualizacoes", "curtidas")) and not sinais.get("ultima_atividade"):
            return {
                "estado": "sem_dados",
                "fonte": "busca",
                "provedor": provedor,
                "consulta": consulta,
                "sinais": sinais,
                "motivo": "o resultado não mostra números nem data",
            }
        return {
            "estado": "ok",
            "fonte": "busca",
            "provedor": provedor,
            "consulta": consulta,
            "titulo": escolhido.titulo,
            "trecho": escolhido.trecho,
            "sinais": sinais,
        }
    return {
        "estado": "bloqueado",
        "fonte": "busca",
        "provedor": "",
        "consulta": consulta,
        "sinais": {},
        "motivo": "; ".join(erros) or "nenhum provedor de busca configurado",
    }


def _registrar(link: dict, leitura: dict) -> dict:
    sinais = leitura.get("sinais") or {}
    anterior = db.ultimo_sinal_atividade(link["candidato_id"])
    comparacao = comparar(anterior, sinais)
    db.salvar_sinal_atividade(
        link["candidato_id"],
        respostas=sinais.get("respostas"),
        visualizacoes=sinais.get("visualizacoes"),
        curtidas=sinais.get("curtidas"),
        ultima_atividade=sinais.get("ultima_atividade") or "",
        posts_novos=comparacao.get("posts_novos"),
        posts_com_pedido=sinais.get("posts_com_pedido"),
        fonte=leitura.get("fonte") or "busca",
        estado=leitura.get("estado") or "sem_dados",
        motivos=comparacao.get("motivos") or [],
    )
    db.atualizar_link_persistente(
        link["candidato_id"],
        {
            "nivel": comparacao["nivel"],
            "ultima_leitura": datetime.now(timezone.utc).isoformat(),
        },
    )
    if comparacao.get("alertar"):
        mensagem = (
            "O interesse está crescendo em um link que ainda está no ar "
            f"({link.get('dominio') or 'fórum'}): "
            + "; ".join(comparacao.get("motivos") or [])[:300]
        )
        try:
            db.notificar_operadores_da_criadora(
                int(link["criadora_id"]), "atividade", mensagem
            )
        except Exception:
            logger.exception("Falha ao avisar o operador sobre atividade")
    return {**leitura, **comparacao}


def rotina_diaria(limite: int = 20) -> dict:
    """Marca persistentes, le cada link vencido e compara com a leitura anterior."""
    try:
        marcados = db.marcar_persistentes_de_forum()
    except Exception:
        logger.exception("Falha ao marcar links persistentes")
        marcados = 0
    links = db.listar_links_persistentes_para_leitura(limite=limite)
    lidos = 0
    alertas = 0
    for link in links:
        leitura = coletar_por_busca(dict(link))
        try:
            resultado = _registrar(dict(link), leitura)
        except Exception:
            logger.exception("Falha ao registrar atividade do link %s", link["candidato_id"])
            continue
        lidos += 1
        if resultado.get("alertar"):
            alertas += 1
    return {
        "executada": True,
        "marcados": marcados,
        "lidos": lidos,
        "alertas": alertas,
    }
