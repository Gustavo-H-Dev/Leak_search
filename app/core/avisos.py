"""Avisos por e-mail: texto sem conteudo sensivel e envio por SMTP.

O e-mail nunca leva trecho, miniatura ou URL do site: so a contagem de novos,
o dominio e o titulo dos tres de maior nota, e o link da fila. O link exige
login e nao carrega dados na URL.

O transporte e SMTP puro, entao serve para Resend, Postmark, Mailgun, Amazon
SES, SendGrid ou um servidor proprio: basta preencher SMTP_HOST, SMTP_PORT,
SMTP_USER, SMTP_PASSWORD e SMTP_FROM.
"""

import html
import logging
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from app import db
from app.core import paleta, pontuacao

logger = logging.getLogger(__name__)
TIPOS = {
    "novos": "Novos resultados",
    "removido": "Conteúdo saiu do ar",
    "resumo_diario": "Resumo diário",
    "resumo_semanal": "Resumo semanal",
    "reupload": "Possíveis reuploads",
}

# Endereço dos links quando APP_BASE_URL não está definido. É o mesmo padrão do
# compose, do OAuth e do README: 8000, não 3000.
BASE_URL_PADRAO = "http://localhost:8000"


def configuracao_smtp() -> dict:
    try:
        porta = int(os.getenv("SMTP_PORT", "587") or 587)
    except ValueError:
        porta = 587
    return {
        "host": os.getenv("SMTP_HOST", "").strip(),
        "porta": porta,
        "usuario": os.getenv("SMTP_USER", "").strip(),
        "senha": os.getenv("SMTP_PASSWORD", ""),
        "remetente": os.getenv("SMTP_FROM", "").strip(),
        "tls": os.getenv("SMTP_TLS", "1").strip().lower() not in {"0", "false", "nao"},
        "ssl": (
            os.getenv("SMTP_SSL", "").strip().lower() in {"1", "true", "sim"}
            or os.getenv("SMTP_USE_SSL", "").strip().lower() in {"1", "true", "sim"}
        ),
    }


def configurado() -> bool:
    dados = configuracao_smtp()
    return bool(dados["host"] and dados["remetente"])


def _base_url() -> str:
    return (os.getenv("APP_BASE_URL", "").strip().rstrip("/")) or BASE_URL_PADRAO


def url_da_fila() -> str:
    return f"{_base_url()}/revisao"


def url_do_acompanhamento() -> str:
    return f"{_base_url()}/acompanhar"


def avisar_base_url_ausente() -> bool:
    """Registra no boot que os links dos e-mails cairão no endereço local."""
    if (os.getenv("APP_BASE_URL") or "").strip():
        return False
    logger.warning(
        "APP_BASE_URL não definido: os links dos avisos por e-mail usam %s. "
        "Configure APP_BASE_URL com o endereço público.",
        BASE_URL_PADRAO,
    )
    return True


def _nome(usuario) -> str:
    return (usuario["public_name"] or usuario["username"] or "").strip()


def _titulo_curto(texto, limite=70) -> str:
    limpo = " ".join((texto or "").split())
    if len(limpo) <= limite:
        return limpo or "(sem título)"
    return limpo[: limite - 1].rstrip() + "…"


def _linhas_top(top) -> list[str]:
    return [
        f"- {item['dominio']} — {_titulo_curto(item['title'])}"
        for item in top
    ]


def _texto_base(nome, total, top, link, periodo) -> str:
    linhas = _linhas_top(top)
    return (
        f"Olá, {nome}.\n\n"
        f"{total} novo(s) resultado(s) {periodo} para revisar.\n\n"
        "Os 3 de maior nota (só site e título):\n"
        + ("\n".join(linhas) if linhas else "- nenhum")
        + f"\n\nAbrir a fila de revisão: {link}\n"
        "\nO link pede login. Nenhum trecho, imagem ou endereço do site vai "
        "neste e-mail.\n"
        "\nVocê recebe este aviso porque ativou as notificações em "
        "Configurações. Dá para desligar a qualquer momento.\n"
    )


