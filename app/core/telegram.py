"""Telegram integrado ao site (cards TG 0 a 6).

Duas formas de leitura, no mesmo provedor e com a mesma saida:

- Opcao A: previa publica ``t.me/s/<canal>``, sem conta do Telegram, lida
  pelo coletor seguro (``app/core/coletor.py``). Nao alcanca grupos, canais
  privados nem bots.
- Opcao B: conta dedicada do projeto via API oficial (MTProto, biblioteca
  Telethon). ``TELEGRAM_API_ID``/``TELEGRAM_API_HASH`` ficam em variavel de
  ambiente; a sessao fica cifrada no banco (``telegram_sessao``) ou em
  ``TELEGRAM_SESSION``. So e usada quando a previa publica nao mostra o canal.

O canal e global (lista de sites de vazamento). Cada post novo vira candidato
na tabela atual, com a mesma pontuacao e a mesma fila de revisao dos outros
sites. O cursor de leitura e por criadora, entao cada uma ve o post novo uma
vez so. Midia so e baixada pelo pipeline de imagem quando a criadora tem
consentimento; sem ele, ficam so os metadados e o link.

Denuncias: o app nao envia e-mail. Ele registra a denuncia (app, DMCA ou
abuso), mostra os enderecos oficiais e acompanha o status; a rotina diaria
reconfere o link e avisa o operador quando ele continua no ar.

Grupos privados ou pagos ficam para tratamento manual: nada aqui entra neles
nem paga acesso.
"""

import asyncio
import base64
import hashlib
import html as html_lib
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app import db
from app.core import (
    coletor,
    pontuacao,
    tipo_fonte,
    variantes_nome,
)

logger = logging.getLogger(__name__)
FUSO = ZoneInfo("America/Sao_Paulo")

STATUS_CANAL = {
    "novo": "Novo",
    "monitorando": "Monitorando",
    "ignorado": "Ignorado",
}
STATUS_DENUNCIA = {
    "registrada": "Registrada",
    "enviada": "Enviada",
    "removida": "Removida",
    "sem_resposta": "Sem resposta",
}
TIPOS_DENUNCIA = {
    "app": "Denúncia no app do Telegram",
    "dmca": "E-mail para dmca@telegram.org",
    "abuso": "E-mail para abuse@telegram.org",
}
DESTINOS_DENUNCIA = {
    "dmca": "dmca@telegram.org",
    "abuso": "abuse@telegram.org",
    "app": "",
}
AVISO_TELEGRAM = (
    "O Telegram processa pedidos de copyright de canais, grupos e bots "
    "públicos. Grupos e conversas privadas ficam fora desse processo."
)
AVISO_GRUPO_PAGO = (
    "Grupos privados ou pagos: só tratamento manual. O sistema não entra "
    "nesses grupos nem paga pelo acesso."
)
AVISO_DENUNCIA = (
    "O app não envia nada: registre aqui o que foi enviado e marque o status. "
    "O Telegram não publica prazo de resposta. Para conteúdo íntimo divulgado "
    "sem consentimento, escreva também para abuse@telegram.org."
)
ORIENTACAO_MENORES = (
    "Se o conteúdo suspeito parecer envolver menor de idade, não baixe nem "
    "guarde a mídia: registre o link e denuncie."
)

_RESERVADOS = {
    "joinchat",
    "c",
    "s",
    "addstickers",
    "addemoji",
    "addlist",
    "share",
    "proxy",
    "socks",
    "iv",
    "login",
    "setlanguage",
    "confirmphone",
    "bg",
    "boost",
    "contact",
    "m",
    "telegram",
    "durov",
}
_CANAL_RE = re.compile(r"[a-z0-9_]{3,64}")
_NUMERO_RE = re.compile(r"([\d.,]+)\s*([kmb])?", re.IGNORECASE)


class ErroTelegram(Exception):
    """Falha controlada do Telegram (canal, previa, sessao ou conta)."""


# --- Configuracao -----------------------------------------------------------


def _flag(valor) -> bool:
    return str(valor or "").strip().lower() in {
        "1",
        "true",
        "sim",
        "s",
        "yes",
        "on",
    }


def _config_bool(nome: str, env: str, padrao: bool = True) -> bool:
    try:
        valor = db.obter_configuracao(f"telegram_{nome}", "")
    except Exception:
        valor = ""
    if str(valor or "").strip() != "":
        return _flag(valor)
    env_val = os.getenv(env, "")
    if str(env_val or "").strip() != "":
        return _flag(env_val)
    return padrao


def ativo() -> bool:
    """Interruptor geral do Telegram no site (ligado por padrao)."""
    return _config_bool("ativo", "TELEGRAM_ATIVO", True)


def previa_ativa() -> bool:
    return _config_bool("previa_ativa", "TELEGRAM_PREVIA_ATIVA", True)


def mtproto_ativo() -> bool:
    return _config_bool("mtproto_ativo", "TELEGRAM_MTPROTO_ATIVO", True)


def _int_env(nome: str, padrao: int, minimo: int = 0, maximo: int = 10**9) -> int:
    try:
        valor = int(str(os.getenv(nome, str(padrao))).strip())
    except (TypeError, ValueError):
        valor = padrao
    return max(minimo, min(maximo, valor))


def intervalo_minutos() -> int:
    """De quanto em quanto tempo o ciclo relê cada canal monitorado."""
    return _int_env("TELEGRAM_INTERVALO_MINUTOS", 60, 0, 24 * 60 * 7)


def max_canais_por_ciclo() -> int:
    return _int_env("TELEGRAM_MAX_CANAIS_POR_CICLO", 10, 1, 100)


def pausa_entre_canais() -> float:
    try:
        return max(0.0, min(60.0, float(os.getenv("TELEGRAM_PAUSA_ENTRE_CANAIS", "2") or 2)))
    except ValueError:
        return 2.0


def limite_posts() -> int:
    return _int_env("TELEGRAM_POSTS_POR_LEITURA", 20, 1, 100)


def dias_rechecagem() -> int:
    return _int_env("TELEGRAM_RECHECAGEM_DIAS", 3, 1, 60)


def max_checagens_por_dia() -> int:
    return _int_env("TELEGRAM_CHECAGENS_POR_DIA", 10, 1, 100)


def max_descoberta_consultas() -> int:
    return _int_env("TELEGRAM_DESCOBERTA_MAX_CONSULTAS", 8, 1, 30)


def disponivel() -> bool:
    """O provedor Telegram pode rodar (previa publica ou conta dedicada)."""
    return ativo() and (previa_ativa() or mtproto_configurado())


# --- Canais, links e posts --------------------------------------------------


def normalizar_canal(valor: str) -> str:
    """@canal, canal ou link t.me viram o username em minusculas.

    Convites privados (t.me/+..., t.me/joinchat/..., t.me/c/...) retornam
    vazio: eles sao tratamento manual.
    """
    texto = (valor or "").strip()
    if not texto:
        return ""
    if texto.startswith("@"):
        usuario = texto[1:].strip().lower()
    else:
        achado = re.search(
            r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/"
            r"(?:s/)?([A-Za-z0-9_]+)",
            texto,
        )
        if achado:
            usuario = achado.group(1).lower()
        elif re.fullmatch(r"[A-Za-z0-9_]{3,64}", texto):
            usuario = texto.lower()
        else:
            return ""
    if usuario in _RESERVADOS or not _CANAL_RE.fullmatch(usuario or ""):
        return ""
    return usuario


def link_do_canal(canal: str) -> str:
    usuario = normalizar_canal(canal)
    return f"https://t.me/{usuario}" if usuario else ""


def link_do_post(canal: str, post_id: int) -> str:
    usuario = normalizar_canal(canal)
    if not usuario or not post_id:
        return ""
    return f"https://t.me/{usuario}/{int(post_id)}"


