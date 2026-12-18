"""Fila de revisao: agrupamento, acoes, desfazer e sugestao de ignorar dominio.

Mapeamento das acoes para os status que ja existiam em `search_candidates`:

- "Vazado"      -> `leaked`   (entra em `leak_reports` e conta como "no ar")
- "Minha página" -> `official` (cadastra a pagina como dela e tira da fila)
- "Outra pessoa" -> `not_me`  (falso positivo; soma em `n_falsos` do dominio)
- "Não sei"     -> `unsure`   (sai da fila de novos sem confirmar nada)

`official` conta como falso positivo do dominio e, como "Minha página", tambem
cadastra a pagina para nao voltar nas proximas buscas.
"""

import json

from app import db
from app.core import dominios_suspeitos, pontuacao, tipo_fonte as tipo_fonte_core

STATUS = {
    "pending": "Novos",
    "leaked": "No ar",
    "not_me": "Outra pessoa",
    "unsure": "Não sei",
    "official": "Oficiais",
}
ACOES = (
    ("leaked", "É um vazado", "primario"),
    ("official", "É minha página", "secundario"),
    ("not_me", "É de outra pessoa", "fantasma"),
    ("unsure", "Não sei", "fantasma"),
)
# (confirmados, falsos) somados no dominio a cada decisao.
FEEDBACK = {"leaked": (1, 0), "not_me": (0, 1), "official": (0, 1)}
LIMITE_IGNORAR = 3
POR_PAGINA = 10
ORDENS = {
    "prioridade": "Ordem sugerida",
    "nota": "Maior nota",
    "recentes": "Mais recentes",
}
# Faixas da ordem sugerida: da pista mais forte para a mais fraca.
FAIXAS_PRIORIDADE = {
    0: "Pode ser sua página",
    1: "Nome e imagem parecidos",
    2: "Nome parecido, imagem diferente",
    3: "Outros sinais",
}
# Motivos que a pontuação grava quando o nome ou o @ da criadora aparece.
SINAIS_DE_NOME = (
    "aparece no título ou na URL",
    "nome público",
    "variante do nome",
    "nome-base",
)
DIAS_FILTRO = ((0, "Qualquer data"), (7, "Últimos 7 dias"), (30, "Últimos 30 dias"), (90, "Últimos 90 dias"))


def decodificar_motivos(valor) -> list[str]:
    if isinstance(valor, list):
        return [str(item) for item in valor]
    try:
        dados = json.loads(valor or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in dados] if isinstance(dados, list) else []


def decodificar_item(linha) -> dict:
    item = dict(linha)
    item["motivos"] = decodificar_motivos(item.get("motivos_json"))
    item["novo"] = bool(item.get("novo_para_criadora"))
    item["engine_nome"] = {
        "serpapi": "SerpApi",
        "tinyfish": "TinyFish",
        "telegram": "Telegram",
    }.get(item.get("engine") or "", item.get("engine") or "")
    item["prova_telegram"] = _prova_telegram(item.get("resposta_bruta_json"))
    item["tipo_fonte"] = item.get("tipo_fonte") or ""
    item["relacao_perfil"] = item.get("relacao_perfil") or ""
    item["tipo_rotulo"] = tipo_fonte_core.rotulo(
        item["tipo_fonte"], item["relacao_perfil"]
    )
    item["pergunta"] = tipo_fonte_core.pergunta(item["tipo_fonte"])
    item["eh_perfil"] = item["tipo_fonte"] == "rede_social"
    item["imagem_faixa"] = item.get("imagem_faixa") or ""
    item["nota_imagem"] = item.get("nota_imagem")
    item["imagem_explicacao"] = item.get("imagem_explicacao") or ""
    item["prioridade_faixa"] = faixa_de_prioridade(item)
    item["prioridade_rotulo"] = FAIXAS_PRIORIDADE[item["prioridade_faixa"]]
    return item


