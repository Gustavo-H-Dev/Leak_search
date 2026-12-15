"""Registro das plataformas de perfil: onde a criadora publica e como confirmar.

Uma fonte só de verdade: nome, domínios, modelo de URL do perfil, expressão
para extrair o @ de um link colado e a ordem das estratégias de consulta. O operador pode ajustar estratégias, ativar ou desativar a plataforma
e trocar o modelo de URL pelo console; os ajustes ficam na configuração do
banco e entram por cima dos padrões, sem reescrever código.

Nada aqui acessa a internet nem guarda conteúdo de terceiros.
"""

import copy
import json
import re
from urllib.parse import urlsplit

from app import db

CHAVE_AJUSTES = "plataformas_perfil"

# Estratégias de resolução, na ordem em que o padrão as oferece.
ESTRATEGIAS = {
    "serpapi_instagram": "SerpApi (perfil do Instagram)",
    "oembed": "oEmbed público da plataforma",
    "api_bluesky": "API pública do Bluesky",
    "coletor": "Leitura do perfil pelo coletor seguro",
    "serpapi_site": "Busca do perfil no Google (SerpApi)",
}

# Nome, domínios, URLs e ordem de consulta por plataforma. Instagram, TikTok e
# Bluesky têm uma fonte pública dedicada; as demais começam pelo coletor e
# caem na busca do Google quando a página não devolve o perfil.
PADRAO = {
    "instagram": {
        "nome": "Instagram",
        "dominios": ["instagram.com", "instagr.am"],
        "modelo": "https://instagram.com/{}",
        "regex_arroba": r"[a-z0-9._]{2,30}",
        "estrategias": ["serpapi_instagram", "coletor"],
    },
    "tiktok": {
        "nome": "TikTok",
        "dominios": ["tiktok.com"],
        "modelo": "https://tiktok.com/@{}",
        "regex_arroba": r"[a-z0-9._]{2,24}",
        "estrategias": ["oembed", "coletor"],
    },
    "x": {
        "nome": "X (Twitter)",
        "dominios": ["x.com", "twitter.com"],
        "modelo": "https://x.com/{}",
        "regex_arroba": r"[a-z0-9_]{2,15}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "privacy": {
        "nome": "Privacy",
        "dominios": ["privacy.com.br"],
        # O perfil público é a própria página de checkout.
        "modelo": "https://privacy.com.br/checkout/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "fatalfans": {
        "nome": "Fatal Fans",
        "dominios": ["fatalfans.com"],
        "modelo": "https://fatalfans.com/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "onlyfans": {
        "nome": "OnlyFans",
        "dominios": ["onlyfans.com"],
        "modelo": "https://onlyfans.com/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "fansly": {
        "nome": "Fansly",
        "dominios": ["fansly.com"],
        "modelo": "https://fansly.com/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "youtube": {
        "nome": "YouTube",
        "dominios": ["youtube.com"],
        "modelo": "https://youtube.com/@{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "telegram": {
        "nome": "Telegram",
        "dominios": ["t.me", "telegram.me"],
        "modelo": "https://t.me/{}",
        "regex_arroba": r"[a-z0-9_]{2,32}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "linktree": {
        "nome": "Linktree",
        "dominios": ["linktr.ee"],
        "modelo": "https://linktr.ee/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "redlinks": {
        "nome": "Redlinks",
        "dominios": ["redlinks.bio"],
        "modelo": "https://redlinks.bio/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "threads": {
        "nome": "Threads",
        "dominios": ["threads.net"],
        "modelo": "https://threads.net/@{}",
        "regex_arroba": r"[a-z0-9._]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "facebook": {
        "nome": "Facebook",
        "dominios": ["facebook.com", "fb.com"],
        "modelo": "https://facebook.com/{}",
        "regex_arroba": r"[a-z0-9.]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "reddit": {
        "nome": "Reddit",
        "dominios": ["reddit.com"],
        # O perfil público fica em /user/<nome>; o link curto /u/<nome> leva lá.
        "modelo": "https://www.reddit.com/user/{}",
        "regex_arroba": r"[a-z0-9_-]{3,20}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "twitch": {
        "nome": "Twitch",
        "dominios": ["twitch.tv"],
        "modelo": "https://twitch.tv/{}",
        "regex_arroba": r"[a-z0-9_]{2,25}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "kick": {
        "nome": "Kick",
        "dominios": ["kick.com"],
        "modelo": "https://kick.com/{}",
        "regex_arroba": r"[a-z0-9_-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "snapchat": {
        "nome": "Snapchat",
        "dominios": ["snapchat.com"],
        "modelo": "https://snapchat.com/add/{}",
        "regex_arroba": r"[a-z0-9._-]{2,30}",
        "estrategias": ["coletor", "serpapi_site"],
    },
    "bluesky": {
        "nome": "Bluesky",
        "dominios": ["bsky.app"],
        "modelo": "https://bsky.app/profile/{}",
        "regex_arroba": r"[a-z0-9._-]{2,60}",
        "estrategias": ["api_bluesky", "coletor"],
    },
}

# Trechos de caminho que não são o nome de usuário de um perfil.
_CAMINHOS_IGNORADOS = {
    "checkout",
    "u",
    "user",
    "profile",
    "add",
    "in",
    "p",
    "reel",
    "reels",
    "stories",
    "explore",
    "share",
    "i",
    "www",
}
_ESQUEMAS_PERIGOSOS = ("javascript:", "data:", "vbscript:", "file:")


