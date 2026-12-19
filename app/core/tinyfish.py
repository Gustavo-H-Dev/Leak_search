"""Cliente TinyFish (TinySearch) para busca web por texto."""

import os
import time

import httpx

from app.core import limite_taxa

API_URL = "https://api.search.tinyfish.ai"
USAGE_URL = f"{API_URL}/usage"
FETCH_URL = "https://api.fetch.tinyfish.ai"
FETCH_MAX_URLS_POR_CHAMADA = 10
FETCH_PER_URL_TIMEOUT_MS = 45000
FETCH_TIMEOUT = 150
FETCH_ESPERA_429_MAXIMA = 10.0
TIMEOUT = 30
LOCATION = "BR"
LANGUAGE = "pt"
TENTATIVAS = 3
RESULTADOS_POR_PAGINA = 10
MAX_PAGINAS = 10
TOTAL_RESULTADOS_PADRAO = RESULTADOS_POR_PAGINA * MAX_PAGINAS


class ErroTinyFish(Exception):
    pass


class TinyFishLimiteTaxa(ErroTinyFish):
    """O TinyFish Fetch respondeu 429; `retry_after` diz quanto esperar."""

    def __init__(self, mensagem: str, retry_after: float = 0.0):
        super().__init__(mensagem)
        self.retry_after = float(retry_after or 0.0)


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


def configurada() -> bool:
    return bool(os.getenv("TINYFISH_API_KEY", "").strip())


def paginas_por_consulta() -> int:
    """Quantas paginas de 10 resultados cada consulta busca (1 a 10).

    Controlado por ``TINYFISH_PAGINAS_POR_CONSULTA``. O padrao 10 busca ate
    100 resultados por consulta; use 1 para voltar aos 10 resultados antigos.
    """
    bruto = os.getenv("TINYFISH_PAGINAS_POR_CONSULTA", "").strip()
    if not bruto:
        return MAX_PAGINAS
    try:
        paginas = int(bruto)
    except ValueError:
        return MAX_PAGINAS
    return max(1, min(MAX_PAGINAS, paginas))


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