def _prova_telegram(valor) -> dict | None:
    """Prova do post do Telegram: link, data, canal, inscritos e visualizações."""
    if isinstance(valor, str):
        try:
            dados = json.loads(valor or "{}")
        except (TypeError, ValueError):
            return None
    elif isinstance(valor, dict):
        dados = valor
    else:
        return None
    if not isinstance(dados, dict) or not dados.get("telegram"):
        return None
    return {
        "canal": str(dados.get("canal") or ""),
        "canal_url": str(dados.get("canal_url") or ""),
        "canal_nome": str(dados.get("canal_nome") or ""),
        "inscritos": int(dados.get("inscritos") or 0),
        "post_id": int(dados.get("post_id") or 0),
        "link": str(dados.get("link") or ""),
        "data_post": str(dados.get("data_post") or ""),
        "visualizacoes": int(dados.get("visualizacoes") or 0),
        "tipo_midia": str(dados.get("tipo_midia") or ""),
        "visto_em": str(dados.get("visto_em") or ""),
        "origem_leitura": str(dados.get("origem_leitura") or ""),
    }


def _tem_sinal_de_nome(item) -> bool:
    """A pontuação já registra em `motivos` quando o nome/@ apareceu."""
    texto = " ".join(item.get("motivos") or ())
    return any(sinal in texto for sinal in SINAIS_DE_NOME)


def _imagem_parecida(item) -> bool:
    """Imagem que confirma a referência ou que ficou na faixa intermediária."""
    from app.core import validacao_imagem

    faixa = item.get("imagem_faixa") or ""
    if faixa == "validado":
        return True
    if faixa != "duvida":
        return False
    nota = item.get("nota_imagem")
    return nota is not None and int(nota) >= validacao_imagem.limite_improvavel()


def faixa_de_prioridade(item) -> int:
    """0 página que pode ser sua; 1 nome e imagem; 2 só nome; 3 outros."""
    if (
        (item.get("tipo_fonte") or "") == "rede_social"
        and (item.get("relacao_perfil") or "") in {"igual", "parecido"}
    ):
        return 0
    if _tem_sinal_de_nome(item):
        return 1 if _imagem_parecida(item) else 2
    return 3


def sinais_fortes_condicao() -> tuple[str, list[str]]:
    """Sinais que não podem sumir só porque a nota ficou abaixo do corte.

    É a mesma pista que dá a faixa 0 (perfil com @ igual/parecido) ou a faixa
    1/2 (nome/@ nos motivos). Devolve a condição SQL e os parâmetros dela, para
    a consulta incluir esses itens mesmo com a nota mínima ativa e trazê-los
    antes dos demais dentro do limite da fila.
    """
    condicoes = [
        "(COALESCE(search_candidates.tipo_fonte, '') = 'rede_social'"
        " AND COALESCE(search_candidates.relacao_perfil, '')"
        " IN ('igual', 'parecido'))"
    ]
    parametros = []
    for sinal in SINAIS_DE_NOME:
        # motivos_json vira JSONB no PostgreSQL: comparar a coluna direto com
        # texto faz o banco recusar a consulta, então o texto vem do CAST.
        condicoes.append(
            "LOWER(COALESCE(CAST(search_candidates.motivos_json AS TEXT), ''))"
            " LIKE ?"
        )
        parametros.append(f"%{sinal.lower()}%")
    return "(" + " OR ".join(condicoes) + ")", parametros


def contar_faixas(candidatos) -> dict[int, int]:
    """Quantos resultados da consulta caem em cada faixa da ordem sugerida."""
    contagem = {faixa: 0 for faixa in FAIXAS_PRIORIDADE}
    for linha in candidatos:
        contagem[faixa_de_prioridade(decodificar_item(linha))] += 1
    return contagem


def filtrar_faixa(candidatos, faixa: int):
    """Mantém só os resultados da faixa escolhida no filtro da tela."""
    return [
        linha
        for linha in candidatos
        if faixa_de_prioridade(decodificar_item(linha)) == int(faixa)
    ]