def url_preview(canal: str) -> str:
    usuario = normalizar_canal(canal)
    return f"https://t.me/s/{usuario}" if usuario else ""


def eh_link_privado(url: str) -> bool:
    """Convite ou grupo privado: t.me/+..., t.me/joinchat/..., t.me/c/..."""
    texto = (url or "").strip().lower()
    return bool(
        re.search(
            r"(?:t\.me|telegram\.me|telegram\.dog)/(?:\+|joinchat/|c/)", texto
        )
    )


def post_telegram(url: str) -> tuple[str, int]:
    """(canal, numero do post) de t.me/canal/123; vazio quando nao e post."""
    canal, post_id = tipo_fonte.post_telegram(url)
    if not canal or not post_id:
        return "", 0
    return normalizar_canal(canal), int(post_id)


def canal_de_url(url: str) -> str:
    """Username do canal presente num link t.me (perfil, post ou previa)."""
    texto = (url or "").strip()
    if not texto or eh_link_privado(texto):
        return ""
    canal, _post = post_telegram(texto)
    if canal:
        return canal
    try:
        host = (urlsplit(texto).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    if host not in {"t.me", "telegram.me", "telegram.dog"}:
        return ""
    return normalizar_canal(texto)


def _numero(texto: str) -> int:
    achado = _NUMERO_RE.search((texto or "").replace("\xa0", " ").strip())
    if not achado:
        return 0
    bruto = achado.group(1)
    sufixo = (achado.group(2) or "").lower()
    if "," in bruto and "." in bruto:
        bruto = bruto.replace(",", "")
    elif "," in bruto:
        bruto = bruto.replace(",", ".")
    try:
        numero = float(bruto)
    except ValueError:
        return 0
    multiplicador = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(sufixo, 1)
    return int(round(numero * multiplicador))


def _limpar_html(texto: str) -> str:
    bruto = texto or ""
    bruto = re.sub(r"(?is)<br\s*/?>", "\n", bruto)
    bruto = re.sub(r"(?is)</?(p|div|blockquote|li)[^>]*>", "\n", bruto)
    bruto = re.sub(r"(?s)<[^>]+>", "", bruto)
    bruto = html_lib.unescape(bruto)
    linhas = [re.sub(r"[ \t\r\f\v]+", " ", linha).strip() for linha in bruto.splitlines()]
    return "\n".join(linha for linha in linhas if linha).strip()[:4000]


def _primeiro_texto(html: str, *padroes) -> str:
    for padrao in padroes:
        achado = re.search(padrao, html or "", re.I | re.S)
        if achado:
            texto = _limpar_html(achado.group(1))
            if texto:
                return texto
    return ""


def extrair_posts_preview(html: str, canal: str = "") -> dict:
    """Le nome, inscritos e posts da previa publica t.me/s/<canal>.

    O HTML bruto fica so na memoria; daqui saem apenas metadados e texto.
    """
    bruto = html or ""
    usuario = normalizar_canal(canal)
    nome = _primeiro_texto(
        bruto,
        r'tgme_channel_info_header_title[^>]*>\s*<span[^>]*>(.*?)</span>',
        r'tgme_page_title[^>]*>\s*<span[^>]*>(.*?)</span>',
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
    )
    inscritos = 0
    contador = re.search(
        r'(?is)<span class="counter_value">\s*([^<]+?)\s*</span>\s*'
        r'<span class="counter_type">\s*(?:subscribers?|members?|inscritos?)\s*</span>',
        bruto,
    )
    if contador:
        inscritos = _numero(contador.group(1))
    if not inscritos:
        extra = _primeiro_texto(bruto, r'tgme_page_extra[^>]*>(.*?)</div>')
        achado = re.search(
            r"([\d.,]+\s*[kmb]?)\s*(?:subscribers?|members?|inscritos?)",
            extra,
            re.I,
        )
        if achado:
            inscritos = _numero(achado.group(1))

    posts: list[dict] = []
    for bloco in re.split(r'<div class="tgme_widget_message_wrap', bruto)[1:]:
        achado = re.search(r'data-post="([^"]+)"', bloco)
        if not achado:
            continue
        referencia = achado.group(1)
        if "/" not in referencia:
            continue
        canal_post, numero = referencia.rsplit("/", 1)
        if not numero.isdigit():
            continue
        post_id = int(numero)
        if post_id <= 0:
            continue
        usuario_post = normalizar_canal(canal_post) or usuario
        data = ""
        data_achada = re.search(r'<time[^>]+datetime="([^"]+)"', bloco)
        if data_achada:
            data = data_achada.group(1)
        texto = _primeiro_texto(
            bloco, r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>'
        )
        views = 0
        views_achada = re.search(
            r'tgme_widget_message_views">\s*([^<]+?)\s*<', bloco
        )
        if views_achada:
            views = _numero(views_achada.group(1))
        tipo_midia = ""
        if "tgme_widget_message_video_player" in bloco or 'tgme_widget_message_video"' in bloco:
            tipo_midia = "video"
        elif "tgme_widget_message_roundvideo" in bloco:
            tipo_midia = "roundvideo"
        elif "tgme_widget_message_photo_wrap" in bloco:
            tipo_midia = "photo"
        elif "tgme_widget_message_document_wrap" in bloco:
            tipo_midia = "document"
        elif "tgme_widget_message_sticker" in bloco:
            tipo_midia = "sticker"
        miniatura = ""
        fundo = re.search(
            r"background-image:url\(['\"]?([^'\")]+)", bloco, re.IGNORECASE
        )
        if fundo:
            valor = html_lib.unescape(fundo.group(1)).strip()
            if valor.startswith(("http://", "https://")):
                miniatura = valor
        posts.append(
            {
                "post_id": post_id,
                "link": link_do_post(usuario_post, post_id),
                "data": data,
                "texto": texto,
                "tipo_midia": tipo_midia,
                "visualizacoes": views,
                "miniatura_url": miniatura,
                "origem": "previa",
            }
        )
    posts.sort(key=lambda item: item["post_id"])
    return {
        "canal": {
            "username": usuario,
            "nome": nome[:200],
            "inscritos": inscritos,
        },
        "posts": posts,
    }


def ler_preview(canal: str, antes_de: int | None = None) -> dict:
    """Le a previa publica pelo coletor seguro. Sem conta do Telegram."""
    usuario = normalizar_canal(canal)
    if not usuario:
        return {
            "ok": False,
            "codigo": "canal_invalido",
            "motivo": "Link ou @ de canal inválido.",
            "canal": "",
            "info": {},
            "posts": [],
        }
    if not previa_ativa():
        return {
            "ok": False,
            "codigo": "previa_desligada",
            "motivo": "A leitura da prévia pública está desligada nas configurações.",
            "canal": usuario,
            "info": {},
            "posts": [],
        }
    url = url_preview(usuario)
    if antes_de:
        url = f"{url}?before={int(antes_de)}"
    resultado = coletor.buscar_pagina(
        url,
        gatilho="telegram",
        respeitar_intervalo=False,
        incluir_html=True,
        exigir_ativo=False,
    )
    if resultado.estado != "ok":
        return {
            "ok": False,
            "codigo": resultado.motivo_codigo or "erro_previa",
            "motivo": resultado.motivo or "Não foi possível ler a prévia do canal.",
            "canal": usuario,
            "info": {},
            "posts": [],
        }
    dados = extrair_posts_preview(resultado.html or "", usuario)
    if not dados["posts"] and not dados["canal"]["nome"]:
        return {
            "ok": False,
            "codigo": "sem_previa",
            "motivo": (
                "O canal não tem prévia pública (t.me/s). Use a conta dedicada "
                "(opção B) ou trate manualmente."
            ),
            "canal": usuario,
            "info": {},
            "posts": [],
        }
    return {
        "ok": True,
        "codigo": "",
        "motivo": "",
        "metodo": "previa",
        "canal": usuario,
        "info": dados["canal"],
        "posts": dados["posts"],
    }


# --- Opcao B: conta dedicada (MTProto / Telethon) ---------------------------


def _chave_fernet():
    from cryptography.fernet import Fernet

    chave = os.getenv("TELEGRAM_SESSAO_CHAVE", "").strip()
    if not chave:
        api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
        if not api_hash:
            raise ErroTelegram(
                "Configure TELEGRAM_API_HASH ou TELEGRAM_SESSAO_CHAVE para "
                "guardar a sessão da conta dedicada."
            )
        chave = base64.urlsafe_b64encode(
            hashlib.sha256(api_hash.encode("utf-8")).digest()
        ).decode("ascii")
    try:
        return Fernet(chave.encode("ascii"))
    except Exception as erro:
        raise ErroTelegram(
            "TELEGRAM_SESSAO_CHAVE inválida: use uma chave Fernet."
        ) from erro


def criptografar_sessao(texto: str) -> str:
    return _chave_fernet().encrypt((texto or "").encode("utf-8")).decode("ascii")


def descriptografar_sessao(token: str) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return _chave_fernet().decrypt((token or "").encode("ascii")).decode("utf-8")
    except InvalidToken as erro:
        raise ErroTelegram(
            "Não foi possível abrir a sessão salva (chave diferente ou dado inválido)."
        ) from erro


def guardar_sessao(texto: str) -> None:
    """Cifra a StringSession e guarda no PostgreSQL (tabela telegram_sessao)."""
    limpo = (texto or "").strip()
    if not limpo:
        raise ValueError("Cole a sessão da conta dedicada.")
    db.salvar_sessao_telegram(criptografar_sessao(limpo))


def _sessao_em_texto() -> str:
    salva = db.obter_sessao_telegram()
    if salva and salva.get("sessao_cifrada"):
        return descriptografar_sessao(salva["sessao_cifrada"])
    return os.getenv("TELEGRAM_SESSION", "").strip()


def mtproto_configurado() -> bool:
    """Variaveis da conta dedicada presentes e sessao legivel."""
    api_id = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    if not api_id or not api_hash:
        return False
    try:
        return bool(_sessao_em_texto())
    except Exception:
        return False


def status_mtproto() -> dict:
    """Situacao para a tela, sem expor nenhum segredo."""
    salva = None
    try:
        salva = db.obter_sessao_telegram()
    except Exception:
        salva = None
    sessao_banco = bool(salva and salva.get("sessao_cifrada"))
    sessao_env = bool(os.getenv("TELEGRAM_SESSION", "").strip())
    erro_sessao = ""
    if sessao_banco:
        try:
            _sessao_em_texto()
        except Exception as erro:
            erro_sessao = str(erro)
    return {
        "api_id": bool(os.getenv("TELEGRAM_API_ID", "").strip()),
        "api_hash": bool(os.getenv("TELEGRAM_API_HASH", "").strip()),
        "sessao_banco": sessao_banco,
        "sessao_env": sessao_env,
        "sessao_atualizada_em": (salva or {}).get("atualizado_em") or "",
        "erro_sessao": erro_sessao,
        "configurado": mtproto_configurado(),
        "biblioteca": _telethon_instalada(),
    }


def _telethon_instalada() -> bool:
    try:
        import telethon  # noqa: F401
    except Exception:
        return False
    return True


def _coletar_mtproto(canal: str, limite: int | None = None) -> dict:
    """Le mensagens recentes pela API oficial com a conta dedicada."""
    usuario = normalizar_canal(canal)
    if not usuario:
        raise ErroTelegram("Canal inválido.")
    api_id_bruto = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    if not api_id_bruto or not api_hash:
        raise ErroTelegram(
            "A conta dedicada não está configurada (TELEGRAM_API_ID e TELEGRAM_API_HASH)."
        )
    try:
        api_id = int(api_id_bruto)
    except ValueError as erro:
        raise ErroTelegram("TELEGRAM_API_ID precisa ser um número.") from erro
    sessao = _sessao_em_texto()
    if not sessao:
        raise ErroTelegram(
            "A sessão da conta dedicada não está configurada. Gere a StringSession "
            "e salve em /admin/telegram ou em TELEGRAM_SESSION."
        )
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception as erro:
        raise ErroTelegram(
            "A biblioteca Telethon não está instalada no servidor."
        ) from erro

    quantidade = max(1, min(int(limite or limite_posts()), 100))

    async def _rodar():
        cliente = TelegramClient(StringSession(sessao), api_id, api_hash)
        try:
            await asyncio.wait_for(cliente.connect(), timeout=20)
            if not await cliente.is_user_authorized():
                raise ErroTelegram(
                    "A conta dedicada não está conectada: a sessão expirou ou é inválida."
                )
            entidade = await cliente.get_entity(usuario)
            mensagens = await cliente.get_messages(entidade, limit=quantidade)
        finally:
            try:
                await cliente.disconnect()
            except Exception:
                pass
        nome = str(getattr(entidade, "title", "") or "")
        inscritos = int(getattr(entidade, "participants_count", 0) or 0)
        posts = []
        for mensagem in reversed(list(mensagens or [])):
            post_id = int(getattr(mensagem, "id", 0) or 0)
            if not post_id:
                continue
            tipo_midia = ""
            if getattr(mensagem, "photo", None):
                tipo_midia = "photo"
            elif getattr(mensagem, "video", None):
                tipo_midia = "video"
            elif getattr(mensagem, "voice", None):
                tipo_midia = "audio"
            elif getattr(mensagem, "document", None):
                tipo_midia = "document"
            elif getattr(mensagem, "sticker", None):
                tipo_midia = "sticker"
            data = ""
            if getattr(mensagem, "date", None):
                data = mensagem.date.astimezone(timezone.utc).isoformat()
            posts.append(
                {
                    "post_id": post_id,
                    "link": link_do_post(usuario, post_id),
                    "data": data,
                    "texto": str(getattr(mensagem, "message", "") or "").strip()[:4000],
                    "tipo_midia": tipo_midia,
                    "visualizacoes": int(getattr(mensagem, "views", 0) or 0),
                    # Nenhuma midia e baixada aqui; so metadados e previa.
                    "miniatura_url": "",
                    "origem": "mtproto",
                }
            )
        posts.sort(key=lambda item: item["post_id"])
        return {
            "ok": True,
            "codigo": "",
            "motivo": "",
            "metodo": "mtproto",
            "canal": usuario,
            "info": {"username": usuario, "nome": nome[:200], "inscritos": inscritos},
            "posts": posts,
        }

    try:
        return asyncio.run(_rodar())
    except ErroTelegram:
        raise
    except Exception as erro:
        raise ErroTelegram(f"Falha na conta dedicada do Telegram: {erro}") from erro


def _verificar_mtproto(canal: str, post_id: int) -> str:
    """`presente`, `ausente` ou `erro` consultando a mensagem pelo ID."""
    api_id_bruto = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    if not api_id_bruto or not api_hash:
        return "erro"
    try:
        api_id = int(api_id_bruto)
        sessao = _sessao_em_texto()
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception:
        return "erro"
    if not sessao:
        return "erro"

    async def _rodar():
        cliente = TelegramClient(StringSession(sessao), api_id, api_hash)
        try:
            await asyncio.wait_for(cliente.connect(), timeout=20)
            if not await cliente.is_user_authorized():
                return "erro"
            mensagem = await cliente.get_messages(canal, ids=int(post_id))
        finally:
            try:
                await cliente.disconnect()
            except Exception:
                pass
        return "presente" if mensagem else "ausente"

    try:
        return asyncio.run(_rodar())
    except Exception:
        logger.warning("Falha ao verificar post do Telegram pela conta dedicada", exc_info=True)
        return "erro"


def coletar_canal(
    canal: str,
    *,
    usar_mtproto: bool = True,
    forcar_metodo: str = "",
) -> dict:
    """Le um canal: tenta a previa publica (A) e cai para a conta dedicada (B)."""
    usuario = normalizar_canal(canal)
    if not usuario:
        return {
            "ok": False,
            "codigo": "canal_invalido",
            "motivo": (
                "Canal inválido. Convites e grupos privados são tratamento manual."
            ),
            "canal": "",
            "info": {},
            "posts": [],
            "metodo": "",
        }
    erro_previa = {
        "codigo": "previa_desligada",
        "motivo": "A prévia pública está desligada nas configurações.",
    }
    if forcar_metodo != "mtproto" and previa_ativa():
        resultado = ler_preview(usuario)
        if resultado.get("ok"):
            return {**resultado, "metodo": "previa"}
        erro_previa = resultado
        if forcar_metodo == "previa":
            return {
                "ok": False,
                "codigo": resultado.get("codigo") or "erro_previa",
                "motivo": resultado.get("motivo") or "Não foi possível ler a prévia.",
                "canal": usuario,
                "info": {},
                "posts": [],
                "metodo": "previa",
            }
    if usar_mtproto and forcar_metodo != "previa" and mtproto_ativo():
        if mtproto_configurado():
            try:
                return _coletar_mtproto(usuario)
            except ErroTelegram as erro:
                return {
                    "ok": False,
                    "codigo": "mtproto",
                    "motivo": str(erro),
                    "motivo_previa": erro_previa.get("motivo", ""),
                    "canal": usuario,
                    "info": {},
                    "posts": [],
                    "metodo": "mtproto",
                }
        if forcar_metodo == "mtproto":
            return {
                "ok": False,
                "codigo": "mtproto_nao_configurado",
                "motivo": (
                    "A conta dedicada (opção B) não está configurada: veja "
                    "TELEGRAM_API_ID, TELEGRAM_API_HASH e a sessão em /admin/telegram."
                ),
                "canal": usuario,
                "info": {},
                "posts": [],
                "metodo": "mtproto",
            }
    motivo = erro_previa.get("motivo") or "Não foi possível ler o canal."
    if erro_previa.get("codigo") == "sem_previa" and not mtproto_configurado():
        motivo += " A conta dedicada (opção B) não está configurada."
    return {
        "ok": False,
        "codigo": erro_previa.get("codigo") or "erro",
        "motivo": motivo,
        "canal": usuario,
        "info": {},
        "posts": [],
        "metodo": "",
    }


# --- Registro e monitoramento -----------------------------------------------


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _agora_utc() -> str:
    return _agora().isoformat()


def _dia_local() -> str:
    return _agora().astimezone(FUSO).date().isoformat()


def registrar_canais_dos_resultados(resultados) -> int:
    """Canais t.me achados numa busca entram na lista como 'novo' (nao leem)."""
    total = 0
    for candidato in resultados or ():
        url = getattr(candidato, "url", "") or (
            candidato.get("url") if isinstance(candidato, dict) else ""
        )
        titulo = getattr(candidato, "titulo", "") or (
            candidato.get("titulo") if isinstance(candidato, dict) else ""
        )
        if not url or eh_link_privado(url):
            continue
        canal = canal_de_url(url)
        if not canal:
            continue
        try:
            registro = db.salvar_canal_telegram(
                canal,
                nome=(titulo or "")[:200],
                origem="resultado",
                status="novo" if not db.obter_canal_telegram(username=canal) else None,
            )
            if registro.get("criado"):
                total += 1
        except Exception:
            logger.warning("Falha ao registrar canal %s", canal, exc_info=True)
    return total


def _coletar_e_salvar_canal(canal: dict, forcar_metodo: str = "") -> dict:
    """Le um canal, guarda os posts e atualiza cursor, inscritos e atividade."""
    usuario = canal["username"]
    inicio = _agora_utc()
    resultado = coletar_canal(usuario, forcar_metodo=forcar_metodo)
    if not resultado.get("ok"):
        motivo = (resultado.get("motivo") or "Falha ao ler o canal.")[:500]
        db.atualizar_canal_telegram(
            canal["id"],
            {
                "ultima_coleta_em": inicio,
                "ultimo_erro": motivo,
                "posts_novos": 0,
            },
        )
        return {
            "ok": False,
            "canal": usuario,
            "canal_id": canal["id"],
            "motivo": motivo,
            "codigo": resultado.get("codigo") or "",
            "posts": 0,
            "novos": 0,
            "metodo": resultado.get("metodo") or "",
        }

    info = resultado.get("info") or {}
    posts = resultado.get("posts") or []
    cursor_anterior = int(canal.get("ultimo_post_id") or 0)
    ids = [int(post["post_id"]) for post in posts if int(post.get("post_id") or 0)]
    max_id = max(ids + [cursor_anterior])
    novos_posts = [post for post in posts if int(post["post_id"]) > cursor_anterior]
    for post in posts:
        try:
            db.salvar_post_telegram(canal["id"], post)
        except Exception:
            logger.warning(
                "Falha ao guardar o post %s do canal %s",
                post.get("post_id"),
                usuario,
                exc_info=True,
            )
    inscritos_anteriores = int(canal.get("inscritos") or 0)
    inscritos = int(info.get("inscritos") or 0) or inscritos_anteriores
    variacao = (inscritos - inscritos_anteriores) if inscritos_anteriores else 0
    atividade = "crescendo" if (novos_posts or variacao > 0) else "estavel"
    ultimo_post_em = canal.get("ultimo_post_em") or ""
    if posts:
        mais_recente = max(posts, key=lambda item: int(item.get("post_id") or 0))
        ultimo_post_em = (mais_recente.get("data") or "")[:40] or ultimo_post_em
    nome = (info.get("nome") or "").strip()[:200] or canal.get("nome") or ""
    db.atualizar_canal_telegram(
        canal["id"],
        {
            "nome": nome,
            "inscritos": inscritos,
            "inscritos_anterior": inscritos_anteriores,
            "variacao_inscritos": variacao,
            "posts_novos": len(novos_posts),
            "ultimo_post_id": max_id,
            "ultimo_post_em": ultimo_post_em,
            "ultima_coleta_em": inicio,
            "ultimo_erro": "",
            "metodo": resultado.get("metodo") or "",
            "atividade": atividade,
        },
    )
    return {
        "ok": True,
        "canal": usuario,
        "canal_id": canal["id"],
        "motivo": "",
        "codigo": "",
        "posts": len(posts),
        "novos": len(novos_posts),
        "primeira_leitura": cursor_anterior == 0 and bool(posts),
        "metodo": resultado.get("metodo") or "",
        "nome": nome,
        "inscritos": inscritos,
    }


def _dados_da_criadora(criadora: dict) -> dict:
    from app.core import perfis_monitorados

    criadora_id = criadora["id"]
    arrobas = perfis_monitorados.arrobas_monitoradas(criadora_id)
    if not arrobas:
        propria = (criadora.get("public_handle") or "").strip().lstrip("@")
        if propria:
            arrobas = [propria]
    variantes = perfis_monitorados.variantes_para_pontuar(criadora_id)
    nome = (criadora.get("public_name") or criadora.get("username") or "").strip()
    nome_base = variantes_nome.nome_base(arrobas) if arrobas else ""
    paginas = perfis_monitorados.paginas_para_ignorar(criadora_id)
    conta = db.dados_estrategia_do_usuario(criadora_id)
    estrategia = db.resolver_estrategia_busca(criadora_id)
    config = estrategia.get("config") or {}
    return {
        "arrobas": arrobas,
        "variantes": variantes,
        "nome": nome,
        "nome_base": nome_base,
        "paginas_oficiais": paginas,
        "termos": list(config.get("termos") or []),
        "termos_exclusao": conta.get("termos_exclusao") or [],
        "termos_contexto": conta.get("termos_contexto") or [],
        "perfil_nome": conta.get("perfil_nome") or "nao_definido",
        "sites": list(config.get("sites") or []),
        "limiar_revisao": config.get("limiar_revisao"),
        "limiar_vazamento": config.get("limiar_vazamento"),
    }


def _criadoras_elegiveis() -> list[dict]:
    """Contas com perfil ativo e autorizacao ativa, como na busca agendada."""
    from app.core import representacao

    lista = []
    for linha in db.listar_usuarios():
        usuario = dict(linha)
        if usuario.get("role") not in {"cliente", "admin"}:
            continue
        criadora_id = usuario["id"]
        try:
            perfis = db.listar_perfis_monitorados(criadora_id, status="ativo")
        except Exception:
            perfis = []
        if not perfis and not (usuario.get("public_handle") or "").strip():
            continue
        try:
            if not representacao.situacao_para_tela(criadora_id)["ativa"]:
                continue
        except Exception:
            continue
        lista.append(usuario)
    return lista


def _casar_canal_criadora(
    criadora: dict,
    canal: dict,
    execucao_id: int,
    contexto: dict | None = None,
) -> dict:
    """Transforma posts novos do canal em candidatos para uma criadora."""
    from app.core import dominios_suspeitos

    criadora_id = criadora["id"]
    cursor = db.obter_cursor_telegram(criadora_id, canal["id"])
    posts = db.listar_posts_telegram(canal["id"], depois_de=cursor, limite=200)
    if not posts:
        return {"novos": 0, "atualizados": 0, "posts": 0, "candidatos": 0}

    dados = contexto or _dados_da_criadora(criadora)
    arrobas = dados["arrobas"]
    # Canal com o mesmo @ da criadora e o canal dela: nao e vazamento.
    usuario_canal = (canal.get("username") or "").lower()
    if usuario_canal and usuario_canal in {
        (arroba or "").lower().lstrip("@") for arroba in arrobas
    }:
        db.avancar_cursor_telegram(criadora_id, canal["id"], posts[-1]["post_id"])
        return {
            "novos": 0,
            "atualizados": 0,
            "posts": len(posts),
            "candidatos": 0,
        }

    contexto_dominios = dominios_suspeitos.contexto_aprovado()
    contexto_fonte = db.contexto_tipo_fonte(criadora_id)
    agora = _agora_utc()
    nome_canal = (canal.get("nome") or "").strip() or usuario_canal
    inscritos = int(canal.get("inscritos") or 0)
    para_salvar = []
    posicoes = []
    for post in posts:
        link = post.get("link") or link_do_post(usuario_canal, post["post_id"])
        texto = (post.get("texto") or "").strip()
        resumo = " ".join(texto.split())[:180]
        titulo = f"{resumo} — {nome_canal}".strip(" —")[:500] or f"Post em @{usuario_canal}"
        trecho = texto[:4000]
        fonte = tipo_fonte.classificar(link, **contexto_fonte)
        avaliacao = pontuacao.avaliar(
            link,
            titulo,
            trecho,
            arrobas=arrobas,
            dominios_vazamento=dados["sites"],
            paginas_oficiais=dados["paginas_oficiais"],
            nome=dados["nome"],
            variantes=dados["variantes"],
            nome_base=dados["nome_base"],
            dominios_aprovados=contexto_dominios["vazamento"],
            tipos_aprovados=contexto_dominios["tipos"],
            tipo_fonte=fonte["tipo_fonte"],
            uso_misto=False,
            termos_exclusao=dados["termos_exclusao"],
            termos_contexto=dados["termos_contexto"],
            limiar_revisao=dados["limiar_revisao"],
            limiar_vazamento=dados["limiar_vazamento"],
        )
        posicoes.append({"url": link, "posicao": len(posicoes) + 1})
        if avaliacao["classificacao"] == "oficial":
            continue
        if not avaliacao.get("sinal_identidade"):
            continue
        limiar = dados["limiar_revisao"]
        if limiar is None:
            limiar = pontuacao.limiar_revisao()
        if int(avaliacao["nota"]) < int(limiar):
            continue
        para_salvar.append(
            {
                "url_normalizada": link,
                "dominio": "t.me",
                "titulo": titulo,
                "trecho": trecho,
                "miniatura_url": post.get("miniatura_url") or "",
                "provedor": "telegram",
                "origem": "t.me",
                "nota": avaliacao["nota"],
                "motivos": avaliacao["motivos"],
                "classificacao": avaliacao["classificacao"],
                "chave_grupo": "",
                "tipo_fonte": fonte,
                "resposta_bruta": {
                    "telegram": True,
                    "canal": usuario_canal,
                    "canal_url": link_do_canal(usuario_canal),
                    "canal_nome": nome_canal,
                    "inscritos": inscritos,
                    "post_id": int(post["post_id"]),
                    "link": link,
                    "data_post": post.get("data_post") or "",
                    "visto_em": agora,
                    "visualizacoes": int(post.get("visualizacoes") or 0),
                    "tipo_midia": post.get("tipo_midia") or "",
                    "origem_leitura": post.get("origem") or "",
                },
            }
        )
    log_id = None
    try:
        log_id = db.registrar_consulta_log(
            execucao_id,
            "telegram",
            f"Telegram: @{usuario_canal}",
            {"canal": usuario_canal, "metodo": canal.get("metodo") or ""},
            posicoes,
            {"canal": usuario_canal, "posts": len(posts)},
            provedor="telegram",
            modo="continuo",
            chamadas=1,
            resultados=len(posts),
            candidatos=len(para_salvar),
        )
    except TypeError:
        log_id = None
    except Exception:
        logger.warning("Falha ao registrar a consulta do Telegram", exc_info=True)
        log_id = None
    for item in para_salvar:
        item["consulta_log_id"] = log_id
    novos, atualizados = db.salvar_candidatos_busca(
        criadora_id, execucao_id, para_salvar
    )
    db.avancar_cursor_telegram(criadora_id, canal["id"], posts[-1]["post_id"])
    return {
        "novos": novos,
        "atualizados": atualizados,
        "posts": len(posts),
        "candidatos": len(para_salvar),
    }


def _pos_busca(criadora_id: int, execucao_id: int) -> None:
    """Mesmo pos-busca da busca normal: imagens e validacao, so com consentimento."""
    try:
        from app.core import candidatos_imagem, validacao_imagem

        candidatos_imagem.enfileirar_da_execucao(criadora_id, execucao_id)
        candidatos_imagem.processar_pendentes(criadora_id)
        validacao_imagem.avaliar_pendentes(criadora_id)
    except Exception:
        logger.exception("Falha no pós-busca do Telegram para a criadora %s", criadora_id)


def processar_para_criadora(
    criadora_id: int,
    *,
    execucao_id: int | None = None,
    forcar_metodo: str = "",
    canais: list[dict] | None = None,
    pausa: bool = True,
) -> dict:
    """Le os canais monitorados e casa os posts novos com uma criadora.

    Chamado pelo fluxo de busca quando o provedor Telegram esta ligado e pelo
    agendador. Reaproveita a execucao existente quando `execucao_id` vem de
    fora; senao cria e fecha uma execucao propria com provedor 'telegram'.
    """
    if not ativo():
        return {
            "ok": False,
            "motivo": "O Telegram está desligado nas configurações.",
            "canais": 0,
            "posts": 0,
            "novos": 0,
            "atualizados": 0,
            "erros": [],
        }
    from app.core import representacao

    criadora_linha = db.obter_usuario_por_id(criadora_id)
    if not criadora_linha:
        return {
            "ok": False,
            "motivo": "Conta não encontrada.",
            "canais": 0,
            "posts": 0,
            "novos": 0,
            "atualizados": 0,
            "erros": [],
        }
    criadora = dict(criadora_linha)
    if not representacao.situacao_para_tela(criadora_id)["ativa"]:
        return {
            "ok": False,
            "motivo": "Aguardando ativação da autorização: o Telegram começa quando o contrato estiver ativo.",
            "canais": 0,
            "posts": 0,
            "novos": 0,
            "atualizados": 0,
            "erros": [],
        }
    lista_canais = canais if canais is not None else db.listar_canais_telegram("monitorando")
    if not lista_canais:
        return {
            "ok": True,
            "motivo": "",
            "canais": 0,
            "posts": 0,
            "novos": 0,
            "atualizados": 0,
            "erros": [],
        }
    propria = execucao_id is None
    if propria:
        execucao_id = db.criar_busca_execucao(
            criadora_id,
            "telegram",
            ["telegram"],
            status="rodando",
            origem="telegram",
        )
    contexto = _dados_da_criadora(criadora)
    total_novos = total_atualizados = total_posts = total_candidatos = 0
    erros: list[str] = []
    lidos = 0
    for indice, canal in enumerate(lista_canais):
        leitura = _coletar_e_salvar_canal(canal, forcar_metodo=forcar_metodo)
        if leitura.get("ok"):
            lidos += 1
        else:
            erros.append(f"@{canal['username']}: {leitura.get('motivo') or 'falha'}")
        atual = db.obter_canal_telegram(canal_id=canal["id"]) or canal
        try:
            resultado = _casar_canal_criadora(
                criadora, atual, execucao_id, contexto=contexto
            )
        except Exception as erro:
            logger.exception("Falha ao casar posts do canal %s", canal["username"])
            erros.append(f"@{canal['username']}: {erro}")
            resultado = {"novos": 0, "atualizados": 0, "posts": 0, "candidatos": 0}
        total_novos += resultado["novos"]
        total_atualizados += resultado["atualizados"]
        total_posts += resultado["posts"]
        total_candidatos += resultado["candidatos"]
        if pausa and indice < len(lista_canais) - 1:
            espera = pausa_entre_canais()
            if espera:
                time.sleep(espera)
    resumo = {
        "canais": lidos,
        "posts": total_posts,
        "candidatos": total_candidatos,
        "novos": total_novos,
        "atualizados": total_atualizados,
        "erros": erros,
    }
    if propria:
        db.finalizar_busca_execucao(
            execucao_id,
            status="concluida" if not erros or total_posts else "avisos",
            resumo=resumo,
            erro="; ".join(erros)[:2000],
        )
        if total_candidatos:
            _pos_busca(criadora_id, execucao_id)
    return {"ok": True, "motivo": "", **resumo}


def processar_canais(limite: int | None = None, pausa: bool = True) -> dict:
    """Rotina do agendador: le os canais vencidos e casa posts com criadoras."""
    if not ativo():
        return {
            "executado": False,
            "motivo": "Telegram desligado nas configurações.",
            "canais": 0,
            "lidos": 0,
            "posts_novos": 0,
            "candidatos": 0,
            "erros": [],
        }
    canais = db.listar_canais_telegram_para_coleta(
        intervalo_minutos(), limite or max_canais_por_ciclo()
    )
    resumo = {
        "executado": True,
        "canais": len(canais),
        "lidos": 0,
        "posts_novos": 0,
        "candidatos": 0,
        "erros": [],
        "detalhes": [],
        "criadoras": 0,
    }
    if not canais:
        return resumo
    lidos: list[dict] = []
    for indice, canal in enumerate(canais):
        leitura = _coletar_e_salvar_canal(canal)
        resumo["detalhes"].append(leitura)
        if leitura.get("ok"):
            resumo["lidos"] += 1
            resumo["posts_novos"] += int(leitura.get("novos") or 0)
            atual = db.obter_canal_telegram(canal_id=canal["id"])
            if atual:
                lidos.append(atual)
        else:
            resumo["erros"].append(
                f"@{canal['username']}: {leitura.get('motivo') or 'falha'}"
            )
        if pausa and indice < len(canais) - 1:
            espera = pausa_entre_canais()
            if espera:
                time.sleep(espera)
    if not lidos:
        return resumo
    for criadora in _criadoras_elegiveis():
        try:
            tem_novos = any(
                db.listar_posts_telegram(
                    canal["id"],
                    depois_de=db.obter_cursor_telegram(criadora["id"], canal["id"]),
                    limite=1,
                )
                for canal in lidos
            )
            if not tem_novos:
                continue
            execucao_id = db.criar_busca_execucao(
                criadora["id"],
                "telegram",
                ["telegram"],
                status="rodando",
                origem="agendada",
            )
            contexto = _dados_da_criadora(criadora)
            total = {"novos": 0, "atualizados": 0, "posts": 0, "candidatos": 0}
            for canal in lidos:
                parcial = _casar_canal_criadora(
                    criadora, canal, execucao_id, contexto=contexto
                )
                for chave in total:
                    total[chave] += parcial[chave]
            db.finalizar_busca_execucao(
                execucao_id,
                status="concluida" if total["posts"] else "avisos",
                resumo=total,
            )
            if total["candidatos"]:
                _pos_busca(criadora["id"], execucao_id)
            resumo["candidatos"] += total["novos"]
            resumo["criadoras"] += 1
        except Exception:
            logger.exception(
                "Falha ao casar posts do Telegram com a criadora %s",
                criadora.get("id"),
            )
            continue
    return resumo


def ler_canal_agora(canal_id: int, forcar_metodo: str = "") -> dict:
    """Botao manual: le um canal e ja casa com as criadoras elegiveis."""
    canal = db.obter_canal_telegram(canal_id=canal_id)
    if not canal:
        raise LookupError("Canal não encontrado.")
    leitura = _coletar_e_salvar_canal(canal, forcar_metodo=forcar_metodo)
    if not leitura.get("ok"):
        return {"ok": False, "motivo": leitura.get("motivo") or "Falha ao ler o canal."}
    atual = db.obter_canal_telegram(canal_id=canal_id) or canal
    total_novos = total_atualizados = 0
    for criadora in _criadoras_elegiveis():
        try:
            if not db.listar_posts_telegram(
                canal_id,
                depois_de=db.obter_cursor_telegram(criadora["id"], canal_id),
                limite=1,
            ):
                continue
            execucao_id = db.criar_busca_execucao(
                criadora["id"],
                "telegram",
                ["telegram"],
                status="rodando",
                origem="manual",
            )
            resultado = _casar_canal_criadora(criadora, atual, execucao_id)
            db.finalizar_busca_execucao(
                execucao_id,
                status="concluida" if resultado["posts"] else "avisos",
                resumo=resultado,
            )
            if resultado["candidatos"]:
                _pos_busca(criadora["id"], execucao_id)
            total_novos += resultado["novos"]
            total_atualizados += resultado["atualizados"]
        except Exception:
            logger.exception("Falha ao casar canal %s com criadora", canal_id)
    return {
        "ok": True,
        "canal": atual["username"],
        "posts": leitura.get("posts", 0),
        "novos": leitura.get("novos", 0),
        "candidatos_novos": total_novos,
        "candidatos_atualizados": total_atualizados,
        "metodo": leitura.get("metodo") or "",
        "primeira_leitura": bool(leitura.get("primeira_leitura")),
    }


def atualizar_dados_canal(canal_id: int) -> dict:
    """So atualiza nome e inscritos pela previa/conta, sem casar posts."""
    canal = db.obter_canal_telegram(canal_id=canal_id)
    if not canal:
        raise LookupError("Canal não encontrado.")
    resultado = coletar_canal(canal["username"])
    if not resultado.get("ok"):
        db.atualizar_canal_telegram(
            canal_id,
            {
                "ultima_coleta_em": _agora_utc(),
                "ultimo_erro": (resultado.get("motivo") or "")[:500],
            },
        )
        return {"ok": False, "motivo": resultado.get("motivo") or "Falha ao ler o canal."}
    info = resultado.get("info") or {}
    inscritos = int(info.get("inscritos") or 0)
    anteriores = int(canal.get("inscritos") or 0)
    variacao = (inscritos - anteriores) if anteriores and inscritos else 0
    campos = {
        "ultima_coleta_em": _agora_utc(),
        "ultimo_erro": "",
        "metodo": resultado.get("metodo") or "",
    }
    if (info.get("nome") or "").strip():
        campos["nome"] = info["nome"].strip()[:200]
    if inscritos:
        campos["inscritos"] = inscritos
        campos["inscritos_anterior"] = anteriores
        campos["variacao_inscritos"] = variacao
    if variacao > 0:
        campos["atividade"] = "crescendo"
    db.atualizar_canal_telegram(canal_id, campos)
    return {"ok": True, "metodo": resultado.get("metodo") or ""}


# --- Descoberta de canais ---------------------------------------------------


def consultas_descoberta(
    arrobas,
    nome: str = "",
    variantes=(),
    termos=(),
    termos_exclusao=(),
    termos_contexto=(),
    limite: int | None = None,
) -> list[str]:
    """Consultas site:t.me com @, nome e variacoes, com contexto e exclusoes."""
    from app.core import consultas_vazamento

    teto = limite or max_descoberta_consultas()
    arrobas_limpas = []
    for arroba in arrobas or ():
        valor = " ".join(str(arroba or "").split()).lstrip("@")
        if valor and valor.lower() not in {a.lower() for a in arrobas_limpas}:
            arrobas_limpas.append(valor)
    arrobas_limpas = arrobas_limpas[:2]
    termos_limpos = [str(t).strip() for t in termos or () if str(t).strip()][:2]
    nome = " ".join((nome or "").split())
    consultas: list[str] = []

    def adicionar(consulta: str) -> None:
        base = " ".join((consulta or "").split())
        if not base:
            return
        texto, _cortada = consultas_vazamento._complementar(
            base,
            contexto=termos_contexto or (),
            exclusoes=termos_exclusao or (),
        )
        if texto.lower() not in {c.lower() for c in consultas}:
            consultas.append(texto)

    for termo in termos_limpos:
        for arroba in arrobas_limpas:
            adicionar(f'site:t.me "@{arroba}" {termo}')
    for arroba in arrobas_limpas:
        adicionar(f'site:t.me "@{arroba}"')
    if nome:
        adicionar(f'site:t.me "{nome}"')
        for termo in termos_limpos[:1]:
            adicionar(f'site:t.me "{nome}" {termo}')
    for variante in [str(v).strip() for v in variantes or () if len(str(v).strip()) >= 4][:2]:
        adicionar(f'site:t.me "{variante}"')
    return consultas[:teto]


def descobrir_canais(
    criadora_id: int,
    *,
    limite_consultas: int | None = None,
    enriquecer: int = 5,
    ator: dict | None = None,
    ip: str = "",
) -> dict:
    """Busca canais com site:t.me + @/nome/variações via TinyFish."""
    from app.core import busca_provedores

    usuario = db.obter_usuario_por_id(criadora_id)
    if not usuario:
        raise LookupError("Criadora não encontrada.")
    if not busca_provedores.configurado("tinyfish"):
        return {
            "ok": False,
            "motivo": "Configure TINYFISH_API_KEY no servidor para descobrir canais.",
            "consultas": 0,
            "criados": 0,
            "atualizados": 0,
            "encontrados": 0,
            "erros": [],
        }
    dados = _dados_da_criadora(dict(usuario))
    consultas = consultas_descoberta(
        dados["arrobas"],
        dados["nome"],
        dados["variantes"],
        dados["termos"],
        dados["termos_exclusao"],
        dados["termos_contexto"],
        limite=limite_consultas,
    )
    achados: dict[str, str] = {}
    erros: list[str] = []
    for consulta in consultas:
        try:
            resultados = busca_provedores.buscar("tinyfish", consulta)
        except Exception as erro:
            erros.append(f"{consulta[:80]}: {erro}")
            continue
        for candidato in resultados:
            if eh_link_privado(candidato.url):
                continue
            canal = canal_de_url(candidato.url)
            if not canal:
                continue
            titulo = re.sub(
                r"(?i)^telegram\s*[:–\-]\s*", "", (candidato.titulo or "").strip()
            ).strip()
            achados.setdefault(canal, titulo[:200] or canal)
    criados = atualizados = 0
    novos_enriquecer: list[str] = []
    for canal, nome in achados.items():
        existente = db.obter_canal_telegram(username=canal)
        try:
            registro = db.salvar_canal_telegram(
                canal,
                nome=nome,
                origem="descoberta",
                criadora_id=criadora_id,
                status="novo" if existente is None else None,
            )
        except Exception:
            logger.warning("Falha ao salvar canal descoberto %s", canal, exc_info=True)
            continue
        if registro.get("criado"):
            criados += 1
            novos_enriquecer.append(canal)
        else:
            atualizados += 1
    enriquecidos = 0
    for indice, canal in enumerate(novos_enriquecer[: max(0, int(enriquecer or 0))]):
        resultado = ler_preview(canal)
        if resultado.get("ok"):
            info = resultado.get("info") or {}
            campos = {}
            if (info.get("nome") or "").strip():
                campos["nome"] = info["nome"].strip()[:200]
            if int(info.get("inscritos") or 0):
                campos["inscritos"] = int(info["inscritos"])
            if campos:
                atual = db.obter_canal_telegram(username=canal)
                if atual:
                    db.atualizar_canal_telegram(atual["id"], campos)
                    enriquecidos += 1
        if indice < len(novos_enriquecer[: max(0, int(enriquecer or 0))]) - 1:
            espera = pausa_entre_canais()
            if espera:
                time.sleep(espera)
    try:
        db.registrar_auditoria(
            "telegram_descoberta",
            actor=ator,
            alvo_tipo="criadora",
            alvo_id=criadora_id,
            detalhe=(
                f"{len(consultas)} consulta(s) · {len(achados)} canal(is) · "
                f"{criados} novo(s)"
            ),
            ip=ip,
        )
    except Exception:
        pass
    return {
        "ok": True,
        "motivo": "",
        "consultas": len(consultas),
        "encontrados": len(achados),
        "criados": criados,
        "atualizados": atualizados,
        "enriquecidos": enriquecidos,
        "erros": erros,
        "canais": sorted(achados),
    }


# --- Denuncias e acompanhamento ---------------------------------------------


def _proxima_checagem(agora: datetime | None = None) -> str:
    base = agora or _agora()
    return (base + timedelta(days=dias_rechecagem())).isoformat()


def _destinatario_da_denuncia(tipo: str, destinatario: str = "") -> str:
    if (destinatario or "").strip():
        return destinatario.strip()[:120]
    return DESTINOS_DENUNCIA.get(tipo, "")


def registrar_denuncia(
    criadora_id: int,
    *,
    leak_id: int | None = None,
    post_url: str = "",
    canal: str = "",
    tipo: str = "dmca",
    status: str = "registrada",
    observacao: str = "",
    ator: dict | None = None,
    ip: str = "",
) -> dict:
    """Registra a denuncia (nao envia nada) e agenda a primeira reconferencia."""
    tipo = (tipo or "dmca").strip().lower()
    if tipo not in TIPOS_DENUNCIA:
        raise ValueError("Tipo de denúncia inválido.")
    status = (status or "registrada").strip().lower()
    if status not in STATUS_DENUNCIA:
        raise ValueError("Status de denúncia inválido.")
    post_url = (post_url or "").strip()
    link_canal, post_id = post_telegram(post_url)
    canal_limpo = (canal or "").strip()
    if link_canal:
        canal_limpo = link_canal
        post_url = link_do_post(link_canal, post_id)
    else:
        canal_limpo = normalizar_canal(canal_limpo)
    if not post_url and not canal_limpo:
        raise ValueError("Informe o link do post ou o canal do Telegram.")
    destinatario = _destinatario_da_denuncia(tipo)
    proxima = _proxima_checagem() if status in {"registrada", "enviada"} else None
    denuncia_id = db.criar_denuncia_telegram(
        criadora_id,
        leak_id=leak_id,
        canal=canal_limpo,
        post_url=post_url,
        tipo=tipo,
        destinatario=destinatario,
        status=status,
        proxima_checagem_em=proxima,
        observacao=observacao,
    )
    try:
        db.registrar_auditoria(
            "telegram_denuncia_registrada",
            actor=ator,
            alvo_tipo="denuncia",
            alvo_id=denuncia_id,
            detalhe=f"tipo={tipo}; canal={canal_limpo or '-'}; status={status}",
            ip=ip,
            em_nome_de=criadora_id,
            canal="telegram",
            resultado=status,
        )
    except Exception:
        pass
    return db.obter_denuncia_telegram(denuncia_id) or {"id": denuncia_id}


def atualizar_status_denuncia(
    denuncia_id: int,
    status: str,
    *,
    nota: str = "",
    ator: dict | None = None,
    ip: str = "",
) -> dict:
    denuncia = db.obter_denuncia_telegram(denuncia_id)
    if not denuncia:
        raise LookupError("Denúncia não encontrada.")
    status = (status or "").strip().lower()
    if status not in STATUS_DENUNCIA:
        raise ValueError("Status de denúncia inválido.")
    campos = {"status": status}
    if status in {"registrada", "enviada"}:
        campos["proxima_checagem_em"] = _proxima_checagem()
    elif status in {"removida", "sem_resposta"}:
        campos["proxima_checagem_em"] = None
    if (nota or "").strip():
        anterior = (denuncia.get("observacao") or "").strip()
        campos["observacao"] = (anterior + "\n" + nota.strip()).strip()[:1000]
    db.atualizar_denuncia_telegram(denuncia_id, campos)
    try:
        db.registrar_auditoria(
            "telegram_denuncia_status",
            actor=ator,
            alvo_tipo="denuncia",
            alvo_id=denuncia_id,
            detalhe=f"{denuncia.get('status')} -> {status}" + (f"; {nota}" if nota else ""),
            ip=ip,
            em_nome_de=denuncia.get("criadora_id"),
            canal="telegram",
            resultado=status,
        )
    except Exception:
        pass
    return db.obter_denuncia_telegram(denuncia_id) or denuncia


def verificar_post(url: str) -> dict:
    """Confere se o post ainda aparece. Nunca muda status sozinho."""
    canal, post_id = post_telegram(url)
    if not canal or not post_id:
        return {
            "resultado": "manual",
            "metodo": "",
            "motivo": (
                "Link de grupo privado, convite ou canal sem post: tratamento manual."
            ),
        }
    if not previa_ativa() and not mtproto_configurado():
        return {"resultado": "nao_verificavel", "metodo": "", "motivo": "Leitura desligada."}
    if previa_ativa():
        leitura = ler_preview(canal)
        if leitura.get("ok"):
            ids = {int(p["post_id"]) for p in leitura.get("posts") or []}
            if post_id in ids:
                return {"resultado": "presente", "metodo": "previa", "motivo": ""}
            antes = ler_preview(canal, antes_de=post_id + 1)
            if antes.get("ok"):
                ids_antes = {int(p["post_id"]) for p in antes.get("posts") or []}
                if post_id in ids_antes:
                    return {"resultado": "presente", "metodo": "previa", "motivo": ""}
                return {"resultado": "ausente", "metodo": "previa", "motivo": ""}
            return {
                "resultado": "presente",
                "metodo": "previa",
                "motivo": "",
            }
    if mtproto_ativo() and mtproto_configurado():
        resultado = _verificar_mtproto(canal, post_id)
        if resultado in {"presente", "ausente"}:
            return {"resultado": resultado, "metodo": "mtproto", "motivo": ""}
    return {
        "resultado": "nao_verificavel",
        "metodo": "",
        "motivo": "Não foi possível conferir o post agora (prévia e conta dedicada indisponíveis).",
    }


def verificar_denuncia(
    denuncia_id: int, *, ator: dict | None = None, ip: str = ""
) -> dict:
    """Reconfere o link, grava o resultado e avisa o operador se continua no ar."""
    denuncia = db.obter_denuncia_telegram(denuncia_id)
    if not denuncia:
        raise LookupError("Denúncia não encontrada.")
    agora = _agora_utc()
    checagem = verificar_post(denuncia.get("post_url") or "")
    resultado = checagem.get("resultado") or "nao_verificavel"
    campos = {
        "ultima_checagem_em": agora,
        "checagem_resultado": resultado,
    }
    if denuncia.get("status") in {"registrada", "enviada"}:
        campos["proxima_checagem_em"] = _proxima_checagem()
    db.atualizar_denuncia_telegram(denuncia_id, campos)
    if resultado == "presente" and denuncia.get("status") == "enviada":
        try:
            db.notificar_operadores_da_criadora(
                denuncia["criadora_id"],
                "telegram_denuncia",
                (
                    "Uma denúncia do Telegram marcada como enviada ainda está no ar "
                    f"({denuncia.get('post_url') or denuncia.get('canal')}). "
                    "Considere reenviar o e-mail."
                ),
            )
        except Exception:
            logger.warning("Não foi possível avisar o operador sobre a denúncia", exc_info=True)
    try:
        db.registrar_auditoria(
            "telegram_denuncia_checagem",
            actor=ator,
            alvo_tipo="denuncia",
            alvo_id=denuncia_id,
            detalhe=f"resultado={resultado}; metodo={checagem.get('metodo') or '-'}",
            ip=ip,
            em_nome_de=denuncia.get("criadora_id"),
            canal="telegram",
            resultado=resultado,
        )
    except Exception:
        pass
    return {**denuncia, **campos, "resultado": resultado, "detalhe": checagem}


def verificar_denuncias_pendentes(limite: int | None = None) -> dict:
    pendentes = db.listar_denuncias_telegram(
        para_checar=True, limite=limite or max_checagens_por_dia()
    )
    resultados = []
    for denuncia in pendentes:
        try:
            resultado = verificar_denuncia(denuncia["id"])
            resultados.append(
                {
                    "id": denuncia["id"],
                    "resultado": resultado.get("resultado", ""),
                }
            )
        except Exception:
            logger.exception("Falha ao reconferir denúncia %s", denuncia.get("id"))
    return {"checadas": len(resultados), "resultados": resultados}


def rotina_diaria() -> dict:
    """Uma vez por dia: reconfere as denuncias do Telegram vencidas."""
    dia = _dia_local()
    if not db.reservar_rotina_diaria("telegram_rotina_dia", dia):
        return {"executada": False, "checadas": 0, "resultados": []}
    checagens = verificar_denuncias_pendentes()
    return {"executada": True, **checagens}


def situacao() -> dict:
    """Resumo para a tela de administracao do Telegram."""
    return {
        "ativo": ativo(),
        "previa_ativa": previa_ativa(),
        "mtproto_ativo": mtproto_ativo(),
        "mtproto": status_mtproto(),
        "canais": db.contar_canais_telegram(),
        "posts": db.contar_posts_telegram(),
        "denuncias": db.contar_denuncias_telegram_por_status(),
        "intervalo_minutos": intervalo_minutos(),
        "pausa": pausa_entre_canais(),
        "dias_rechecagem": dias_rechecagem(),
        "aviso_telegram": AVISO_TELEGRAM,
        "aviso_grupo_pago": AVISO_GRUPO_PAGO,
        "aviso_denuncia": AVISO_DENUNCIA,
        "orientacao_menores": ORIENTACAO_MENORES,
        "status_canal": STATUS_CANAL,
        "status_denuncia": STATUS_DENUNCIA,
        "tipos_denuncia": TIPOS_DENUNCIA,
        "destinos": DESTINOS_DENUNCIA,
    }