def _html_documento(conteudo: str, titulo: str) -> str:
    """Envelope do e-mail: sempre no tema claro, com estilo inline.

    Cliente de e-mail não lê `var()` nem a folha do produto, então as cores
    vêm de `app.core.paleta` (que lê a fonte única, tema.css). O `color-scheme`
    fixa o claro mesmo para quem usa o modo escuro no sistema ou no cliente.
    """
    fundo = paleta.cor("claro", "bg")
    cartao = paleta.cor("claro", "surface")
    texto = paleta.cor("claro", "text")
    suave = paleta.cor("claro", "text-muted")
    borda = paleta.cor("claro", "border")
    return f"""<!doctype html>
<html lang="pt-br"><head>
<meta charset="utf-8">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{html.escape(titulo)}</title>
</head>
<body bgcolor="{fundo}" style="margin:0;padding:24px;background:{fundo};color:{texto};font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.55">
<div style="max-width:560px;margin:0 auto;background:{cartao};border:1px solid {borda};border-radius:12px;padding:24px">
{conteudo}
<p style="margin:18px 0 0;color:{suave};font-size:12px;line-height:1.5">
O link pede login e não carrega dados na URL. Nenhum trecho, imagem ou
endereço do site vai neste e-mail. Você recebe este aviso porque ativou as
notificações em Configurações; dá para desligar a qualquer momento.
</p>
</div>
</body></html>"""


def _html_base(nome, total, top, link, periodo) -> str:
    link_cor = paleta.cor("claro", "primary-soft")
    itens = "".join(
        '<li style="margin:0 0 4px"><strong>{}</strong> — {}</li>'.format(
            html.escape(item["dominio"] or ""), html.escape(_titulo_curto(item["title"]))
        )
        for item in top
    ) or "<li>nenhum</li>"
    conteudo = f"""<p style="margin:0 0 12px">Olá, {html.escape(nome)}.</p>
<p style="margin:0 0 12px"><strong>{total} novo(s) resultado(s)</strong> {html.escape(periodo)} para revisar.</p>
<p style="margin:0 0 12px">Os 3 de maior nota (só site e título):</p>
<ul style="margin:0 0 12px;padding-left:20px">{itens}</ul>
<p style="margin:0"><a style="color:{link_cor};font-weight:600" href="{html.escape(link)}">Abrir a fila de revisão</a></p>"""
    return _html_documento(conteudo, f"{total} novo(s) resultado(s) para revisar")


def montar_email_novos(usuario, total, top):
    assunto = f"{total} novo(s) resultado(s) para revisar"
    link = url_da_fila()
    nome = _nome(usuario)
    return (
        assunto,
        _texto_base(nome, total, top, link, "depois da última varredura"),
        _html_base(nome, total, top, link, "depois da última varredura"),
    )


def montar_email_resumo(usuario, tipo, total, top):
    periodo = "hoje" if tipo == "resumo_diario" else "nesta semana"
    assunto = f"Resumo {'diário' if tipo == 'resumo_diario' else 'semanal'}: {total} novo(s)"
    link = url_da_fila()
    nome = _nome(usuario)
    return assunto, _texto_base(nome, total, top, link, periodo), _html_base(
        nome, total, top, link, periodo
    )


def montar_email_reuploads(usuario, itens):
    """Aviso sem trecho: so dominio, titulo e a contagem de reuploads."""
    total = len(itens)
    assunto = f"{total} possível(is) reupload(s) de conteúdo removido"
    link = url_da_fila()
    nome = _nome(usuario)
    linhas = [
        f"- {item.get('novo_dominio') or item.get('dominio') or 'site'} — "
        f"{_titulo_curto(item.get('novo_titulo'))}"
        for item in itens[:5]
    ]
    texto = (
        f"Olá, {nome}.\n\n"
        f"{total} possível(is) reupload(s) de conteúdo removido para revisar.\n\n"
        "Só site e título, sem trecho nem imagem:\n"
        + ("\n".join(linhas) if linhas else "- nenhum")
        + f"\n\nAbrir a revisão: {link}\n"
        "\nO aviso leva apenas domínio, título e a contagem de possíveis "
        "reuploads. Nenhum trecho, imagem ou endereço do site vai neste e-mail.\n"
        "\nVocê recebe este aviso porque ativou as notificações em "
        "Configurações. Dá para desligar a qualquer momento.\n"
    )
    itens_html = "".join(
        "<li><strong>{}</strong> — {}</li>".format(
            html.escape(item.get("novo_dominio") or item.get("dominio") or "site"),
            html.escape(_titulo_curto(item.get("novo_titulo"))),
        )
        for item in itens[:5]
    ) or "<li>nenhum</li>"
    link_cor = paleta.cor("claro", "primary-soft")
    conteudo = f"""<p style="margin:0 0 12px">Olá, {html.escape(nome)}.</p>
<p style="margin:0 0 12px"><strong>{total} possível(is) reupload(s)</strong> de conteúdo removido para revisar.</p>
<p style="margin:0 0 12px">Só site e título, sem trecho nem imagem:</p>
<ul style="margin:0 0 12px;padding-left:20px">{itens_html}</ul>
<p style="margin:0"><a style="color:{link_cor};font-weight:600" href="{html.escape(link)}">Abrir a revisão</a></p>"""
    corpo_html = _html_documento(
        conteudo, f"{total} possível(is) reupload(s) de conteúdo removido"
    )
    return assunto, texto, corpo_html