def resumo_conversao(candidatos) -> list[dict]:
    """Acerto por faixa: vazado x descartado, só entre o que já foi decidido.

    Resultados ainda em aberto aparecem à parte e não entram na taxa, para não
    parecer que uma faixa erra mais só porque tem mais itens sem revisão.
    """
    resumo = {
        faixa: {
            "faixa": faixa,
            "rotulo": rotulo,
            "total": 0,
            "vazados": 0,
            "descartados": 0,
            "em_aberto": 0,
            "taxa": None,
        }
        for faixa, rotulo in FAIXAS_PRIORIDADE.items()
    }
    for linha in candidatos:
        item = decodificar_item(linha)
        dados = resumo[item["prioridade_faixa"]]
        dados["total"] += 1
        status = item.get("status") or ""
        if status == "leaked":
            dados["vazados"] += 1
        elif status in {"not_me", "official"}:
            dados["descartados"] += 1
        else:
            dados["em_aberto"] += 1
    for dados in resumo.values():
        decididos = dados["vazados"] + dados["descartados"]
        if decididos:
            dados["taxa"] = round(100 * dados["vazados"] / decididos)
    return [resumo[faixa] for faixa in sorted(resumo)]


def _chave_prioridade(item) -> tuple:
    faixa = int(item.get("prioridade_faixa") or 0)
    # Perfil com o @ exato vem antes do parecido dentro da primeira faixa.
    exato = 0 if item.get("relacao_perfil") == "igual" else 1
    return (
        faixa,
        exato if faixa == 0 else 0,
        -int(item.get("nota_imagem") or 0),
        -int(item.get("nota") or 0),
    )


def agrupar(candidatos, *, prioridade: bool = False) -> list[dict]:
    """Um card por `chave_grupo`; os demais viram "outros" dentro do card.

    Com `prioridade`, a lista é reordenada antes do agrupamento para que o
    card fique com o resultado mais forte do grupo como principal.
    """
    itens = [decodificar_item(linha) for linha in candidatos]
    if prioridade:
        itens.sort(key=_chave_prioridade)
    grupos = []
    por_chave: dict[str, dict] = {}
    for item in itens:
        chave = item.get("chave_grupo") or ""
        if chave and chave in por_chave:
            por_chave[chave]["outros"].append(item)
            por_chave[chave]["ids"].append(item["id"])
            continue
        grupo = {"principal": item, "outros": [], "ids": [item["id"]]}
        if chave:
            por_chave[chave] = grupo
        grupos.append(grupo)
    return grupos


def diluir_dominios(grupos) -> list[dict]:
    """Evita dois cards seguidos do mesmo site, sem perder a ordem geral.

    Só troca a posição quando existe outro domínio disponível; se todos os
    restantes são do mesmo site, mantém a ordem original.
    """
    restantes = list(grupos)
    resultado = []
    anterior = None
    while restantes:
        escolhido = None
        for indice, grupo in enumerate(restantes):
            dominio = grupo["principal"].get("dominio") or ""
            if dominio and dominio != anterior:
                escolhido = indice
                break
        if escolhido is None:
            escolhido = 0
        grupo = restantes.pop(escolhido)
        resultado.append(grupo)
        anterior = grupo["principal"].get("dominio") or ""
    return resultado


def _ajustar_feedback(url: str, status: str, sinal: int) -> None:
    if status not in FEEDBACK:
        return
    confirmados, falsos = FEEDBACK[status]
    try:
        dominios_suspeitos.ajustar_feedback(
            url, confirmados * sinal, falsos * sinal
        )
    except Exception:
        pass


