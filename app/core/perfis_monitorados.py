"""Perfis e variantes que a criadora configura, e as páginas oficiais automáticas.

Este modulo so orquestra: validacao/normalizacao dos dados e o estado do
onboarding. A persistencia fica em `app.db` e a geracao das variantes continua
em `app.core.variantes_nome` (nada foi reimplementado).
"""

import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from app import db
from app.core import pontuacao, variantes_nome

# Plataformas com perfil publico que a busca sabe reconhecer como oficial.
PLATAFORMAS = {
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "x": "X (Twitter)",
    "youtube": "YouTube",
    "onlyfans": "OnlyFans",
    "privacy": "Privacy",
    "fatalfans": "Fatal Fans",
    "fansly": "Fansly",
    "telegram": "Telegram",
    "linktree": "Linktree",
    "threads": "Threads",
    "facebook": "Facebook",
    "twitch": "Twitch",
    "kick": "Kick",
    "snapchat": "Snapchat",
    "bluesky": "Bluesky",
}

MODELOS_DE_URL = {
    "instagram": "https://instagram.com/{}",
    "tiktok": "https://tiktok.com/@{}",
    "x": "https://x.com/{}",
    "youtube": "https://youtube.com/@{}",
    "onlyfans": "https://onlyfans.com/{}",
    "privacy": "https://privacy.com.br/@{}",
    "fatalfans": "https://fatalfans.com/{}",
    "fansly": "https://fansly.com/{}",
    "telegram": "https://t.me/{}",
    "linktree": "https://linktr.ee/{}",
    "threads": "https://threads.net/@{}",
    "facebook": "https://facebook.com/{}",
    "twitch": "https://twitch.tv/{}",
    "kick": "https://kick.com/{}",
    "snapchat": "https://snapchat.com/add/{}",
    "bluesky": "https://bsky.app/profile/{}",
}

_ARROBA_VALIDA = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,29})[a-z0-9]$")

# Plataformas oferecidas no cadastro, na ordem em que a criadora as usa.
# O dicionario completo acima continua valendo para contas ja cadastradas.
PLATAFORMAS_OFERECIDAS = {
    "instagram": "Instagram",
    "privacy": "Privacy",
    "x": "X (Twitter)",
    "fatalfans": "Fatal Fans",
    "tiktok": "TikTok",
}

# Perfil e paginas sao a mesma coisa: nao existe um passo separado so para site.
# O ultimo passo e o aceite que libera o monitoramento e dispara a busca.
PASSOS = (
    (1, "Seu perfil e suas páginas", "Suas contas e as páginas que são suas"),
    (2, "Como seu nome aparece", "As formas do seu nome nos títulos"),
    (3, "Suas imagens", "Comparar fotos e rosto, se você quiser"),
    (4, "Autorizar e buscar", "Confira, autorize e a busca começa"),
)


def _chave_estado(nome: str, criadora_id: int) -> str:
    return f"{nome}:{criadora_id}"


def normalizar_arroba(arroba: str) -> str:
    """Arroba minusculo, sem @ e sem espacos."""
    return (arroba or "").strip().lstrip("@").strip().lower()


def validar_arroba(plataforma: str, arroba: str) -> str:
    plataforma = (plataforma or "").strip().lower()
    if plataforma not in PLATAFORMAS:
        raise ValueError("Plataforma desconhecida.")
    normalizado = normalizar_arroba(arroba)
    if not normalizado:
        raise ValueError("Informe a arroba do perfil.")
    if not _ARROBA_VALIDA.match(normalizado):
        raise ValueError(
            "A arroba deve ter de 2 a 31 caracteres, usando letras, números, "
            "ponto, hífen ou sublinhado."
        )
    return normalizado


def url_do_perfil(plataforma: str, arroba: str) -> str:
    modelo = MODELOS_DE_URL.get((plataforma or "").lower())
    if not modelo:
        return ""
    return modelo.format(arroba)