def _contar_por_dominio(itens) -> list[tuple[str, int]]:
    contagem: dict[str, int] = {}
    for item in itens:
        dominio = (item.get("dominio") or "").strip() or "site"
        contagem[dominio] = contagem.get(dominio, 0) + 1
    return sorted(contagem.items(), key=lambda par: (-par[1], par[0]))


def montar_email_remocao(usuario, itens):
    """Aviso curto: quantos links saíram, em quais sites e o acompanhamento."""
    total = len(itens)
    assunto = (
        "1 conteúdo saiu do ar"
        if total == 1
        else f"{total} conteúdos saíram do ar"
    )
    link = url_do_acompanhamento()
    nome = _nome(usuario)
    por_dominio = _contar_por_dominio(itens)
    linhas = [f"- {dominio} ({quantos})" for dominio, quantos in por_dominio]
    texto = (
        f"Olá, {nome}.\n\n"
        f"{total} link(s) que você pediu para remover saíram do ar.\n\n"
        "Por site:\n"
        + ("\n".join(linhas) if linhas else "- nenhum")
        + f"\n\nAcompanhar os seus pedidos: {link}\n"
        "\nO link pede login. Nenhum trecho, imagem ou endereço do site vai "
        "neste e-mail.\n"
        "\nVocê recebe este aviso porque ativou “quando um conteúdo sair do ar” "
        "nas suas preferências. Dá para desligar a qualquer momento.\n"
    )
    itens_html = "".join(
        "<li><strong>{}</strong> ({})</li>".format(html.escape(dominio), quantos)
        for dominio, quantos in por_dominio
    ) or "<li>nenhum</li>"
    link_cor = paleta.cor("claro", "primary-soft")
    conteudo = f"""<p style="margin:0 0 12px">Olá, {html.escape(nome)}.</p>
<p style="margin:0 0 12px"><strong>{total} link(s)</strong> que você pediu para remover saíram do ar.</p>
<p style="margin:0 0 12px">Por site:</p>
<ul style="margin:0 0 12px;padding-left:20px">{itens_html}</ul>
<p style="margin:0"><a style="color:{link_cor};font-weight:600" href="{html.escape(link)}">Acompanhar os seus pedidos</a></p>"""
    corpo_html = _html_documento(conteudo, "Conteúdo fora do ar")
    return assunto, texto, corpo_html


def notificar_remocao(criadora_id, acao_id):
    """Avisa que o link saiu do ar; a chave por ação evita duplicar."""
    preferencias = db.obter_preferencia_aviso(criadora_id)
    if not int(preferencias.get("email_removido") or 0):
        return 0
    usuario = db.obter_usuario_por_id(criadora_id)
    if usuario is None or not (usuario["email"] or "").strip():
        return 0
    acao = db.obter_acao_remocao(criadora_id, acao_id)
    if acao is None:
        return 0
    assunto, texto, corpo_html = montar_email_remocao(
        usuario, [{"dominio": acao.get("dominio") or ""}]
    )
    criado = db.criar_aviso(
        criadora_id,
        "removido",
        f"removido:{criadora_id}:{acao_id}",
        assunto,
        texto,
        corpo_html,
    )
    if criado:
        enviar_pendentes()
        return 1
    return 0


def notificar_reuploads(criadora_id, itens=None):
    """Enfileira um aviso por possivel reupload novo, usando as preferencias."""
    preferencias = db.obter_preferencia_aviso(criadora_id)
    if not int(preferencias.get("email_retorno") or 0):
        return 0
    usuario = db.obter_usuario_por_id(criadora_id)
    if usuario is None or not (usuario["email"] or "").strip():
        return 0
    itens = itens if itens is not None else db.listar_possiveis_reuploads(
        criadora_id, "novo"
    )
    if not itens:
        return 0
    assunto, texto, corpo_html = montar_email_reuploads(usuario, itens)
    criados = 0
    for item in itens:
        if db.criar_aviso(
            criadora_id,
            "reupload",
            f"reupload:{criadora_id}:{item['id']}",
            assunto,
            texto,
            corpo_html,
        ):
            criados += 1
    if criados:
        enviar_pendentes()
    return criados


