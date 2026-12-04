"""Cliente TinyFish (TinySearch) para busca web por texto."""

import os
import time

import httpx

from app.core import limite_taxa

API_URL = "https://api.search.tinyfish.ai"
USAGE_URL = f"{API_URL}/usage"
TIMEOUT = 30
LOCATION = "BR"
LANGUAGE = "pt"
TENTATIVAS = 3


class ErroTinyFish(Exception):
    pass


class TinyFishNaoConfigurada(ErroTinyFish):
    pass


class TinyFishSemCreditos(ErroTinyFish):
    pass


class TinyFishLimiteDiario(ErroTinyFish):
    """O teto diario do app foi atingido antes de chamar a API."""


def _mensagem_limite_diario(limite: int) -> str:
    return (
        f"O limite diário de {limite:,} buscas do TinyFish foi atingido; "
        "o contador reseta à meia-noite."
    ).replace(",", ".")


def _limite_por_minuto() -> int:
    return limite_taxa.limite_por_minuto()


def _chave() -> str:
    chave = os.getenv("TINYFISH_API_KEY", "").strip()
    if not chave:
        raise TinyFishNaoConfigurada(
            "Configure a variável TINYFISH_API_KEY no ambiente do servidor."
        )
    return chave


def _aguardar_janela() -> None:
    """Espera a vaga no limite global (Redis) ou na janela local."""
    limite_taxa.aguardar_tinyfish()


def _mensagem_de_erro(resposta: httpx.Response) -> str:
    try:
        dados = resposta.json()
    except ValueError:
        return f"TinyFish respondeu HTTP {resposta.status_code}."
    if isinstance(dados, dict):
        detalhe = dados.get("error") or dados.get("message") or dados.get("detail")
        codigo = dados.get("code")
        if detalhe or codigo:
            return f"TinyFish: {detalhe or codigo}."
    return f"TinyFish respondeu HTTP {resposta.status_code}."


def _inteiro(valor, padrao: int = 0) -> int:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return padrao


def obter_uso(limite: int = 50, desde: str = "") -> dict:
    """Le os registros de busca da conta (GET /usage); nao consome buscas."""
    chave = _chave()
    parametros = {"limit": max(1, min(_inteiro(limite, 50), 1000)), "page": 1}
    if desde:
        parametros["start_after"] = desde
    try:
        resposta = httpx.get(
            USAGE_URL,
            params=parametros,
            headers={"X-API-Key": chave},
            timeout=TIMEOUT,
        )
    except httpx.RequestError as erro:
        raise ErroTinyFish("Nao foi possivel consultar o uso do TinyFish.") from erro

    if resposta.status_code >= 400:
        raise ErroTinyFish(_mensagem_de_erro(resposta))

    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ErroTinyFish("O TinyFish retornou uma resposta invalida.") from erro
    if not isinstance(dados, dict):
        raise ErroTinyFish("O TinyFish retornou uma resposta invalida.")

    registros = []
    itens = dados.get("items")
    for item in itens if isinstance(itens, list) else []:
        if not isinstance(item, dict):
            continue
        codigo = item.get("status_code")
        registros.append(
            {
                "consulta": str(item.get("query") or ""),
                "codigo": codigo if isinstance(codigo, int) else None,
                "resultados": _inteiro(item.get("result_count")),
                "criado_em": str(item.get("created_at") or ""),
            }
        )

    return {
        "total": _inteiro(dados.get("total")),
        "pagina": _inteiro(dados.get("page"), 1),
        "paginas": _inteiro(dados.get("total_pages"), 1),
        "limite_pagina": _inteiro(dados.get("limit"), limite),
        "registros": registros,
        "concluidas": sum(1 for item in registros if item["codigo"] == 200),
        "falhas": sum(
            1 for item in registros if (item["codigo"] or 0) >= 400
        ),
    }


def pesquisar(query: str) -> dict:
    """Executa uma busca e devolve o JSON bruto da resposta."""
    chave = _chave()
    if not (query or "").strip():
        raise ErroTinyFish("A consulta do TinyFish está vazia.")

    ultima_falha = ""
    for tentativa in range(TENTATIVAS):
        limite_dia = limite_taxa.limite_por_dia()
        if limite_taxa.reservar_dia_tinyfish() > limite_dia:
            raise TinyFishLimiteDiario(_mensagem_limite_diario(limite_dia))
        _aguardar_janela()
        try:
            resposta = httpx.get(
                API_URL,
                params={
                    "query": query.strip(),
                    "location": LOCATION,
                    "language": LANGUAGE,
                },
                headers={"X-API-Key": chave},
                timeout=TIMEOUT,
            )
        except httpx.RequestError as erro:
            ultima_falha = "Não foi possível conectar ao TinyFish."
            if tentativa + 1 >= TENTATIVAS:
                raise ErroTinyFish(ultima_falha) from erro
            time.sleep(2**tentativa)
            continue

        if resposta.status_code == 429:
            espera = resposta.headers.get("retry-after", "")
            try:
                pausa = float(espera)
            except ValueError:
                pausa = 60.0 / _limite_por_minuto() * (tentativa + 2)
            ultima_falha = "TinyFish: limite de requisições atingido (HTTP 429)."
            if tentativa + 1 >= TENTATIVAS:
                raise ErroTinyFish(ultima_falha)
            time.sleep(max(1.0, pausa))
            continue

        if resposta.status_code == 402:
            raise TinyFishSemCreditos(
                "O TinyFish chegou ao limite gratuito do dia e a carteira está "
                "sem saldo. Adicione créditos em agent.tinyfish.ai/wallet ou "
                "aguarde a renovação diária, à meia-noite."
            )

        if resposta.status_code in {500, 503}:
            ultima_falha = _mensagem_de_erro(resposta)
            if tentativa + 1 >= TENTATIVAS:
                raise ErroTinyFish(ultima_falha)
            time.sleep(2**tentativa * 2)
            continue

        if resposta.status_code >= 400:
            raise ErroTinyFish(_mensagem_de_erro(resposta))

        try:
            dados = resposta.json()
        except ValueError as erro:
            raise ErroTinyFish("O TinyFish retornou uma resposta inválida.") from erro
        if not isinstance(dados, dict):
            raise ErroTinyFish("O TinyFish retornou uma resposta inválida.")
        return dados

    raise ErroTinyFish(ultima_falha or "O TinyFish não concluiu a busca.")
