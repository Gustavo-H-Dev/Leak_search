"""Fase 5C: escada de escalonamento com prazos e lembretes.

O app nao envia nada: ele gera o texto, mostra o destino, guarda o prazo e cria
a tarefa. Quem envia e a criadora. A presenca do link e conferida apenas pelo
buscador (como na Fase 5) e pelo botao "Confirmo que ainda esta no ar / ja
saiu" — nunca abrindo a pagina do site.

Os degraus e os prazos ficam em `app/core/escada_regras.yaml`. As datas sao
contadas em dias inteiros no fuso de Sao Paulo; o banco guarda a data
(AAAA-MM-DD), sem hora.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml

logger = logging.getLogger(__name__)

ARQUIVO_REGRAS = Path("app/core/escada_regras.yaml")
FUSO = ZoneInfo("America/Sao_Paulo")

STATUS = {
    "a_enviar": "A enviar",
    "enviado": "Enviado",
    "aguardando": "Aguardando resposta",
    "removido": "Removido",
    "recusado": "Recusado",
    "sem_resposta": "Sem resposta",
    "nao_aplicavel": "Não se aplica",
}
STATUS_ORDEM = tuple(STATUS)
STATUS_ATIVOS = ("enviado", "aguardando")
STATUS_ENCERRADOS = ("removido", "recusado", "nao_aplicavel")

# Alinhado a Fase 5: a_enviar, enviado, aguardando, removido e recusado sao os
# mesmos; sem_resposta e nao_aplicavel sao novos desta fase.
TRANSICOES = {
    "a_enviar": {"enviado", "nao_aplicavel"},
    "enviado": {"aguardando", "removido", "recusado", "sem_resposta", "nao_aplicavel"},
    "aguardando": {"enviado", "removido", "recusado", "sem_resposta"},
    "sem_resposta": {"enviado", "recusado", "nao_aplicavel"},
    "recusado": {"enviado", "nao_aplicavel"},
    "removido": set(),
    "nao_aplicavel": {"a_enviar"},
}

ROTULOS_CAMADA = {
    "site": "Site",
    "hospedagem": "Hospedagem",
    "cdn": "CDN",
    "registrador": "Registrador",
    "google": "Google",
    "bing": "Bing",
    "indice": "Índices e agregadores",
    "telegram": "Telegram",
    "rede_social": "Rede social",
    "outro": "Outro",
}

CAMADAS_MANUAIS = ("cdn", "indice", "telegram", "rede_social", "outro")

AVISO_REPASSE = (
    "Este aviso pode ser repassado ao operador do site e a terceiros, e parte "
    "dele pode ser publicada em bancos públicos de avisos. Ele leva o seu nome."
)
AVISO_TELEGRAM = (
    "O Telegram processa pedidos de copyright de canais, grupos e bots públicos. "
    "Grupos e conversas privadas ficam fora desse processo."
)
AVISO_MODELO_ESCADA = "Modelo a ser revisado por advogado."
DECLARACAO_TITULARIDADE = (
    "Declaro que sou a titular ou representante autorizada e que as informações "
    "deste pedido são verdadeiras. O texto gerado leva o meu nome e pode ser "
    "repassado ao operador do site e a terceiros."
)

_CACHE_REGRAS: dict[str, object] = {"chave": None, "regras": {}}


# --- Configuracao ----------------------------------------------------------


def carregar_regras(caminho=None) -> dict:
    caminho = Path(caminho or ARQUIVO_REGRAS)
    try:
        marca = caminho.stat().st_mtime
    except OSError:
        logger.warning("Arquivo da escada não encontrado: %s", caminho)
        return {"degraus": [], "destinos": {}, "limiar_dominio": 3}
    chave = (str(caminho), marca)
    if _CACHE_REGRAS.get("chave") == chave:
        return _CACHE_REGRAS["regras"]  # type: ignore[return-value]
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as falha:
        logger.warning("Não foi possível ler %s: %s", caminho, falha)
        return {"degraus": [], "destinos": {}, "limiar_dominio": 3}
    degraus = []
    for item in dados.get("degraus") or []:
        if not isinstance(item, dict) or not item.get("chave"):
            continue
        degraus.append(
            {
                "chave": str(item["chave"]).strip().lower(),
                "camada": str(item.get("camada") or "outro").strip().lower(),
                "dia": max(0, int(item.get("dia") or 0)),
                "prazo_dias": max(1, int(item.get("prazo_dias") or 4)),
                "rotulo": str(item.get("rotulo") or item["chave"]).strip(),
                "modelo": str(item.get("modelo") or item.get("camada") or "outro").strip(),
                "canal": str(item.get("canal") or "formulario").strip().lower(),
                "destino": str(item.get("destino") or "manual").strip().lower(),
                "condicao": str(item.get("condicao") or "").strip().lower(),
            }
        )
    regras = {
        "degraus": degraus,
        "destinos": {
            str(chave).strip().lower(): str(valor).strip()
            for chave, valor in (dados.get("destinos") or {}).items()
        },
        "limiar_dominio": max(1, int(dados.get("limiar_dominio") or 3)),
        "checagens_por_dia": max(0, int(dados.get("checagens_por_dia") or 10)),
        "reincidencia_dias": max(1, int(dados.get("reincidencia_dias") or 30)),
    }
    _CACHE_REGRAS["chave"] = chave
    _CACHE_REGRAS["regras"] = regras
    return regras


def degrau_por_chave(chave: str) -> dict | None:
    chave = (chave or "").strip().lower()
    return next(
        (item for item in carregar_regras()["degraus"] if item["chave"] == chave), None
    )


def limiar_dominio() -> int:
    return int(carregar_regras().get("limiar_dominio") or 3)


# --- Datas -----------------------------------------------------------------


def hoje() -> date:
    return datetime.now(timezone.utc).astimezone(FUSO).date()


def _data(valor) -> date | None:
    if isinstance(valor, datetime):
        return valor.astimezone(timezone.utc).date()
    if isinstance(valor, date):
        return valor
    texto = str(valor or "").strip()
    if not texto:
        return None
    try:
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(texto[:10])
        except ValueError:
            return None


def data_de_referencia(pedido: dict, agora: date | None = None) -> date:
    """Dia 0 da escada: a criacao do pedido (nao o envio)."""
    return _data((pedido or {}).get("criado_em")) or (agora or hoje())


def calcular_prazos(
    pedido: dict, regras: dict | None = None, agora: date | None = None
) -> list[dict]:
    """Cada degrau com a data em que passa a valer (dia 0, 4, 8...)."""
    regras = regras or carregar_regras()
    base = data_de_referencia(pedido, agora)
    hoje_ = agora or hoje()
    # Reincidencia (5D): o pedido nasce num degrau mais alto (dia 4 por padrao)
    # e a escada nao mostra os degraus anteriores, que ja foram cumpridos no
    # pedido original.
    inicial = str((pedido or {}).get("degrau_inicial") or "").strip().lower()
    dia_inicial = next(
        (
            item["dia"]
            for item in regras.get("degraus") or []
            if item["chave"] == inicial
        ),
        None,
    )
    prazos = []
    for degrau in regras.get("degraus") or []:
        if dia_inicial is not None and degrau["dia"] < dia_inicial:
            continue
        vence = base + timedelta(days=degrau["dia"])
        prazos.append(
            {
                **degrau,
                "vence_em": vence.isoformat(),
                "disponivel": hoje_ >= vence,
                "atraso_dias": max(0, (hoje_ - vence).days),
            }
        )
    return prazos


def prazo_de_resposta(enviado_em, prazo_dias: int) -> str:
    base = _data(enviado_em) or hoje()
    return (base + timedelta(days=max(1, int(prazo_dias)))).isoformat()


def prazo_vencido(valor, agora: date | None = None) -> bool:
    quando = _data(valor)
    return bool(quando and quando <= (agora or hoje()))


def dias_de_atraso(valor, agora: date | None = None) -> int:
    quando = _data(valor)
    if not quando:
        return 0
    return max(0, ((agora or hoje()) - quando).days)


# --- Destinos --------------------------------------------------------------


def _hospedagem_conhecida(cadeia: dict | None) -> bool:
    nome = str((cadeia or {}).get("host_nome") or "").strip()
    if not nome:
        return False
    return not nome.lower().startswith("desconhecida")


def _tem_link_telegram(pedido: dict) -> bool:
    for item in (pedido or {}).get("itens") or []:
        try:
            host = (urlsplit(item.get("url") or "").hostname or "").lower()
        except ValueError:
            host = ""
        if host in {"t.me", "telegram.me", "telegram.dog"}:
            return True
    return False


def condicao_satisfeita(
    condicao: str, pedido: dict, cadeia: dict | None, contato: dict | None
) -> bool:
    condicao = (condicao or "").strip().lower()
    if not condicao:
        return True
    if condicao == "hospedagem_conhecida":
        return _hospedagem_conhecida(cadeia)
    if condicao == "link_telegram":
        return _tem_link_telegram(pedido)
    if condicao == "manual":
        return False
    return False


def destino_do_degrau(
    degrau: dict,
    pedido: dict,
    cadeia: dict | None,
    contato: dict | None,
    regras: dict | None = None,
) -> str:
    """Destino em texto: e-mail, URL ou aviso para a criadora preencher."""
    regras = regras or carregar_regras()
    tipo = degrau.get("destino") or "manual"
    contato = contato or {}
    cadeia = cadeia or {}
    if tipo == "contato_manual":
        return (
            (contato.get("email") or "").strip()
            or (contato.get("url_formulario") or "").strip()
        )
    if tipo == "host_rdap":
        return (
            (cadeia.get("host_abuse_email") or "").strip()
            or (cadeia.get("host_informado_pela_cdn") or "").strip()
        )
    if tipo == "registrador_rdap":
        return (cadeia.get("registrador_abuse_email") or "").strip()
    return str((regras.get("destinos") or {}).get(tipo) or "").strip()


# --- Status ----------------------------------------------------------------


def pode_transicionar(atual: str, novo: str) -> bool:
    return (novo or "") in TRANSICOES.get((atual or "").strip(), set())


def proxima_etapa(status: str) -> list[str]:
    return [chave for chave in STATUS_ORDEM if chave in TRANSICOES.get(status or "", set())]


# --- Criacao e avaliacao ---------------------------------------------------


def _acoes_por_degrau(acoes) -> dict[str, dict]:
    return {item["degrau"]: item for item in acoes or []}


def degraus_para_criar(
    pedido: dict,
    cadeia: dict | None,
    contato: dict | None,
    acoes,
    regras: dict | None = None,
    agora: date | None = None,
) -> list[dict]:
    """Degraus que ja podem virar acao, sempre do menor dia pendente.

    Um grupo de cada vez: o dia 4 nao aparece antes de o dia 0 ter sido criado,
    e nada e recriado (a chave do degrau e unica por pedido).
    """
    regras = regras or carregar_regras()
    existentes = _acoes_por_degrau(acoes)
    hoje_ = agora or hoje()
    if (pedido or {}).get("status") == "removido":
        return []
    pendentes = []
    for degrau in calcular_prazos(pedido, regras, hoje_):
        if degrau["chave"] in existentes or not degrau["disponivel"]:
            continue
        if not condicao_satisfeita(
            degrau["condicao"], pedido, cadeia, contato
        ):
            continue
        pendentes.append(degrau)
    if not pendentes:
        return []
    menor_dia = min(item["dia"] for item in pendentes)
    return [item for item in pendentes if item["dia"] == menor_dia]


def proximo_degrau_configurado(degrau_chave: str, regras: dict | None = None) -> dict | None:
    regras = regras or carregar_regras()
    degraus = regras.get("degraus") or []
    for indice, item in enumerate(degraus):
        if item["chave"] == degrau_chave:
            return degraus[indice + 1] if indice + 1 < len(degraus) else None
    return None


# --- Tarefas ---------------------------------------------------------------


def tarefas(acoes, agora: date | None = None) -> list[dict]:
    """O que a criadora precisa fazer hoje, sem duplicar o mesmo degrau."""
    hoje_ = agora or hoje()
    lista = []
    for acao in acoes or []:
        status = acao.get("status")
        vence = _data(acao.get("proximo_passo_em"))
        if status == "a_enviar":
            lista.append(
                {
                    "tipo": "enviar",
                    "titulo": f"Enviar: {ROTULOS_CAMADA.get(acao.get('camada'), acao.get('camada'))}",
                    "atraso_dias": dias_de_atraso(vence, hoje_) if vence else 0,
                    "acao": acao,
                }
            )
        elif status in STATUS_ATIVOS and vence and vence <= hoje_:
            lista.append(
                {
                    "tipo": "escalar",
                    "titulo": (
                        "Prazo venceu: escalar para o próximo degrau"
                        f" ({ROTULOS_CAMADA.get(acao.get('camada'), acao.get('camada'))})"
                    ),
                    "atraso_dias": dias_de_atraso(vence, hoje_),
                    "acao": acao,
                }
            )
    lista.sort(key=lambda item: (-item["atraso_dias"], item["acao"].get("id") or 0))
    return lista


# --- Agregacao e metricas --------------------------------------------------


def _media(valores) -> float | None:
    valores = [valor for valor in valores if valor is not None]
    return (sum(valores) / len(valores)) if valores else None


def _dias_entre(inicio, fim) -> int | None:
    primeiro, segundo = _data(inicio), _data(fim)
    if not primeiro or not segundo:
        return None
    return max(0, (segundo - primeiro).days)


def metricas(acoes) -> dict:
    """Tempo ate a remocao por camada/dominio e aceitacao em Google e Bing."""
    por_camada: dict[str, dict] = {}
    por_dominio: dict[str, dict] = {}
    for acao in acoes or []:
        camada = acao.get("camada") or "outro"
        dominio = acao.get("dominio") or ""
        tempo = _dias_entre(acao.get("enviado_em"), acao.get("removido_em"))
        registro = por_camada.setdefault(
            camada,
            {
                "camada": camada,
                "rotulo": ROTULOS_CAMADA.get(camada, camada),
                "criadas": 0,
                "enviadas": 0,
                "removidas": 0,
                "recusadas": 0,
                "sem_resposta": 0,
                "tempos": [],
            },
        )
        registro["criadas"] += 1
        if acao.get("enviado_em"):
            registro["enviadas"] += 1
        if acao.get("status") == "removido":
            registro["removidas"] += 1
        elif acao.get("status") == "recusado":
            registro["recusadas"] += 1
        elif acao.get("status") == "sem_resposta":
            registro["sem_resposta"] += 1
        if tempo is not None:
            registro["tempos"].append(tempo)

        if dominio:
            registro_dominio = por_dominio.setdefault(
                dominio,
                {
                    "dominio": dominio,
                    "criadas": 0,
                    "enviadas": 0,
                    "removidas": 0,
                    "pendentes": 0,
                    "tempos": [],
                },
            )
            registro_dominio["criadas"] += 1
            if acao.get("enviado_em"):
                registro_dominio["enviadas"] += 1
            if acao.get("status") == "removido":
                registro_dominio["removidas"] += 1
            elif acao.get("status") not in STATUS_ENCERRADOS:
                registro_dominio["pendentes"] += 1
            if tempo is not None:
                registro_dominio["tempos"].append(tempo)

    camadas = []
    for registro in sorted(por_camada.values(), key=lambda item: item["camada"]):
        camadas.append(
            {
                **registro,
                "tempo_medio_dias": _media(registro["tempos"]),
                "taxa_remocao": (
                    registro["removidas"] / registro["enviadas"]
                    if registro["enviadas"]
                    else 0.0
                ),
            }
        )
    dominios = []
    for registro in sorted(por_dominio.values(), key=lambda item: item["dominio"]):
        dominios.append(
            {
                **registro,
                "tempo_medio_dias": _media(registro["tempos"]),
                "taxa_remocao": (
                    registro["removidas"] / registro["enviadas"]
                    if registro["enviadas"]
                    else 0.0
                ),
            }
        )
    buscadores = {
        chave: next((item for item in camadas if item["camada"] == chave), None)
        for chave in ("google", "bing")
    }
    return {"camadas": camadas, "dominios": dominios, "buscadores": buscadores}


def sugerir_dominio(metricas_dominio: list[dict], limiar: int | None = None) -> list[dict]:
    """Dominios com N links pendentes: candidatos a acao no nivel do dominio."""
    limiar = limiar or limiar_dominio()
    return [
        item for item in metricas_dominio if item.get("pendentes", 0) >= limiar
    ]


def resumo_degrau(degrau: dict, acao: dict | None, agora: date | None = None) -> dict:
    """Estado visual de um degrau na tela (existente, pendente ou previsto)."""
    agora = agora or hoje()
    if acao:
        vence = acao.get("proximo_passo_em")
        return {
            **degrau,
            "acao": acao,
            "estado": "acao",
            "vencido": (
                acao.get("status") in ("a_enviar",) + STATUS_ATIVOS
                and prazo_vencido(vence, agora)
            ),
            "atraso_dias": dias_de_atraso(vence, agora) if vence else 0,
        }
    vence = _data(degrau.get("vence_em"))
    if vence and vence <= agora:
        return {**degrau, "acao": None, "estado": "pendente", "vencido": True, "atraso_dias": dias_de_atraso(vence, agora)}
    return {**degrau, "acao": None, "estado": "previsto", "vencido": False, "atraso_dias": 0}


# --- Criacao e rotina (usa o banco) ----------------------------------------


def _alvo_do_pedido(pedido: dict) -> dict:
    from app import db

    alvo = dict(db.obter_usuario_por_id(pedido.get("user_id")) or {})
    return {
        "public_name": alvo.get("public_name") or "",
        "username": alvo.get("username") or "",
        "public_handle": alvo.get("public_handle") or "",
    }


def texto_do_degrau(degrau: dict, pedido: dict, alvo: dict) -> str:
    from app.core import remocao

    return remocao.gerar_texto_degrau(
        degrau["modelo"],
        nome=alvo.get("public_name") or alvo.get("username") or "",
        arroba=(alvo.get("public_handle") or "").lstrip("@"),
        urls=[item["url"] for item in pedido.get("itens") or []],
        dominio=pedido.get("dominio") or "",
        descricao=remocao.DESCRICAO_PADRAO,
    )


def _degrau_da_acao(acao: dict) -> dict:
    """Degrau da config para uma acao ja criada (inclusive as manuais)."""
    degrau = degrau_por_chave(acao.get("degrau") or "")
    if degrau:
        return degrau
    camada = (acao.get("camada") or "outro").strip().lower()
    return {
        "chave": acao.get("degrau") or "manual",
        "camada": camada,
        "modelo": camada,
    }


def gerar_texto_da_acao(
    pedido: dict, acao: dict, alvo: dict | None = None
) -> str:
    """Gera o texto de um degrau. Só é chamado depois da declaração."""
    alvo = dict(alvo) if alvo else _alvo_do_pedido(pedido)
    return texto_do_degrau(_degrau_da_acao(acao), pedido, alvo)


def declarar_titularidade(
    pedido: dict,
    acao: dict,
    usuario: str,
    alvo: dict | None = None,
) -> dict:
    """Checkbox da criadora: grava data/hora e usuário (sem IP) e o texto."""
    from app import db

    texto = gerar_texto_da_acao(pedido, acao, alvo)
    if not texto.strip():
        raise ValueError("Não foi possível gerar o texto desta camada.")
    return db.registrar_declaracao_acao(
        pedido["user_id"], acao["id"], usuario, texto
    )


def garantir_degras(
    pedido: dict,
    cadeia: dict | None = None,
    contato: dict | None = None,
    alvo: dict | None = None,
    regras: dict | None = None,
    agora: date | None = None,
) -> list[int]:
    """Cria os degraus ja vencidos (um grupo de cada vez). Nada e enviado."""
    from app import db

    regras = regras or carregar_regras()
    acoes = db.listar_acoes_remocao(pedido["user_id"], pedido_id=pedido["id"])
    criar = degraus_para_criar(pedido, cadeia, contato, acoes, regras, agora)
    if not criar:
        return []
    criadas = []
    try:
        from app.core import representacao

        avaliacao = representacao.avaliacao_da_acao(
            pedido["user_id"],
            criar[0]["camada"],
            urls=[item["url"] for item in pedido.get("itens") or []],
            agora=agora,
        )
    except Exception:  # representacao nunca impede a escada de montar a tela
        logger.exception("Falha ao avaliar a autorização do pedido %s", pedido.get("id"))
        avaliacao = {"ok": False}
    for degrau in criar:
        destino = destino_do_degrau(degrau, pedido, cadeia, contato, regras)
        # O texto so e gerado depois da declaracao de titularidade.
        acao_id = db.criar_acao_remocao(
            pedido["user_id"],
            pedido["id"],
            pedido.get("dominio") or "",
            degrau["camada"],
            degrau["chave"],
            destino=destino,
            canal=degrau["canal"],
            prazo_dias=degrau["prazo_dias"],
            contato_id=(
                (contato or {}).get("id")
                if degrau["destino"] == "contato_manual"
                else None
            ),
            proximo_passo_em=degrau["vence_em"],
        )
        if acao_id:
            try:
                from app.core import representacao

                avaliacao_degrau = dict(avaliacao)
                if avaliacao.get("ok"):
                    avaliacao_degrau = representacao.avaliar_envio(
                        avaliacao.get("autorizacao"),
                        degrau["camada"],
                        perfis_criadora=[],
                        perfil_id=0,
                        midias_confirmadas=True,
                        agora=agora,
                    )
                    avaliacao_degrau["autorizacao"] = avaliacao.get("autorizacao")
                representacao.aplicar_aprovacao_inicial(acao_id, avaliacao_degrau)
            except Exception:
                logger.exception("Falha ao marcar a aprovação do degrau %s", acao_id)
            criadas.append(acao_id)
    return criadas


def adicionar_acao_manual(
    pedido: dict,
    camada: str,
    destino: str = "",
    alvo: dict | None = None,
    prazo_dias: int = 7,
    agora: date | None = None,
) -> int:
    """Camada avulsa (CDN, índice, rede social) que a criadora adiciona."""
    import secrets

    from app import db

    camada = (camada or "").strip().lower()
    if camada not in CAMADAS_MANUAIS:
        raise ValueError("Camada inválida para adicionar na mão.")
    degrau = {
        "chave": f"manual_{camada}_{secrets.token_hex(2)}",
        "camada": camada,
        "modelo": camada,
        "prazo_dias": max(1, int(prazo_dias or 7)),
    }
    vence = (agora or hoje()).isoformat()
    return db.criar_acao_remocao(
        pedido["user_id"],
        pedido["id"],
        pedido.get("dominio") or "",
        camada,
        degrau["chave"],
        destino=(destino or "").strip()[:500],
        canal="email" if "@" in (destino or "") else "formulario",
        prazo_dias=degrau["prazo_dias"],
        proximo_passo_em=vence,
    )


def montar_tela(
    pedido: dict,
    cadeia: dict | None,
    contato: dict | None,
    acoes,
    regras: dict | None = None,
    agora: date | None = None,
) -> tuple[list[dict], list[dict]]:
    """Degraus na ordem da escada + acoes manuais, prontos para o template."""
    regras = regras or carregar_regras()
    existentes = _acoes_por_degrau(acoes)
    linhas = []
    for degrau in calcular_prazos(pedido, regras, agora):
        if degrau["condicao"] == "manual":
            continue
        if not condicao_satisfeita(degrau["condicao"], pedido, cadeia, contato):
            if degrau["chave"] not in existentes:
                continue
        linhas.append(resumo_degrau(degrau, existentes.get(degrau["chave"]), agora))
    manuais = [
        acao for acao in acoes or [] if str(acao.get("degrau") or "").startswith("manual_")
    ]
    return linhas, manuais


def verificar_presenca(agora: date | None = None, limite: int | None = None) -> int:
    """Confere no buscador (nunca no site) se os links dos pedidos ainda aparecem."""
    from app import db
    from app.core import busca_provedores, pontuacao

    regras = carregar_regras()
    limite = regras.get("checagens_por_dia", 10) if limite is None else limite
    if not limite:
        return 0
    consultas = 0
    for pedido in db.listar_pedidos_com_escada(somente_ativas=True, limite=50):
        if consultas >= limite:
            break
        provedor = pedido.get("provedor") or "serpapi"
        if provedor not in busca_provedores.PROVEDORES_TEXTO:
            provedor = "serpapi"
        encontrados = 0
        conferidas = 0
        for item in (pedido.get("itens") or [])[:5]:
            if consultas >= limite:
                break
            alvo = pontuacao.normalizar_url(item["url"])
            consultas += 1
            try:
                achados = busca_provedores.buscar(provedor, item["url"])
            except Exception as falha:  # provedor fora do ar nao derruba a rotina
                logger.warning("Checagem da escada falhou para %s: %s", item["url"], falha)
                continue
            conferidas += 1
            if any(
                pontuacao.normalizar_url(candidato.url) == alvo for candidato in achados
            ):
                encontrados += 1
        if not conferidas:
            continue
        db.registrar_checagem_acoes(
            pedido["id"], "presente" if encontrados else "ausente", {}
        )
    return consultas


def escalar_vencidas(agora: date | None = None, regras: dict | None = None) -> list[int]:
    """Cria o proximo grupo de degraus quando o prazo venceu e o link segue no ar."""
    from app import db

    regras = regras or carregar_regras()
    criadas: list[int] = []
    for pedido in db.listar_pedidos_com_escada():
        if pedido.get("status") == "removido":
            continue
        acoes = db.listar_acoes_remocao(pedido["user_id"], pedido_id=pedido["id"])
        if not acoes:
            continue
        if any(
            acao.get("checagem_resultado") == "ausente"
            and acao.get("status") in STATUS_ATIVOS
            for acao in acoes
        ):
            # A busca nao encontrou o link: o caminho e confirmar a remocao.
            continue
        vencidas = [
            acao
            for acao in acoes
            if acao.get("status") in STATUS_ATIVOS
            and prazo_vencido(acao.get("proximo_passo_em"), agora)
        ]
        if not vencidas:
            continue
        criadas.extend(
            garantir_degras(
                pedido,
                db.obter_cadeia_dominio(pedido["dominio"]),
                db.obter_contato_abuso(pedido["dominio"]),
                regras=regras,
                agora=agora,
            )
        )
    return criadas


def rotina_diaria(
    agora: date | None = None, limite_checagens: int | None = None
) -> dict:
    """Uma execucao por dia: confere a busca e cria a tarefa de escalar."""
    from app import db

    dia = (agora or hoje()).isoformat()
    if not db.reservar_rotina_diaria("escada_rotina_dia", dia):
        return {"executada": False, "consultas": 0, "criadas": []}
    consultas = verificar_presenca(agora, limite_checagens)
    criadas = escalar_vencidas(agora)
    return {"executada": True, "consultas": consultas, "criadas": criadas}