def enviar_email(destino, assunto, texto, corpo_html) -> None:
    dados = configuracao_smtp()
    if not (dados["host"] and dados["remetente"]):
        raise RuntimeError("SMTP não configurado (SMTP_HOST/SMTP_FROM).")
    mensagem = EmailMessage()
    mensagem["Subject"] = assunto
    mensagem["From"] = dados["remetente"]
    mensagem["To"] = destino
    mensagem.set_content(texto)
    mensagem.add_alternative(corpo_html, subtype="html")
    # Porta 465 (SSL direto) é comum em provedores como Brevo e Mailgun.
    usar_ssl = dados["ssl"] or dados["porta"] == 465
    classe = smtplib.SMTP_SSL if usar_ssl else smtplib.SMTP
    with classe(dados["host"], dados["porta"], timeout=20) as conexao:
        if dados["tls"] and not usar_ssl:
            conexao.starttls()
        if dados["usuario"]:
            conexao.login(dados["usuario"], dados["senha"])
        conexao.send_message(mensagem)


def notificar_novos(criadora_id, execucao_id):
    """Cria o aviso da varredura quando a preferência está ligada."""
    preferencias = db.obter_preferencia_aviso(criadora_id)
    if not int(preferencias.get("email_scan") or 0):
        return None
    usuario = db.obter_usuario_por_id(criadora_id)
    if usuario is None or not (usuario["email"] or "").strip():
        return None
    candidatos = db.candidatos_novos_da_execucao(
        execucao_id, pontuacao.limiar_revisao()
    )
    if not candidatos:
        return None
    assunto, texto, corpo_html = montar_email_novos(
        usuario, len(candidatos), candidatos[:3]
    )
    aviso_id = db.criar_aviso(
        criadora_id, "novos", f"novos:{execucao_id}", assunto, texto, corpo_html
    )
    if aviso_id:
        enviar_pendentes()
    return aviso_id


def _quando(iso):
    try:
        momento = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento


def processar_resumos(base=None):
    """Enfileira resumos diário/semanal devidos, sem repetir o mesmo período."""
    base = base or datetime.now(timezone.utc)
    limiar = pontuacao.limiar_revisao()
    criados = []
    for usuario in db.listar_usuarios():
        if usuario["role"] == "admin":
            continue
        preferencias = db.obter_preferencia_aviso(usuario["id"])
        for tipo, chave_pref, dias in (
            ("resumo_diario", "resumo_diario", 1),
            ("resumo_semanal", "resumo_semanal", 7),
        ):
            if not int(preferencias.get(chave_pref) or 0):
                continue
            ultimo = _quando(preferencias.get(f"ultimo_{chave_pref}"))
            if ultimo is not None:
                if tipo == "resumo_diario" and ultimo.date() >= base.date():
                    continue
                if tipo == "resumo_semanal" and (base - ultimo) < timedelta(days=7):
                    continue
            desde = ultimo or (base - timedelta(days=dias))
            total = db.contar_novos_desde(usuario["id"], desde.isoformat(), limiar)
            if not total:
                continue
            top = db.top_candidatos_desde(usuario["id"], desde.isoformat(), limiar)
            assunto, texto, corpo_html = montar_email_resumo(usuario, tipo, total, top)
            chave = f"{tipo}:{usuario['id']}:{base.date().isoformat()}"
            if db.criar_aviso(usuario["id"], tipo, chave, assunto, texto, corpo_html):
                db.registrar_resumo_enviado(usuario["id"], tipo, base.isoformat())
                criados.append(usuario["id"])
    if criados:
        enviar_pendentes()
    return criados


def enviar_pendentes(limite=20):
    """Envia a caixa de saída. Sem SMTP configurado, nada é descartado."""
    if not configurado():
        return {"enviados": 0, "motivo": "SMTP não configurado."}
    enviados = 0
    for aviso in db.listar_avisos_pendentes(limite):
        if not (aviso["email"] or "").strip() or not int(aviso["email_verified"] or 0):
            db.marcar_aviso_erro(aviso["id"], "E-mail da conta não confirmado.")
            continue
        try:
            enviar_email(
                aviso["email"], aviso["assunto"], aviso["corpo_texto"], aviso["corpo_html"]
            )
            db.marcar_aviso_enviado(aviso["id"])
            enviados += 1
        except Exception as falha:  # SMTP fora do ar não derruba a busca
            logger.warning("Falha ao enviar aviso %s: %s", aviso["id"], falha)
            db.marcar_aviso_erro(aviso["id"], str(falha))
    return {"enviados": enviados, "motivo": ""}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    db.iniciar_banco()
    print(processar_resumos())
    print(enviar_pendentes())


if __name__ == "__main__":
    main()