def pesquisar(query: str, pagina: int = 0) -> dict:
    """Executa uma busca e devolve o JSON bruto da resposta."""
    chave = _chave()
    if not (query or "").strip():
        raise ErroTinyFish("A consulta do TinyFish está vazia.")

    parametros = {
        "query": query.strip(),
        "location": LOCATION,
        "language": LANGUAGE,
    }
    if pagina:
        parametros["page"] = max(0, min(MAX_PAGINAS, int(pagina)))

    ultima_falha = ""
    for tentativa in range(TENTATIVAS):
        limite_dia = limite_taxa.limite_por_dia()
        if limite_taxa.reservar_dia_tinyfish() > limite_dia:
            raise TinyFishLimiteDiario(_mensagem_limite_diario(limite_dia))
        _aguardar_janela()
        try:
            resposta = httpx.get(
                API_URL,
                params=parametros,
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


def _espera_do_429(resposta: httpx.Response) -> float:
    valor = (resposta.headers.get("retry-after") or "").strip()
    try:
        return max(0.0, float(valor))
    except ValueError:
        return max(1.0, 60.0 / limite_taxa.limite_fetch_por_minuto() * 2)


def _mensagem_limite_fetch(limite: int) -> str:
    return (
        f"O limite diário de {limite:,} URLs do TinyFish Fetch foi atingido; "
        "o contador reseta à meia-noite."
    ).replace(",", ".")


def _limpar_urls(urls) -> list[str]:
    vistas = set()
    limpas = []
    for url in urls or []:
        texto = str(url or "").strip()
        if not texto.startswith(("http://", "https://")) or texto in vistas:
            continue
        vistas.add(texto)
        limpas.append(texto)
    return limpas


def buscar_paginas(
    urls,
    *,
    timeout_ms: int | None = None,
    finalidade: str = "",
) -> dict:
    """Le paginas em lote pelo TinyFish Fetch (ate 10 URLs por chamada).

    O limite do Fetch conta URLs, nao chamadas: cada URL do lote passa pela
    fila do limite por minuto e pelo teto diario antes do pedido. Devolve
    `results` e `errors` com a URL em cada item (quem chama casa pela URL,
    nunca pela posicao) e quantas URLs foram consumidas.
    """
    chave = _chave()
    lista = _limpar_urls(urls)
    if not lista:
        return {"results": [], "errors": [], "urls_consultadas": 0}

    espera_timeout = FETCH_PER_URL_TIMEOUT_MS
    if timeout_ms:
        try:
            espera_timeout = max(1, min(110000, int(timeout_ms)))
        except (TypeError, ValueError):
            espera_timeout = FETCH_PER_URL_TIMEOUT_MS

    resultados: list[dict] = []
    erros: list[dict] = []
    consumidas = 0
    limite_dia = limite_taxa.limite_fetch_por_dia()
    for inicio in range(0, len(lista), FETCH_MAX_URLS_POR_CHAMADA):
        lote = lista[inicio : inicio + FETCH_MAX_URLS_POR_CHAMADA]
        if limite_taxa.reservar_dia_tinyfish_fetch(len(lote)) > limite_dia:
            raise TinyFishLimiteDiario(_mensagem_limite_fetch(limite_dia))
        limite_taxa.aguardar_tinyfish_fetch(len(lote))
        corpo = {
            "urls": lote,
            "format": "markdown",
            "links": True,
            "image_links": True,
            "per_url_timeout_ms": espera_timeout,
        }
        if (finalidade or "").strip():
            corpo["purpose"] = finalidade.strip()[:2000]

        ultima_falha = ""
        for tentativa in range(2):
            try:
                resposta = httpx.post(
                    FETCH_URL,
                    json=corpo,
                    headers={"X-API-Key": chave},
                    timeout=FETCH_TIMEOUT,
                )
            except httpx.RequestError as erro:
                ultima_falha = "Não foi possível conectar ao TinyFish Fetch."
                if tentativa == 1:
                    raise ErroTinyFish(ultima_falha) from erro
                time.sleep(1)
                continue

            if resposta.status_code == 429:
                pausa = _espera_do_429(resposta)
                mensagem = "TinyFish Fetch: limite de requisições atingido (HTTP 429)."
                if tentativa == 0 and pausa <= FETCH_ESPERA_429_MAXIMA:
                    time.sleep(max(1.0, pausa))
                    continue
                raise TinyFishLimiteTaxa(mensagem, retry_after=pausa)

            if resposta.status_code == 402:
                raise TinyFishSemCreditos(
                    "O TinyFish Fetch chegou ao limite gratuito do dia e a "
                    "carteira está sem saldo. Adicione créditos em "
                    "agent.tinyfish.ai/wallet ou aguarde a renovação diária."
                )

            if resposta.status_code in {500, 503}:
                ultima_falha = _mensagem_de_erro(resposta)
                if tentativa == 1:
                    raise ErroTinyFish(ultima_falha)
                time.sleep(1)
                continue

            if resposta.status_code >= 400:
                raise ErroTinyFish(_mensagem_de_erro(resposta))

            try:
                dados = resposta.json()
            except ValueError as erro:
                raise ErroTinyFish(
                    "O TinyFish Fetch retornou uma resposta inválida."
                ) from erro
            if not isinstance(dados, dict):
                raise ErroTinyFish(
                    "O TinyFish Fetch retornou uma resposta inválida."
                )
            consumidas += len(lote)
            resultados.extend(
                item for item in dados.get("results") or [] if isinstance(item, dict)
            )
            erros.extend(
                item for item in dados.get("errors") or [] if isinstance(item, dict)
            )
            break
        else:  # pragma: no cover - o laço sempre sai por break ou raise
            raise ErroTinyFish(ultima_falha or "O TinyFish Fetch não concluiu.")

    return {"results": resultados, "errors": erros, "urls_consultadas": consumidas}