def _ajustes() -> dict:
    """Ajustes do operador por plataforma, guardados como JSON na configuração."""
    try:
        bruto = db.obter_configuracao(CHAVE_AJUSTES, "")
    except Exception:
        return {}
    if not bruto:
        return {}
    try:
        dados = json.loads(bruto)
    except (TypeError, ValueError):
        return {}
    if not isinstance(dados, dict):
        return {}
    return {str(chave): valor for chave, valor in dados.items() if isinstance(valor, dict)}


def registro() -> dict[str, dict]:
    """Registro completo: padrões com os ajustes do operador por cima."""
    ajustes = _ajustes()
    final = {}
    for chave, dados in PADRAO.items():
        item = copy.deepcopy(dados)
        ajuste = ajustes.get(chave) or {}
        if isinstance(ajuste.get("estrategias"), list):
            item["estrategias"] = [
                nome for nome in ajuste["estrategias"] if nome in ESTRATEGIAS
            ]
        if isinstance(ajuste.get("ativo"), bool):
            item["ativo"] = ajuste["ativo"]
        if isinstance(ajuste.get("modelo"), str) and ajuste["modelo"].strip():
            item["modelo"] = ajuste["modelo"].strip()
        if isinstance(ajuste.get("marcador"), str):
            item["marcador"] = ajuste["marcador"].strip()[:200]
        item.setdefault("ativo", True)
        item.setdefault("marcador", "")
        final[chave] = item
    return final


def obter(plataforma: str) -> dict:
    chave = (plataforma or "").strip().lower()
    dados = registro().get(chave)
    if not dados:
        raise ValueError("Plataforma desconhecida.")
    return dados


def nomes() -> dict[str, str]:
    return {chave: dados["nome"] for chave, dados in registro().items()}


def estrategias(plataforma: str) -> list[str]:
    """Estratégias ligadas, na ordem configurada; vazio quando desativada."""
    dados = obter(plataforma)
    if not dados.get("ativo", True):
        return []
    return [nome for nome in dados["estrategias"] if nome in ESTRATEGIAS]


def salvar_ajustes(
    plataforma: str,
    *,
    estrategias_escolhidas=None,
    ativo=None,
    modelo: str = "",
    marcador: str | None = None,
) -> dict:
    """Guarda a escolha do operador sem alterar o padrão do código."""
    chave = (plataforma or "").strip().lower()
    if chave not in PADRAO:
        raise ValueError("Plataforma desconhecida.")
    ajustes = _ajustes()
    atual = dict(ajustes.get(chave) or {})
    if estrategias_escolhidas is not None:
        escolhidas = []
        for nome in estrategias_escolhidas:
            nome = str(nome or "").strip()
            if nome not in ESTRATEGIAS:
                raise ValueError(f"Estratégia desconhecida: {nome}.")
            if nome not in escolhidas:
                escolhidas.append(nome)
        atual["estrategias"] = escolhidas
    if ativo is not None:
        atual["ativo"] = bool(ativo)
    if (modelo or "").strip():
        if not _modelo_valido(modelo):
            raise ValueError("O modelo de URL precisa usar {} no lugar do @.")
        atual["modelo"] = modelo.strip()
    if marcador is not None:
        # Texto que prova que a página é do perfil (ex.: o próprio @).
        # Vazio vale: a descoberta volta a exigir o @ na página.
        atual["marcador"] = str(marcador).strip()[:200]
    ajustes[chave] = atual
    db.salvar_configuracao(
        CHAVE_AJUSTES, json.dumps(ajustes, ensure_ascii=False, sort_keys=True)
    )
    return obter(chave)


def _modelo_valido(modelo: str) -> bool:
    texto = (modelo or "").strip()
    if not texto.startswith("https://") or "{}" not in texto:
        return False
    return len(texto) <= 300


def validar_arroba(plataforma: str, arroba: str) -> str:
    """@ normalizado e conferido contra os caracteres da própria plataforma."""
    dados = obter(plataforma)
    normalizado = (arroba or "").strip().lstrip("@").strip().lower()
    if not normalizado:
        raise ValueError("Informe a arroba do perfil.")
    if not re.fullmatch(dados["regex_arroba"], normalizado):
        raise ValueError(
            f"A arroba não parece válida para o {dados['nome']}. "
            "Confira a grafia do @."
        )
    return normalizado


def url_do_perfil(plataforma: str, arroba: str) -> str:
    modelo = obter(plataforma).get("modelo") or ""
    if not modelo:
        return ""
    try:
        return modelo.format(validar_arroba(plataforma, arroba))
    except (ValueError, IndexError, KeyError):
        return ""


def _dominio_de(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    return host.removeprefix("www.")


def detectar(texto: str) -> dict | None:
    """Reconhece plataforma e @ em um link colado (ou devolve None)."""
    bruto = (texto or "").strip()
    if not bruto:
        return None
    minusculo = bruto.lower()
    if minusculo.startswith(_ESQUEMAS_PERIGOSOS):
        return None
    if "://" not in bruto and "/" not in bruto:
        return None
    candidato = bruto if "://" in bruto else f"https://{bruto}"
    try:
        partes = urlsplit(candidato)
    except ValueError:
        return None
    if partes.scheme not in {"http", "https"}:
        return None
    host = _dominio_de(partes.hostname or "")
    if not host:
        return None
    for chave, dados in registro().items():
        if not any(host == dominio or host.endswith(f".{dominio}") for dominio in dados["dominios"]):
            continue
        for trecho in partes.path.split("/"):
            limpo = trecho.strip().lstrip("@").strip()
            if not limpo or limpo.lower() in _CAMINHOS_IGNORADOS:
                continue
            try:
                arroba = validar_arroba(chave, limpo)
            except ValueError:
                continue
            return {
                "plataforma": chave,
                "plataforma_nome": dados["nome"],
                "arroba": arroba,
                "link": url_do_perfil(chave, arroba),
            }
    return None
