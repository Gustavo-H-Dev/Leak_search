"""Console de dominios de foco do operador (card K1).

Regras: nada aqui faz requisicao HTTP fora de `coletor` (K0). Todo dominio ja
existente mantem status, tipo, foco e observacao; o cadastro em massa so cria o
que falta. Toda mudanca e auditada.
"""

import re

from app import db
from app.core import coletor

CAMPOS_EDITAVEIS = (
    "tipo",
    "status",
    "foco",
    "prioridade",
    "uso_misto",
    "ativo",
    "observacao",
    "dominios_relacionados",
)

STATUS_ATIVIDADE = ("sim", "nao", "desconhecido")
_REGEX_DOMINIO = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$"
)
_SEPARADOR = re.compile(r"[\n;,]")


def normalizar(valor: str) -> str:
    """Dominio minusculo, sem www, esquema, caminho, porta ou @."""
    dominio = (valor or "").strip().lower()
    dominio = re.sub(r"^[a-z]+://", "", dominio)
    dominio = dominio.split("/")[0].split("?")[0].split("#")[0]
    dominio = dominio.split("@")[-1].split(":")[0]
    return dominio.removeprefix("www.").rstrip(".")


def dominio_valido(dominio: str) -> bool:
    if not dominio or len(dominio) > 253 or "." not in dominio:
        return False
    return bool(_REGEX_DOMINIO.fullmatch(dominio))


def _booleano(valor) -> int:
    texto = str(valor or "").strip().lower()
    return 1 if texto in {"1", "true", "sim", "s", "yes", "y"} else 0


def _texto_status(valor, padrao="desconhecido") -> str:
    texto = str(valor or "").strip().lower()
    return texto if texto in STATUS_ATIVIDADE else padrao


def ler_linha(linha: str) -> dict:
    """Uma linha de lista ou CSV: dominio[, tipo, status, foco, uso_misto, obs]."""
    partes = [parte.strip() for parte in re.split(r"[,;\t]", linha or "")]
    if not partes or not partes[0]:
        return {"erro": "linha vazia"}
    dominio = normalizar(partes[0])
    if not dominio_valido(dominio):
        return {"erro": f"domínio inválido: {partes[0].strip()}", "valor": partes[0]}
    item = {"dominio": dominio}
    if len(partes) > 1 and partes[1]:
        tipo = partes[1].lower()
        if tipo not in db.TIPOS_DOMINIO:
            return {"erro": f"tipo inválido para {dominio}: {partes[1]}", "valor": linha}
        item["tipo"] = tipo
    if len(partes) > 2 and partes[2]:
        status = partes[2].lower()
        if status not in db.STATUS_DOMINIO:
            return {"erro": f"status inválido para {dominio}: {partes[2]}", "valor": linha}
        item["status"] = status
    if len(partes) > 3 and partes[3]:
        item["foco"] = _booleano(partes[3])
    if len(partes) > 4 and partes[4]:
        item["uso_misto"] = _booleano(partes[4])
    if len(partes) > 5 and partes[5]:
        item["observacao"] = partes[5][:500]
    return item


def importar(texto: str, ator: dict | None = None, ip: str = "", origem="manual") -> dict:
    """Cadastra uma lista/CSV; devolve relatorio (criados, mantidos, invalidos)."""
    itens = []
    invalidos = []
    por_dominio = {}
    for linha in (texto or "").splitlines():
        if not (linha or "").strip():
            continue
        item = ler_linha(linha)
        if item.get("erro"):
            invalidos.append(item)
            continue
        atual = por_dominio.get(item["dominio"])
        if atual is None:
            por_dominio[item["dominio"]] = item
            itens.append(item)
            continue
        # Linha repetida: completa o que a primeira nao trazia (ex.: o dominio
        # sozinho e, depois, a mesma linha em CSV com tipo e foco).
        for campo, valor in item.items():
            if campo == "dominio":
                continue
            if atual.get(campo) in (None, ""):
                atual[campo] = valor
    relatorio = db.semear_dominios(itens, origem=origem)
    relatorio["invalidos"] = invalidos
    try:
        db.registrar_auditoria(
            "dominios_importados",
            actor=ator,
            alvo_tipo="dominio",
            alvo_id="lote",
            detalhe=(
                f"criados {len(relatorio['criados'])} · mantidos "
                f"{len(relatorio['mantidos'])} · inválidos {len(invalidos)}"
            ),
            ip=ip,
        )
    except Exception:
        pass
    return relatorio


def alterar(dominio: str, campos: dict, ator: dict | None = None, ip: str = "") -> dict:
    """Corrige tipo/foco/uso_misto/observacao de um dominio com auditoria."""
    dominio = normalizar(dominio)
    if not dominio_valido(dominio):
        raise ValueError("Domínio inválido.")
    antes = db.obter_dominio_suspeito(dominio)
    if antes is None:
        raise LookupError("Domínio não encontrado.")
    limpos = {}
    for campo, valor in (campos or {}).items():
        if campo not in CAMPOS_EDITAVEIS:
            continue
        if campo == "tipo":
            if valor not in db.TIPOS_DOMINIO:
                raise ValueError("Tipo de domínio inválido.")
            limpos[campo] = valor
        elif campo == "status":
            if valor not in db.STATUS_DOMINIO:
                raise ValueError("Status de domínio inválido.")
            limpos[campo] = valor
        elif campo in {"foco", "uso_misto"}:
            limpos[campo] = _booleano(valor)
        elif campo == "prioridade":
            try:
                limpos[campo] = max(0, min(100, int(valor)))
            except (TypeError, ValueError):
                raise ValueError("Prioridade inválida.")
        elif campo == "ativo":
            limpos[campo] = _texto_status(valor)
        else:
            limpos[campo] = str(valor or "")[:500]
    if not limpos:
        raise ValueError("Nada para alterar.")
    db.atualizar_dominio_admin(dominio, limpos)
    depois = db.obter_dominio_suspeito(dominio)
    try:
        db.registrar_auditoria(
            "dominio_alterado",
            actor=ator,
            alvo_tipo="dominio",
            alvo_id=dominio,
            detalhe="; ".join(
                f"{campo}: {antes.get(campo)} -> {depois.get(campo)}"
                for campo in limpos
            )[:2000],
            ip=ip,
        )
    except Exception:
        pass
    return depois