def aplicar(
    criadora_id: int, ids, status: str, autor_id: int, observacao: str = ""
) -> dict:
    """Aplica a acao em todos os ids do card e devolve o que o desfazer precisa.

    No "não sei" a criadora pode deixar uma mensagem opcional para a equipe;
    ela fica salva no candidato e não aparece na tela da criadora.
    """
    ids = [int(item) for item in ids]
    # Chamada direta (fora do FastAPI) pode trazer o marcador Form no lugar.
    observacao = observacao.strip()[:500] if isinstance(observacao, str) else ""
    if status not in {"leaked", "not_me", "unsure", "official"}:
        raise ValueError("Ação de revisão inválida.")
    if not ids:
        raise ValueError("Nenhum candidato selecionado.")
    candidatos = []
    for candidato_id in ids:
        linha = db.obter_candidato(candidato_id, criadora_id)
        if linha is None:
            raise LookupError("Candidato não encontrado.")
        candidatos.append(dict(linha))

    anteriores = {}
    leaks_criados = []
    paginas_criadas = []
    for candidato in candidatos:
        anteriores[str(candidato["id"])] = candidato["status"]
        db.atualizar_status_candidato(candidato["id"], criadora_id, status)
        if status == "unsure" and observacao:
            db.salvar_nota_criadora(candidato["id"], criadora_id, observacao)
        if status in FEEDBACK:
            try:
                dominios_suspeitos.registrar_feedback(candidato["url"], status)
            except Exception:
                pass
        if status == "leaked":
            if not db.site_vazado_existe(criadora_id, candidato["url"]):
                leaks_criados.append(candidato["url"])
            db.adicionar_site_vazado(
                criadora_id,
                autor_id,
                candidato["url"],
                candidato["title"],
                candidato["source"],
                candidato["snippet"],
                candidato["thumbnail"],
                candidato["engine"],
                {"origem": "revisao", "candidato_id": candidato["id"]},
            )
        elif status == "official":
            url_oficial = pontuacao.normalizar_url(candidato["url"])
            if url_oficial:
                nova = db.adicionar_pagina_oficial(
                    criadora_id,
                    url_oficial,
                    pontuacao.dominio_de(url_oficial),
                    origem="revisao",
                )
                if nova:
                    paginas_criadas.append(
                        {"pagina": url_oficial, "url": candidato["url"]}
                    )
            if candidato.get("phash"):
                db.adicionar_hash_oficial(
                    criadora_id, candidato["url"], candidato["phash"]
                )

    sugestao = None
    if status == "not_me" and candidatos:
        dominio = candidatos[0].get("dominio") or ""
        if dominio and not db.dominio_ignorado(dominio):
            total = db.contar_candidatos_dominio_status(
                criadora_id, dominio, "not_me"
            )
            if total >= LIMITE_IGNORAR:
                sugestao = {"dominio": dominio, "total": total}
    return {
        "anteriores": anteriores,
        "leaks_criados": leaks_criados,
        "paginas_criadas": paginas_criadas,
        "sugerir_ignorar": sugestao,
        "observacao_salva": bool(status == "unsure" and observacao),
    }


def desfazer(
    criadora_id: int, anteriores: dict, leaks_criados=(), paginas_criadas=()
) -> int:
    """Volta cada candidato ao status anterior e desfaz os efeitos da acao."""
    revertidos = 0
    for chave, anterior in (anteriores or {}).items():
        try:
            candidato_id = int(chave)
        except (TypeError, ValueError):
            continue
        if anterior not in db.STATUS_CANDIDATO:
            continue
        candidato = db.obter_candidato(candidato_id, criadora_id)
        if candidato is None:
            continue
        atual = candidato["status"]
        if atual == anterior:
            continue
        _ajustar_feedback(candidato["url"], atual, -1)
        _ajustar_feedback(candidato["url"], anterior, 1)
        db.atualizar_status_candidato(candidato_id, criadora_id, anterior)
        revertidos += 1
    for url in leaks_criados or ():
        db.remover_site_vazado(criadora_id, url)
    # "Minha página" só sai do cadastro de oficiais quando foi criado agora.
    for item in paginas_criadas or ():
        if isinstance(item, dict):
            pagina = str(item.get("pagina") or "")
            url = str(item.get("url") or pagina)
        else:
            pagina = str(item or "")
            url = pagina
        if not pagina:
            continue
        db.remover_pagina_oficial(criadora_id, pagina)
        db.remover_hash_oficial(criadora_id, url)
    return revertidos
