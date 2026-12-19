"""Interface unica dos provedores de busca por texto.

Um provedor de cada vez é o modo antigo (Automático ou escolhido). No modo
paralelo (card 07), a mesma consulta roda em todos os provedores configurados
ao mesmo tempo e os resultados são unidos por URL normalizada.
"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace

from app.core import pontuacao, serpapi, tinyfish

logger = logging.getLogger(__name__)

# Ordem estável: TinyFish primeiro, porque a cota dele é muito maior.
PROVEDORES_TEXTO = ("tinyfish", "serpapi")
PROVEDORES_NOMES = {
    "serpapi": "SerpAPI (Google)",
    "tinyfish": "TinyFish (web)",
}


@dataclass(frozen=True)
class Candidato:
    url: str
    dominio: str
    titulo: str
    trecho: str
    miniatura_url: str = ""
    provedor: str = ""
    provedores: tuple[str, ...] = ()
    resposta_bruta: dict = field(default_factory=dict)


def _candidato(provedor, url, titulo, trecho, miniatura, bruto):
    normalizada = pontuacao.normalizar_url(url)
    if not normalizada:
        return None
    return Candidato(
        url=normalizada,
        dominio=pontuacao.dominio_de(normalizada),
        titulo=(titulo or "Resultado")[:500],
        trecho=(trecho or "")[:4000],
        miniatura_url=miniatura or "",
        provedor=provedor,
        provedores=(provedor,),
        resposta_bruta=bruto,
    )


def buscar_serpapi(
    query: str, engine: str = "google", parametros: dict | None = None
) -> list[Candidato]:
    # A estratégia manda gl/hl/safe (e às vezes tbs) em ``parametros``; os
    # padrões daqui só valem para quem não informou nada, senão a SerpApi
    # recebe o mesmo argumento duas vezes.
    opcoes = {"gl": "br", "hl": "pt", "safe": "off", "num": "100"}
    opcoes.update(parametros or {})
    dados = serpapi.pesquisar(engine, q=query, **opcoes)
    candidatos = []
    for item in serpapi.normalizar_resultados(dados, engine):
        candidato = _candidato(
            "serpapi",
            item.get("link", ""),
            item.get("titulo", ""),
            item.get("resumo", ""),
            item.get("miniatura", ""),
            {"engine": engine, "query": query, "resultado": item},
        )
        if candidato:
            candidatos.append(candidato)
    return candidatos


def buscar_imagem(url_imagem: str) -> list[Candidato]:
    """Google Lens: onde a imagem de uma foto dela já apareceu.

    Só a SerpApi oferece isso; o TinyFish continua sendo busca por texto.
    """
    dados = serpapi.pesquisar(
        "google_lens", url=url_imagem, hl="pt", gl="br", safe="off"
    )
    candidatos = []
    for item in serpapi.normalizar_resultados(dados, "google_lens"):
        candidato = _candidato(
            "serpapi",
            item.get("link", ""),
            item.get("titulo", ""),
            item.get("resumo", ""),
            item.get("miniatura", ""),
            {"engine": "google_lens", "imagem": url_imagem, "resultado": item},
        )
        if candidato:
            candidatos.append(candidato)
    return candidatos


def buscar_tinyfish(query: str, progresso=None) -> list[Candidato]:
    candidatos = []
    vistos: set[str] = set()
    total_paginas = tinyfish.paginas_por_consulta()
    for pagina in range(total_paginas):
        try:
            dados = tinyfish.pesquisar(query, pagina=pagina)
        except Exception:
            if pagina == 0:
                raise
            logger.exception(
                "TinyFish falhou na pagina %s da consulta %r; usando o que ja veio",
                pagina,
                query,
            )
            break
        resultados = dados.get("results")
        if not isinstance(resultados, list):
            break
        antes = len(candidatos)
        for item in resultados:
            if not isinstance(item, dict):
                continue
            candidato = _candidato(
                "tinyfish",
                item.get("url", ""),
                item.get("title", ""),
                item.get("snippet", ""),
                "",
                {"query": query, "resultado": item},
            )
            if candidato and candidato.url not in vistos:
                vistos.add(candidato.url)
                candidatos.append(candidato)
        if progresso is not None:
            try:
                progresso(pagina + 1, total_paginas)
            except Exception:
                logger.exception("Falha ao informar o progresso da pagina")
        if len(resultados) < tinyfish.RESULTADOS_POR_PAGINA:
            break
        # Pagina inteira repetida: a API nao avancou ou nao ha mais nada novo.
        # Parar aqui evita gastar as chamadas restantes sem trazer resultado.
        if pagina + 1 < total_paginas and len(candidatos) == antes:
            logger.info(
                "TinyFish repetiu a pagina %s da consulta %r; parando",
                pagina + 1,
                query,
            )
            break
    return candidatos


def buscar(provedor: str, query: str, **opcoes) -> list[Candidato]:
    if provedor == "tinyfish":
        return buscar_tinyfish(query, progresso=opcoes.get("progresso"))
    if provedor == "serpapi":
        return buscar_serpapi(
            query, engine=opcoes.get("engine", "google"), parametros=opcoes.get("parametros")
        )
    raise ValueError(f"Provedor de busca desconhecido: {provedor}")


def _timeout_consulta() -> float:
    try:
        return max(5.0, float(os.getenv("BUSCA_PROVEDOR_TIMEOUT", "25")))
    except (TypeError, ValueError):
        return 25.0


def _limite_paralelo() -> int:
    try:
        return max(1, int(os.getenv("BUSCA_PROVEDOR_CONCORRENCIA", "4")))
    except (TypeError, ValueError):
        return 4


def buscar_paralelo(
    query: str,
    provedores,
    *,
    engine: str = "google",
    parametros: dict | None = None,
) -> tuple[list[Candidato], list[str]]:
    """Roda a mesma consulta em vários provedores e junta o resultado.

    Devolve (candidatos, erros). A falha de um provedor não interrompe os
    outros: o erro fica registrado e a busca segue com o que veio.
    """
    nomes = [nome for nome in dict.fromkeys(provedores or ()) if nome]
    if not nomes:
        return [], []
    if len(nomes) == 1:
        try:
            return buscar(
                nomes[0], query, engine=engine, parametros=parametros
            ), []
        except (serpapi.ErroSerpApi, tinyfish.ErroTinyFish) as erro:
            return [], [f"{nomes[0]}: {erro}"]
        except Exception as erro:  # rede, JSON inesperado, tempo esgotado
            logger.exception("Provedor %s falhou na consulta", nomes[0])
            return [], [f"{nomes[0]}: {erro}"]

    unicos: dict[str, Candidato] = {}
    erros: list[str] = []
    limite = min(_limite_paralelo(), len(nomes))
    # TinyFish pagina em varias chamadas; o tempo da consulta acompanha isso.
    paginas = tinyfish.paginas_por_consulta() if "tinyfish" in nomes else 1
    timeout_consulta = _timeout_consulta() * 2 * max(1, paginas)
    with ThreadPoolExecutor(max_workers=limite) as pool:
        futuros = {
            pool.submit(
                buscar, nome, query, engine=engine, parametros=parametros
            ): nome
            for nome in nomes
        }
        for futuro in as_completed(futuros, timeout=timeout_consulta):
            nome = futuros[futuro]
            try:
                resultados = futuro.result()
            except (serpapi.ErroSerpApi, tinyfish.ErroTinyFish) as erro:
                erros.append(f"{nome}: {erro}")
                continue
            except Exception as erro:
                logger.exception("Provedor %s falhou na consulta", nome)
                erros.append(f"{nome}: {erro}")
                continue
            for candidato in resultados:
                existente = unicos.get(candidato.url)
                if existente is None:
                    unicos[candidato.url] = candidato
                else:
                    unicos[candidato.url] = replace(
                        existente,
                        provedores=tuple(
                            dict.fromkeys(
                                (*existente.provedores, *candidato.provedores)
                            )
                        ),
                    )
    return list(unicos.values()), erros


def configurado(provedor: str) -> bool:
    import os

    variavel = {
        "serpapi": "SERPAPI_API_KEY",
        "tinyfish": "TINYFISH_API_KEY",
    }.get(provedor, "")
    return bool(variavel and os.getenv(variavel, "").strip())
