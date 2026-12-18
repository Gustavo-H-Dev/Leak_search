"""Ponto único de acesso HTTP a sites de terceiros (card K0).

Decisões do dono (2026-12): fóruns são lidos pelo TinyFish Fetch e as demais
checagens pelo próprio servidor do Render; o robots.txt é sempre respeitado; o
User-Agent é de navegador comum. O módulo inteiro é a única porta de saída HTTP
para sites de vazamento, fóruns e hospedagens.

O que este módulo garante:

- só http/https, com DNS resolvido e IPs privados/loopback/link-local/metadados
  de nuvem bloqueados em cada salto de redirecionamento (máximo de 3);
- timeout, teto de tamanho e apenas HTML/texto — nenhuma mídia é baixada;
- JavaScript nunca é executado no servidor;
- robots.txt é consultado antes de cada domínio (com cache de 1 h);
- uma requisição por domínio a cada N segundos, teto por execução, espera
  crescente em 429/403 e disjuntor após falhas seguidas;
- login, paywall e desafio anti-robô viram "bloqueada" — nada é contornado;
- sinal de conteúdo com menores interrompe tudo, não guarda nada e avisa o
  operador com orientação de denúncia;
- o HTML bruto nunca sai da memória: guardamos só título, texto extraído,
  IDs de posts e um hash; a auditoria (`coleta_log`) não tem conteúdo.

Limitação conhecida: a validação de DNS acontece antes da conexão e o httpx
resolve o nome de novo ao conectar. Um DNS que mude entre a validação e a
conexão (DNS rebinding) não é detectado por este módulo; o backend TinyFish
também recusa IPs privados do lado dele.
"""

import hashlib
import html as html_lib
import io
import ipaddress
import logging
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from app import db

logger = logging.getLogger(__name__)

TINYFISH_FETCH_URL = "https://api.fetch.tinyfish.ai"

# Decisão do dono: identificar-se como navegador comum. O comentário fica para
# que a escolha seja visível e reversível (basta trocar a constante).
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

MAX_TEXTO = 20000
MAX_REDIRECTS = 3
STATUS_REDIRECT = {301, 302, 303, 307, 308}
TIPOS_ACEITOS = {
    "text/html",
    "application/xhtml+xml",
    "text/plain",
}

ORIENTACAO_DENUNCIA = (
    "Orientação: não abra nem compartilhe o conteúdo. Denuncie ao canal "
    "oficial do país — no Brasil, SaferNet Brasil (www.safernet.org.br) — e, "
    "se houver risco imediato, à polícia. Confirme o canal atual antes de "
    "orientar a criadora."
)

TERMOS_MENORES_PADRAO = (
    "menor de idade",
    "menores de idade",
    "underage",
    "preteen",
    "lolicon",
    "pedofilia",
    "pedófilo",
    "pedofilo",
    "child porn",
)

_LOGIN = (
    "faça login",
    "faca login",
    "entre para continuar",
    "sign in to continue",
    "log in to view",
    "login required",
    "somente membros",
    "members only",
    "área restrita",
    "area restrita",
    "conteúdo para assinantes",
    "conteudo para assinantes",
    "assine para",
    "subscribe to continue",
)
_PAYWALL = (
    "paywall",
    "conteúdo exclusivo para assinantes",
    "conteudo exclusivo para assinantes",
    "premium content",
)
_CAPTCHA = (
    "captcha",
    "cf-challenge",
    "checking your browser",
    "verifique se você é humano",
    "verifique se voce e humano",
    "just a moment",
    "attention required",
)

_MAPA_ERRO_TINYFISH = {
    "bot_blocked": ("captcha", "O site pediu verificação anti-robô. Não contornamos."),
    "page_not_found": ("http_404", "A página não existe mais (HTTP 404/410)."),
    "target_unreachable": ("falha_rede", "Não foi possível conectar ao site."),
    "timeout": ("tempo", "O site demorou demais para responder."),
    "target_http_error": ("http_4xx", "O site respondeu com erro HTTP."),
    "proxy_error": ("falha_rede", "O serviço de leitura não conseguiu chegar ao site."),
}

_estado_dominio: dict[str, dict] = {}
_robots_cache: dict[str, tuple[float, bool, str]] = {}
_alertas_menores: dict[str, float] = {}
_alertas_barreira: dict[str, float] = {}
_trava = threading.Lock()
_contador_execucao = 0
_execucao_aberta = False
_TRANSPORTE = None  # injetável nos testes (httpx.MockTransport)