def alterar_lote(dominios, campos: dict, ator: dict | None = None, ip: str = "") -> int:
    total = 0
    for dominio in dominios or ():
        try:
            alterar(dominio, campos, ator=ator, ip=ip)
            total += 1
        except (ValueError, LookupError):
            continue
    return total


def ignorar(dominio: str, ator: dict | None = None, ip: str = "") -> bool:
    """Omite o dominio das proximas buscas, sem tirar da lista."""
    dominio = normalizar(dominio)
    if not dominio_valido(dominio):
        raise ValueError("Domínio inválido.")
    if not db.ignorar_dominio(dominio):
        return False
    try:
        db.registrar_auditoria(
            "dominio_omitido",
            actor=ator,
            alvo_tipo="dominio",
            alvo_id=dominio,
            detalhe="omitido das próximas buscas; continua na lista de domínios",
            ip=ip,
        )
    except Exception:
        pass
    return True


def ignorar_lote(dominios, ator: dict | None = None, ip: str = "") -> int:
    total = 0
    for dominio in dominios or ():
        try:
            if ignorar(dominio, ator=ator, ip=ip):
                total += 1
        except ValueError:
            continue
    return total


def desomitir(dominio: str, ator: dict | None = None, ip: str = "") -> bool:
    """Volta a mostrar o dominio nas buscas (tira da lista de omitidos)."""
    dominio = normalizar(dominio)
    if not dominio_valido(dominio):
        raise ValueError("Domínio inválido.")
    if not db.permitir_dominio(dominio):
        return False
    try:
        db.registrar_auditoria(
            "dominio_mostrado",
            actor=ator,
            alvo_tipo="dominio",
            alvo_id=dominio,
            detalhe="voltou a aparecer nas buscas",
            ip=ip,
        )
    except Exception:
        pass
    return True


def desomitir_lote(dominios, ator: dict | None = None, ip: str = "") -> int:
    total = 0
    for dominio in dominios or ():
        try:
            if desomitir(dominio, ator=ator, ip=ip):
                total += 1
        except ValueError:
            continue
    return total


def verificar(dominio: str, ator: dict | None = None, ip: str = "") -> dict:
    """Pede ao coletor (K0) para conferir o dominio; nunca faz HTTP aqui."""
    dominio = normalizar(dominio)
    if not dominio_valido(dominio):
        raise ValueError("Domínio inválido.")
    resultado = coletor.verificar_dominio(dominio)
    if resultado.get("estado") == "indisponivel":
        return resultado
    db.atualizar_dominio_admin(
        dominio,
        {
            "ativo": _texto_status(resultado.get("ativo")),
            "redireciona_para": normalizar(resultado.get("redireciona_para") or ""),
            "verificado_em": resultado.get("verificado_em") or "",
        },
    )
    destino = normalizar(resultado.get("redireciona_para") or "")
    if destino and destino != dominio and dominio_valido(destino):
        # Redirecionamento vira sugestao; nunca aprovacao automatica.
        db.semear_dominios(
            [
                {
                    "dominio": destino,
                    "status": "sugerido",
                    "observacao": f"redirecionamento de {dominio}",
                }
            ],
            origem="auto",
        )
    try:
        db.registrar_auditoria(
            "dominio_verificado",
            actor=ator,
            alvo_tipo="dominio",
            alvo_id=dominio,
            detalhe=f"ativo {resultado.get('ativo')} · destino {destino or '-'}",
            ip=ip,
        )
    except Exception:
        pass
    return resultado


def contadores(dominio: str) -> dict:
    """Aparicoes, confirmados, removidos, reincidencias e tempo medio."""
    dominio = normalizar(dominio)
    base = db.obter_dominio_suspeito(dominio) or {}
    return {
        "aparicoes": int(base.get("n_aparicoes") or 0),
        "confirmados": int(base.get("n_confirmados") or 0),
        "removidos": db.contar_removidos_do_dominio(dominio),
        "reincidencias": db.contar_reincidencias_do_dominio(dominio),
        "tempo_medio_dias": db.tempo_medio_remocao_dominio(dominio),
    }


def filtrar(itens, *, busca="", tipo="", status="", foco="", ativo=""):
    busca = (busca or "").strip().lower()
    resultado = []
    for item in itens or ():
        if busca and busca not in item["dominio"] and busca not in (
            item.get("observacao") or ""
        ).lower():
            continue
        if tipo and item.get("tipo") != tipo:
            continue
        if status and item.get("status") != status:
            continue
        if foco in {"sim", "nao"} and bool(item.get("foco")) != (foco == "sim"):
            continue
        if ativo and (item.get("ativo") or "desconhecido") != ativo:
            continue
        resultado.append(item)
    return resultado