def normalizar_pagina(url: str) -> tuple[str, str]:
    """(url normalizada, dominio). Levanta ValueError se a URL nao servir.

    Parametros de consulta e fragmento saem: a pagina oficial e a mesma
    independentemente do `?hl=pt` que o navegador acrescenta.
    """
    normalizada = pontuacao.normalizar_url(url)
    if normalizada:
        partes = urlparse(normalizada)
        normalizada = f"{partes.scheme}://{partes.netloc}{partes.path.rstrip('/')}"
    dominio = pontuacao.dominio_de(normalizada)
    if not normalizada or not dominio:
        raise ValueError("Informe uma URL pública válida, como https://seu-site.com.")
    if len(normalizada) > 500:
        raise ValueError("URL longa demais.")
    return normalizada, dominio


def salvar_perfil(criadora_id: int, plataforma: str, arroba: str) -> bool:
    """Cria ou reativa um perfil monitorado. False quando ja existia ativo."""
    arroba = validar_arroba(plataforma, arroba)
    existentes = db.listar_perfis_monitorados(criadora_id)
    for perfil in existentes:
        if (perfil["plataforma"], perfil["arroba"]) == (plataforma, arroba):
            if perfil["status"] != "ativo":
                db.atualizar_status_perfil_monitorado(perfil["id"], criadora_id, "ativo")
                return True
            return False
    limite = db.limite_perfis_monitorados(criadora_id)
    if len(existentes) >= limite:
        raise ValueError(
            f"O limite de {limite} perfis monitorados "
            "já foi atingido. Remova um perfil ou pause antes de adicionar outro."
        )
    db.adicionar_perfil_monitorado(criadora_id, plataforma, arroba)
    return True


def arrobas_monitoradas(criadora_id: int, apenas_ativos: bool = True) -> list[str]:
    status = "ativo" if apenas_ativos else None
    return [
        perfil["arroba"]
        for perfil in db.listar_perfis_monitorados(criadora_id, status=status)
    ]


def sugerir_variantes(criadora_id: int) -> list[str]:
    """Variantes geradas a partir das arrobas monitoradas.

    Reaproveita `variantes_nome.variantes_dos_arrobas`; quando nao ha perfil
    configurado ainda, usa o @ do cadastro para nao deixar o passo vazio.
    """
    arrobas = arrobas_monitoradas(criadora_id)
    if not arrobas:
        usuario = db.obter_usuario_por_id(criadora_id)
        if usuario and usuario["public_handle"]:
            arrobas = [usuario["public_handle"]]
    return variantes_nome.variantes_dos_arrobas(arrobas)


def salvar_variantes(criadora_id: int, textos, origem: str = "gerada") -> int:
    """Grava variantes novas e devolve quantas entraram."""
    total = 0
    for texto in textos:
        limpo = " ".join((texto or "").split()).lower()
        if not limpo or len(limpo) < 2 or len(limpo) > 80:
            continue
        if db.adicionar_variante_nome(criadora_id, limpo, origem=origem):
            total += 1
    return total


def salvar_pagina(criadora_id: int, url: str, origem: str = "manual") -> None:
    """Guarda uma página oficial da própria criadora."""
    normalizada, dominio = normalizar_pagina(url)
    db.adicionar_pagina_oficial(criadora_id, normalizada, dominio, origem)


def variantes_para_pontuar(criadora_id: int) -> list[str]:
    """Apenas as variantes ativas; contas sem onboarding seguem como antes."""
    linhas = db.listar_variantes_nome(criadora_id)
    if not linhas:
        return variantes_nome.variantes_dos_arrobas(arrobas_monitoradas(criadora_id))
    return [linha["texto"] for linha in linhas if int(linha["ativo"] or 0)]


def paginas_para_ignorar(criadora_id: int) -> list[str]:
    return [pagina["url"] for pagina in db.listar_paginas_oficiais(criadora_id)]