class ErroUrl(Exception):
    """URL recusada antes de qualquer conexão."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


class ErroBackend(Exception):
    """Falha ou recusa do backend de leitura."""

    def __init__(self, codigo: str, mensagem: str, status: int = 0):
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.status = status


@dataclass
class ResultadoPagina:
    url: str
    estado: str
    dominio: str = ""
    final_url: str = ""
    status: int = 0
    tipo_conteudo: str = ""
    bytes: int = 0
    titulo: str = ""
    texto: str = ""
    descricao: str = ""
    ids_posts: list[str] = field(default_factory=list)
    hash_conteudo: str = ""
    motivo: str = ""
    motivo_codigo: str = ""
    backend: str = ""
    duracao_ms: int = 0
    redirecionamentos: list[str] = field(default_factory=list)
    previa_imagem: str = ""
    # HTML bruto so em memoria, quando o chamador pede (previa do Telegram).
    # Nunca vai para o banco nem para `as_dict()`.
    html: str = field(default="", repr=False)

    def as_dict(self) -> dict:
        dados = dict(self.__dict__)
        dados.pop("html", None)
        return dados


@dataclass
class ResultadoImagem:
    """Imagem pública baixada só na memória (card V2)."""

    url: str
    estado: str
    dominio: str = ""
    final_url: str = ""
    status: int = 0
    tipo: str = ""
    bytes: int = 0
    largura: int = 0
    altura: int = 0
    conteudo: bytes = b""
    motivo: str = ""
    motivo_codigo: str = ""
    duracao_ms: int = 0

    def as_dict(self) -> dict:
        dados = dict(self.__dict__)
        dados.pop("conteudo", None)
        return dados


# --- Configuração -----------------------------------------------------------


def _flag(valor) -> bool:
    return str(valor or "").strip().lower() in {"1", "true", "sim", "s", "yes", "on"}


def _config(nome: str, env: str, padrao: str) -> str:
    try:
        valor = db.obter_configuracao(f"coletor_{nome}", "")
    except Exception:
        valor = ""
    if str(valor or "").strip():
        return str(valor).strip()
    return os.getenv(env, padrao).strip()


def _int_config(nome: str, env: str, padrao: int, minimo=0, maximo=10**9) -> int:
    try:
        valor = int(_config(nome, env, str(padrao)))
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def ativo() -> bool:
    return _flag(_config("ativo", "COLETOR_ATIVO", "0"))


def ativo_por_configuracao() -> bool:
    """Compatibilidade com o stub anterior."""
    return ativo()


def _backend_config() -> str:
    escolhido = _config("backend", "COLETOR_BACKEND", "auto").lower()
    return escolhido if escolhido in {"auto", "http", "tinyfish"} else "auto"


def _timeout() -> int:
    return _int_config("timeout", "COLETOR_TIMEOUT_SEGUNDOS", 10, 1, 60)


def _max_bytes() -> int:
    return _int_config("max_bytes", "COLETOR_MAX_BYTES", 2 * 1024 * 1024, 1024, 20 * 1024 * 1024)


def _intervalo() -> int:
    return _int_config("intervalo", "COLETOR_INTERVALO_SEGUNDOS", 5, 0, 3600)


def _max_por_execucao() -> int:
    return _int_config("max_por_execucao", "COLETOR_MAX_POR_EXECUCAO", 50, 1, 1000)


def _imagem_max_bytes() -> int:
    return _int_config(
        "imagem_max_bytes", "COLETOR_IMAGEM_MAX_BYTES", 1024 * 1024, 1024, 10 * 1024 * 1024
    )


def _imagem_max_pixels() -> int:
    return _int_config(
        "imagem_max_pixels",
        "COLETOR_IMAGEM_MAX_PIXELES",
        20_000_000,
        10_000,
        100_000_000,
    )


def _imagem_timeout() -> int:
    return _int_config("imagem_timeout", "COLETOR_IMAGEM_TIMEOUT_SEGUNDOS", 8, 1, 30)


def _falhas_disjuntor() -> int:
    return _int_config("falhas_disjuntor", "COLETOR_FALHAS_DISJUNTOR", 3, 1, 100)


def _pausa_disjuntor() -> int:
    return _int_config("pausa_disjuntor", "COLETOR_PAUSA_DISJUNTOR", 600, 30, 86400)


def _termos_menores() -> tuple[str, ...]:
    extra = _config("termos_menores", "COLETOR_TERMOS_MENORES", "")
    itens = [item.strip().lower() for item in extra.split(",") if item.strip()]
    return tuple(dict.fromkeys(TERMOS_MENORES_PADRAO + tuple(itens)))


def _normalizar_dominio_texto(valor: str) -> str:
    dominio = (valor or "").strip().lower()
    dominio = re.sub(r"^[a-z]+://", "", dominio)
    dominio = dominio.split("/")[0].split("?")[0].split("#")[0]
    dominio = dominio.split("@")[-1].split(":")[0]
    return dominio.removeprefix("www.").rstrip(".")


def dominios_nunca() -> list[str]:
    bruto = _config("dominios_nunca", "COLETOR_DOMINIOS_NUNCA", "")
    itens = [item for item in re.split(r"[\n;,]", bruto) if item.strip()]
    return list(dict.fromkeys(_normalizar_dominio_texto(item) for item in itens if _normalizar_dominio_texto(item)))


def configuracao() -> dict:
    return {
        "ativo": ativo(),
        "backend": _backend_config(),
        "dominios_nunca": "\n".join(dominios_nunca()),
        "max_por_execucao": _max_por_execucao(),
        "intervalo": _intervalo(),
        "timeout": _timeout(),
        "max_bytes": _max_bytes(),
        "imagem_max_bytes": _imagem_max_bytes(),
        "imagem_max_pixels": _imagem_max_pixels(),
        "user_agent": USER_AGENT,
        "robots": True,
        "tinyfish_configurado": bool(os.getenv("TINYFISH_API_KEY", "").strip()),
    }


def salvar_configuracao(
    *,
    ativo_ligado: bool,
    backend: str,
    dominios_nunca_texto: str,
    max_por_execucao: int,
    intervalo: int,
    ator: dict | None = None,
    ip: str = "",
) -> None:
    backend = (backend or "auto").strip().lower()
    if backend not in {"auto", "http", "tinyfish"}:
        raise ValueError("Backend inválido.")
    try:
        maximo = int(max_por_execucao)
        pausa = int(intervalo)
    except (TypeError, ValueError) as erro:
        raise ValueError("Limites precisam ser números.") from erro
    if not 1 <= maximo <= 1000:
        raise ValueError("O teto por execução deve ficar entre 1 e 1000.")
    if not 0 <= pausa <= 3600:
        raise ValueError("O intervalo deve ficar entre 0 e 3600 segundos.")
    lista = []
    for item in re.split(r"[\n;,]", dominios_nunca_texto or ""):
        dominio = _normalizar_dominio_texto(item)
        if dominio:
            lista.append(dominio)
    db.salvar_configuracao("coletor_ativo", "1" if ativo_ligado else "0")
    db.salvar_configuracao("coletor_backend", backend)
    db.salvar_configuracao("coletor_dominios_nunca", "\n".join(dict.fromkeys(lista)))
    db.salvar_configuracao("coletor_max_por_execucao", str(maximo))
    db.salvar_configuracao("coletor_intervalo", str(pausa))
    try:
        db.registrar_auditoria(
            "coletor_configurado",
            actor=ator,
            alvo_tipo="coletor",
            alvo_id="config",
            detalhe=f"ativo={'sim' if ativo_ligado else 'nao'} · backend={backend}",
            ip=ip,
        )
    except Exception:
        logger.warning("Nao foi possivel auditar a configuracao do coletor")


def iniciar_execucao() -> None:
    """Zera o contador do teto por execução (chamado pelo agendador)."""
    global _contador_execucao, _execucao_aberta
    with _trava:
        _contador_execucao = 0
        _execucao_aberta = True


def finalizar_execucao() -> None:
    global _execucao_aberta
    with _trava:
        _execucao_aberta = False


def _limpar_estado() -> None:
    """Só para testes: esquece limites, disjuntores, cache e contadores."""
    global _contador_execucao, _execucao_aberta, _TRANSPORTE
    with _trava:
        _estado_dominio.clear()
        _robots_cache.clear()
        _alertas_menores.clear()
        _alertas_barreira.clear()
        _contador_execucao = 0
        _execucao_aberta = False
        _TRANSPORTE = None


def disponivel() -> bool:
    """Verdadeiro só quando o operador ligou o coletor."""
    return ativo()


# --- Segurança de rede ------------------------------------------------------


def _ip_bloqueado(endereco) -> bool:
    ip = ipaddress.ip_address(endereco)
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return True
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    for rede in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "169.254.169.254/32",
        "192.0.0.0/24",
        "198.18.0.0/15",
    ):
        try:
            if ip in ipaddress.ip_network(rede):
                return True
        except ValueError:
            continue
    return False


def _resolver_ips(host: str, porta: int) -> list[str]:
    infos = socket.getaddrinfo(host, porta, type=socket.SOCK_STREAM)
    return [str(info[4][0]).split("%")[0] for info in infos]


def _validar_url(url: str) -> str:
    partes = urlsplit((url or "").strip())
    if partes.scheme not in {"http", "https"}:
        raise ErroUrl("url_invalida", "Só endereços http/https são aceitos.")
    if partes.username or partes.password:
        raise ErroUrl("url_invalida", "Endereço com usuário ou senha é recusado.")
    host = (partes.hostname or "").strip().lower()
    if not host:
        raise ErroUrl("url_invalida", "O endereço não tem domínio.")
    try:
        porta = partes.port or (443 if partes.scheme == "https" else 80)
    except ValueError as erro:
        raise ErroUrl("url_invalida", "Porta inválida no endereço.") from erro
    try:
        ips = _resolver_ips(host, porta)
    except socket.gaierror as erro:
        raise ErroUrl("dns", "Não foi possível resolver o domínio.") from erro
    if not ips:
        raise ErroUrl("dns", "O domínio não tem endereço.")
    for endereco in ips:
        try:
            if _ip_bloqueado(endereco):
                raise ErroUrl(
                    "ssrf",
                    "Endereço interno, privado ou de metadados de nuvem bloqueado.",
                )
        except ValueError as erro:
            raise ErroUrl("ssrf", "Endereço de rede inválido.") from erro
    return host


def _absolutizar(valor: str, base: str) -> str:
    valor = (valor or "").strip()
    if not valor:
        return base
    if "://" not in valor:
        return f"{urlsplit(base).scheme}://{valor.lstrip('/')}"
    return valor


def _limpar_url(url: str) -> str:
    partes = urlsplit(url.strip())
    host = (partes.hostname or "").lower()
    host = f"[{host}]" if ":" in host else host
    porta = f":{partes.port}" if partes.port else ""
    caminho = partes.path or "/"
    consulta = f"?{partes.query}" if partes.query else ""
    return f"{partes.scheme.lower()}://{host}{porta}{caminho}{consulta}"


# --- Backends ---------------------------------------------------------------


def _cabecalhos() -> dict:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    }


def _http_bruto(url: str, *, timeout: int, max_bytes: int) -> dict:
    """Uma requisição direta (backend do servidor), sem seguir redirecionamento."""
    try:
        with httpx.Client(
            follow_redirects=False,
            timeout=timeout,
            headers=_cabecalhos(),
            transport=_TRANSPORTE,
        ) as cliente:
            with cliente.stream("GET", url) as resposta:
                cabecalhos = {chave.lower(): valor for chave, valor in resposta.headers.items()}
                status = resposta.status_code
                if status in STATUS_REDIRECT or status >= 400:
                    return {
                        "status": status,
                        "headers": cabecalhos,
                        "corpo": b"",
                        "final_url": url,
                    }
                tipo = (cabecalhos.get("content-type") or "").split(";")[0].strip().lower()
                if tipo not in TIPOS_ACEITOS:
                    return {
                        "status": status,
                        "headers": cabecalhos,
                        "corpo": b"",
                        "final_url": url,
                        "tipo_recusado": tipo or "desconhecido",
                    }
                pedacos = []
                total = 0
                for pedaco in resposta.iter_bytes():
                    total += len(pedaco)
                    if total > max_bytes:
                        raise ErroBackend(
                            "tamanho",
                            f"A página passa do limite de {max_bytes} bytes.",
                        )
                    pedacos.append(pedaco)
                return {
                    "status": status,
                    "headers": cabecalhos,
                    "corpo": b"".join(pedacos),
                    "final_url": url,
                }
    except httpx.TimeoutException as erro:
        raise ErroBackend("tempo", "O site demorou demais para responder.") from erro
    except httpx.HTTPError as erro:
        raise ErroBackend("falha_rede", "Não foi possível conectar ao site.") from erro


def _cabecalhos_imagem() -> dict:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    }


def _tipo_imagem_bytes(conteudo: bytes) -> str:
    """Tipo pelo conteúdo real; Content-Type e extensão não valem."""
    if not conteudo:
        return ""
    if conteudo.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if conteudo.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(conteudo) >= 12 and conteudo.startswith(b"RIFF") and conteudo[8:12] == b"WEBP":
        return "webp"
    return ""


def _dimensoes_imagem(conteudo: bytes) -> tuple[int, int]:
    """Lê só o cabeçalho da imagem; pixels demais são recusados antes de abrir."""
    from PIL import Image

    with Image.open(io.BytesIO(conteudo)) as imagem:
        return imagem.size


def _imagem_bruta(url: str, *, timeout: int, max_bytes: int) -> dict:
    """Uma requisição de imagem, sem redirecionar e com teto de bytes."""
    try:
        with httpx.Client(
            follow_redirects=False,
            timeout=timeout,
            headers=_cabecalhos_imagem(),
            transport=_TRANSPORTE,
        ) as cliente:
            with cliente.stream("GET", url) as resposta:
                cabecalhos = {chave.lower(): valor for chave, valor in resposta.headers.items()}
                status = resposta.status_code
                if status in STATUS_REDIRECT or status >= 400:
                    return {
                        "status": status,
                        "headers": cabecalhos,
                        "corpo": b"",
                        "final_url": url,
                    }
                pedacos = []
                total = 0
                for pedaco in resposta.iter_bytes():
                    total += len(pedaco)
                    if total > max_bytes:
                        raise ErroBackend(
                            "tamanho",
                            f"A imagem passa do limite de {max_bytes} bytes.",
                        )
                    pedacos.append(pedaco)
                return {
                    "status": status,
                    "headers": cabecalhos,
                    "corpo": b"".join(pedacos),
                    "final_url": url,
                }
    except httpx.TimeoutException as erro:
        raise ErroBackend("tempo", "O site demorou demais para responder.") from erro
    except httpx.HTTPError as erro:
        raise ErroBackend("falha_rede", "Não foi possível conectar ao site.") from erro


def _tinyfish_bruto(url: str, *, timeout: int, max_bytes: int) -> dict:
    """Leitura pelo TinyFish Fetch (fóruns), que renderiza e esconde nosso IP."""
    chave = os.getenv("TINYFISH_API_KEY", "").strip()
    if not chave:
        raise ErroBackend(
            "sem_chave",
            "O backend TinyFish não está configurado (TINYFISH_API_KEY ausente).",
        )
    corpo = {
        "urls": [url],
        "format": "html",
        "links": False,
        "image_links": False,
        "ttl": 0,
        "per_url_timeout_ms": int(timeout * 1000),
        "purpose": (
            "Monitorar, a pedido da criadora e do operador, se uma página pública "
            "cita o material dela. Guardamos apenas texto e contagens."
        ),
    }
    try:
        resposta = httpx.post(
            TINYFISH_FETCH_URL,
            json=corpo,
            headers={"X-API-Key": chave},
            timeout=timeout + 5,
        )
    except httpx.TimeoutException as erro:
        raise ErroBackend("tempo", "O TinyFish demorou demais para responder.") from erro
    except httpx.HTTPError as erro:
        raise ErroBackend("falha_rede", "Não foi possível conectar ao TinyFish.") from erro

    if resposta.status_code == 429:
        raise ErroBackend("limite_site", "O TinyFish pediu para esperar (HTTP 429).")
    if resposta.status_code == 402:
        raise ErroBackend("sem_credito", "O TinyFish está sem créditos.")
    if resposta.status_code >= 400:
        raise ErroBackend(
            "falha_backend",
            f"O TinyFish respondeu HTTP {resposta.status_code}.",
            status=resposta.status_code,
        )
    try:
        dados = resposta.json()
    except ValueError as erro:
        raise ErroBackend("falha_backend", "O TinyFish devolveu uma resposta inválida.") from erro
    if not isinstance(dados, dict):
        raise ErroBackend("falha_backend", "O TinyFish devolveu uma resposta inválida.")

    resultados = dados.get("results") if isinstance(dados.get("results"), list) else []
    if not resultados:
        erros = dados.get("errors") if isinstance(dados.get("errors"), list) else []
        erro = erros[0] if erros and isinstance(erros[0], dict) else {}
        codigo_origem = str(erro.get("error") or "sem_resultado")
        codigo, mensagem = _MAPA_ERRO_TINYFISH.get(
            codigo_origem, ("falha_backend", f"O TinyFish não devolveu a página ({codigo_origem}).")
        )
        raise ErroBackend(codigo, mensagem, status=int(erro.get("status") or 0))

    item = resultados[0] if isinstance(resultados[0], dict) else {}
    texto = str(item.get("text") or "")
    if len(texto.encode("utf-8")) > max_bytes:
        raise ErroBackend("tamanho", f"A página passa do limite de {max_bytes} bytes.")
    final = _absolutizar(str(item.get("final_url") or item.get("url") or url), url)
    return {
        "status": 200,
        "headers": {"content-type": "text/html; charset=utf-8"},
        "corpo": texto.encode("utf-8"),
        "final_url": final,
        "titulo": str(item.get("title") or ""),
    }


_BACKENDS = {"http": _http_bruto, "tinyfish": _tinyfish_bruto}


def registrar_backend(nome: str, funcao) -> None:
    """Troca um backend (testes). A função recebe (url, timeout=, max_bytes=)."""
    _BACKENDS[nome] = funcao


def _backend_para(dominio: str) -> str:
    escolhido = _backend_config()
    if escolhido in {"http", "tinyfish"}:
        return escolhido
    tipo = ""
    try:
        item = db.obter_dominio_suspeito(dominio) or {}
        tipo = str(item.get("tipo") or "")
    except Exception:
        tipo = ""
    return "tinyfish" if tipo == "forum" else "http"


# --- Ritmo, robots e disjuntor ---------------------------------------------


def _agora() -> float:
    return time.time()


def _pode_agora(dominio: str) -> tuple[bool, str, int]:
    with _trava:
        estado = _estado_dominio.setdefault(dominio, {})
        agora = _agora()
        pausa = float(estado.get("pausa_ate") or 0)
        if pausa > agora:
            return (
                False,
                str(estado.get("pausa_motivo") or "disjuntor"),
                int(pausa - agora) + 1,
            )
        intervalo = _intervalo()
        ultima = float(estado.get("ultima") or 0)
        if intervalo and ultima and agora - ultima < intervalo:
            return False, "limite", int(intervalo - (agora - ultima)) + 1
        estado["ultima"] = agora
        return True, "", 0


def _marcar_falha(dominio: str) -> None:
    with _trava:
        estado = _estado_dominio.setdefault(dominio, {})
        estado["falhas"] = int(estado.get("falhas") or 0) + 1
        if estado["falhas"] >= _falhas_disjuntor():
            fator = estado["falhas"] - _falhas_disjuntor()
            pausa = min(86400, _pausa_disjuntor() * (2 ** min(fator, 6)))
            estado["pausa_ate"] = _agora() + pausa
            estado["pausa_motivo"] = "disjuntor"


def _marcar_sucesso(dominio: str) -> None:
    with _trava:
        estado = _estado_dominio.setdefault(dominio, {})
        estado["falhas"] = 0
        estado["pausa_ate"] = 0
        estado["pausa_motivo"] = ""


def _pausar(dominio: str, segundos: int) -> None:
    """Espera crescente em 429/403: dobra a cada falha, até 1 h."""
    with _trava:
        estado = _estado_dominio.setdefault(dominio, {})
        falhas = int(estado.get("falhas") or 0)
        espera = min(3600, segundos * (2 ** min(max(0, falhas - 1), 4)))
        estado["pausa_ate"] = max(
            float(estado.get("pausa_ate") or 0), _agora() + espera
        )
        estado["pausa_motivo"] = "site_recusou"


def _dominio_na_lista(dominio: str) -> bool:
    host = _normalizar_dominio_texto(dominio)
    for item in dominios_nunca():
        if host == item or host.endswith("." + item):
            return True
    return False


def _executar_backend(url: str, backend: str, timeout: int, max_bytes: int) -> tuple[dict, str, list[str]]:
    """Chama o backend seguindo no máximo 3 redirecionamentos, revalidando cada um."""
    atual = url
    redirecionamentos: list[str] = []
    for salto in range(MAX_REDIRECTS + 1):
        _validar_url(atual)
        bruto = _BACKENDS[backend](atual, timeout=timeout, max_bytes=max_bytes)
        final = str(bruto.get("final_url") or atual)
        if final != atual:
            try:
                _validar_url(final)
            except ErroUrl as erro:
                raise ErroUrl("redirecionamento_interno", erro.mensagem) from erro
            redirecionamentos.append(final)
            atual = final
        status = int(bruto.get("status") or 0)
        if status in STATUS_REDIRECT:
            if salto >= MAX_REDIRECTS:
                raise ErroBackend("redirecionamentos", "A página redireciona demais.")
            destino = urljoin(atual, str((bruto.get("headers") or {}).get("location") or ""))
            if not destino:
                raise ErroBackend("redirecionamentos", "Redirecionamento sem destino.")
            _validar_url(destino)
            atual = destino
            redirecionamentos.append(destino)
            continue
        return bruto, atual, redirecionamentos
    raise ErroBackend("redirecionamentos", "A página redireciona demais.")


def _robots_permite(url: str, backend: str, timeout: int, max_bytes: int) -> tuple[bool, str]:
    partes = urlsplit(url)
    chave = f"{partes.scheme}://{partes.netloc}"
    agora = _agora()
    with _trava:
        cache = _robots_cache.get(chave)
    if cache and cache[0] > agora:
        return cache[1], cache[2]

    robots_url = f"{chave}/robots.txt"
    permite, motivo = True, ""
    try:
        bruto, _, _ = _executar_backend(
            robots_url, backend, min(timeout, 5), min(max_bytes, 256 * 1024)
        )
        status = int(bruto.get("status") or 0)
        if status in {401, 403}:
            permite, motivo = False, "O robots.txt do site é restrito."
        elif status >= 500:
            permite, motivo = False, "O robots.txt do site está indisponível."
        elif status >= 400:
            permite = True
        else:
            texto = _decodificar(bruto.get("corpo") or b"", (bruto.get("headers") or {}).get("content-type", ""))
            from urllib.robotparser import RobotFileParser

            parser = RobotFileParser()
            parser.parse(texto.splitlines())
            permite = parser.can_fetch(USER_AGENT, url)
            if not permite:
                motivo = "O robots.txt do site não permite esta leitura."
    except ErroBackend as erro:
        permite, motivo = False, f"Não foi possível ler o robots.txt ({erro.mensagem})"
    except ErroUrl as erro:
        permite, motivo = False, f"robots.txt bloqueado por segurança ({erro.mensagem})"

    with _trava:
        _robots_cache[chave] = (agora + 3600, permite, motivo)
    return permite, motivo


# --- Extração (sem guardar HTML) -------------------------------------------


def _decodificar(corpo: bytes, content_type: str) -> str:
    achado = re.search(r"charset=([\w-]+)", content_type or "", re.IGNORECASE)
    charset = achado.group(1) if achado else "utf-8"
    try:
        return corpo.decode(charset, errors="replace")
    except LookupError:
        return corpo.decode("utf-8", errors="replace")


_PREVIA_IMAGEM_PADROES = (
    r"""<meta[^>]+property=["']og:image(?::secure_url)?["'][^>]+content=["']([^"']+)["']""",
    r"""<meta[^>]+content=["']([^"']+)["'][^>]+property=["']og:image(?::secure_url)?["']""",
    r"""<meta[^>]+name=["']twitter:image(?::src)?["'][^>]+content=["']([^"']+)["']""",
    r"""<meta[^>]+content=["']([^"']+)["'][^>]+name=["']twitter:image(?::src)?["']""",
    r"""<video[^>]+poster=["']([^"']+)["']""",
)


def _previa_imagem(bruto: str, base: str) -> str:
    """Endereço da imagem de prévia (og:image, twitter:image ou poster)."""
    for padrao in _PREVIA_IMAGEM_PADROES:
        achado = re.search(padrao, bruto or "", re.I)
        if achado:
            valor = html_lib.unescape(achado.group(1)).strip()
            if valor:
                return urljoin(base, valor)
    return ""


def _descricao(bruto: str) -> str:
    """Descrição da página (og:description ou meta description), sem tags."""
    for padrao in (
        r'<meta[^>]+(?:property|name)=["\']og:description["\'][^>]+content=["\']([^"\']*)',
        r'<meta[^>]+(?:property|name)=["\']description["\'][^>]+content=["\']([^"\']*)',
        r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']og:description["\']',
    ):
        achado = re.search(padrao, bruto or "", re.I)
        if achado:
            texto = re.sub(r"(?s)<[^>]+>", " ", html_lib.unescape(achado.group(1)))
            return re.sub(r"\s+", " ", texto).strip()[:500]
    return ""


def _titulo(bruto: str) -> str:
    """Título da página, sem tags."""
    achado = re.search(r"(?is)<title[^>]*>(.*?)</title\s*>", bruto)
    if not achado:
        return ""
    texto = re.sub(r"(?s)<[^>]+>", " ", achado.group(1))
    texto = html_lib.unescape(texto)
    return re.sub(r"\s+", " ", texto).strip()[:300]


def _texto_visivel(bruto: str) -> str:
    """Texto visivel da pagina, sem tags."""
    sem_scripts = re.sub(
        r"(?is)<(script|style|noscript|template|svg)[^>]*>.*?</\1\s*>", " ", bruto
    )
    sem_comentarios = re.sub(r"(?s)<!--.*?-->", " ", sem_scripts)
    com_quebras = re.sub(
        r"(?is)</?(p|div|br|li|tr|td|th|h[1-6]|section|article|header|footer|blockquote|pre)\b[^>]*>",
        "\n",
        sem_comentarios,
    )
    sem_tags = re.sub(r"(?s)<[^>]+>", " ", com_quebras)
    texto = html_lib.unescape(sem_tags)
    linhas = [re.sub(r"[ \t\r\f\v]+", " ", linha).strip() for linha in texto.splitlines()]
    return "\n".join(linha for linha in linhas if linha)[:MAX_TEXTO]


def _ids_de_posts(bruto: str, texto: str) -> list[str]:
    padroes = (
        r"href=\"[^\"]*?/(?:posts?|threads?|topic|t)/(\d{2,})",
        r"showthread\.php\?[^\"]*?\bt=(\d{2,})",
        r"viewtopic\.php\?[^\"]*?\bp=(\d{2,})",
        r"#post-(\d{2,})",
    )
    ids: list[str] = []
    for padrao in padroes:
        ids.extend(re.findall(padrao, bruto, flags=re.IGNORECASE))
    ids.extend(re.findall(r"#post-(\d{2,})", texto))
    return list(dict.fromkeys(ids))[:500]


def _tem_termo(haystack: str, termos) -> bool:
    for termo in termos:
        if termo and termo in haystack:
            return True
    return False


def contem_sinal_menores(texto: str) -> bool:
    """Sinal público de conteúdo envolvendo menores (mesmas regras do K0)."""
    return _tem_termo((texto or "").lower(), _termos_menores())


# --- Notificações -----------------------------------------------------------


def _avisar_operadores(mensagem: str) -> None:
    try:
        for operador in db.listar_operadores():
            db.criar_notificacao_operador(
                operador["id"], "coletor_seguranca", mensagem
            )
    except Exception:
        logger.warning("Nao foi possivel avisar os operadores do coletor")


def _alerta_barreira(dominio: str, motivo: str) -> None:
    agora = _agora()
    with _trava:
        anterior = _alertas_barreira.get(dominio, 0)
        if agora - anterior < 3600:
            return
        _alertas_barreira[dominio] = agora
    _avisar_operadores(
        f"A leitura de {dominio} foi bloqueada ({motivo}). Nada foi contornado; "
        "a página ficou registrada como bloqueada para o operador decidir."
    )


def _alerta_menores(dominio: str) -> None:
    agora = _agora()
    with _trava:
        anterior = _alertas_menores.get(dominio, 0)
        if agora - anterior < 3600:
            return
        _alertas_menores[dominio] = agora
    _avisar_operadores(
        f"A leitura de {dominio} foi interrompida por possível conteúdo envolvendo "
        f"menores. Nada dessa página foi guardado. {ORIENTACAO_DENUNCIA}"
    )


# --- Registro e resultado ---------------------------------------------------


def _fechar(
    resultado: ResultadoPagina,
    *,
    dominio: str,
    backend: str,
    gatilho: str,
    inicio: float,
    url_log: str | None = None,
) -> ResultadoPagina:
    resultado.duracao_ms = int((time.perf_counter() - inicio) * 1000)
    try:
        db.registrar_coleta(
            url=resultado.url if url_log is None else url_log,
            dominio=dominio,
            backend=backend,
            status_http=resultado.status,
            tamanho=resultado.bytes,
            duracao_ms=resultado.duracao_ms,
            motivo_bloqueio=resultado.motivo,
            estado=resultado.estado,
            gatilho=gatilho,
            hash_conteudo=resultado.hash_conteudo,
            motivo_codigo=resultado.motivo_codigo,
        )
    except Exception:
        logger.warning("Nao foi possivel registrar a coleta", exc_info=True)
    return resultado


# --- API principal ----------------------------------------------------------


def buscar_pagina(
    url: str,
    *,
    backend: str | None = None,
    gatilho: str = "manual",
    respeitar_intervalo: bool = True,
    incluir_html: bool = False,
    exigir_ativo: bool = True,
) -> ResultadoPagina:
    """Le uma pagina publica e devolve so metadados e texto extraido."""
    global _contador_execucao
    inicio = time.perf_counter()
    gatilho = (gatilho or "manual").strip()[:40] or "manual"
    dominio = ""
    backend = (backend or "").strip()

    def bloquear(
        codigo: str,
        motivo: str,
        *,
        estado: str = "bloqueada",
        status: int = 0,
        tamanho: int = 0,
        url_log: str | None = None,
        final: str = "",
    ) -> ResultadoPagina:
        resultado = ResultadoPagina(
            url=url or "",
            estado=estado,
            dominio=dominio,
            final_url=final,
            status=status,
            bytes=tamanho,
            motivo=motivo,
            motivo_codigo=codigo,
            backend=backend,
        )
        return _fechar(
            resultado,
            dominio=dominio,
            backend=backend,
            gatilho=gatilho,
            inicio=inicio,
            url_log=url_log,
        )

    if not str(url or "").strip():
        return bloquear("url_invalida", "Endereço vazio.", estado="erro")

    if exigir_ativo and not ativo():
        return bloquear(
            "desativado",
            "O coletor está desligado. Nada foi acessado.",
            estado="desativado",
        )

    try:
        host = _validar_url(url)
        url = _limpar_url(url)
    except ErroUrl as erro:
        return bloquear(erro.codigo, erro.mensagem, estado="bloqueada")
    except ValueError:
        return bloquear(
            "url_invalida", "Endereço com formato inválido.", estado="bloqueada"
        )

    dominio = host.removeprefix("www.")
    backend = backend or _backend_para(dominio)

    if backend == "tinyfish" and not os.getenv("TINYFISH_API_KEY", "").strip():
        return bloquear(
            "sem_chave",
            "O backend TinyFish não está configurado (TINYFISH_API_KEY ausente).",
            estado="erro",
        )

    if _dominio_na_lista(dominio):
        return bloquear(
            "dominio_ignorado",
            "Este domínio está na lista de nunca acessar.",
        )

    if _execucao_aberta:
        with _trava:
            _contador_execucao += 1
            excedeu = _contador_execucao > _max_por_execucao()
        if excedeu:
            return bloquear(
                "limite_execucao",
                "O teto de leituras desta execução foi atingido.",
            )

    timeout = _timeout()
    max_bytes = _max_bytes()

    permite, motivo_robots = _robots_permite(url, backend, timeout, max_bytes)
    if not permite:
        return bloquear("robots", motivo_robots)

    if respeitar_intervalo:
        pode, motivo_ritmo, espera = _pode_agora(dominio)
        if not pode:
            if motivo_ritmo == "disjuntor":
                texto = f"O domínio está em pausa por falhas seguidas. Tente em {espera}s."
            elif motivo_ritmo == "site_recusou":
                texto = f"O site recusou leituras recentes. Tente em {espera}s."
            else:
                texto = f"Aguarde {espera}s antes de ler este domínio de novo."
            return bloquear(motivo_ritmo, texto)

    try:
        bruto, final_url, redirecionamentos = _executar_backend(
            url, backend, timeout, max_bytes
        )
    except ErroUrl as erro:
        return bloquear(erro.codigo, erro.mensagem)
    except ValueError:
        return bloquear(
            "url_invalida", "O site devolveu um endereço inválido.", estado="erro"
        )
    except ErroBackend as erro:
        if erro.codigo in {"tempo", "falha_rede", "limite_site"}:
            _marcar_falha(dominio)
        estado = "bloqueada" if erro.codigo in {"captcha", "limite_site"} else "erro"
        if erro.codigo == "limite_site":
            _pausar(dominio, 60)
        return bloquear(erro.codigo, erro.mensagem, estado=estado, status=erro.status)

    status = int(bruto.get("status") or 0)
    if status in {403, 429}:
        _marcar_falha(dominio)
        _pausar(dominio, 60 if status == 429 else 120)
        return bloquear(
            "site_recusou",
            "O site recusou a leitura. Não insistimos nem contornamos.",
            status=status,
            final=final_url,
        )
    if status >= 500:
        _marcar_falha(dominio)
        return bloquear(
            "http_5xx",
            f"O site respondeu com erro HTTP {status}.",
            estado="erro",
            status=status,
            final=final_url,
        )
    if status >= 400:
        return bloquear(
            "http_404" if status in {404, 410} else "http_4xx",
            f"A página respondeu HTTP {status}.",
            estado="erro",
            status=status,
            final=final_url,
        )

    tipo_recusado = bruto.get("tipo_recusado")
    if tipo_recusado:
        return bloquear(
            "tipo_conteudo",
            f"Conteúdo recusado ({tipo_recusado}); só lemos HTML ou texto.",
            status=status,
            final=final_url,
        )

    corpo = bruto.get("corpo") or b""
    if len(corpo) > max_bytes:
        return bloquear("tamanho", "A página passa do limite de tamanho.", status=status)

    tipo = (bruto.get("headers") or {}).get("content-type", "")
    html_bruto = _decodificar(corpo, tipo)
    titulo = str(bruto.get("titulo") or "") or _titulo(html_bruto)
    texto = _texto_visivel(html_bruto)
    ids = _ids_de_posts(html_bruto, texto)
    hash_conteudo = hashlib.sha256(texto.encode("utf-8")).hexdigest() if texto else ""

    avaliacao = f"{titulo}\n{texto[:5000]}".lower()
    if _tem_termo(avaliacao, _termos_menores()):
        resultado = ResultadoPagina(
            url="",
            estado="bloqueado_seguranca",
            dominio=dominio,
            final_url="",
            status=status,
            tipo_conteudo=tipo,
            bytes=0,
            titulo="",
            texto="",
            hash_conteudo="",
            motivo=(
                "Possível conteúdo envolvendo menores: a leitura foi interrompida "
                f"e nada foi guardado. {ORIENTACAO_DENUNCIA}"
            ),
            motivo_codigo="seguranca_menores",
            backend=backend,
            redirecionamentos=[],
        )
        _alerta_menores(dominio)
        return _fechar(
            resultado,
            dominio=dominio,
            backend=backend,
            gatilho=gatilho,
            inicio=inicio,
            url_log="",
        )

    if _tem_termo(avaliacao, _LOGIN):
        _alerta_barreira(dominio, "exige login")
        return bloquear(
            "login",
            "A página exige login. Não entramos em áreas fechadas.",
            status=status,
            final=final_url,
        )
    if _tem_termo(avaliacao, _PAYWALL):
        _alerta_barreira(dominio, "tem paywall")
        return bloquear(
            "paywall",
            "A página tem paywall. Não contornamos.",
            status=status,
            final=final_url,
        )
    if _tem_termo(avaliacao, _CAPTCHA):
        _alerta_barreira(dominio, "pediu verificação anti-robô")
        return bloquear(
            "captcha",
            "O site pediu verificação anti-robô. Não contornamos.",
            status=status,
            final=final_url,
        )

    _marcar_sucesso(dominio)
    resultado = ResultadoPagina(
        url=url,
        estado="ok",
        dominio=dominio,
        final_url=final_url,
        status=status,
        tipo_conteudo=tipo,
        bytes=len(corpo),
        titulo=titulo,
        texto=texto,
        descricao=_descricao(html_bruto),
        ids_posts=ids,
        hash_conteudo=hash_conteudo,
        motivo="",
        motivo_codigo="",
        backend=backend,
        redirecionamentos=redirecionamentos,
        previa_imagem=_previa_imagem(html_bruto, final_url),
        html=html_bruto if incluir_html else "",
    )
    return _fechar(
        resultado, dominio=dominio, backend=backend, gatilho=gatilho, inicio=inicio
    )


def verificar_dominio(dominio: str) -> dict:
    """Confere DNS, HTTP, redirecionamento e título da página inicial (K1)."""
    dominio = _normalizar_dominio_texto(dominio)
    agora = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not dominio:
        return {
            "estado": "erro",
            "dominio": "",
            "ativo": "desconhecido",
            "redireciona_para": "",
            "verificado_em": agora,
            "motivo": "Domínio inválido.",
        }
    if not ativo():
        return {
            "estado": "indisponivel",
            "dominio": dominio,
            "ativo": "desconhecido",
            "redireciona_para": "",
            "verificado_em": "",
            "motivo": "O coletor está desligado no painel do operador.",
        }

    resultado = buscar_pagina(
        f"https://{dominio}/", gatilho="verificar_dominio"
    )
    if resultado.estado == "erro" and resultado.motivo_codigo in {"falha_rede", "dns"}:
        resultado = buscar_pagina(
            f"http://{dominio}/",
            gatilho="verificar_dominio",
            respeitar_intervalo=False,
        )

    destino = ""
    if resultado.estado == "ok":
        final_host = _normalizar_dominio_texto(urlsplit(resultado.final_url).hostname or "")
        if final_host and final_host != dominio:
            destino = final_host

    if resultado.estado == "ok":
        ativo_dominio = "sim"
    elif resultado.motivo_codigo in {"falha_rede", "dns", "http_404", "http_4xx"}:
        ativo_dominio = "nao"
    else:
        ativo_dominio = "desconhecido"

    return {
        "estado": resultado.estado,
        "dominio": dominio,
        "ativo": ativo_dominio,
        "redireciona_para": destino,
        "verificado_em": agora,
        "titulo": resultado.titulo,
        "status": resultado.status,
        "motivo": resultado.motivo,
        "motivo_codigo": resultado.motivo_codigo,
    }


# --- Imagens de candidatos (card V2) ---------------------------------------


def _fechar_imagem(
    resultado: ResultadoImagem, *, dominio: str, gatilho: str, inicio: float
) -> ResultadoImagem:
    """Audita a leitura da imagem; o log nunca recebe o conteúdo."""
    resultado.duracao_ms = int((time.perf_counter() - inicio) * 1000)
    try:
        db.registrar_coleta(
            url=resultado.url,
            dominio=dominio,
            backend="http",
            status_http=resultado.status,
            tamanho=resultado.bytes,
            duracao_ms=resultado.duracao_ms,
            motivo_bloqueio=resultado.motivo,
            estado=resultado.estado,
            gatilho=gatilho,
            hash_conteudo="",
            motivo_codigo=resultado.motivo_codigo,
        )
    except Exception:
        logger.warning("Nao foi possivel registrar a leitura de imagem", exc_info=True)
    return resultado


def buscar_imagem(
    url: str,
    *,
    gatilho: str = "imagem",
    respeitar_intervalo: bool = True,
) -> ResultadoImagem:
    """Baixa uma imagem pública só na memória (card V2).

    Reaproveita as proteções do K0: só http/https, DNS/IP público em cada
    salto de redirecionamento, limite por domínio, disjuntor, teto por execução
    e auditoria em ``coleta_log`` sem conteúdo. Aceita apenas JPEG, PNG e WebP,
    verificados pelos magic bytes (Content-Type e extensão não contam), com
    teto de bytes e de pixels. Nada é gravado em disco.
    """
    global _contador_execucao
    inicio = time.perf_counter()
    gatilho = (gatilho or "imagem").strip()[:40] or "imagem"
    dominio = ""

    def bloquear(
        codigo: str,
        motivo: str,
        *,
        estado: str = "bloqueada",
        status: int = 0,
        final: str = "",
    ) -> ResultadoImagem:
        resultado = ResultadoImagem(
            url=url or "",
            estado=estado,
            dominio=dominio,
            final_url=final,
            status=status,
            motivo=motivo,
            motivo_codigo=codigo,
        )
        return _fechar_imagem(
            resultado, dominio=dominio, gatilho=gatilho, inicio=inicio
        )

    if not str(url or "").strip():
        return bloquear("url_invalida", "Endereço vazio.", estado="erro")
    if not ativo():
        return bloquear(
            "desativado",
            "O coletor está desligado. Nada foi acessado.",
            estado="desativado",
        )
    try:
        host = _validar_url(url)
        url = _limpar_url(url)
    except ErroUrl as erro:
        return bloquear(erro.codigo, erro.mensagem)
    except ValueError:
        return bloquear("url_invalida", "Endereço com formato inválido.")

    dominio = host.removeprefix("www.")
    if _dominio_na_lista(dominio):
        return bloquear(
            "dominio_ignorado", "Este domínio está na lista de nunca acessar."
        )
    if _execucao_aberta:
        with _trava:
            _contador_execucao += 1
            excedeu = _contador_execucao > _max_por_execucao()
        if excedeu:
            return bloquear(
                "limite_execucao",
                "O teto de leituras desta execução foi atingido.",
            )
    if respeitar_intervalo:
        pode, motivo_ritmo, espera = _pode_agora(dominio)
        if not pode:
            if motivo_ritmo == "disjuntor":
                texto = f"O domínio está em pausa por falhas seguidas. Tente em {espera}s."
            elif motivo_ritmo == "site_recusou":
                texto = f"O site recusou leituras recentes. Tente em {espera}s."
            else:
                texto = f"Aguarde {espera}s antes de ler este domínio de novo."
            return bloquear(motivo_ritmo, texto)

    timeout = _imagem_timeout()
    max_bytes = _imagem_max_bytes()
    redirecionamentos = 0
    final = url
    while True:
        try:
            bruto = _imagem_bruta(url, timeout=timeout, max_bytes=max_bytes)
        except ErroUrl as erro:
            return bloquear(erro.codigo, erro.mensagem)
        except ErroBackend as erro:
            if erro.codigo in {"tempo", "falha_rede", "tamanho"}:
                _marcar_falha(dominio)
            estado = "bloqueada" if erro.codigo == "limite_site" else "erro"
            return bloquear(
                erro.codigo, erro.mensagem, estado=estado, status=erro.status
            )

        status = int(bruto.get("status") or 0)
        final = str(bruto.get("final_url") or url)
        if status in STATUS_REDIRECT:
            destino = (bruto.get("headers") or {}).get("location", "")
            redirecionamentos += 1
            if not destino or redirecionamentos > MAX_REDIRECTS:
                return bloquear(
                    "redirecionamento",
                    "O endereço redireciona demais.",
                    status=status,
                    final=final,
                )
            proximo = urljoin(url, destino)
            try:
                _validar_url(proximo)
            except ErroUrl as erro:
                return bloquear(
                    "redirecionamento_interno",
                    "Redirecionamento para endereço não público.",
                    status=status,
                    final=final,
                )
            url = _limpar_url(proximo)
            continue
        if status in {403, 429}:
            _marcar_falha(dominio)
            _pausar(dominio, 60 if status == 429 else 120)
            return bloquear(
                "site_recusou",
                "O site recusou a leitura. Não insistimos nem contornamos.",
                status=status,
                final=final,
            )
        if status >= 500:
            _marcar_falha(dominio)
            return bloquear(
                "http_5xx",
                f"O site respondeu com erro HTTP {status}.",
                estado="erro",
                status=status,
                final=final,
            )
        if status >= 400:
            return bloquear(
                "http_404" if status in {404, 410} else "http_4xx",
                f"A imagem respondeu HTTP {status}.",
                estado="erro",
                status=status,
                final=final,
            )
        break

    conteudo = bruto.get("corpo") or b""
    tipo = _tipo_imagem_bytes(conteudo)
    if not tipo:
        return bloquear(
            "tipo_conteudo",
            "O conteúdo não é uma imagem JPEG, PNG ou WebP.",
            estado="erro",
            status=status,
            final=final,
        )
    try:
        largura, altura = _dimensoes_imagem(conteudo)
    except Exception:
        return bloquear(
            "imagem_invalida",
            "A imagem está corrompida ou não pôde ser lida.",
            estado="erro",
            status=status,
            final=final,
        )
    if largura <= 0 or altura <= 0 or largura * altura > _imagem_max_pixels():
        return bloquear(
            "pixels",
            "A imagem tem pixels demais para processar com segurança.",
            estado="erro",
            status=status,
            final=final,
        )

    _marcar_sucesso(dominio)
    resultado = ResultadoImagem(
        url=url,
        estado="ok",
        dominio=dominio,
        final_url=final,
        status=status,
        tipo=tipo,
        bytes=len(conteudo),
        largura=largura,
        altura=altura,
        conteudo=conteudo,
    )
    return _fechar_imagem(
        resultado, dominio=dominio, gatilho=gatilho, inicio=inicio
    )


def buscar_video_parcial(
    url: str, *, max_bytes: int, segundos: int = 8, gatilho: str = "candidato_video"
) -> ResultadoImagem:
    """Baixa só o começo de um vídeo de prévia (opção desligada por padrão).

    Usa ``Range`` para pedir no máximo ``max_bytes``; nada é gravado aqui. Quem
    chama escreve o trecho num temporário, extrai um quadro com o FFmpeg e apaga
    o temporário no ``finally``. Se o servidor ignorar o Range, a resposta é
    recusada em vez de baixar o vídeo inteiro.
    """
    inicio = time.perf_counter()
    site = ""

    def bloquear(codigo: str, motivo: str, *, estado: str = "bloqueada") -> ResultadoImagem:
        resultado = ResultadoImagem(
            url=url or "", estado=estado, dominio=site, motivo=motivo, motivo_codigo=codigo
        )
        return _fechar_imagem(resultado, dominio=site, gatilho=gatilho, inicio=inicio)

    if not ativo():
        return bloquear(
            "desativado", "O coletor está desligado. Nada foi acessado.", estado="desativado"
        )
    try:
        host = _validar_url(url)
        url = _limpar_url(url)
    except ErroUrl as erro:
        return bloquear(erro.codigo, erro.mensagem)
    except ValueError:
        return bloquear("url_invalida", "Endereço com formato inválido.")
    site = host.removeprefix("www.")
    if _dominio_na_lista(site):
        return bloquear("dominio_ignorado", "Este domínio está na lista de nunca acessar.")
    pode, motivo_ritmo, espera = _pode_agora(site)
    if not pode:
        return bloquear(motivo_ritmo, f"Aguarde {espera}s antes de ler este domínio de novo.")

    max_bytes = max(1024, min(int(max_bytes), _imagem_max_bytes() * 20))
    try:
        with httpx.Client(
            follow_redirects=False,
            timeout=max(5, int(segundos)),
            headers={**_cabecalhos_imagem(), "Range": f"bytes=0-{max_bytes - 1}"},
            transport=_TRANSPORTE,
        ) as cliente:
            with cliente.stream("GET", url) as resposta:
                status = resposta.status_code
                if status in STATUS_REDIRECT:
                    return bloquear("redirecionamento", "O vídeo redireciona para outro endereço.")
                if status in {403, 429}:
                    _marcar_falha(site)
                    _pausar(site, 60 if status == 429 else 120)
                    return bloquear("site_recusou", "O site recusou a leitura.")
                if status >= 400:
                    return bloquear(
                        "http_404" if status in {404, 410} else "http_4xx",
                        f"O vídeo respondeu HTTP {status}.",
                        estado="erro",
                    )
                pedacos = []
                total = 0
                for pedaco in resposta.iter_bytes():
                    total += len(pedaco)
                    if total > max_bytes:
                        return bloquear("tamanho", "O trecho do vídeo passa do limite.", estado="erro")
                    pedacos.append(pedaco)
    except httpx.TimeoutException:
        _marcar_falha(site)
        return bloquear("tempo", "O vídeo demorou demais para responder.", estado="erro")
    except httpx.HTTPError:
        _marcar_falha(site)
        return bloquear("falha_rede", "Não foi possível conectar ao site.", estado="erro")

    conteudo = b"".join(pedacos)
    if status == 200 and total >= max_bytes:
        # Sem 206 o servidor mandou o arquivo todo: não guardamos nada.
        return bloquear("sem_range", "O servidor não aceita baixar só um trecho.")
    if not conteudo:
        return bloquear("vazio", "O servidor não devolveu o trecho do vídeo.", estado="erro")
    _marcar_sucesso(site)
    resultado = ResultadoImagem(
        url=url,
        estado="ok",
        dominio=site,
        final_url=url,
        status=status,
        tipo="video",
        bytes=len(conteudo),
        conteudo=conteudo,
    )
    return _fechar_imagem(resultado, dominio=site, gatilho=gatilho, inicio=inicio)


def ler_pagina(url: str) -> dict:
    """Leitura para o operador (K3). Nunca devolve HTML bruto.

    Traz também a descrição e a prévia da página: é por aqui que a consulta do
    perfil público monta o nome, a bio e o avatar. Sem essas duas chaves todo
    perfil lido pelo coletor aparecia sem foto. A prévia é um endereço, não a
    imagem: o conteúdo continua sendo baixado só pelo `buscar_imagem`.
    """
    resultado = buscar_pagina(url, gatilho="leitura")
    return {
        "estado": resultado.estado,
        "url": resultado.url,
        "titulo": resultado.titulo,
        "texto": resultado.texto,
        "descricao": resultado.descricao,
        "previa_imagem": resultado.previa_imagem,
        "html": "",
        "ids_posts": resultado.ids_posts,
        "hash_conteudo": resultado.hash_conteudo,
        "motivo": resultado.motivo,
        "motivo_codigo": resultado.motivo_codigo,
        "final_url": resultado.final_url,
        "status": resultado.status,
    }