def estado(criadora_id: int) -> dict:
    """Progresso do onboarding: dados salvos e o passo em que ela parou."""
    perfis = db.listar_perfis_monitorados(criadora_id)
    variantes = db.listar_variantes_nome(criadora_id)
    paginas = db.listar_paginas_oficiais(criadora_id)
    usuario = db.obter_usuario_por_id(criadora_id)
    nome = (dict(usuario).get("public_name") or "").strip() if usuario else ""
    registro = db.obter_onboarding_estado(criadora_id) or {}

    variantes_vistas = bool(
        db.obter_configuracao(_chave_estado("onboarding_variantes_vistas", criadora_id))
    )
    paginas_vistas = bool(
        db.obter_configuracao(_chave_estado("onboarding_paginas_vistas", criadora_id))
    )
    imagens_vistas = bool(
        db.obter_configuracao(_chave_estado("onboarding_imagens_vistas", criadora_id))
    )
    consentimento_imagem = bool(db.consentimento_ativo(criadora_id, "imagem"))
    concluido = bool(registro.get("concluido_em")) or bool(
        db.obter_configuracao(_chave_estado("onboarding_concluido", criadora_id))
    )

    # As páginas oficiais fazem parte do passo 1 (perfil e páginas são a
    # mesma coisa); só o perfil e o nome são obrigatórios para concluí-lo.
    # O passo das imagens é opcional: consentir ou pular conta como visto.
    status = {
        1: bool(perfis) and bool(nome),
        2: bool(variantes) or variantes_vistas,
        3: consentimento_imagem or imagens_vistas,
        4: concluido,
    }
    passos = [
        {
            "numero": numero,
            "titulo": titulo,
            "descricao": descricao,
            "concluido": status[numero],
        }
        for numero, titulo, descricao in PASSOS
    ]
    try:
        atual = int(registro.get("passo_atual") or 0)
    except (TypeError, ValueError):
        atual = 0
    if atual not in status or status.get(atual):
        atual = next((numero for numero, pronto in status.items() if not pronto), 4)
    return {
        "passos": passos,
        "atual": atual,
        "concluido": concluido,
        "perfis": perfis,
        "variantes": variantes,
        "paginas": paginas,
    }


def salvar_passo(criadora_id: int, passo: int) -> None:
    """Guarda em que passo ela está para retomar depois."""
    db.salvar_onboarding_estado(criadora_id, passo_atual=passo)


def concluir(criadora_id: int) -> None:
    db.concluir_onboarding_estado(criadora_id)
    db.registrar_onboarding_evento(criadora_id, len(PASSOS) + 1, "concluido")
    db.salvar_configuracao(
        _chave_estado("onboarding_concluido", criadora_id),
        datetime.now(timezone.utc).isoformat(),
    )


def marcar_variantes_vistas(criadora_id: int) -> None:
    """A etapa 2 e opcional: passar por ela ja conta como concluida."""
    db.salvar_configuracao(
        _chave_estado("onboarding_variantes_vistas", criadora_id), "1"
    )
    db.salvar_onboarding_estado(criadora_id, passo_atual=3)
    db.registrar_onboarding_evento(criadora_id, 2, "variacoes_vistas")


def marcar_imagens_vistas(criadora_id: int) -> None:
    """O passo das imagens é opcional: consentir ou pular leva ao aceite."""
    db.salvar_configuracao(
        _chave_estado("onboarding_imagens_vistas", criadora_id), "1"
    )
    db.salvar_onboarding_estado(criadora_id, passo_atual=4)
    db.registrar_onboarding_evento(criadora_id, 3, "imagens_vistas")


def marcar_paginas_vistas(criadora_id: int) -> None:
    """As páginas vivem no passo 1; seguir daqui leva ao nome e às variações."""
    db.salvar_configuracao(
        _chave_estado("onboarding_paginas_vistas", criadora_id), "1"
    )
    db.salvar_onboarding_estado(criadora_id, passo_atual=2)
    db.registrar_onboarding_evento(criadora_id, 1, "paginas_vistas")


def marcar_onboarding_pendente(criadora_id: int) -> None:
    """Conta criada pelo admin entra no onboarding no primeiro acesso."""
    db.salvar_configuracao(_chave_estado("onboarding_pendente", criadora_id), "1")


def consumir_onboarding_pendente(criadora_id: int) -> bool:
    """Uma unica entrada no onboarding; depois a conta segue o fluxo normal."""
    chave = _chave_estado("onboarding_pendente", criadora_id)
    if not db.obter_configuracao(chave):
        return False
    db.salvar_configuracao(chave, "")
    return True
