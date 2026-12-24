import asyncio
import csv
import io
import json
import logging
import mimetypes
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool

from app import db, scheduler
from app.core import (
    agendamento,
    telegram,
    atividade as atividade_core,
    autenticacao,
    avisos as avisos_core,
    busca_provedores,
    busca_web,
    analise,
    cadeia as cadeia_core,
    candidatos as candidatos_core,
    candidatos_imagem as candidatos_imagem_core,
    coletor,
    consentimento as consentimento_core,
    descoberta_contas,
    derrubadas as derrubadas_core,
    consultas_vazamento,
    dashboard as dashboard_core,
    estrategias_busca,
    datas,
    dominios_admin,
    dominios_suspeitos as dominios_core,
    escada as escada_core,
    fluxo_busca,
    imagens,
    instagram,
    limite_taxa,
    marcas_sites,
    oauth_google,
    pagina_minha as pagina_minha_core,
    pdf_simples,
    perfil_publico,
    perfis_monitorados as perfis_core,
    plataformas_perfil,
    pontuacao,
    produto,
    provedores_busca,
    referencias as referencias_core,
    remocao as remocao_core,
    representacao as representacao_core,
    reupload as reupload_core,
    revisao as revisao_core,
    revisao_imagem as revisao_imagem_core,
    rosto as rosto_core,
    validacao_imagem as validacao_imagem_core,
    seguranca,
    serpapi,
    sites_oficiais,
    tema as tema_core,
    tipo_fonte as tipo_fonte_core,
    tinyfish,
)
from app.core.middleware_auth import AutenticacaoMiddleware

PASTA_OFICIAIS = Path(os.getenv("MEDIA_DIR", "media/oficiais"))
PASTA_FOTOS_BUSCA = Path(
    os.getenv(
        "USER_SEARCH_MEDIA_DIR",
        str(PASTA_OFICIAIS.parent / "fotos_busca"),
    )
)
EXTENSOES_PERMITIDAS = {".jpg", ".jpeg", ".png", ".webp"}
TAMANHO_MAXIMO = 20 * 1024 * 1024  # 20 MB
logger = logging.getLogger(__name__)

# Vitrine dos componentes em /dev/componentes. Fica desligada por padrao: em
# producao nenhuma variavel e definida, entao a rota responde 404.
COMPONENTES_DEV_ATIVO = os.getenv("APP_ENV", "").strip().lower() in {
    "dev",
    "development",
    "local",
} or os.getenv("DEV_COMPONENTES", "").strip().lower() in {"1", "true", "yes"}

WHATSAPP_PADRAO = "https://wa.me/5548988664421"


def _link_whatsapp(texto: str = "") -> str:
    """Link da equipe no WhatsApp; aceita número puro ou URL em WHATSAPP_EQUIPE."""
    base = (os.getenv("WHATSAPP_EQUIPE", "").strip().rstrip("/")) or WHATSAPP_PADRAO
    if base.isdigit():
        base = f"https://wa.me/{base}"
    if not texto:
        return base
    return f"{base}?text={quote(texto)}"


PASTA_OFICIAIS.mkdir(parents=True, exist_ok=True)
PASTA_FOTOS_BUSCA.mkdir(parents=True, exist_ok=True)
db.iniciar_banco()
avisos_core.avisar_base_url_ausente()
referencias_core.limpar_temporarios()


def _remover_criadoras_antigas():
    for arquivo_antigo in db.remover_criadoras_sem_conta():
        if Path(arquivo_antigo).name != arquivo_antigo:
            logger.error("Arquivo antigo com caminho inválido não foi removido: %s", arquivo_antigo)
            continue
        try:
            (PASTA_OFICIAIS / arquivo_antigo).unlink(missing_ok=True)
        except OSError:
            logger.exception("Não foi possível remover arquivo antigo: %s", arquivo_antigo)


_remover_criadoras_antigas()

app = FastAPI(title=f"{produto.nome()} de Vazamentos")
session_secret = db.obter_segredo_sessao()
app.add_middleware(AutenticacaoMiddleware)
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() in {"1", "true", "yes"}
app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    session_cookie="leak_search_session",
    max_age=14 * 24 * 60 * 60,
    same_site="lax",
    https_only=COOKIE_SECURE,
)
app.add_middleware(seguranca.CabecalhosSeguranca)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.on_event("startup")
def _iniciar_agendador_do_site():
    """Agendador embutido (padrão no Render): lê o Telegram e roda as rotinas.

    Em testes e quando AGENDADOR_NO_SITE=0 (serviço scheduler do compose) a
    thread não sobe. Falha aqui nunca derruba o site.
    """
    try:
        scheduler.iniciar_agendador_no_site()
    except Exception:
        logger.exception("Falha ao iniciar o agendador embutido do site")


def _contexto_template(request: Request):
    session = request.scope.get("session", {})
    usuario = getattr(request.state, "user", None)
    # O tema vai no <html> ja na primeira resposta: nenhuma piscada.
    tema = tema_core.resolver(usuario, request)
    return {
        "csrf_token": session.get("csrf_token", ""),
        "current_user": usuario,
        "tema": tema,
        "tema_cor": tema_core.cor_do_tema(tema),
        "tema_cores_auto": tema_core.COR_DO_TEMA_AUTO,
        "tema_opcoes": tema_core.TEMAS,
        "tema_rotulos": tema_core.ROTULOS,
        "favicon": tema_core.arquivo_favicon(tema),
        "produto": produto.nome(),
        "caminho_atual": request.url.path,
        "google_login_ativo": oauth_google.configurado(),
    }


templates = Jinja2Templates(
    directory="app/templates",
    context_processors=[_contexto_template],
)
# Toda data que aparece na tela sai no horario de Brasilia: o banco guarda UTC e
# a conversao acontece aqui, sem escrever o fuso na interface.
templates.env.filters["quando"] = datas.formatar
templates.env.filters["quando_dia"] = datas.formatar_data
# Nome humano do bloco de consulta: código só existe no código e no banco.
templates.env.filters["bloco"] = lambda codigo: estrategias_busca.MODELOS_ROTULOS.get(
    str(codigo or ""), str(codigo or "—")
)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "Gustavo.souza").strip()
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip()
ADMIN_INITIAL_PASSWORD = os.getenv("ADMIN_INITIAL_PASSWORD", "")
if ADMIN_INITIAL_PASSWORD:
    email_admin = autenticacao.validar_email(ADMIN_EMAIL)
    db.criar_admin_se_ausente(
        ADMIN_USERNAME,
        email_admin,
        autenticacao.hash_senha(ADMIN_INITIAL_PASSWORD),
    )
elif not db.obter_usuario_por_login(ADMIN_USERNAME):
    logger.warning(
        "Conta admin ainda não criada. Configure ADMIN_EMAIL e ADMIN_INITIAL_PASSWORD."
    )


async def validar_csrf(request: Request):
    esperado = request.session.get("csrf_token", "")

    # Tenta o header X-CSRFToken primeiro (usado por fetch com headers)
    enviado = request.headers.get("x-csrftoken")

    # Se nao tiver header, tenta ler do corpo do formulário (FormData)
    if not enviado:
        try:
            formulario = await request.form()
            enviado = formulario.get("csrf_token")
        except Exception:
            enviado = None

    logger.info(f"CSRF validation: enviado={bool(enviado)}, esperado={bool(esperado)}, session_keys={list(request.session.keys())}")
    if not isinstance(enviado, str) or not secrets.compare_digest(enviado, esperado):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")


def _csrf():
    return [Depends(validar_csrf)]


def exigir_admin(request: Request):
    usuario = request.state.user
    if not usuario or usuario["role"] != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")


def _admin_csrf():
    return [Depends(exigir_admin), Depends(validar_csrf)]


def exigir_operador(request: Request):
    """Operador e admin entram no console; a criadora não."""
    usuario = request.state.user
    if not usuario or usuario["role"] not in {"operador", "admin"}:
        raise HTTPException(
            status_code=403, detail="Acesso restrito ao operador de representação."
        )


def _operador_csrf():
    return [Depends(exigir_operador), Depends(validar_csrf)]


def _ator_do_pedido(request: Request) -> dict:
    usuario = request.state.user
    return dict(usuario) if usuario else {}


def _criadora_do_operador(request: Request, criadora_id: int):
    """O operador só alcança as criadoras atribuídas a ele."""
    atual = request.state.user
    if atual["role"] == "admin":
        alvo = db.obter_usuario_por_id(criadora_id)
    elif not db.criadora_atribuida(atual["id"], criadora_id):
        raise HTTPException(
            status_code=403, detail="Esta criadora não está atribuída a você."
        )
    else:
        alvo = db.obter_usuario_por_id(criadora_id)
    if alvo is None:
        raise HTTPException(status_code=404, detail="Criadora não encontrada.")
    return alvo


@app.get("/arquivos/{nome_arquivo}", dependencies=[Depends(exigir_admin)])
def obter_arquivo_catalogo(nome_arquivo: str):
    if Path(nome_arquivo).name != nome_arquivo:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    caminho = PASTA_OFICIAIS / nome_arquivo
    if not caminho.is_file():
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    return FileResponse(caminho, media_type=mimetypes.guess_type(nome_arquivo)[0])


def _usuario_alvo_busca(request: Request, usuario_id: int = 0):
    atual = request.state.user
    if atual["role"] == "operador":
        if not usuario_id:
            atribuidas = db.criadoras_do_operador(atual["id"])
            if len(atribuidas) == 1:
                usuario_id = atribuidas[0]["id"]
            elif not atribuidas:
                raise HTTPException(
                    status_code=403,
                    detail="Nenhuma criadora atribuída a você ainda.",
                )
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Escolha a criadora no console do operador.",
                )
        _criadora_do_operador(request, usuario_id)
    elif atual["role"] != "admin":
        if usuario_id and usuario_id != atual["id"]:
            raise HTTPException(
                status_code=403,
                detail="Clientes só podem pesquisar a própria conta.",
            )
        usuario_id = atual["id"]
    elif not usuario_id:
        usuario_id = atual["id"]

    alvo = db.obter_usuario_por_id(usuario_id)
    if alvo is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    return alvo


def _proximo_caminho(valor: str) -> str:
    if valor.startswith("/") and not valor.startswith("//") and not re.search(r"[\r\n]", valor):
        return valor
    return "/"


@app.post("/tema", dependencies=_csrf())
def definir_tema(
    request: Request,
    tema: str = Form(...),
    proximo: str = Form("/"),
):
    """Troca o tema: grava no banco (se logada) e no cookie (vale no login)."""
    valor = tema_core.normalizar(tema)
    if valor is None:
        raise HTTPException(status_code=400, detail="Tema inválido.")
    usuario = getattr(request.state, "user", None)
    if usuario:
        db.definir_tema_usuario(usuario["id"], valor)
        db.registrar_auditoria(
            "tema_alterado",
            actor=usuario,
            alvo_tipo="usuario",
            alvo_id=usuario["id"],
            detalhe=f"Tema: {valor}.",
        )
    resposta = RedirectResponse(_proximo_caminho(proximo), status_code=303)
    tema_core.aplicar_cookie(resposta, valor, secure=COOKIE_SECURE)
    return resposta


def _nova_sessao(request: Request, user_id: int):
    token = secrets.token_urlsafe(32)
    expira = (datetime.now(timezone.utc) + timedelta(days=14)).isoformat()
    db.criar_sessao(autenticacao.hash_token(token), user_id, expira)
    request.session.clear()
    request.session["auth_session"] = token
    request.session["csrf_token"] = secrets.token_urlsafe(32)


def _url_aplicacao(path: str, **parametros: str) -> str:
    base_url = os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")
    return f"{base_url}{path}?{urlencode(parametros)}"


def _criar_token_email(user_id: int, finalidade: str, validade: timedelta):
    token, token_hash, expira = autenticacao.gerar_token(validade)
    db.salvar_token_auth(token_hash, user_id, finalidade, expira)
    return token


async def _enviar_email_token(
    user_id: int,
    email: str,
    username: str,
    finalidade: str,
):
    if finalidade == "confirmar_email":
        token = _criar_token_email(
            user_id, finalidade, timedelta(hours=24)
        )
        link = _url_aplicacao("/confirmar-email", token=token)
        assunto = "Confirme seu e-mail"
        corpo = (
            f"Olá, {username}.\n\n"
            "Para confirmar seu endereço de e-mail, abra este link:\n"
            f"{link}\n\nO link expira em 24 horas."
        )
    else:
        token = _criar_token_email(user_id, finalidade, timedelta(hours=1))
        link = _url_aplicacao("/redefinir-senha", token=token)
        assunto = "Redefinição de senha"
        corpo = (
            f"Olá, {username}.\n\n"
            "Para definir uma nova senha, abra este link:\n"
            f"{link}\n\nO link expira em 1 hora. "
            "Se você não solicitou isso, ignore esta mensagem."
        )
    await run_in_threadpool(autenticacao.enviar_email, email, assunto, corpo)


@app.get("/login", response_class=HTMLResponse)
def login_formulario(
    request: Request,
    next: str = "/",
    erro: str = "",
    mensagem: str = "",
):
    if request.state.user:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "erro": erro,
            "next": _proximo_caminho(next),
            "mensagem": (
                "Senha redefinida. Entre com sua nova senha."
                if mensagem == "senha_alterada"
                else mensagem
            ),
        },
    )


@app.post("/login", response_class=HTMLResponse, dependencies=_csrf())
async def login(
    request: Request,
    username: str = Form(...),
    senha: str = Form(...),
    next: str = Form("/"),
):
    ip = seguranca.ip_do_cliente(request)
    tentativas = db.tentativas_login_recentes(username, ip)
    if max(tentativas["por_usuario"], tentativas["por_ip"]) >= db.MAX_TENTATIVAS_LOGIN:
        db.registrar_auditoria(
            "login_bloqueado",
            alvo_tipo="login",
            alvo_id=username.strip(),
            detalhe="Limite de tentativas em 15 minutos.",
            ip=ip,
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "erro": "Muitas tentativas. Aguarde 15 minutos e tente de novo.",
                "mensagem": "",
                "next": _proximo_caminho(next),
            },
            status_code=429,
        )
    usuario = db.obter_usuario_por_login(username.strip())
    if not usuario or not autenticacao.verificar_senha(usuario["password_hash"], senha):
        db.registrar_tentativa_login(username, ip)
        if max(tentativas["por_usuario"], tentativas["por_ip"]) + 1 >= db.MAX_TENTATIVAS_LOGIN:
            db.registrar_auditoria(
                "login_falha",
                alvo_tipo="login",
                alvo_id=username.strip(),
                detalhe="Atingiu o limite de tentativas em 15 minutos.",
                ip=ip,
            )
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "erro": "Usuário ou senha incorretos.",
                "mensagem": "",
                "next": _proximo_caminho(next),
            },
            status_code=400,
        )
    db.limpar_tentativas_login(username, ip)
    if not usuario["email_verified"] and autenticacao.confirmacao_email_obrigatoria():
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "erro": "Confirme seu e-mail antes de entrar.",
                "mensagem": "",
                "next": _proximo_caminho(next),
            },
            status_code=403,
        )
    if not usuario["email_verified"]:
        db.confirmar_email(usuario["id"])
    if autenticacao.password_hasher.check_needs_rehash(usuario["password_hash"]):
        db.atualizar_senha(
            usuario["id"], autenticacao.hash_senha(senha)
        )
    db.limpar_tentativas_login(username, ip)
    _nova_sessao(request, usuario["id"])
    # A conta manda: o cookie passa a refletir o tema salvo na pessoa.
    tema_salvo = tema_core.do_usuario(usuario)
    # Conta criada pelo admin entra no onboarding no primeiro acesso.
    if (usuario["role"] != "admin"
            and perfis_core.consumir_onboarding_pendente(usuario["id"])):
        resposta = RedirectResponse("/onboarding", status_code=303)
    else:
        resposta = RedirectResponse(_proximo_caminho(next), status_code=303)
    if tema_salvo:
        tema_core.aplicar_cookie(resposta, tema_salvo, secure=COOKIE_SECURE)
    return resposta


def _erro_login_google(request: Request, mensagem: str, status_code: int = 400):
    return templates.TemplateResponse(
        request,
        "login.html",
        {"erro": mensagem, "mensagem": "", "next": "/"},
        status_code=status_code,
    )


def _entrar_com_google(
    request: Request,
    usuario,
    destino: str = "/",
    evento: str = "login_google",
):
    """Abre a mesma sessao do login por senha, com auditoria própria."""
    _nova_sessao(request, usuario["id"])
    db.registrar_auditoria(
        evento,
        actor=usuario,
        alvo_tipo="usuario",
        alvo_id=usuario["id"],
        detalhe="Entrada com Google.",
        ip=seguranca.ip_do_cliente(request),
    )
    resposta = RedirectResponse(_proximo_caminho(destino or "/"), status_code=303)
    tema_salvo = tema_core.do_usuario(usuario)
    if tema_salvo:
        tema_core.aplicar_cookie(resposta, tema_salvo, secure=COOKIE_SECURE)
    return resposta


def _usuario_para_google(email: str) -> str:
    """Gera um @ livre a partir do e-mail; o onboarding deixa trocar o nome."""
    base = re.sub(r"[^A-Za-z0-9._-]+", ".", email.split("@")[0]).strip("._-")[:26]
    if len(base) < 3:
        base = (base + "pessoa")[:26]
    candidato = base
    for _ in range(20):
        ocupado = candidato.casefold() == ADMIN_USERNAME.casefold() or (
            db.obter_usuario_por_login(candidato) is not None
        )
        if not ocupado:
            return candidato
        candidato = f"{base[:27]}.{secrets.randbelow(9000) + 1000}"
    return f"{base[:20]}.{secrets.token_hex(4)}"


@app.get("/entrar-google")
def entrar_com_google(request: Request, next: str = "/"):
    """Manda a pessoa ao Google por link: o CSP não permite formulário fora."""
    if request.state.user:
        return RedirectResponse("/", status_code=303)
    if not oauth_google.configurado():
        return _erro_login_google(
            request,
            "A entrada com Google ainda não está configurada no servidor.",
            503,
        )
    estado, verificador, desafio = oauth_google.novo_estado()
    request.session["oauth_google_estado"] = estado
    request.session["oauth_google_verificador"] = verificador
    request.session["oauth_google_destino"] = _proximo_caminho(next)
    return RedirectResponse(
        oauth_google.url_autorizacao(estado, desafio), status_code=303
    )


@app.get("/auth/google/callback", response_class=HTMLResponse)
def google_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
):
    esperado = request.session.pop("oauth_google_estado", "")
    verificador = request.session.pop("oauth_google_verificador", "")
    destino = request.session.pop("oauth_google_destino", "/") or "/"
    if error:
        return _erro_login_google(request, "A entrada com Google foi cancelada.")
    if (
        not code
        or not esperado
        or not isinstance(state, str)
        or not secrets.compare_digest(state, esperado)
    ):
        return _erro_login_google(
            request, "A entrada com Google expirou. Tente de novo."
        )
    if not oauth_google.configurado():
        return _erro_login_google(
            request,
            "A entrada com Google ainda não está configurada no servidor.",
            503,
        )
    try:
        token = oauth_google.trocar_codigo(code, verificador)
        dados = oauth_google.dados_do_usuario(token)
    except oauth_google.ErroGoogle:
        logger.exception("Falha ao falar com o Google")
        return _erro_login_google(
            request,
            "O Google não respondeu agora. Tente de novo em instantes.",
            502,
        )
    if not dados["email_verified"]:
        return _erro_login_google(
            request,
            "O Google não confirmou este e-mail. Entre com sua senha ou use outro e-mail.",
        )
    try:
        email = autenticacao.validar_email(dados["email"])
    except ValueError:
        return _erro_login_google(request, "O Google não devolveu um e-mail válido.")
    if not dados["sub"]:
        return _erro_login_google(
            request, "O Google não devolveu a identificação da conta."
        )

    identidade = db.obter_identidade_externa("google", dados["sub"])
    if identidade:
        usuario = db.obter_usuario_por_id(identidade["user_id"])
        if usuario is None:
            return _erro_login_google(
                request, "A conta ligada a este Google não existe mais."
            )
        return _entrar_com_google(request, usuario, destino)

    usuario = db.obter_usuario_por_email(email)
    if usuario is not None:
        ligado = db.identidade_externa_do_usuario(usuario["id"], "google")
        if ligado and ligado["provedor_user_id"] != dados["sub"]:
            return _erro_login_google(
                request, "Esta conta já está ligada a outra conta do Google."
            )
        if usuario["password_hash"]:
            # Mesmo e-mail numa conta com senha: confirma a senha uma vez
            # antes de ligar o Google, para ninguém tomar a conta.
            request.session["google_pendente"] = {
                "sub": dados["sub"],
                "email": email,
                "destino": destino,
            }
            return templates.TemplateResponse(
                request,
                "google_confirmar.html",
                {"email": email, "erro": ""},
            )
        db.vincular_identidade_externa(usuario["id"], "google", dados["sub"], email)
        return _entrar_com_google(request, usuario, destino, evento="vinculo_google")

    username = _usuario_para_google(email)
    novo_id = None
    for _ in range(2):
        try:
            novo_id = db.criar_usuario_sem_senha(
                username, email, (dados["nome"] or "").strip()[:80] or None
            )
            break
        except db.INTEGRITY_ERRORS:
            username = _usuario_para_google(email)
    if novo_id is None:
        return _erro_login_google(
            request, "Não foi possível criar a conta agora. Tente de novo.", 500
        )
    db.vincular_identidade_externa(novo_id, "google", dados["sub"], email)
    perfis_core.marcar_onboarding_pendente(novo_id)
    _nova_sessao(request, novo_id)
    db.registrar_auditoria(
        "cadastro_google",
        actor=db.obter_usuario_por_id(novo_id),
        alvo_tipo="usuario",
        alvo_id=novo_id,
        detalhe="Conta criada com Google.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse("/onboarding", status_code=303)


@app.post(
    "/auth/google/vincular",
    response_class=HTMLResponse,
    dependencies=_csrf(),
)
def google_vincular(request: Request, senha: str = Form(...)):
    pendente = request.session.get("google_pendente")
    if not isinstance(pendente, dict) or not pendente.get("sub"):
        return _erro_login_google(
            request, "A entrada com Google expirou. Tente de novo."
        )
    email = str(pendente.get("email") or "")
    usuario = db.obter_usuario_por_email(email)
    if usuario is None or not usuario["password_hash"]:
        request.session.pop("google_pendente", None)
        return _erro_login_google(request, "A conta não existe mais. Tente de novo.")
    ip = seguranca.ip_do_cliente(request)
    tentativas = db.tentativas_login_recentes(usuario["username"], ip)
    if max(tentativas["por_usuario"], tentativas["por_ip"]) >= db.MAX_TENTATIVAS_LOGIN:
        return templates.TemplateResponse(
            request,
            "google_confirmar.html",
            {
                "email": email,
                "erro": "Muitas tentativas. Aguarde 15 minutos e tente de novo.",
            },
            status_code=429,
        )
    if not autenticacao.verificar_senha(usuario["password_hash"], senha):
        db.registrar_tentativa_login(usuario["username"], ip)
        return templates.TemplateResponse(
            request,
            "google_confirmar.html",
            {"email": email, "erro": "Senha incorreta. Tente de novo."},
            status_code=400,
        )
    db.limpar_tentativas_login(usuario["username"], ip)
    db.vincular_identidade_externa(
        usuario["id"], "google", str(pendente["sub"]), email
    )
    destino = pendente.get("destino") or "/"
    request.session.pop("google_pendente", None)
    return _entrar_com_google(request, usuario, destino, evento="vinculo_google")


@app.get("/cadastro", response_class=HTMLResponse)
def cadastro_formulario(request: Request, erro: str = "", mensagem: str = ""):
    return templates.TemplateResponse(
        request,
        "cadastro.html",
        {
            "erro": erro,
            "mensagem": mensagem,
            "confirmacao_email_obrigatoria": autenticacao.confirmacao_email_obrigatoria(),
        },
    )


@app.post("/verificar-instagram")
async def verificar_instagram(request: Request, arroba: str = Form(...), csrf_token: str = Form(...)):
    """Verifica perfil Instagram. CSRF validado manualmente para garantir JSON"""
    logger.info(f"Verificar instagram: arroba={arroba}, csrf={bool(csrf_token)}")
    logger.info(f"DEBUG: Content-Type response will be: application/json")
    try:
        # Validar CSRF manualmente (garante resposta JSON em caso de erro)
        esperado = request.session.get("csrf_token", "")
        logger.info(f"DEBUG CSRF: enviado={bool(csrf_token)}, esperado={bool(esperado)}")
        if not isinstance(csrf_token, str) or not secrets.compare_digest(csrf_token, esperado):
            logger.info(f"DEBUG: CSRF validation FAILED - returning JSON error")
            return JSONResponse(
                {"ok": False, "erro": "Token CSRF inválido."},
                status_code=403
            )
        
        logger.info(f"DEBUG: CSRF validation OK - proceeding")
        usuario = serpapi.validar_usuario_instagram(arroba)
        dados = await run_in_threadpool(serpapi.pesquisar, "instagram_profile", profile_id=usuario)
        perfil, posts = serpapi.normalizar_perfil_instagram(dados)
        if not perfil.get("username"):
            return JSONResponse({"ok": False, "erro": "Perfil não encontrado ou privado."}, status_code=400)
        return JSONResponse({
            "ok": True,
            "perfil": {
                "username": perfil["username"],
                "nome": perfil["nome"],
                "biografia": perfil["biografia"],
                "seguidores": perfil["seguidores"],
                "seguindo": perfil["seguindo"],
                "privado": perfil["privado"],
                "verificado": perfil["verificado"],
                "link": perfil["link"],
                "foto_perfil": perfil.get("foto_perfil", ""),
            }
        })
    except (ValueError, serpapi.SerpApiNaoConfigurada, serpapi.ErroSerpApi) as erro:
        logger.info(f"DEBUG: SerpApi error - returning JSON: {erro}")
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)
    except Exception as erro:
        logger.exception("Erro inesperado ao verificar Instagram")
        return JSONResponse({"ok": False, "erro": "Erro interno do servidor"}, status_code=500)


@app.post("/debug-instagram")
async def debug_instagram(request: Request, arroba: str = Form(...), csrf_token: str = Form(...)):
    """Endpoint de DEBUG para testar resposta JSON"""
    logger.info(f"DEBUG endpoint called: arroba={arroba}")
    return JSONResponse(
        {
            "debug": True,
            "arroba": arroba,
            "csrf_sent": bool(csrf_token),
            "csrf_in_session": bool(request.session.get("csrf_token")),
            "message": "Este endpoint retorna JSON puro"
        }
    )


@app.post("/test-instagram")
async def test_instagram(request: Request, arroba: str = Form(...)):
    """Test endpoint without CSRF for debugging"""
    logger.info(f"Test instagram: arroba={arroba}")
    try:
        usuario = serpapi.validar_usuario_instagram(arroba)
        dados = await run_in_threadpool(serpapi.pesquisar, "instagram_profile", profile_id=usuario)
        perfil, posts = serpapi.normalizar_perfil_instagram(dados)
        if not perfil.get("username"):
            return JSONResponse({"ok": False, "erro": "Perfil não encontrado ou privado."}, status_code=400)
        return JSONResponse({
            "ok": True,
            "perfil": {
                "username": perfil["username"],
                "nome": perfil["nome"],
                "biografia": perfil["biografia"],
                "seguidores": perfil["seguidores"],
                "seguindo": perfil["seguindo"],
                "privado": perfil["privado"],
                "verificado": perfil["verificado"],
                "link": perfil["link"],
                "foto_perfil": perfil.get("foto_perfil", ""),
            }
        })
    except (ValueError, serpapi.SerpApiNaoConfigurada, serpapi.ErroSerpApi) as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)
    except Exception as erro:
        logger.exception("Erro inesperado ao verificar Instagram")
        return JSONResponse({"ok": False, "erro": "Erro interno do servidor"}, status_code=500)


@app.post("/cadastro", response_class=HTMLResponse, dependencies=_csrf())
async def cadastrar(
    request: Request,
    username: str = Form(...),
    email: str = Form(...),
    senha: str = Form(...),
):
    # Nome e @ sao pedidos no onboarding; aqui so o essencial para entrar.
    try:
        user_id, username, email = _criar_conta(username, email, senha)
        confirmacao_email_obrigatoria = autenticacao.confirmacao_email_obrigatoria()
    except ValueError as erro:
        return templates.TemplateResponse(
            request,
            "cadastro.html",
            {
                "erro": str(erro),
                "mensagem": "",
                "confirmacao_email_obrigatoria": autenticacao.confirmacao_email_obrigatoria(),
                "username_valor": username,
                "email_valor": email,
            },
            status_code=400,
        )
    except db.INTEGRITY_ERRORS:
        return templates.TemplateResponse(
            request,
            "cadastro.html",
            {
                "erro": "Esse nome de usuário ou e-mail já está cadastrado.",
                "mensagem": "",
                "confirmacao_email_obrigatoria": autenticacao.confirmacao_email_obrigatoria(),
                "username_valor": username,
                "email_valor": email,
            },
            status_code=400,
        )

    if confirmacao_email_obrigatoria:
        try:
            await _enviar_email_token(
                user_id,
                email,
                username,
                "confirmar_email",
            )
        except autenticacao.ErroEmail:
            logger.exception("Falha ao enviar confirmação de e-mail para novo cadastro")
            return templates.TemplateResponse(
                request,
                "cadastro.html",
                {
                    "erro": (
                        "A conta foi criada, mas não foi possível enviar o e-mail. "
                        "Use a opção de reenviar confirmação."
                    ),
                    "mensagem": "",
                    "confirmacao_email_obrigatoria": True,
                },
                status_code=503,
            )

        return templates.TemplateResponse(
            request,
            "cadastro.html",
            {
                "erro": "",
                "mensagem": (
                    "Cadastro concluído. Sua conta já está ativa."
                    if not confirmacao_email_obrigatoria
                    else "Cadastro recebido. Enviamos um link para confirmar seu e-mail."
                ),
                "confirmacao_email_obrigatoria": confirmacao_email_obrigatoria,
            },
        )

    _nova_sessao(request, user_id)
    # Conta nova cai no onboarding: e ali que ela diz o que sera monitorado.
    return RedirectResponse("/onboarding", status_code=303)


def _criar_conta(username, email, senha, nome_publico=None, arroba=None):
    username = autenticacao.validar_usuario(username)
    email = autenticacao.validar_email(email)
    nome_publico = (nome_publico or "").strip()
    if nome_publico and len(nome_publico) > 80:
        raise ValueError("Informe seu nome com até 80 caracteres.")
    # Sem @ no cadastro: o passo 1 do onboarding preenche o perfil monitorado.
    arroba = (arroba or "").strip()
    arroba = serpapi.validar_usuario_instagram(arroba) if arroba else None
    autenticacao.validar_senha(senha)
    if username.casefold() == ADMIN_USERNAME.casefold():
        raise ValueError("Esse nome de usuário está reservado.")
    if autenticacao.confirmacao_email_obrigatoria() and not autenticacao.email_configurado():
        raise ValueError("O envio de e-mail ainda não está configurado.")
    user_id = db.criar_usuario(
        username, email, autenticacao.hash_senha(senha), nome_publico, arroba
    )
    if not autenticacao.confirmacao_email_obrigatoria():
        db.confirmar_email(user_id)
    return user_id, username, email


@app.get("/confirmar-email", response_class=HTMLResponse)
def confirmar_email_formulario(request: Request, token: str = "", erro: str = ""):
    return templates.TemplateResponse(
        request,
        "confirmar_email.html",
        {"token": token, "erro": erro, "confirmado": False},
    )


@app.post(
    "/confirmar-email",
    response_class=HTMLResponse,
    dependencies=_csrf(),
)
def confirmar_email(request: Request, token: str = Form(...)):
    user_id = db.consumir_token_auth(
        autenticacao.hash_token(token),
        "confirmar_email",
    )
    if user_id is None:
        return templates.TemplateResponse(
            request,
            "confirmar_email.html",
            {
                "token": "",
                "erro": "O link é inválido ou expirou. Solicite outro e-mail.",
                "confirmado": False,
            },
            status_code=400,
        )
    db.confirmar_email(user_id)
    return templates.TemplateResponse(
        request,
        "confirmar_email.html",
        {"token": "", "erro": "", "confirmado": True},
    )


@app.post("/reenviar-confirmacao", response_class=HTMLResponse, dependencies=_csrf())
async def reenviar_confirmacao(request: Request, email: str = Form(...)):
    mensagem = "Se houver uma conta pendente para esse endereço, enviaremos um novo link."
    if not autenticacao.confirmacao_email_obrigatoria():
        return templates.TemplateResponse(
            request,
            "cadastro.html",
            {
                "erro": "",
                "mensagem": "A confirmação de e-mail está desativada no momento.",
                "confirmacao_email_obrigatoria": False,
            },
        )
    usuario = db.obter_usuario_por_email(email.strip())
    if usuario and not usuario["email_verified"] and autenticacao.email_configurado():
        try:
            await _enviar_email_token(
                usuario["id"],
                usuario["email"],
                usuario["username"],
                "confirmar_email",
            )
        except autenticacao.ErroEmail:
            logger.exception("Falha ao reenviar confirmação de e-mail")
    return templates.TemplateResponse(
        request,
        "cadastro.html",
        {
            "erro": "",
            "mensagem": mensagem,
            "confirmacao_email_obrigatoria": True,
        },
    )


@app.get("/esqueci-senha", response_class=HTMLResponse)
def esqueci_senha_formulario(request: Request, mensagem: str = "", erro: str = ""):
    return templates.TemplateResponse(
        request,
        "esqueci_senha.html",
        {"erro": erro, "mensagem": mensagem},
    )


@app.post("/esqueci-senha", response_class=HTMLResponse, dependencies=_csrf())
async def solicitar_redefinicao(request: Request, email: str = Form(...)):
    usuario = db.obter_usuario_por_email(email.strip())
    if usuario and usuario["email_verified"] and autenticacao.email_configurado():
        try:
            await _enviar_email_token(
                usuario["id"],
                usuario["email"],
                usuario["username"],
                "redefinir_senha",
            )
        except autenticacao.ErroEmail:
            logger.exception("Falha ao enviar link de redefinição de senha")
    return templates.TemplateResponse(
        request,
        "esqueci_senha.html",
        {
            "erro": "",
            "mensagem": (
                "Se houver uma conta confirmada para esse endereço, "
                "enviamos instruções para redefinir a senha."
            ),
        },
    )


@app.get("/redefinir-senha", response_class=HTMLResponse)
def redefinir_senha_formulario(
    request: Request,
    token: str = "",
    erro: str = "",
):
    return templates.TemplateResponse(
        request,
        "redefinir_senha.html",
        {"token": token, "erro": erro},
    )


@app.post("/redefinir-senha", response_class=HTMLResponse, dependencies=_csrf())
def redefinir_senha(
    request: Request,
    token: str = Form(...),
    senha: str = Form(...),
    confirmar_senha: str = Form(...),
):
    try:
        autenticacao.validar_senha(senha)
        if senha != confirmar_senha:
            raise ValueError("As senhas não coincidem.")
    except ValueError as erro:
        return templates.TemplateResponse(
            request,
            "redefinir_senha.html",
            {"token": token, "erro": str(erro)},
            status_code=400,
        )
    user_id = db.consumir_token_auth(
        autenticacao.hash_token(token),
        "redefinir_senha",
    )
    if user_id is None:
        return templates.TemplateResponse(
            request,
            "redefinir_senha.html",
            {
                "token": "",
                "erro": "O link é inválido ou expirou. Solicite uma nova redefinição.",
            },
            status_code=400,
        )
    db.atualizar_senha(user_id, autenticacao.hash_senha(senha))
    db.revogar_sessoes_usuario(user_id)
    return RedirectResponse("/login?mensagem=senha_alterada", status_code=303)


@app.post("/perfil-busca/alterar-senha", dependencies=_csrf())
def alterar_senha_perfil_busca(
    request: Request,
    senha_atual: str = Form(...),
    senha: str = Form(...),
    confirmar_senha: str = Form(...),
):
    usuario = db.obter_usuario_por_login(request.state.user["username"])
    if not usuario or not autenticacao.verificar_senha(
        usuario["password_hash"], senha_atual
    ):
        return RedirectResponse(
            "/perfil-busca?erro=" + quote("A senha atual está incorreta."),
            status_code=303,
        )
    try:
        autenticacao.validar_senha(senha)
        if senha != confirmar_senha:
            raise ValueError("As senhas não coincidem.")
    except ValueError as erro:
        return RedirectResponse(
            "/perfil-busca?erro=" + quote(str(erro)),
            status_code=303,
        )
    user_id = request.state.user["id"]
    db.atualizar_senha(user_id, autenticacao.hash_senha(senha))
    db.revogar_sessoes_usuario(user_id)
    _nova_sessao(request, user_id)
    return RedirectResponse("/", status_code=303)


@app.post("/logout", dependencies=_csrf())
def logout(request: Request):
    token = request.session.get("auth_session")
    if isinstance(token, str):
        db.revogar_sessao(autenticacao.hash_token(token))
    request.session.clear()
    request.session["csrf_token"] = secrets.token_urlsafe(32)
    return RedirectResponse("/", status_code=303)


async def _ler_imagem(arquivo: UploadFile) -> bytes:
    dados = await arquivo.read(TAMANHO_MAXIMO + 1)
    if len(dados) > TAMANHO_MAXIMO:
        raise ValueError("O arquivo é maior que 20 MB.")
    return dados


async def _salvar_foto_busca(user_id: int, arquivo: UploadFile):
    extensao = Path(arquivo.filename or "").suffix.lower()
    if extensao not in EXTENSOES_PERMITIDAS:
        raise ValueError("Formato não suportado. Use JPG, PNG ou WEBP.")
    dados = await _ler_imagem(arquivo)
    imagens.calcular_phash(dados)
    nome_arquivo = f"{uuid.uuid4().hex}{extensao}"
    caminho = PASTA_FOTOS_BUSCA / nome_arquivo
    caminho.write_bytes(dados)
    try:
        foto_id = db.adicionar_foto_busca(
            user_id,
            nome_arquivo,
            arquivo.filename or nome_arquivo,
        )
    except db.INTEGRITY_ERRORS:
        caminho.unlink(missing_ok=True)
        raise
    return foto_id, nome_arquivo, dados


def _voltar_com_erro(mensagem: str):
    return RedirectResponse("/catalogo?erro=" + quote(mensagem), status_code=303)


def _voltar_ao_formulario_edicao(criadora_id: int, mensagem: str):
    return RedirectResponse(
        "/criadoras/{}/editar?erro=".format(criadora_id) + quote(mensagem),
        status_code=303,
    )


@app.get("/", response_class=HTMLResponse)
def home(request: Request, mensagem: str = ""):
    usuario = request.state.user
    if usuario and usuario["role"] != "admin":
        limiar = pontuacao.limiar_revisao()
        return templates.TemplateResponse(
            request,
            "painel.html",
            {
                "titulo": "Início",
                "resumo": dashboard_core.resumo_dashboard(usuario["id"]),
                "whatsapp_equipe": _link_whatsapp(
                    "Preciso de ajuda com o meu monitoramento"
                ),
                "limiar": limiar,
                "mensagem": mensagem,
            },
        )
    contexto = {
        "titulo": f"{produto.nome()} de Vazamentos",
        "whatsapp_equipe": _link_whatsapp(),
    }
    if usuario and usuario["role"] == "admin":
        contexto["pendencias"] = _pendencias_de_operacao()
    return templates.TemplateResponse(request, "home.html", contexto)


@app.get(
    "/dev/componentes",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def componentes_dev(request: Request):
    """Vitrine do design system, apenas em desenvolvimento."""
    if not COMPONENTES_DEV_ATIVO:
        raise HTTPException(status_code=404, detail="Not Found")
    return templates.TemplateResponse(
        request, "dev_componentes.html", {"titulo": "Componentes (dev)"}
    )


def _pendencias_de_operacao():
    """Checklist do admin: contas que ainda nao conseguem gerar resultados."""
    pendencias = []
    for usuario in db.listar_usuarios():
        nome = usuario["public_name"] or usuario["username"]
        link = f"/usuarios/{usuario['id']}/editar"
        if not _perfil_pronto_para_busca(usuario):
            pendencias.append(
                {
                    "usuario": nome,
                    "texto": "perfil de busca incompleto (nome público e arroba)",
                    "link": link,
                    "acao": "Completar perfil",
                }
            )
            continue
        if not db.contar_candidatos_por_status(usuario["id"]):
            pendencias.append(
                {
                    "usuario": nome,
                    "texto": "nenhuma busca executada para esta conta",
                    "link": f"/busca-web?target_user_id={usuario['id']}",
                    "acao": "Rodar primeira busca",
                }
            )
        estado = _status_vazamento(usuario["id"])
        if estado.get("estado") == "erro":
            pendencias.append(
                {
                    "usuario": nome,
                    "texto": "a última busca falhou: "
                    + (estado.get("erro") or "erro não informado")[:120],
                    "link": f"/busca-web?target_user_id={usuario['id']}",
                    "acao": "Ver busca",
                }
            )
    return pendencias


@app.get("/saude")
def saude():
    return {"status": "ok"}


@app.post(
    "/usuarios/{usuario_id}/perfil",
    dependencies=[Depends(exigir_admin), *_csrf()],
)
def atualizar_perfil_usuario(
    request: Request,
    usuario_id: int,
    role: str = Form(...),
):
    if role not in {"admin", "cliente"}:
        return RedirectResponse(
            "/usuarios?erro=" + quote("Perfil de usuário inválido."),
            status_code=303,
        )
    try:
        atualizado = db.atualizar_perfil_usuario(usuario_id, role)
    except ValueError as erro:
        return RedirectResponse("/usuarios?erro=" + quote(str(erro)), status_code=303)
    if not atualizado:
        return RedirectResponse(
            "/usuarios?erro=" + quote("Usuário não encontrado."),
            status_code=303,
        )
    return RedirectResponse(
        ("/" if usuario_id == request.state.user["id"] and role != "admin"
         else "/usuarios?mensagem=" + quote("Perfil atualizado.")),
        status_code=303,
    )


@app.get("/perfil-busca", response_class=HTMLResponse)
def perfil_busca(request: Request, erro: str = "", mensagem: str = ""):
    usuario = db.obter_usuario_por_id(request.state.user["id"])
    return templates.TemplateResponse(
        request,
        "perfil_busca.html",
        {
            "usuario": usuario,
            "fotos": db.listar_fotos_busca(usuario["id"]),
            "perfis": db.listar_perfis_monitorados(usuario["id"]),
            "agendamento": agendamento.estado(usuario["id"]),
            "erro": erro,
            "mensagem": mensagem,
        },
    )


@app.post("/perfil-busca", dependencies=_csrf())
def salvar_perfil_busca(
    request: Request,
    nome_publico: str = Form(""),
    arroba: str = Form(...),
):
    nome_publico = nome_publico.strip()
    if len(nome_publico) > 80:
        return RedirectResponse(
            "/perfil-busca?erro="
            + quote("Informe um nome público com até 80 caracteres."),
            status_code=303,
        )
    try:
        arroba_normalizada = serpapi.validar_usuario_instagram(arroba)
    except ValueError as erro:
        return RedirectResponse(
            "/perfil-busca?erro=" + quote(str(erro)),
            status_code=303,
        )

    # O @ e obrigatorio e conferido no proprio Instagram: grafia errada deixa
    # de virar uma busca inteira sem resultado. A bio tambem alimenta os
    # arrobas descobertos e as paginas oficiais automaticas.
    aviso = ""
    try:
        dados = instagram.buscar_perfil(arroba_normalizada)
    except instagram.PerfilInstagramNaoEncontrado as erro:
        return RedirectResponse(
            "/perfil-busca?erro=" + quote(str(erro)),
            status_code=303,
        )
    except instagram.BuscaInstagramIndisponivel as erro:
        aviso = f" Perfil salvo, mas a validacao no Instagram falhou agora: {erro}"
    else:
        perfil = dados["perfil"]
        if not nome_publico:
            nome_publico = (perfil.get("nome") or "").strip()[:80]
        fluxo_busca.registrar_perfil_instagram(
            request.state.user["id"], arroba_normalizada, perfil
        )
    if not nome_publico:
        nome_publico = arroba_normalizada
    db.atualizar_perfil_busca(
        request.state.user["id"], nome_publico, arroba_normalizada
    )
    return RedirectResponse(
        "/perfil-busca?mensagem="
        + quote("Perfil de busca validado e salvo." + aviso),
        status_code=303,
    )


@app.post("/perfil-busca/fotos", dependencies=_csrf())
async def enviar_foto_busca(
    request: Request,
    arquivo: UploadFile = File(...),
):
    # A busca visual saiu do produto; as fotos antigas ficam guardadas até a
    # exclusão da conta e não são mais recebidas.
    raise HTTPException(status_code=404, detail="Recurso removido.")


@app.get("/fotos-busca/{foto_id}")
def obter_foto_busca(request: Request, foto_id: int):
    raise HTTPException(status_code=404, detail="Recurso removido.")
    foto = db.obter_foto_busca(foto_id)
    if foto is None:
        raise HTTPException(status_code=404, detail="Foto não encontrada.")
    if (
        request.state.user["role"] != "admin"
        and foto["user_id"] != request.state.user["id"]
    ):
        raise HTTPException(status_code=403, detail="Acesso negado.")
    nome_arquivo = foto["arquivo"]
    if Path(nome_arquivo).name != nome_arquivo:
        raise HTTPException(status_code=404, detail="Foto não encontrada.")
    caminho = PASTA_FOTOS_BUSCA / nome_arquivo
    if not caminho.is_file():
        raise HTTPException(status_code=404, detail="Arquivo de foto não encontrado.")
    return FileResponse(caminho, media_type=mimetypes.guess_type(nome_arquivo)[0])


@app.post("/perfil-busca/fotos/{foto_id}/excluir", dependencies=_csrf())
def excluir_foto_busca(request: Request, foto_id: int):
    raise HTTPException(status_code=404, detail="Recurso removido.")
    foto = db.obter_foto_busca(foto_id)
    if foto is None or foto["user_id"] != request.state.user["id"]:
        return RedirectResponse(
            "/perfil-busca?erro=" + quote("Foto não encontrada."),
            status_code=303,
        )
    if db.excluir_foto_busca(foto_id, request.state.user["id"]):
        caminho = PASTA_FOTOS_BUSCA / foto["arquivo"]
        caminho.unlink(missing_ok=True)
    return RedirectResponse(
        "/perfil-busca?mensagem=" + quote("Foto removida."),
        status_code=303,
    )


# ------------------------------------------------------- perfis monitorados

def _destino_do_formulario(voltar_para: str) -> str:
    # O passo a passo e a unica tela de dados; a rota antiga so redireciona.
    return "/onboarding"


def _redirecionar_com(destino: str, passo: int, chave: str, texto: str):
    separador = "&" if "?" in destino else "?"
    return RedirectResponse(
        f"{destino}{separador}passo={passo}&{chave}={quote(texto)}", status_code=303
    )


def _resposta_de_perfis(
    request: Request, destino: str, passo: int, chave: str, texto: str, extra=None
):
    """Redireciona no envio normal; devolve JSON para o salvamento sem recarregar."""
    if "application/json" in (request.headers.get("accept") or "").lower():
        dados = {"ok": chave == "mensagem", chave: texto}
        if extra:
            dados.update(extra)
        return JSONResponse(dados)
    return _redirecionar_com(destino, passo, chave, texto)


def _perfis_para_json(criadora_id: int) -> list[dict]:
    return [
        {
            "id": perfil["id"],
            "arroba": perfil["arroba"],
            "plataforma": perfil["plataforma"],
            "plataforma_nome": perfis_core.PLATAFORMAS_OFERECIDAS.get(
                perfil["plataforma"], perfil["plataforma"]
            ),
            "status": perfil["status"],
            "foto": perfil_publico.foto_do_perfil(
                perfil["plataforma"], perfil["arroba"]
            ),
        }
        for perfil in db.listar_perfis_monitorados(criadora_id)
    ]


def _contexto_perfis(request: Request, erro: str = "", mensagem: str = "") -> dict:
    criadora_id = request.state.user["id"]
    dados = perfis_core.estado(criadora_id)
    dados["perfis"] = [
        {
            **dict(perfil),
            "foto": perfil_publico.foto_do_perfil(
                perfil["plataforma"], perfil["arroba"]
            ),
        }
        for perfil in dados["perfis"]
    ]
    textos = {variante["texto"] for variante in dados["variantes"]}
    return {
        "estado": dados,
        "plataformas": perfis_core.PLATAFORMAS_OFERECIDAS,
        "sugestoes": [
            texto
            for texto in perfis_core.sugerir_variantes(criadora_id)
            if texto not in textos
        ],
        "limite_perfis": db.limite_perfis_monitorados(criadora_id),
        "paginas_oficiais": dados["paginas"],
        "primeira_busca_feita": bool(
            db.obter_configuracao(f"primeira_busca_disparada:{criadora_id}")
        ),
        "whatsapp_equipe": _link_whatsapp(
            "Preciso de ajuda com o meu monitoramento"
        ),
        "preferencias_aviso": db.obter_preferencia_aviso(criadora_id),
        "avisos_recentes": db.listar_avisos_usuario(criadora_id),
        "avisos_tipos": avisos_core.TIPOS,
        "smtp_configurado": avisos_core.configurado(),
        "agendamento": agendamento.estado(criadora_id),
        "status_textos": agendamento.STATUS_TEXTOS,
        "motivos": agendamento.MOTIVOS_FALHA,
        "erro": erro,
        "mensagem": mensagem,
        "representacao": representacao_core.situacao_para_tela(criadora_id),
        "perfis_para_confirmar": representacao_core.perfis_para_confirmar(
            [dict(perfil) for perfil in dados["perfis"]]
        ),
        "lembrete_dias": db.dias_lembrete_perfis(),
        "operadores": db.operadores_da_criadora(criadora_id),
        "consentimentos": consentimento_core.situacao(criadora_id),
    }


def _busca_automatica_do_onboarding(criadora_id: int, estado: dict) -> dict:
    """Nick do cadastro vira o primeiro @ procurado assim que o passo 1 abre.

    Só acontece uma vez por conta e só enquanto ela não tem perfil salvo. A
    marca fica no banco para que recarregar a página não gaste Fetch de novo.
    """
    if estado.get("perfis"):
        return {"arroba_inicial": "", "busca_automatica": ""}
    usuario = db.obter_usuario_por_id(criadora_id)
    dados = dict(usuario) if usuario else {}
    arroba = perfis_core.normalizar_arroba(
        dados.get("public_handle") or dados.get("username") or ""
    )
    if not arroba:
        return {"arroba_inicial": "", "busca_automatica": ""}
    chave = f"onboarding_descoberta_auto:{criadora_id}"
    try:
        if db.obter_configuracao(chave, ""):
            return {"arroba_inicial": arroba, "busca_automatica": ""}
        db.salvar_configuracao(chave, arroba)
        return {"arroba_inicial": arroba, "busca_automatica": arroba}
    except Exception:
        logger.warning("Não foi possível marcar a busca automática do onboarding", exc_info=True)
        return {"arroba_inicial": arroba, "busca_automatica": ""}


@app.get("/onboarding", response_class=HTMLResponse)
def onboarding(request: Request, passo: int = 0, erro: str = "", mensagem: str = ""):
    contexto = _contexto_perfis(request, erro, mensagem)
    numeros = {numero for numero, _, _ in perfis_core.PASSOS}
    contexto["passo"] = passo if passo in numeros else contexto["estado"]["atual"]
    if contexto["passo"] == 1:
        contexto.update(
            _busca_automatica_do_onboarding(
                request.state.user["id"], contexto["estado"]
            )
        )
    else:
        contexto.update({"arroba_inicial": "", "busca_automatica": ""})
    return templates.TemplateResponse(request, "onboarding.html", contexto)


def _ir_para_conta(secao: str, erro: str = "", mensagem: str = ""):
    destino = f"/conta?secao={secao}"
    if erro:
        destino += "&erro=" + quote(erro)
    if mensagem:
        destino += "&mensagem=" + quote(mensagem)
    return RedirectResponse(destino, status_code=303)


@app.get("/conta", response_class=HTMLResponse)
def minha_conta(
    request: Request,
    secao: str = "perfis",
    erro: str = "",
    mensagem: str = "",
):
    """Conta da criadora em um só lugar: perfis, autorização, aparência, dados."""
    if request.state.user["role"] == "operador":
        return RedirectResponse("/operador", status_code=303)
    secoes = {"perfis", "autorizacao", "imagens", "aparencia", "dados"}
    if secao not in secoes:
        secao = "perfis"
    contexto = _contexto_perfis(request, erro, mensagem)
    contexto["passo"] = 1
    if secao == "autorizacao":
        contexto.update(_contexto_autorizacao(request, erro, mensagem))
    elif secao == "imagens":
        contexto.update(_contexto_referencias(request.state.user["id"]))
    elif secao == "dados":
        contexto.update(_contexto_dados_conta(request, erro, mensagem))
    contexto["secao"] = secao
    contexto["titulo"] = "Minha conta"
    return templates.TemplateResponse(request, "conta.html", contexto)


@app.get("/configuracoes/perfis", response_class=HTMLResponse)
def configuracoes_perfis(request: Request, erro: str = "", mensagem: str = ""):
    if request.state.user["role"] == "cliente":
        return _ir_para_conta("perfis", erro, mensagem)
    # Nao existe mais uma tela de "meus dados" separada: o passo a passo e a
    # unica tela onde a criadora (e o admin) editam perfis e variacoes.
    destino = "/onboarding?passo=1"
    if erro:
        destino += "&erro=" + quote(erro)
    if mensagem:
        destino += "&mensagem=" + quote(mensagem)
    return RedirectResponse(destino, status_code=303)


def _voltar_para_perfis(chave: str, texto: str):
    return RedirectResponse(
        f"/conta?secao=perfis&{chave}={quote(texto)}", status_code=303
    )


@app.post("/configuracoes/avisos", dependencies=_csrf())
def salvar_preferencias_de_aviso(
    request: Request,
    email_scan: str = Form(""),
    resumo_diario: str = Form(""),
    resumo_semanal: str = Form(""),
    email_removido: str = Form(""),
    email_retorno: str = Form(""),
):
    """Liga/desliga cada aviso por e-mail (o canal é sempre o e-mail)."""
    db.salvar_preferencia_aviso(
        request.state.user["id"],
        bool(email_scan.strip()),
        bool(resumo_diario.strip()),
        bool(resumo_semanal.strip()),
        bool(email_removido.strip()),
        bool(email_retorno.strip()),
    )
    return _voltar_para_perfis("mensagem", "Preferências de aviso salvas.")


# ------------------------------------ agendamento (decisao do admin)

def _voltar_para_agendamentos(chave: str, texto: str):
    return RedirectResponse(
        f"/admin/agendamentos?{chave}={quote(texto)}", status_code=303
    )


@app.get(
    "/admin/agendamentos",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_agendamentos(request: Request, mensagem: str = "", erro: str = ""):
    """Só o admin decide quando cada criadora é escaneada."""
    contas = [
        {"usuario": dict(usuario), "agendamento": agendamento.estado(usuario["id"])}
        for usuario in db.listar_usuarios()
        if usuario["role"] == "cliente"
    ]
    return templates.TemplateResponse(
        request,
        "admin_agendamentos.html",
        {
            "titulo": "Agendamentos",
            "contas": contas,
            "frequencias": agendamento.FREQUENCIAS,
            "dias_semana": agendamento.DIAS_SEMANA,
            "horas": agendamento.HORAS,
            "status_textos": agendamento.STATUS_TEXTOS,
            "motivos": agendamento.MOTIVOS_FALHA,
            "mensagem": mensagem,
            "erro": erro,
        },
    )


def _auditar_agendamento(request: Request, usuario_id: int, detalhe: str):
    db.registrar_auditoria(
        "agendamento_alterado",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=usuario_id,
        detalhe=detalhe,
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario_id,
    )


@app.post("/admin/agendamentos/{usuario_id}", dependencies=_admin_csrf())
def admin_salvar_agendamento(
    request: Request,
    usuario_id: int,
    frequencia: str = Form("semanal"),
    hora: str = Form("9"),
    dia_semana: str = Form("0"),
):
    if db.obter_usuario_por_id(usuario_id) is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    try:
        agendamento.salvar(usuario_id, frequencia, hora, dia_semana)
    except ValueError as falha:
        return _voltar_para_agendamentos("erro", str(falha))
    _auditar_agendamento(
        request, usuario_id, f"Frequência {frequencia}, {hora}h, dia {dia_semana}."
    )
    return _voltar_para_agendamentos("mensagem", "Agendamento salvo.")


@app.post("/admin/agendamentos/{usuario_id}/desligar", dependencies=_admin_csrf())
def admin_desligar_agendamento(request: Request, usuario_id: int):
    if db.obter_usuario_por_id(usuario_id) is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    if not agendamento.desativar(usuario_id):
        return _voltar_para_agendamentos(
            "mensagem", "Não havia agendamento para desligar."
        )
    _auditar_agendamento(request, usuario_id, "Agendamento desligado.")
    return _voltar_para_agendamentos("mensagem", "Agendamento desligado.")


@app.post("/admin/agendamentos/{usuario_id}/escanear-agora", dependencies=_admin_csrf())
def admin_escanear_agora(request: Request, usuario_id: int):
    if db.obter_usuario_por_id(usuario_id) is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    execucao_id, mensagem = agendamento.disparar_agora(usuario_id, origem="manual")
    if execucao_id:
        _auditar_agendamento(request, usuario_id, "Busca disparada pelo admin.")
    return _voltar_para_agendamentos("mensagem" if execucao_id else "erro", mensagem)


@app.get("/configuracoes/historico", response_class=HTMLResponse)
def historico_de_execucoes(request: Request):
    """Historico da propria criadora: data, provedor, buscas, novos, duracao."""
    return templates.TemplateResponse(
        request,
        "historico.html",
        {
            "execucoes": db.listar_execucoes_criadora(request.state.user["id"]),
            "motivos": agendamento.MOTIVOS_FALHA,
            "status_textos": agendamento.STATUS_TEXTOS,
            "provedores": busca_provedores.PROVEDORES_NOMES,
        },
    )


@app.post("/onboarding/perfis", dependencies=_csrf())
def salvar_perfis_monitorados(
    request: Request,
    tarefas: BackgroundTasks,
    plataforma: list[str] = Form([]),
    arroba: list[str] = Form([]),
    confirmacao: list[str] = Form([]),
    nome_publico: str = Form(""),
    pagina_url: str = Form(""),
    voltar_para: str = Form(""),
    avancar: str = Form(""),
):
    criadora_id = request.state.user["id"]
    destino = _destino_do_formulario(voltar_para)
    adicionados = 0
    instagram_salvo = ""
    confirmacoes: dict[tuple[str, str], str] = {}
    for item in confirmacao:
        partes = (item or "").split(":", 2)
        if len(partes) == 3 and partes[0] and partes[1]:
            confirmacoes[(partes[0], partes[1])] = partes[2] or "com_previa"
    for indice, valor in enumerate(arroba):
        if not (valor or "").strip():
            continue
        escolhida = plataforma[indice] if indice < len(plataforma) else "instagram"
        # Ela pode colar o link do perfil: a plataforma e o @ vêm do link.
        detectado = plataformas_perfil.detectar(valor)
        if detectado:
            escolhida, valor = detectado["plataforma"], detectado["arroba"]
        try:
            if perfis_core.salvar_perfil(criadora_id, escolhida, valor):
                adicionados += 1
                if escolhida == "instagram" and not instagram_salvo:
                    instagram_salvo = perfis_core.normalizar_arroba(valor)
                db.registrar_auditoria(
                    "perfil_criado",
                    actor=request.state.user,
                    alvo_tipo="perfil",
                    alvo_id=valor,
                    detalhe=escolhida,
                    ip=seguranca.ip_do_cliente(request),
                )
        except ValueError as falha:
            return _resposta_de_perfis(request, destino, 1, "erro", str(falha))
    # Confirmação da prévia ("Essa é a sua conta?"): guarda o tipo e o resumo.
    for (plataforma_confirmada, arroba_confirmada), como in confirmacoes.items():
        perfil = next(
            (
                item
                for item in db.listar_perfis_monitorados(criadora_id)
                if (item["plataforma"], item["arroba"])
                == (plataforma_confirmada, arroba_confirmada)
            ),
            None,
        )
        if not perfil:
            continue
        resumo = perfil_publico.resumo_confirmacao(
            plataforma_confirmada, arroba_confirmada
        )
        db.confirmar_perfil_monitorado(
            perfil["id"],
            criadora_id,
            como,
            json.dumps(resumo, ensure_ascii=False),
        )
    nome = " ".join((nome_publico or "").split())
    if len(nome) > 80:
        return _resposta_de_perfis(
            request, destino, 1, "erro", "Use um nome com até 80 caracteres."
        )
    if not nome:
        # Sem nome no cadastro, ele vem do perfil confirmado; quem já tem um
        # nome (admin, conta antiga) continua com o dele.
        usuario = db.obter_usuario_por_id(criadora_id)
        if not ((dict(usuario).get("public_name") or "").strip() if usuario else ""):
            nome = _nome_publico_do_perfil(criadora_id)
    if nome:
        usuario = db.obter_usuario_por_id(criadora_id)
        handle = (
            (dict(usuario).get("public_handle") or instagram_salvo or "")
            .strip()
            .lstrip("@")
            .lower()
        )
        db.atualizar_perfil_busca(criadora_id, nome, handle or None)
    pagina_salva = False
    if (pagina_url or "").strip():
        try:
            perfis_core.salvar_pagina(criadora_id, pagina_url, origem="onboarding")
            pagina_salva = True
        except ValueError as falha:
            return _resposta_de_perfis(request, destino, 1, "erro", str(falha))
    if not adicionados and not nome and not pagina_salva:
        return _resposta_de_perfis(
            request, destino, 1, "mensagem", "Nenhum perfil novo para salvar."
        )
    _espelhar_instagram_no_perfil_de_busca(criadora_id, instagram_salvo)
    _talvez_importar_perfil_automatico(criadora_id, tarefas)
    texto_salvo = f"{adicionados} perfil(is) salvo(s)."
    if pagina_salva:
        texto_salvo += " Página adicionada."
    seguinte = (avancar or "").strip().lower() in {"sim", "1", "on"}
    if seguinte:
        perfis_core.salvar_passo(criadora_id, 2)
        return _resposta_de_perfis(
            request,
            destino,
            2,
            "mensagem",
            texto_salvo,
            {
                "perfis": _perfis_para_json(criadora_id),
                "proximo": "/onboarding?passo=2&mensagem=" + quote(texto_salvo),
            },
        )
    # Sem "continuar", a criadora fica no passo 1 e pode cadastrar mais contas.
    perfis_core.salvar_passo(criadora_id, 1)
    return _resposta_de_perfis(
        request,
        destino,
        1,
        "mensagem",
        texto_salvo,
        {"perfis": _perfis_para_json(criadora_id)},
    )


@app.post("/onboarding/perfis/verificar")
async def verificar_perfil_monitorado(
    request: Request,
    plataforma: str = Form(""),
    arroba: str = Form(""),
    url: str = Form(""),
    csrf_token: str = Form(""),
):
    """Dados publicos do perfil para a criadora confirmar a conta antes de salvar."""
    esperado = request.session.get("csrf_token", "")
    if not isinstance(csrf_token, str) or not secrets.compare_digest(csrf_token, esperado):
        return JSONResponse(
            {"ok": False, "erro": "Token CSRF inválido."}, status_code=403
        )
    try:
        perfil = await run_in_threadpool(
            perfil_publico.consultar,
            plataforma,
            arroba,
            url=url,
            criadora_id=request.state.user["id"],
        )
    except perfil_publico.LimiteDeTentativas as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=429)
    except ValueError as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)
    except perfil_publico.PerfilNaoEncontrado as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=404)
    return JSONResponse({"ok": True, "perfil": perfil})


@app.post("/onboarding/perfis/descobrir")
async def descobrir_perfis_do_mesmo_arroba(
    request: Request,
    plataforma: str = Form(""),
    arroba: str = Form(""),
    csrf_token: str = Form(""),
):
    """Procura o mesmo @ nas outras plataformas oferecidas no cadastro.

    A maioria das criadoras usa o mesmo nome em tudo; encontrar as outras
    contas a partir do primeiro @ evita cadastrar uma por uma no escuro.
    """
    esperado = request.session.get("csrf_token", "")
    if not isinstance(csrf_token, str) or not secrets.compare_digest(csrf_token, esperado):
        return JSONResponse(
            {"ok": False, "erro": "Token CSRF inválido."}, status_code=403
        )
    criadora_id = request.state.user["id"]
    base = (plataforma or "instagram").strip().lower()
    if base not in perfis_core.PLATAFORMAS_OFERECIDAS:
        base = "instagram"
    try:
        limpo = perfis_core.validar_arroba(base, arroba)
    except ValueError as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)

    existentes = {
        (perfil["plataforma"], perfil["arroba"])
        for perfil in db.listar_perfis_monitorados(criadora_id)
    }
    alvos = [
        chave
        for chave in perfis_core.PLATAFORMAS_OFERECIDAS
        if chave != base and (chave, limpo) not in existentes
    ]

    async def procurar(chave: str):
        try:
            dados = await run_in_threadpool(
                perfil_publico.consultar, chave, limpo, criadora_id=criadora_id
            )
        except Exception:
            return None
        if dados.get("estado") != "encontrado":
            return None
        return {
            "plataforma": chave,
            "plataforma_nome": perfis_core.PLATAFORMAS_OFERECIDAS[chave],
            "arroba": dados.get("arroba") or limpo,
            "nome": dados.get("nome") or "",
            "foto": dados.get("foto") or "",
            "link": dados.get("link") or "",
        }

    encontrados = [
        item for item in await asyncio.gather(*(procurar(chave) for chave in alvos)) if item
    ]
    return JSONResponse({"ok": True, "encontrados": encontrados})


@app.post("/onboarding/perfis/buscar")
async def buscar_contas_do_passo_1(
    request: Request,
    entrada: str = Form(""),
    csrf_token: str = Form(""),
):
    """Monta o perfil em cada site oficial e lê todos pelo TinyFish Fetch.

    O passo 1 tem um campo só: a criadora digita o @ ou cola o link do perfil.
    As URLs candidatas vão em uma chamada só ao Fetch (até 10 URLs) e voltam
    como "Encontramos estas contas, são suas?". As que já estão salvas voltam
    marcadas, sem repetir a leitura. O SerpApi só entra como reserva para site
    inconclusivo e com cota.
    """
    esperado = request.session.get("csrf_token", "")
    if not isinstance(csrf_token, str) or not secrets.compare_digest(csrf_token, esperado):
        return JSONResponse(
            {"ok": False, "erro": "Token CSRF inválido."}, status_code=403
        )
    texto = (entrada or "").strip()
    if not texto:
        return JSONResponse(
            {"ok": False, "erro": "Informe o seu @ ou o link do perfil."},
            status_code=400,
        )
    criadora_id = request.state.user["id"]
    if "://" in texto or "/" in texto:
        # Link colado: procuramos só na plataforma do link.
        detectado = plataformas_perfil.detectar(texto)
        if not detectado:
            return JSONResponse(
                {
                    "ok": False,
                    "erro": "Não reconhecemos esse link. Cole o endereço completo do perfil.",
                },
                status_code=400,
            )
        alvos = [detectado["plataforma"]]
        arroba = detectado["arroba"]
    else:
        # Só o @: montamos o endereço em todos os sites oficiais oferecidos.
        alvos = list(perfis_core.PLATAFORMAS_OFERECIDAS)
        arroba = perfis_core.normalizar_arroba(texto)
    if len(arroba) < 2:
        return JSONResponse(
            {"ok": False, "erro": "Confira o @: ele tem pelo menos 2 caracteres."},
            status_code=400,
        )

    try:
        resultado = await run_in_threadpool(
            descoberta_contas.descobrir, arroba, criadora_id, alvos
        )
    except Exception:
        logger.exception("Falha inesperada na descoberta de contas")
        resultado = {
            "ok": True,
            "arroba": arroba,
            "encontrados": [],
            "sugestoes": [],
            "nao_encontradas": [],
            "inconclusivas": [],
            "aviso": (
                "Não conseguimos ler os perfis agora. Confira o @ ou salve "
                "sem buscar."
            ),
        }
    return JSONResponse({**resultado, "ok": True})


def _csrf_do_json(request: Request, csrf_token: str) -> bool:
    esperado = request.session.get("csrf_token", "")
    return isinstance(csrf_token, str) and secrets.compare_digest(
        csrf_token, esperado
    )


@app.post("/onboarding/descoberta/{descoberta_id}/confirmar")
def confirmar_conta_da_descoberta(
    request: Request,
    descoberta_id: int,
    tarefas: BackgroundTasks,
    csrf_token: str = Form(""),
):
    """A criadora disse "sim, é minha": salva o perfil e marca confirmada."""
    if not _csrf_do_json(request, csrf_token):
        return JSONResponse(
            {"ok": False, "erro": "Token CSRF inválido."}, status_code=403
        )
    criadora_id = request.state.user["id"]
    try:
        registro = descoberta_contas.confirmar_conta(descoberta_id, criadora_id)
    except ValueError as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)
    except Exception:
        logger.exception("Falha ao confirmar a conta da descoberta")
        return JSONResponse(
            {"ok": False, "erro": "Não foi possível salvar agora. Tente de novo."},
            status_code=500,
        )
    db.registrar_auditoria(
        "perfil_criado",
        actor=request.state.user,
        alvo_tipo="perfil",
        alvo_id=registro["arroba"],
        detalhe=f"{registro['plataforma']} pela descoberta",
        ip=seguranca.ip_do_cliente(request),
    )
    if registro["plataforma"] == "instagram":
        _espelhar_instagram_no_perfil_de_busca(criadora_id, registro["arroba"])
    _talvez_importar_perfil_automatico(criadora_id, tarefas)
    return JSONResponse(
        {
            "ok": True,
            "mensagem": f"@{registro['arroba']} confirmada e salva.",
            "perfis": _perfis_para_json(criadora_id),
        }
    )


@app.post("/onboarding/descoberta/{descoberta_id}/rejeitar")
def rejeitar_conta_da_descoberta(
    request: Request,
    descoberta_id: int,
    csrf_token: str = Form(""),
):
    """A criadora disse "não é minha": descarta o candidato."""
    if not _csrf_do_json(request, csrf_token):
        return JSONResponse(
            {"ok": False, "erro": "Token CSRF inválido."}, status_code=403
        )
    criadora_id = request.state.user["id"]
    if not descoberta_contas.rejeitar_conta(descoberta_id, criadora_id):
        return JSONResponse(
            {"ok": False, "erro": "Conta não encontrada."}, status_code=404
        )
    return JSONResponse({"ok": True, "mensagem": "Conta descartada."})


@app.get("/perfil-foto/{plataforma}/{arroba}")
def foto_do_perfil_publico(plataforma: str, arroba: str):
    """Serve o avatar do perfil pelo próprio site, sem hotlink do site de origem."""
    conteudo, tipo = perfil_publico.foto_publica(plataforma, arroba)
    if not conteudo:
        return Response(status_code=404)
    return Response(
        conteudo,
        media_type=tipo,
        headers={"Cache-Control": "private, max-age=1800"},
    )


def _nome_publico_do_perfil(criadora_id: int) -> str:
    """Nome que a criadora já confirmou no perfil; o passo 1 não pede mais.

    O nome público é o termo das buscas de texto, então ele não pode ficar
    vazio: vem do perfil confirmado e, sem nenhum nome público, do próprio @.
    """
    for perfil in db.listar_perfis_monitorados(criadora_id):
        resumo = perfil_publico.resumo_confirmacao(
            perfil["plataforma"], perfil["arroba"]
        )
        nome = " ".join((resumo.get("nome") or "").split())
        if nome:
            return nome[:80]
    perfis = db.listar_perfis_monitorados(criadora_id)
    return (perfis[0]["arroba"] if perfis else "")[:80]


def _espelhar_instagram_no_perfil_de_busca(criadora_id: int, arroba: str) -> None:
    """O @ salvo no passo 1 vira o perfil de busca de quem entrou sem um."""
    if not arroba:
        return
    usuario = db.obter_usuario_por_id(criadora_id)
    if not usuario or (usuario["public_handle"] or "").strip():
        return
    db.atualizar_perfil_busca(criadora_id, usuario["public_name"] or "", arroba)


@app.post("/onboarding/perfis/{perfil_id}/status", dependencies=_csrf())
def alternar_perfil_monitorado(
    request: Request, perfil_id: int, voltar_para: str = Form("")
):
    criadora_id = request.state.user["id"]
    destino = _destino_do_formulario(voltar_para)
    perfil = db.obter_perfil_monitorado(perfil_id, criadora_id)
    if perfil is None:
        return _redirecionar_com(destino, 1, "erro", "Perfil não encontrado.")
    novo = "pausado" if perfil["status"] == "ativo" else "ativo"
    db.atualizar_status_perfil_monitorado(perfil_id, criadora_id, novo)
    return _redirecionar_com(destino, 1, "mensagem", f"Perfil {novo}.")


@app.post("/onboarding/perfis/{perfil_id}/excluir", dependencies=_csrf())
def excluir_perfil_monitorado(
    request: Request, perfil_id: int, voltar_para: str = Form("")
):
    destino = _destino_do_formulario(voltar_para)
    if not db.excluir_perfil_monitorado(perfil_id, request.state.user["id"]):
        return _redirecionar_com(destino, 1, "erro", "Perfil não encontrado.")
    db.registrar_auditoria(
        "perfil_removido",
        actor=request.state.user,
        alvo_tipo="perfil",
        alvo_id=perfil_id,
        ip=seguranca.ip_do_cliente(request),
    )
    return _redirecionar_com(destino, 1, "mensagem", "Perfil removido.")


@app.post("/onboarding/variantes", dependencies=_csrf())
def salvar_variantes_do_onboarding(
    request: Request,
    nova_variante: list[str] = Form([]),
    texto_novo: str = Form(""),
    variante_ativa: list[int] = Form([]),
    voltar_para: str = Form(""),
):
    criadora_id = request.state.user["id"]
    destino = _destino_do_formulario(voltar_para)
    existentes = {linha["id"] for linha in db.listar_variantes_nome(criadora_id)}
    criadas = perfis_core.salvar_variantes(criadora_id, nova_variante)
    if texto_novo.strip():
        criadas += perfis_core.salvar_variantes(
            criadora_id, [texto_novo], origem="manual"
        )
    ativas = {int(item) for item in variante_ativa}
    for variante in db.listar_variantes_nome(criadora_id):
        if variante["id"] in existentes:
            db.atualizar_variante_nome(
                variante["id"], criadora_id, variante["id"] in ativas
            )
    perfis_core.marcar_variantes_vistas(criadora_id)
    mensagem = (
        f"{criadas} variação(ões) nova(s) e lista atualizada."
        if criadas
        else "Lista de variações atualizada."
    )
    return _redirecionar_com(destino, 3, "mensagem", mensagem)


@app.post("/onboarding/variantes/{variante_id}/excluir", dependencies=_csrf())
def excluir_variante_do_onboarding(
    request: Request, variante_id: int, voltar_para: str = Form("")
):
    destino = _destino_do_formulario(voltar_para)
    if not db.excluir_variante_nome(variante_id, request.state.user["id"]):
        return _redirecionar_com(destino, 2, "erro", "Variação não encontrada.")
    return _redirecionar_com(destino, 2, "mensagem", "Variação removida.")


@app.post("/onboarding/concluir", dependencies=_csrf())
def concluir_onboarding(request: Request):
    perfis_core.concluir(request.state.user["id"])
    return RedirectResponse("/onboarding?passo=4", status_code=303)


VERSAO_AUTORIZACAO_ONBOARDING = "2026-12-passo-a-passo"


def _garantir_autorizacao_de_monitoramento(
    request: Request, criadora_id: int
) -> int | None:
    """O aceite do passo a passo vale como autorização de monitoramento.

    A busca só lê páginas públicas: nada é enviado a ninguém. Por isso o
    aceite libera apenas o escopo `monitoramento`. Avisos, denúncias e
    remoções continuam exigindo o contrato assinado.
    """
    situacao = representacao_core.situacao_para_tela(criadora_id)
    if situacao["ativa"]:
        return (situacao.get("autorizacao") or {}).get("id")
    perfis = [
        perfil["id"]
        for perfil in db.listar_perfis_monitorados(criadora_id, status="ativo")
    ]
    pendentes = [
        item
        for item in db.listar_autorizacoes(criadora_id)
        if item["status"] == "pendente"
    ]
    if pendentes:
        # Reaproveita a pendente: acrescenta o monitoramento sem descartar
        # os escopos e perfis que ela já tinha escolhido.
        atual = pendentes[0]
        autorizacao_id = atual["id"]
        db.atualizar_escopo_autorizacao(
            autorizacao_id,
            criadora_id,
            list(
                dict.fromkeys(
                    representacao_core.perceber_escopo(atual) + ["monitoramento"]
                )
            ),
            list(
                dict.fromkeys(representacao_core.perceber_perfis(atual) + perfis)
            ),
            representacao_core.perceber_modos(atual),
            ator=dict(request.state.user),
        )
    else:
        autorizacao_id = db.criar_autorizacao(
            criadora_id,
            ["monitoramento"],
            perfis,
            representacao_core.modos_padrao(),
            contrato_versao=VERSAO_AUTORIZACAO_ONBOARDING,
            contrato_referencia="Aceite no passo a passo",
            criado_por=criadora_id,
        )
    db.assinar_autorizacao(
        autorizacao_id,
        criadora_id,
        "aceite_no_passo_a_passo",
        contrato_versao=VERSAO_AUTORIZACAO_ONBOARDING,
        contrato_referencia="Aceite no passo a passo",
        ator=dict(request.state.user),
    )
    db.registrar_auditoria(
        "autorizacao_assinada",
        actor=request.state.user,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="Aceite no passo a passo; escopo de monitoramento.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
        autorizacao_id=autorizacao_id,
        autorizacao_versao=VERSAO_AUTORIZACAO_ONBOARDING,
    )
    return autorizacao_id


def _disparar_primeira_busca(
    criadora_id: int, tarefas: BackgroundTasks
) -> tuple[bool, str]:
    """A busca inicial é uma só, incluída no cadastro, e igual às demais."""
    chave = f"primeira_busca_disparada:{criadora_id}"
    if db.obter_configuracao(chave):
        return True, "Sua busca inicial já foi feita."
    alvo = db.obter_usuario_por_id(criadora_id)
    if not representacao_core.situacao_para_tela(criadora_id)["ativa"]:
        return (
            False,
            "Tudo pronto. Sua busca começa quando a autorização estiver ativa.",
        )
    if not perfis_core.arrobas_monitoradas(criadora_id) and not (
        alvo["public_handle"] or ""
    ).strip():
        return False, "Adicione ao menos um perfil antes de buscar."
    return _iniciar_busca_de_vazamentos(alvo, tarefas, primeira=True)


@app.post("/onboarding/comecar", dependencies=_csrf())
def comecar_onboarding(
    request: Request, tarefas: BackgroundTasks, ciencia: str = Form("")
):
    """Aceite final: autoriza o monitoramento, conclui e roda a busca uma vez."""
    criadora_id = request.state.user["id"]
    if not perfis_core.arrobas_monitoradas(criadora_id):
        return _redirecionar_com(
            "/onboarding",
            1,
            "erro",
            "Adicione pelo menos o seu Instagram para começar.",
        )
    if (ciencia or "").strip().lower() not in {"1", "on", "true", "sim"}:
        return _redirecionar_com(
            "/onboarding",
            4,
            "erro",
            "Marque a autorização de monitoramento para começar.",
        )
    agendamento.garantir_padrao(criadora_id)
    _garantir_autorizacao_de_monitoramento(request, criadora_id)
    _ok, texto = _disparar_primeira_busca(criadora_id, tarefas)
    perfis_core.concluir(criadora_id)
    return RedirectResponse("/revisao?mensagem=" + quote(texto), status_code=303)


@app.post("/onboarding/imagens", dependencies=_csrf())
async def salvar_imagens_do_onboarding(
    request: Request,
    tarefas: BackgroundTasks,
    aceite_imagem: str = Form(""),
    aceite_biometria: str = Form(""),
    titularidade: str = Form(""),
    arquivo: UploadFile = File(None),
):
    """Consentimentos de imagem e rosto e, se ela quiser, as referências."""
    criadora_id = request.state.user["id"]
    ator = dict(request.state.user)
    ligados = {"1", "on", "true", "sim"}
    marcados = [
        tipo
        for tipo, valor in (
            ("imagem", aceite_imagem),
            ("biometria", aceite_biometria),
        )
        if (valor or "").strip().lower() in ligados
    ]
    if marcados and (titularidade or "").strip().lower() not in ligados:
        return _redirecionar_com(
            "/onboarding",
            3,
            "erro",
            "Confirme que as imagens são suas ou de quem autorizou aparecer.",
        )
    for tipo in marcados:
        if consentimento_core.exige_consentimento(criadora_id, tipo):
            continue
        try:
            consentimento_core.registrar(
                criadora_id,
                tipo,
                ator=ator,
                metodo="propria_criadora",
                titularidade=True,
            )
        except ValueError as erro:
            return _redirecionar_com("/onboarding", 3, "erro", str(erro))
    texto = ""
    if arquivo is not None and getattr(arquivo, "filename", ""):
        try:
            texto = await _receber_referencia(
                criadora_id,
                arquivo,
                origem="upload_criadora",
                ator=ator,
                em_nome_de=criadora_id,
                background_tasks=tarefas,
            )
        except referencias_core.SemConsentimento as erro:
            return _redirecionar_com(
                "/onboarding",
                3,
                "erro",
                f"{erro} Marque o consentimento de imagens acima.",
            )
        except referencias_core.ErroMidia as erro:
            return _redirecionar_com("/onboarding", 3, "erro", str(erro))
    _talvez_importar_perfil_automatico(criadora_id, tarefas)
    perfis_core.marcar_imagens_vistas(criadora_id)
    return _redirecionar_com(
        "/onboarding",
        4,
        "mensagem",
        texto or "Tudo certo por aqui. Falta só autorizar a busca.",
    )


def _talvez_importar_perfil_automatico(
    criadora_id: int, tarefas: BackgroundTasks
) -> None:
    """Base de comparação nasce junto com o perfil confirmado (D142).

    Silencioso de propósito: o passo 1 e o passo 3 não mudam de resposta por
    causa disto. Se não há consentimento, @ ativo ou se a base já tem foto
    pública, nada acontece.
    """
    job_id = referencias_core.importar_perfil_automatico(criadora_id)
    if job_id:
        tarefas.add_task(
            referencias_core.processar_job, job_id, em_nome_de=criadora_id
        )


@app.post("/onboarding/imagens/pular", dependencies=_csrf())
def pular_imagens_do_onboarding(request: Request):
    """Ela pode seguir sem comparar imagens: a busca continua pelo texto."""
    perfis_core.marcar_imagens_vistas(request.state.user["id"])
    return RedirectResponse("/onboarding?passo=4", status_code=303)


@app.post("/onboarding/busca", dependencies=_csrf())
def primeira_busca_do_onboarding(request: Request, tarefas: BackgroundTasks):
    """Compatibilidade: o botão antigo agora é o mesmo do Começar."""
    ok, texto = _disparar_primeira_busca(request.state.user["id"], tarefas)
    return _redirecionar_com("/onboarding", 4, "mensagem" if ok else "erro", texto)


@app.get(
    "/catalogo",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
@app.get(
    "/usuarios",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def catalogo(request: Request, erro: str = "", mensagem: str = ""):
    contexto = {
        "usuarios": db.listar_usuarios(),
        "perfis_nome": estrategias_busca.PERFIS_NOME,
        "erro": erro,
        "mensagem": mensagem,
    }
    return templates.TemplateResponse(request, "catalogo.html", contexto)


def _contexto_novo_usuario(erro: str = "") -> dict:
    estrategias = db.listar_estrategias_busca()
    padrao = next((item for item in estrategias if item["padrao"]), None)
    return {
        "erro": erro,
        "estrategias": estrategias,
        "estrategia_padrao_id": padrao["id"] if padrao else 0,
    }


@app.get("/usuarios/novo", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)])
def novo_usuario_formulario(request: Request, erro: str = ""):
    return templates.TemplateResponse(
        request, "usuario_form.html", _contexto_novo_usuario(erro)
    )


@app.post("/usuarios", response_class=HTMLResponse, dependencies=_admin_csrf())
async def novo_usuario(
    request: Request,
    username: str = Form(...),
    email: str = Form(...),
    nome_publico: str = Form(...),
    senha: str = Form(...),
    confirmar_senha: str = Form(...),
    estrategia_busca_id: int = Form(0),
):
    # O @ e os demais perfis ficam para o onboarding, como no cadastro publico.
    if estrategia_busca_id and db.obter_estrategia_busca(estrategia_busca_id) is None:
        return templates.TemplateResponse(
            request,
            "usuario_form.html",
            _contexto_novo_usuario("Estratégia de busca não encontrada."),
            status_code=400,
        )
    try:
        user_id, username, email = _criar_conta(
            username, email, senha, nome_publico=nome_publico
        )
    except ValueError as erro:
        return templates.TemplateResponse(
            request, "usuario_form.html",
            _contexto_novo_usuario(str(erro)), status_code=400
        )
    except db.INTEGRITY_ERRORS:
        return templates.TemplateResponse(
            request, "usuario_form.html",
            _contexto_novo_usuario(
                "Esse nome de usuário ou e-mail já está cadastrado."
            ),
            status_code=400,
        )
    if estrategia_busca_id:
        # A conta já nasceu na padrão; aqui só vale a escolha do admin.
        db.definir_estrategia_do_usuario(user_id, estrategia_busca_id)
    # No primeiro acesso a conta passa pelo mesmo onboarding do cadastro publico.
    perfis_core.marcar_onboarding_pendente(user_id)
    if autenticacao.confirmacao_email_obrigatoria():
        try:
            await _enviar_email_token(user_id, email, username, "confirmar_email")
        except autenticacao.ErroEmail:
            logger.exception("Falha ao enviar confirmação de e-mail para novo usuário")
            return RedirectResponse(
                "/usuarios?erro=" + quote(
                    "Conta criada, mas o e-mail de confirmação não foi enviado. "
                    "Use a opção de reenviar confirmação no cadastro."
                ),
                status_code=303,
            )
        mensagem = (
            "Usuário criado. Enviamos um link para confirmar o e-mail. "
            "No primeiro acesso ele passa pelo onboarding."
        )
    else:
        mensagem = (
            "Usuário criado. No primeiro acesso ele passa pelo onboarding. "
            "Informe a senha inicial por um meio seguro."
        )
    return RedirectResponse("/usuarios?mensagem=" + quote(mensagem), status_code=303)


def _contexto_usuario_editar(
    usuario, erro: str = "", estrategia_atual_id=None, mensagem: str = ""
):
    if estrategia_atual_id is None:
        estrategia_atual_id = db.obter_estrategia_do_usuario(usuario["id"])
    return {
        "usuario": usuario,
        "erro": erro,
        "mensagem": mensagem,
        "planos": db.listar_planos(),
        "estrategias": db.listar_estrategias_busca(),
        "estrategia_atual_id": estrategia_atual_id or 0,
        "perfis_nome": estrategias_busca.PERFIS_NOME,
        "estrategia_dados": db.dados_estrategia_do_usuario(usuario["id"]),
        "sugestao": db.sugestao_estrategia(usuario["id"]),
        "escaladas": db.listar_escaladas(usuario["id"]),
        "modo_busca": db.modo_busca_da_conta(usuario["id"]),
        "arroba_busca": _arroba_para_busca(usuario),
        "perfis_monitorados": db.listar_perfis_monitorados(usuario["id"]),
        "plataformas": perfis_core.PLATAFORMAS_OFERECIDAS,
        "paginas_oficiais": db.listar_paginas_oficiais(usuario["id"]),
        "arrobas_descobertos": db.listar_arrobas_descobertos(usuario["id"]),
    }


@app.get("/usuarios/{usuario_id}/editar", response_class=HTMLResponse,
         dependencies=[Depends(exigir_admin)])
def editar_usuario_formulario(
    request: Request, usuario_id: int, erro: str = "", mensagem: str = ""
):
    usuario = db.obter_usuario_por_id(usuario_id)
    if usuario is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    return templates.TemplateResponse(
        request,
        "usuario_editar.html",
        _contexto_usuario_editar(usuario, erro, mensagem=mensagem),
    )


@app.post("/usuarios/{usuario_id}/editar", response_class=HTMLResponse,
          dependencies=_admin_csrf())
async def editar_usuario(
    request: Request,
    usuario_id: int,
    username: str = Form(...),
    email: str = Form(...),
    nome_publico: str = Form(...),
    arroba: str = Form(...),
    role: str = Form("cliente"),
    plano: str = Form(""),
    senha: str = Form(""),
    confirmar_senha: str = Form(""),
    estrategia_busca_id: int = Form(0),
    perfil_nome: str = Form("nao_definido"),
    termos_exclusao: str = Form(""),
    termos_contexto: str = Form(""),
):
    usuario = db.obter_usuario_por_id(usuario_id)
    if usuario is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    estrategia_alterada = False
    try:
        username = autenticacao.validar_usuario(username)
        if (username.casefold() == ADMIN_USERNAME.casefold()
                and username.casefold() != usuario["username"].casefold()):
            raise ValueError("Esse nome de usuário está reservado.")
        email = autenticacao.validar_email(email)
        nome_publico = nome_publico.strip()
        if not nome_publico or len(nome_publico) > 80:
            raise ValueError("Informe o nome público com até 80 caracteres.")
        arroba = serpapi.validar_usuario_instagram(arroba)
        if senha != confirmar_senha:
            raise ValueError("As senhas não coincidem.")
        password_hash = autenticacao.hash_senha(senha) if senha else None
        if (email != usuario["email"] and autenticacao.confirmacao_email_obrigatoria()
                and not autenticacao.email_configurado()):
            raise ValueError("Configure o envio de e-mail antes de alterar o endereço.")
        if plano and not db.obter_plano(plano):
            raise ValueError("Plano inexistente.")
        if estrategia_busca_id and db.obter_estrategia_busca(
            estrategia_busca_id
        ) is None:
            raise ValueError("Estratégia de busca não encontrada.")
        email_alterado = db.editar_usuario(
            usuario_id, username, email, nome_publico, arroba, role, password_hash
        )
        if email_alterado is None:
            raise HTTPException(status_code=404, detail="Usuário não encontrado.")
        if plano:
            db.atualizar_plano_usuario(usuario_id, plano)
        db.definir_perfil_nome(usuario_id, perfil_nome)
        db.definir_termos_da_criadora(usuario_id, termos_exclusao, termos_contexto)
        if (estrategia_busca_id
                and estrategia_busca_id
                != db.obter_estrategia_do_usuario(usuario_id)):
            db.definir_estrategia_do_usuario(usuario_id, estrategia_busca_id)
            estrategia_alterada = True
    except ValueError as erro:
        return templates.TemplateResponse(
            request, "usuario_editar.html",
            _contexto_usuario_editar(
                {**dict(usuario), "username": username, "email": email,
                 "public_name": nome_publico, "public_handle": arroba,
                 "role": role, "plano": plano},
                str(erro),
                estrategia_busca_id,
            ),
            status_code=400,
        )
    except db.INTEGRITY_ERRORS:
        return templates.TemplateResponse(
            request, "usuario_editar.html",
            _contexto_usuario_editar(
                usuario,
                "Esse nome de usuário ou e-mail já está cadastrado.",
                estrategia_busca_id,
            ),
            status_code=400,
        )
    if estrategia_alterada:
        db.registrar_auditoria(
            "usuario_estrategia",
            actor=request.state.user,
            alvo_tipo="usuario",
            alvo_id=usuario_id,
            detalhe=f"Estratégia de busca {estrategia_busca_id} vinculada.",
            ip=seguranca.ip_do_cliente(request),
        )
    mensagem = "Usuário atualizado."
    falha_email = False
    if email_alterado and autenticacao.confirmacao_email_obrigatoria():
        try:
            await _enviar_email_token(usuario_id, email, username, "confirmar_email")
        except autenticacao.ErroEmail:
            logger.exception("Falha ao enviar confirmação de e-mail alterado")
            falha_email = True
            mensagem = ("Usuário atualizado, mas o e-mail de confirmação não foi enviado. "
                        "Solicite o reenvio na página de cadastro.")
        else:
            mensagem = "Usuário atualizado. Confirme o novo e-mail antes de entrar."
    if usuario_id == request.state.user["id"] and (email_alterado or password_hash):
        request.session.pop("auth_session", None)
        return RedirectResponse(
            "/login?" + ("erro=" if falha_email else "mensagem=") + quote(mensagem),
            status_code=303,
        )
    if usuario_id == request.state.user["id"] and role != "admin":
        return RedirectResponse("/", status_code=303)
    return RedirectResponse(
        "/usuarios?" + ("erro=" if falha_email else "mensagem=") + quote(mensagem),
        status_code=303,
    )


@app.post("/usuarios/{usuario_id}/varredura-inicial", dependencies=_admin_csrf())
def refazer_varredura_inicial(request: Request, usuario_id: int):
    if db.obter_usuario_por_id(usuario_id) is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    db.reabrir_varredura_inicial(usuario_id)
    db.registrar_auditoria(
        "varredura_inicial_reaberta",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=usuario_id,
        detalhe="A próxima busca será a varredura inicial completa.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/usuarios/{usuario_id}/editar?mensagem="
        + quote("Pronto: a próxima busca desta conta será a varredura completa."),
        status_code=303,
    )


@app.post("/usuarios/{usuario_id}/estrategia-sugerida", dependencies=_admin_csrf())
def aceitar_estrategia_sugerida(request: Request, usuario_id: int):
    sugestao = db.aplicar_estrategia_sugerida(usuario_id)
    if sugestao:
        db.registrar_auditoria(
            "usuario_estrategia_sugerida",
            actor=request.state.user,
            alvo_tipo="usuario",
            alvo_id=usuario_id,
            detalhe=f"Sugestão aceita: {sugestao['estrategia_nome']}.",
            ip=seguranca.ip_do_cliente(request),
        )
    return RedirectResponse(
        f"/usuarios/{usuario_id}/editar?mensagem="
        + quote("Estratégia sugerida aplicada."),
        status_code=303,
    )


@app.post(
    "/usuarios/{usuario_id}/estrategia-sugerida/manter", dependencies=_admin_csrf()
)
def manter_estrategia_atual(request: Request, usuario_id: int):
    db.marcar_estrategia_mantida(usuario_id)
    return RedirectResponse(
        f"/usuarios/{usuario_id}/editar?mensagem="
        + quote("Mantida a estratégia atual."),
        status_code=303,
    )


@app.post("/usuarios/{usuario_id}/excluir", dependencies=_admin_csrf())
def excluir_usuario(request: Request, usuario_id: int):
    alvo = db.obter_usuario_por_id(usuario_id)
    if alvo is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    db.registrar_auditoria(
        "usuario_excluido",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=usuario_id,
        detalhe=f"Conta {alvo['username']} excluída pelo admin.",
        ip=seguranca.ip_do_cliente(request),
    )
    try:
        arquivos = db.excluir_usuario(usuario_id)
    except ValueError as erro:
        return RedirectResponse("/usuarios?erro=" + quote(str(erro)), status_code=303)
    if arquivos is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    falha = _apagar_arquivos_do_usuario(arquivos)
    mensagem = ("Usuário excluído, mas alguns arquivos não puderam ser removidos; consulte os logs."
                if falha else "Usuário excluído.")
    if usuario_id == request.state.user["id"]:
        request.session.clear()
        return RedirectResponse(
            "/login?" + ("erro=" if falha else "mensagem=") + quote(mensagem),
            status_code=303,
        )
    return RedirectResponse(
        "/usuarios?" + ("erro=" if falha else "mensagem=") + quote(mensagem),
        status_code=303,
    )


@app.post("/criadoras/{criadora_id}/editar", dependencies=_admin_csrf())
def editar_criadora(
    criadora_id: int,
    nome: str = Form(...),
    email: str = Form(""),
    arroba: str = Form(""),
):
    nome = nome.strip()
    if not nome or len(nome) > 80:
        return _voltar_ao_formulario_edicao(
            criadora_id, "O nome da criadora deve ter entre 1 e 80 caracteres."
        )
    email = email.strip()
    if email:
        try:
            email = autenticacao.validar_email(email)
        except ValueError as erro:
            return _voltar_ao_formulario_edicao(criadora_id, str(erro))
    handle = ""
    if arroba.strip():
        try:
            handle = serpapi.validar_usuario_instagram(arroba)
        except ValueError as erro:
            return _voltar_ao_formulario_edicao(criadora_id, str(erro))
    try:
        atualizado = db.atualizar_criadora_contato(
            criadora_id, nome, email, handle
        )
    except db.INTEGRITY_ERRORS:
        return _voltar_ao_formulario_edicao(
            criadora_id, "Já existe um perfil de criadora com esse nome ou e-mail."
        )
    if not atualizado:
        return _voltar_ao_formulario_edicao(
            criadora_id, "Perfil não encontrado ou já associado a uma conta."
        )
    return RedirectResponse(
        "/usuarios?mensagem=" + quote("Perfil de criadora atualizado."),
        status_code=303,
    )


@app.get(
    "/criadoras/nova",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def nova_criadora_formulario(request: Request, erro: str = ""):
    return RedirectResponse("/usuarios/novo", status_code=303)


@app.get(
    "/criadoras/{criadora_id}/editar",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def editar_criadora_formulario(
    request: Request,
    criadora_id: int,
    erro: str = "",
    mensagem: str = "",
):
    criadora = db.obter_criadora(criadora_id)
    if criadora is None:
        return RedirectResponse(
            "/usuarios?erro=" + quote("Criadora não encontrada."), status_code=303
        )
    conteudos = db.listar_conteudos_criadora(criadora_id)
    criadora = dict(criadora)
    criadora["conteudos"] = conteudos
    return templates.TemplateResponse(
        request,
        "criadora_form.html",
        {"criadora": criadora, "erro": erro, "mensagem": mensagem},
    )


@app.post("/criadoras/{criadora_id}/excluir", dependencies=_admin_csrf())
def excluir_criadora(criadora_id: int):
    try:
        arquivos = db.excluir_criadora(criadora_id)
    except ValueError:
        return _voltar_com_erro(
            "Criadora associada a uma conta não pode ser excluída."
        )
    if arquivos is None:
        return _voltar_com_erro("Criadora não encontrada.")
    for nome_arquivo in arquivos:
        try:
            (PASTA_OFICIAIS / nome_arquivo).unlink(missing_ok=True)
        except OSError:
            logger.exception(
                "Criadora %s removida do banco, mas o arquivo %s não pôde ser excluído",
                criadora_id,
                nome_arquivo,
            )
    return RedirectResponse(
        "/usuarios?mensagem=" + quote("Criadora excluída com sucesso."),
        status_code=303,
    )


@app.post("/conteudos", dependencies=_admin_csrf())
async def novo_conteudo(criadora_id: int = Form(...), arquivo: UploadFile = File(...)):
    extensao = Path(arquivo.filename or "").suffix.lower()
    if extensao not in EXTENSOES_PERMITIDAS:
        return _voltar_com_erro("Formato não suportado. Use JPG, PNG ou WEBP.")
    try:
        dados = await _ler_imagem(arquivo)
        phash = imagens.calcular_phash(dados)
    except ValueError as erro:
        return _voltar_com_erro(str(erro))

    nome_arquivo = f"{uuid.uuid4().hex}{extensao}"
    (PASTA_OFICIAIS / nome_arquivo).write_bytes(dados)
    db.adicionar_conteudo(criadora_id, "foto", nome_arquivo, arquivo.filename, [phash])
    return RedirectResponse("/catalogo", status_code=303)


@app.post("/conteudos/{conteudo_id}/excluir", dependencies=_admin_csrf())
def excluir_conteudo(conteudo_id: int):
    nome_arquivo = db.excluir_conteudo(conteudo_id)
    if nome_arquivo is None:
        return _voltar_com_erro("Conteúdo não encontrado.")

    try:
        (PASTA_OFICIAIS / nome_arquivo).unlink(missing_ok=True)
    except OSError:
        logger.exception(
            "Conteúdo %s removido do banco, mas o arquivo %s não pôde ser excluído",
            conteudo_id,
            nome_arquivo,
        )
        return _voltar_com_erro(
            "Conteúdo removido do banco, mas o arquivo não pôde ser excluído."
        )

    mensagem = quote("Conteúdo excluído com sucesso.")
    return RedirectResponse("/catalogo?mensagem=" + mensagem, status_code=303)


def _referencias_do_usuario(alvo):
    """Hashes de referência: catálogo, fotos do perfil e sites oficiais."""
    nome = dict(alvo).get("public_name")
    referencias = [
        {"phash": linha["phash"], "origem": f"Catálogo — {nome or linha['criadora']}"}
        for linha in db.listar_hashes_criadora_do_usuario(alvo["id"])
    ]
    for foto in db.listar_fotos_busca(alvo["id"]):
        if Path(foto["arquivo"]).name != foto["arquivo"]:
            continue
        try:
            phash = imagens.calcular_phash(
                (PASTA_FOTOS_BUSCA / foto["arquivo"]).read_bytes()
            )
        except (OSError, ValueError):
            continue
        referencias.append(
            {"phash": phash, "origem": f"Foto do perfil — {foto['nome_original']}"}
        )
    referencias.extend(
        {"phash": linha["phash"], "origem": f"Site oficial — {linha['url']}"}
        for linha in db.listar_hashes_oficiais(alvo["id"])
        if linha["phash"]
    )
    return referencias


STATUS_VALIDA = {
    "pending": "Pendentes",
    "abaixo": "Abaixo do corte",
    "leaked": "Vazados",
    "not_me": "Não sou eu",
    "official": "Oficiais",
}

CLASSIFICACAO_NOMES = {
    "provavel_vazamento": "Provável vazamento",
    "oficial": "Oficial",
    "falso_positivo": "Falso positivo",
    "indefinido": "Indefinido",
}


def comparacao_imagem_ativa() -> bool:
    """Liga/desliga a comparacao por pHash sem remover o codigo existente."""
    return os.getenv("COMPARACAO_IMAGEM_ATIVA", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


BuscaInstagramIndisponivel = instagram.BuscaInstagramIndisponivel
USER_AGENT_IMAGEM = instagram.USER_AGENT_IMAGEM


def _baixar_miniatura(url: str) -> str:
    return instagram.baixar_hash_da_miniatura(url)


def _buscar_postagens_instagram(alvo: dict) -> list[dict]:
    """Postagens de todas as contas do Instagram da criadora.

    As referências de imagem podem vir de qualquer conta monitorada, não só do
    @ principal do cadastro.
    """
    dados_alvo = dict(alvo) if not isinstance(alvo, dict) else alvo
    contas: list[str] = []
    principal = (dados_alvo.get("public_handle") or "").strip().lstrip("@").lower()
    if principal:
        contas.append(principal)
    try:
        for perfil in db.listar_perfis_monitorados(
            int(dados_alvo.get("id") or 0), status="ativo"
        ):
            arroba = (perfil["arroba"] or "").strip().lstrip("@").lower()
            if perfil["plataforma"] == "instagram" and arroba and arroba not in contas:
                contas.append(arroba)
    except Exception:
        logger.warning("Não foi possível listar os perfis monitorados", exc_info=True)
    if not contas:
        raise BuscaInstagramIndisponivel("Nenhuma conta do Instagram configurada.")

    posts: list[dict] = []
    vistos: set[str] = set()
    falhas: list[Exception] = []
    for conta in contas:
        try:
            _perfil, achados = instagram.buscar_postagens(conta)
        except BuscaInstagramIndisponivel as erro:
            falhas.append(erro)
            continue
        for post in achados:
            codigo = (
                post.get("shortcode") or post.get("codigo") or post.get("url") or ""
            )
            if codigo and codigo in vistos:
                continue
            if codigo:
                vistos.add(codigo)
            posts.append(post)
    if not posts and falhas:
        raise falhas[0]
    return posts


@app.get("/valida")
def valida_legado(request: Request):
    """A Valida virou a fila de revisao; links antigos continuam funcionando."""
    destino = "/revisao"
    if request.url.query:
        destino = f"{destino}?{request.url.query}"
    return RedirectResponse(destino, status_code=307)


STATUS_FILA = ("pending", "unsure", "leaked", "not_me", "official")


def _inteiro(valor, padrao: int) -> int:
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return padrao


@app.get("/revisao", response_class=HTMLResponse)
def revisao(
    request: Request,
    target_user_id: int = 0,
    status: str = "pending",
    engine: str = "",
    dominio: str = "",
    nota: str = "",
    abaixo: str = "",
    dias: str = "0",
    ordem: str = "prioridade",
    pagina: str = "1",
    mensagem: str = "",
    aba: str = "",
    faixa: str = "",
    pagina_url: str = "",
    pagina_ids: str = "",
):
    """Fila de revisao: um card por grupo, filtros, ordenacao e paginacao."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    aba_atual = aba if aba in {"conteudo", "perfis"} else ""
    if status not in STATUS_FILA:
        status = "pending"
    if ordem not in revisao_core.ORDENS:
        ordem = "prioridade"
    limiar = pontuacao.limiar_revisao()
    filtro_abaixo = status == "pending" and bool((abaixo or "").strip())
    nota_maxima = None
    if filtro_abaixo:
        nota_minima = None
        nota_maxima = max(0, limiar - 1)
    elif (nota or "").strip():
        nota_minima = max(0, _inteiro(nota, limiar))
    else:
        nota_minima = limiar if status == "pending" else None
    # Na ordem sugerida, a pista mais forte (perfil parecido ou nome/@) entra
    # mesmo abaixo da nota mínima; a consulta também a traz antes do limite.
    sinais_fortes = None
    if ordem == "prioridade" and nota_minima is not None and not (nota or "").strip():
        sinais_fortes = revisao_core.sinais_fortes_condicao()
    # A revisão com imagem deixou de ser uma tela à parte: o que a imagem deixou
    # em dúvida entra nesta mesma fila, mesmo com a nota de texto abaixo do
    # corte.
    incluir_imagem_em_duvida = status == "pending" and nota_minima is not None
    dias_filtro = max(0, _inteiro(dias, 0))
    desde_iso = (
        (datetime.now(timezone.utc) - timedelta(days=dias_filtro)).isoformat()
        if dias_filtro
        else ""
    )

    linhas = db.listar_candidatos_revisao_filtrada(
        alvo["id"],
        status=status,
        nota_minima=nota_minima,
        nota_maxima=nota_maxima,
        engine=engine,
        dominio=dominio,
        desde_iso=desde_iso,
        ordem=ordem,
        tipo_fonte=aba_atual,
        sinais_fortes=sinais_fortes,
        incluir_imagem_em_duvida=incluir_imagem_em_duvida,
    )
    faixa_atual = _inteiro(faixa, -1) if (faixa or "").strip() else None
    if faixa_atual not in revisao_core.FAIXAS_PRIORIDADE:
        faixa_atual = None
    faixas_contagem = revisao_core.contar_faixas(linhas)
    if faixa_atual is not None:
        linhas = revisao_core.filtrar_faixa(linhas, faixa_atual)
    grupos = revisao_core.agrupar(linhas, prioridade=(ordem == "prioridade"))
    if ordem == "prioridade":
        grupos = revisao_core.diluir_dominios(grupos)
    total_paginas = max(1, -(-len(grupos) // revisao_core.POR_PAGINA))
    pagina_atual = min(max(1, _inteiro(pagina, 1)), total_paginas)
    inicio = (pagina_atual - 1) * revisao_core.POR_PAGINA
    grupos_pagina = grupos[inicio : inicio + revisao_core.POR_PAGINA]
    # A foto do site entra no card quando já foi coletada; sem isso, o card
    # oferece o botão para tentar trazê-la.
    com_foto = db.candidatos_com_miniatura(
        [int(candidato_id) for grupo in grupos_pagina for candidato_id in grupo["ids"]]
    )
    for grupo in grupos_pagina:
        grupo["tem_miniatura"] = int(grupo["principal"]["id"]) in com_foto

    # Cada contador usa os mesmos filtros da lista que ele abre: o que esta
    # escondido (perfil sem relacao, abaixo do corte ou fora da aba) nao soma.
    nota_custom = max(0, _inteiro(nota, limiar)) if (nota or "").strip() else None

    # A aba Novos tem regra propria (corte, sinais fortes, imagem em duvida)
    # que nao muda quando a tela esta noutro estado.
    if status == "pending":
        pendente_nota_minima = nota_minima
        pendente_nota_maxima = nota_maxima
        pendente_sinais_fortes = sinais_fortes
        pendente_imagem_em_duvida = incluir_imagem_em_duvida
    else:
        pendente_nota_minima = nota_custom if nota_custom is not None else limiar
        pendente_nota_maxima = None
        pendente_sinais_fortes = (
            revisao_core.sinais_fortes_condicao()
            if ordem == "prioridade" and nota_custom is None
            else None
        )
        pendente_imagem_em_duvida = True

    def _contar_status(status_alvo, tipo_fonte=""):
        if status_alvo == "pending":
            return db.contar_candidatos_revisao_filtrada(
                alvo["id"],
                status=status_alvo,
                nota_minima=pendente_nota_minima,
                nota_maxima=pendente_nota_maxima,
                engine=engine,
                dominio=dominio,
                desde_iso=desde_iso,
                tipo_fonte=tipo_fonte,
                sinais_fortes=pendente_sinais_fortes,
                incluir_imagem_em_duvida=pendente_imagem_em_duvida,
            )
        return db.contar_candidatos_revisao_filtrada(
            alvo["id"],
            status=status_alvo,
            nota_minima=nota_custom,
            engine=engine,
            dominio=dominio,
            desde_iso=desde_iso,
            tipo_fonte=tipo_fonte,
        )

    contagens_fila = {
        chave: _contar_status(chave, aba_atual) for chave in revisao_core.STATUS
    }
    contagens_tipo = {
        "rede_social": _contar_status(status, "perfis"),
        "conteudo": _contar_status(status, "conteudo"),
    }
    conversao_faixas = (
        revisao_core.resumo_conversao(db.candidatos_para_conversao(alvo["id"]))
        if request.state.user["role"] != "cliente"
        else []
    )
    # "O que já identificamos" e o reconhecimento facial são da própria
    # criadora; o operador e o admin não decidem por ela.
    eh_minha_revisao = int(alvo["id"]) == int(request.state.user["id"])
    fila_imagem = (
        revisao_imagem_core.fila_criadora(alvo["id"]) if eh_minha_revisao else {}
    )
    # Quantos filtros estao diferentes do padrao: o botao "Filtros" mostra isso.
    filtros_ativos = sum(
        1
        for ativo in (
            bool(engine),
            bool(dominio),
            bool((nota or "").strip()),
            dias_filtro > 0,
            ordem != "prioridade",
            faixa_atual is not None,
            filtro_abaixo,
        )
        if ativo
    )
    return templates.TemplateResponse(
        request,
        "revisao.html",
        {
            "target_user": alvo,
            "target_user_id": alvo["id"],
            "target_users": (
                db.listar_usuarios_para_busca()
                if request.state.user["role"] == "admin"
                else []
            ),
            "grupos": grupos_pagina,
            "total_grupos": len(grupos),
            "total_candidatos": sum(len(grupo["ids"]) for grupo in grupos),
            "pagina": pagina_atual,
            "total_paginas": total_paginas,
            "status_atual": status,
            "status_nomes": revisao_core.STATUS,
            "contagens": contagens_fila,
            "dominios": db.dominios_com_candidatos(alvo["id"], status),
            "filtros": {
                "engine": engine,
                "dominio": dominio,
                "nota": nota,
                "dias": dias_filtro,
                "ordem": ordem,
            },
            "provedores": busca_provedores.PROVEDORES_NOMES,
            "ordens": revisao_core.ORDENS,
            "faixa_atual": faixa_atual,
            "faixas_contagem": faixas_contagem,
            "faixas_rotulos": revisao_core.FAIXAS_PRIORIDADE,
            "conversao_faixas": conversao_faixas,
            "dias_filtro": revisao_core.DIAS_FILTRO,
            "nota_minima": limiar,
            "mensagem": mensagem,
            "vazamento_status": _formatar_status_vazamento(
                _status_vazamento(alvo["id"])
            ),
            "acoes": revisao_core.ACOES,
            "situacoes": db.situacoes_leaks(alvo["id"]),
            "abaixo": db.contar_candidatos_abaixo_do_limiar(alvo["id"], limiar),
            "filtro_abaixo": filtro_abaixo,
            "reuploads": (
                db.listar_possiveis_reuploads(alvo["id"], "novo")
                if not aba_atual
                else []
            ),
            "reupload_decisoes": reupload_core.DECISOES,
            "reupload_status": reupload_core.STATUS,
            "dominios_reincidentes": db.dominios_reincidentes(alvo["id"]),
            "aba_atual": aba_atual,
            "contagens_tipo": contagens_tipo,
            "tipos_fonte_rotulos": tipo_fonte_core.ROTULOS,
            "perfis_falsos": (
                db.listar_perfis_falsos(alvo["id"], status="novo")
                if request.state.user["role"] != "cliente"
                else []
            ),
            "pagina_url": pagina_url,
            "pagina_ids": pagina_ids,
            "eh_minha_revisao": eh_minha_revisao,
            "filtros_ativos": filtros_ativos,
            "base_comparacao": (
                referencias_core.base_para_comparacao(alvo["id"])
                if eh_minha_revisao
                else {}
            ),
            "identificados": fila_imagem.get("identificados", []),
            "rosto": (
                rosto_core.resumo(alvo["id"]) if eh_minha_revisao else {}
            ),
        },
    )


@app.post("/revisao/reupload/{reupload_id}", dependencies=_csrf())
def decidir_reupload(
    request: Request,
    reupload_id: int,
    decisao: str = Form(...),
    target_user_id: int = Form(0),
):
    """A criadora decide se um alerta de reupload e confirmado ou nao."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    try:
        resultado = reupload_core.revisar_reupload(
            alvo["id"], reupload_id, decisao, request.state.user["id"]
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/revisao?target_user_id={alvo['id']}&mensagem={quote(str(falha))}",
            status_code=303,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Possível reupload não encontrado.")
    mensagem = "Reupload descartado."
    if decisao == "confirmado":
        mensagem = "Reupload confirmado. O pedido e o degrau de reincidência foram criados."
    elif decisao == "nao_sei":
        mensagem = "Marcado como não sei; segue em revisão."
    destino = f"/revisao?target_user_id={alvo['id']}&mensagem={quote(mensagem)}"
    if resultado.get("pedido_id"):
        destino = (
            f"/remocao/{resultado['pedido_id']}?target_user_id={alvo['id']}"
            f"&mensagem={quote(mensagem)}"
        )
    return RedirectResponse(destino, status_code=303)


@app.post("/revisao/{candidato_id}/foto", dependencies=_csrf())
async def buscar_foto_do_candidato(
    request: Request,
    candidato_id: int,
    target_user_id: int = Form(0),
    status: str = Form("pending"),
):
    """Tenta trazer a foto pública do site para o card de revisão.

    O card pede a foto sozinho ao abrir a fila (JSON); o botão continua para
    tentar de novo quando o site não publica imagem.
    """
    candidato = _candidato_visivel(request, candidato_id)
    resultado = await run_in_threadpool(
        candidatos_imagem_core.coletar_candidato,
        int(candidato_id),
        criadora_id=int(candidato.get("user_id") or 0),
    )
    estado = str(resultado.get("estado") or "")
    if estado == "ok":
        texto = "Foto do site carregada."
    elif estado == "sem_consentimento":
        texto = "A revisão com imagem está desligada na sua conta."
    elif estado == "sem_imagem":
        texto = "O site não publica uma foto que possamos trazer."
    else:
        texto = resultado.get("motivo") or "Não foi possível trazer a foto do site."
    # A coleta pode mudar a faixa da imagem; a fila usa isso para reposicionar
    # o card sem recarregar a página.
    avaliacao = (
        db.obter_avaliacao_candidato(
            int(candidato_id), int(candidato.get("user_id") or 0)
        )
        or {}
    )
    atualizado = revisao_core.decodificar_item(
        {
            **dict(candidato),
            "imagem_faixa": avaliacao.get("faixa") or "",
            "nota_imagem": avaliacao.get("nota_imagem"),
        }
    )
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse(
            {
                "ok": estado == "ok",
                "estado": estado,
                "mensagem": texto,
                "prioridade_faixa": atualizado["prioridade_faixa"],
                "prioridade_rotulo": atualizado["prioridade_rotulo"],
                "imagem_url": (
                    f"/imagens-candidatos/{int(candidato_id)}/miniatura"
                    if estado == "ok"
                    else ""
                ),
            }
        )
    consulta = f"target_user_id={int(target_user_id or 0)}&status={quote(status or 'pending')}"
    return RedirectResponse(
        f"/revisao?{consulta}&mensagem={quote(texto)}", status_code=303
    )


def _resposta_revisao(request: Request, dados: dict, destino: str):
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, **dados})
    return RedirectResponse(destino, status_code=303)


@app.post("/revisao/acao", dependencies=_csrf())
def acao_de_revisao(
    request: Request,
    ids: list[int] = Form([]),
    grupos: list[str] = Form([]),
    status: str = Form(...),
    observacao: str = Form(""),
    target_user_id: int = Form(0),
):
    """Aplica "Vazado", "Minha página", "Outra pessoa" ou "Não sei" no card.

    A decisão em lote manda um checkbox por card com os ids do grupo separados
    por vírgula; aqui eles são abertos e juntados aos ids do card individual.
    """
    alvo = _usuario_alvo_busca(request, target_user_id)
    selecionados = list(ids)
    # Chamada direta (fora do FastAPI) pode trazer o marcador Form no lugar.
    if not isinstance(grupos, (list, tuple)):
        grupos = []
    for valor in grupos:
        for parte in str(valor or "").split(","):
            parte = parte.strip()
            if parte.isdigit():
                selecionados.append(int(parte))
    selecionados = list(dict.fromkeys(selecionados))
    try:
        resultado = revisao_core.aplicar(
            alvo["id"],
            selecionados,
            status,
            request.state.user["id"],
            observacao=observacao,
        )
    except ValueError as falha:
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"ok": False, "erro": str(falha)}, status_code=400)
        return RedirectResponse(
            f"/revisao?target_user_id={alvo['id']}&mensagem={quote(str(falha))}",
            status_code=303,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Candidato não encontrado.")
    mensagem = "Revisão salva."
    if resultado.get("observacao_salva"):
        mensagem = "Revisão salva. Sua mensagem foi enviada para a equipe."
    return _resposta_revisao(
        request,
        {
            "mensagem": mensagem,
            "grupo": {str(item): status for item in selecionados},
            **resultado,
        },
        f"/revisao?target_user_id={alvo['id']}&mensagem={quote(mensagem)}",
    )


@app.post("/revisao/desfazer", dependencies=_csrf())
def desfazer_revisao(
    request: Request,
    anteriores: str = Form("{}"),
    leaks_criados: str = Form("[]"),
    paginas_criadas: str = Form("[]"),
    rejeicoes: str = Form("[]"),
    faixas_anteriores: str = Form("{}"),
    imagem: str = Form(""),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    try:
        mapa = json.loads(anteriores or "{}")
        leaks = json.loads(leaks_criados or "[]")
        paginas = json.loads(paginas_criadas or "[]")
        rejeicoes_ids = json.loads(rejeicoes or "[]")
        faixas = json.loads(faixas_anteriores or "{}")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Desfazer inválido.")
    if (
        not isinstance(mapa, dict)
        or not isinstance(leaks, list)
        or not isinstance(paginas, list)
        or not isinstance(rejeicoes_ids, list)
        or not isinstance(faixas, dict)
    ):
        raise HTTPException(status_code=400, detail="Desfazer inválido.")
    if imagem:
        # Decisão tomada no card com imagem: além do status, desfaz as rejeições
        # por hash e o arquivamento em cascata dos parecidos.
        resultado = revisao_imagem_core.desfazer(
            alvo["id"],
            mapa,
            rejeicoes=rejeicoes_ids,
            faixas_anteriores=faixas,
            leaks_criados=leaks,
            paginas_criadas=paginas,
        )
        revertidos = resultado["revertidos"]
    else:
        revertidos = revisao_core.desfazer(
            alvo["id"], mapa, leaks or (), paginas or ()
        )
    return _resposta_revisao(
        request,
        {"mensagem": f"{revertidos} item(ns) restaurado(s).", "revertidos": revertidos},
        f"/revisao?target_user_id={alvo['id']}&mensagem={quote('Revisão desfeita.')}",
    )


# --- Revisão com imagem (cards V3, V4 e V5) ---------------------------------


def _candidato_visivel(request: Request, candidato_id: int) -> dict:
    """A criadora alcança só os dela; o operador, só as criadoras atribuídas."""
    candidato = db.obter_candidato_por_id(int(candidato_id))
    if not candidato:
        raise HTTPException(status_code=404, detail="Resultado não encontrado.")
    usuario = request.state.user
    dono = int(candidato.get("user_id") or 0)
    if usuario["role"] == "cliente":
        if dono != int(usuario["id"]):
            raise HTTPException(status_code=404, detail="Resultado não encontrado.")
    else:
        _criadora_do_operador(request, dono)
    return dict(candidato)


@app.get("/imagens-candidatos/{candidato_id}/miniatura")
def miniatura_do_candidato(request: Request, candidato_id: int):
    """Serve a prévia legível do resultado; a imagem em tamanho original não."""
    _candidato_visivel(request, candidato_id)
    dados = db.obter_miniatura_candidato(int(candidato_id))
    if not dados:
        raise HTTPException(status_code=404, detail="Sem miniatura para este item.")
    return Response(
        content=dados,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@app.get("/logo-site/{dominio}")
def logo_do_site(dominio: str):
    """Serve o logo do site de origem de um resultado.

    O ícone é buscado e cacheado pelo servidor, então o navegador não pede
    nada a um serviço externo. Sem logo, responde 404 e o card mostra a
    inicial do domínio no lugar.
    """
    logo = marcas_sites.obter(dominio)
    if not logo:
        raise HTTPException(status_code=404, detail="Sem logo para este site.")
    conteudo, tipo = logo
    return Response(
        content=conteudo,
        media_type=tipo,
        headers={"Cache-Control": "private, max-age=86400"},
    )


@app.get("/revisao/imagem")
def revisao_com_imagem(
    request: Request, mensagem: str = "", erro: str = ""
):
    """A revisão com imagem virou parte da fila de revisão.

    A criadora trabalha numa tela só; links e favoritos antigos continuam
    funcionando, sem uma segunda tela para ela cuidar.
    """
    destino = "/revisao"
    aviso = mensagem or erro
    if aviso:
        destino = f"{destino}?mensagem={quote(aviso)}"
    return RedirectResponse(destino, status_code=303)


def _resposta_revisao_imagem(request: Request, dados: dict, destino: str):
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, **dados})
    return RedirectResponse(destino, status_code=303)


@app.post("/revisao/imagem/acao", dependencies=_csrf())
def acao_de_revisao_imagem(
    request: Request,
    ids: list[int] = Form([]),
    decisao: str = Form(...),
    observacao: str = Form(""),
):
    """A criadora confirma "É meu", "É outra pessoa" ou "Não sei" (até 10).

    É o mesmo caminho da fila única: grava o status, os hashes e o arquivamento
    em cascata dos parecidos, e volta para `/revisao`.
    """
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    try:
        resultado = revisao_imagem_core.decidir(
            usuario["id"], ids, decisao, usuario["id"], observacao=observacao
        )
    except ValueError as falha:
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"ok": False, "erro": str(falha)}, status_code=400)
        return RedirectResponse(
            f"/revisao?mensagem={quote(str(falha))}", status_code=303
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    mensagem = "Revisão salva."
    if resultado.get("observacao_salva"):
        mensagem = "Revisão salva. Sua mensagem foi enviada para a equipe."
    if resultado.get("arquivados"):
        mensagem += f" {resultado['arquivados']} parecido(s) arquivado(s)."
    return _resposta_revisao_imagem(
        request,
        {"mensagem": mensagem, **resultado},
        f"/revisao?mensagem={quote(mensagem)}",
    )


@app.post("/revisao/imagem/desfazer", dependencies=_csrf())
def desfazer_revisao_imagem(
    request: Request,
    anteriores: str = Form("{}"),
    rejeicoes: str = Form("[]"),
    faixas_anteriores: str = Form("{}"),
):
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    try:
        mapa = json.loads(anteriores or "{}")
        rejeicoes_ids = json.loads(rejeicoes or "[]")
        faixas = json.loads(faixas_anteriores or "{}")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Desfazer inválido.")
    if not isinstance(mapa, dict) or not isinstance(faixas, dict):
        raise HTTPException(status_code=400, detail="Desfazer inválido.")
    resultado = revisao_imagem_core.desfazer(
        usuario["id"], mapa, rejeicoes=rejeicoes_ids, faixas_anteriores=faixas
    )
    return _resposta_revisao_imagem(
        request,
        {"mensagem": "Revisão desfeita.", **resultado},
        f"/revisao?mensagem={quote('Revisão desfeita.')}",
    )


@app.post("/revisao/imagem/{candidato_id}/contestar", dependencies=_csrf())
def contestar_avaliacao(request: Request, candidato_id: int):
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    try:
        revisao_imagem_core.contestar(usuario["id"], candidato_id, usuario["id"])
    except LookupError:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return RedirectResponse(
        f"/revisao?mensagem={quote('Obrigado. O item voltou para a revisão.')}",
        status_code=303,
    )


@app.get("/revisao/imagem/{candidato_id}/abrir")
def abrir_site_do_resultado(request: Request, candidato_id: int):
    """Registra o toque e só então manda para o site original (nunca embutido)."""
    candidato = _candidato_visivel(request, candidato_id)
    db.registrar_auditoria(
        "resultado_original_aberto",
        actor=request.state.user,
        alvo_tipo="candidato",
        alvo_id=int(candidato_id),
        detalhe="Toque deliberado no site original, com aviso de conteúdo adulto.",
        em_nome_de=int(candidato.get("user_id") or 0),
        resultado="aberto",
    )
    destino = str(candidato.get("url") or "")
    if not destino.startswith(("http://", "https://")):
        raise HTTPException(status_code=404, detail="Endereço indisponível.")
    return RedirectResponse(destino, status_code=303)


@app.post("/conta/rosto/apagar", dependencies=_csrf())
def apagar_dados_faciais(request: Request):
    """Botão "Apagar meus dados faciais" (card V4)."""
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    resultado = rosto_core.apagar_dados(
        usuario["id"], ator=dict(usuario), em_nome_de=usuario["id"]
    )
    mensagem = (
        f"Dados faciais apagados ({resultado['apagados']} referência(s)). "
        "Nenhuma foto é guardada."
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote(mensagem)}", status_code=303
    )


@app.get("/operador/imagens")
def operador_imagens(request: Request, criadora_id: int = 0):
    """Tela antiga: a revisão com imagem agora é a fila única de /revisao."""
    usuario = request.state.user
    if usuario["role"] not in {"operador", "admin"}:
        raise HTTPException(status_code=403, detail="Acesso restrito ao operador.")
    destino = "/revisao"
    if criadora_id:
        destino += f"?target_user_id={criadora_id}"
    return RedirectResponse(destino, status_code=303)


@app.post("/operador/imagens/processar", dependencies=_operador_csrf())
def operador_processar_avaliacoes(
    request: Request, criadora_id: int = Form(...)
):
    _criadora_do_operador(request, criadora_id)
    resultado = validacao_imagem_core.avaliar_pendentes(criadora_id)
    mensagem = f"{resultado['avaliados']} resultado(s) avaliado(s)."
    return RedirectResponse(
        f"/operador/imagens?criadora_id={criadora_id}&mensagem={quote(mensagem)}",
        status_code=303,
    )


@app.post("/operador/imagens/{candidato_id}/faixa", dependencies=_operador_csrf())
def operador_reclassificar_faixa(
    request: Request,
    candidato_id: int,
    faixa: str = Form(...),
    criadora_id: int = Form(...),
):
    _criadora_do_operador(request, criadora_id)
    try:
        revisao_imagem_core.reclassificar(
            criadora_id, candidato_id, faixa, request.state.user["id"]
        )
    except (ValueError, LookupError) as falha:
        return RedirectResponse(
            f"/operador/imagens?criadora_id={criadora_id}&erro={quote(str(falha))}",
            status_code=303,
        )
    return RedirectResponse(
        f"/operador/imagens?criadora_id={criadora_id}"
        f"&mensagem={quote('Faixa atualizada.')}",
        status_code=303,
    )


@app.post("/operador/imagens/grupo/faixa", dependencies=_operador_csrf())
def operador_reclassificar_grupo(
    request: Request,
    chave_grupo: str = Form(...),
    faixa: str = Form(...),
    criadora_id: int = Form(...),
):
    _criadora_do_operador(request, criadora_id)
    try:
        atualizados = revisao_imagem_core.reclassificar_grupo(
            criadora_id, chave_grupo, faixa, request.state.user["id"]
        )
    except (ValueError, LookupError) as falha:
        return RedirectResponse(
            f"/operador/imagens?criadora_id={criadora_id}&erro={quote(str(falha))}",
            status_code=303,
        )
    return RedirectResponse(
        f"/operador/imagens?criadora_id={criadora_id}"
        f"&mensagem={quote(f'{atualizados} item(ns) do grupo atualizado(s).')}",
        status_code=303,
    )


@app.post("/operador/imagens/{candidato_id}/amostra", dependencies=_operador_csrf())
def operador_conferir_amostra(
    request: Request,
    candidato_id: int,
    correto: str = Form("1"),
    criadora_id: int = Form(...),
):
    _criadora_do_operador(request, criadora_id)
    try:
        revisao_imagem_core.corrigir_amostra(
            criadora_id, candidato_id, correto in {"1", "sim", "true"}, request.state.user["id"]
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return RedirectResponse(
        f"/operador/imagens?criadora_id={criadora_id}"
        f"&mensagem={quote('Amostra conferida.')}",
        status_code=303,
    )


@app.post("/operador/imagens/{candidato_id}/abrir", dependencies=_operador_csrf())
def operador_abrir_resultado(
    request: Request, candidato_id: int, criadora_id: int = Form(...)
):
    _criadora_do_operador(request, criadora_id)
    candidato = _candidato_visivel(request, candidato_id)
    db.registrar_auditoria(
        "resultado_original_aberto",
        actor=request.state.user,
        alvo_tipo="candidato",
        alvo_id=int(candidato_id),
        detalhe="Operador abriu o site original a partir da revisão com imagem.",
        em_nome_de=criadora_id,
        resultado="aberto",
    )
    destino = str(candidato.get("url") or "")
    if not destino.startswith(("http://", "https://")):
        raise HTTPException(status_code=404, detail="Endereço indisponível.")
    return RedirectResponse(destino, status_code=303)


@app.post("/revisao/{candidato_id}/remocao", dependencies=_csrf())
def atualizar_remocao(
    request: Request,
    candidato_id: int,
    situacao: str = Form(...),
    status: str = Form("leaked"),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    candidato = db.obter_candidato(candidato_id, alvo["id"])
    if candidato is None:
        raise HTTPException(status_code=404, detail="Candidato não encontrado.")
    if candidato["status"] != "leaked":
        raise HTTPException(
            status_code=400, detail="Só um vazamento confirmado tem remoção."
        )
    if situacao not in db.SITUACOES_REMOCAO:
        raise HTTPException(status_code=400, detail="Situação inválida.")
    db.atualizar_situacao_leak(alvo["id"], candidato["url"], situacao)
    return RedirectResponse(
        f"/revisao?status=leaked&target_user_id={alvo['id']}"
        f"&mensagem={quote('Situação da remoção atualizada.')}",
        status_code=303,
    )


@app.post("/revisao/ignorar-dominio", dependencies=_csrf())
def ignorar_dominio_da_revisao(
    request: Request,
    dominio: str = Form(...),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    if not db.ignorar_dominio(dominio):
        raise HTTPException(status_code=400, detail="Domínio inválido.")
    return RedirectResponse(
        f"/revisao?target_user_id={alvo['id']}"
        f"&mensagem={quote('Domínio ignorado nas próximas buscas.')}",
        status_code=303,
    )


@app.post("/valida/buscar-instagram", dependencies=_csrf())
async def valida_buscar_instagram_agora(request: Request):
    """Forca uma nova busca de postagens do Instagram para o usuario alvo."""
    # O formulario informa qual criadora esta selecionada na pagina; sem isso a
    # busca salvaria as postagens na conta do proprio admin logado.
    formulario = await request.form()
    try:
        alvo_id = int(formulario.get("target_user_id") or 0)
    except (TypeError, ValueError):
        alvo_id = 0
    alvo = _usuario_alvo_busca(request, alvo_id)
    try:
        posts = _buscar_postagens_instagram(alvo)
    except BuscaInstagramIndisponivel as erro:
        return JSONResponse({"ok": False, "erro": str(erro)}, status_code=400)
    except Exception as erro:
        logger.exception("Falha ao forcar busca de Instagram para valida")
        return JSONResponse(
            {"ok": False, "erro": f"Erro inesperado: {erro}"}, status_code=500
        )
    try:
        salvos = db.salvar_postagens_instagram(alvo["id"], posts) if posts else 0
        db.registrar_busca_instagram(alvo["id"])
        ultima = db.obter_ultima_busca_instagram(alvo["id"])
    except Exception as erro:
        logger.exception("Falha ao salvar postagens do Instagram para valida")
        return JSONResponse(
            {"ok": False, "erro": f"Erro ao salvar as postagens: {erro}"},
            status_code=500,
        )
    return JSONResponse(
        {
            "ok": True,
            "postagens": len(posts),
            "salvos": salvos,
            "ultima_busca": ultima,
        }
    )


def _ids_do_formulario(valor: str) -> list[int]:
    ids = []
    for parte in (valor or "").split(","):
        try:
            ids.append(int(parte.strip()))
        except (TypeError, ValueError):
            continue
    return ids


def _voltar_para_revisao(
    alvo_id: int,
    mensagem: str,
    *,
    aba: str = "",
    pagina_url: str = "",
    pagina_ids: str = "",
) -> RedirectResponse:
    destino = f"/revisao?target_user_id={alvo_id}&mensagem={quote(mensagem)}"
    if aba:
        destino += f"&aba={aba}"
    if pagina_url:
        destino += f"&pagina_url={quote(pagina_url)}"
    if pagina_ids:
        destino += f"&pagina_ids={pagina_ids}"
    return RedirectResponse(destino, status_code=303)


@app.post("/revisao/perfil-falso", dependencies=_csrf())
def acao_perfil_parecido(
    request: Request,
    candidato_id: int = Form(...),
    acao: str = Form(...),
    target_user_id: int = Form(0),
):
    """Perfis parecidos: minha página, é uma cópia ou não tem relação (#33)."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    candidato = db.obter_candidato(candidato_id, alvo["id"])
    if candidato is None:
        raise HTTPException(status_code=404, detail="Candidato não encontrado.")
    dados = dict(candidato)
    quer_json = "application/json" in request.headers.get("accept", "")
    if acao == "meu":
        try:
            resultado = pagina_minha_core.cadastrar(
                alvo["id"],
                dados.get("url") or "",
                modo="perfil",
                candidato_id=candidato_id,
                ator=request.state.user,
                ip=seguranca.ip_do_cliente(request),
            )
        except ValueError as falha:
            if quer_json:
                return JSONResponse({"ok": False, "erro": str(falha)}, status_code=400)
            return _voltar_para_revisao(alvo["id"], str(falha))
        paginas_criadas = (
            [{"pagina": resultado["url"], "url": resultado["url"]}]
            if resultado.get("criado_pagina")
            else []
        )
        if quer_json:
            return JSONResponse(
                {
                    "ok": True,
                    "acao": "meu",
                    **resultado,
                    "paginas_criadas": paginas_criadas,
                }
            )
        return _voltar_para_revisao(
            alvo["id"],
            resultado["mensagem"],
            pagina_url=resultado["url"],
            pagina_ids=",".join(str(item) for item in resultado["ids"]),
        )
    if acao == "copia":
        revisao_core.aplicar(
            alvo["id"], [candidato_id], "not_me", request.state.user["id"]
        )
        fonte = {
            "plataforma": dados.get("plataforma") or "",
            "arroba": dados.get("perfil_arroba") or "",
        }
        if not fonte["plataforma"]:
            classificacao = tipo_fonte_core.classificar(dados.get("url") or "")
            fonte = {
                "plataforma": classificacao.get("plataforma") or "",
                "arroba": classificacao.get("perfil_arroba") or "",
            }
        db.registrar_perfil_falso(
            alvo["id"],
            candidato_id,
            dados.get("url") or "",
            fonte["plataforma"],
            fonte["arroba"],
        )
        db.registrar_auditoria(
            "perfil_falso",
            actor=request.state.user,
            alvo_tipo="candidato",
            alvo_id=str(candidato_id),
            detalhe=f"criadora {alvo['id']} marcou perfil parecido como cópia",
            ip=seguranca.ip_do_cliente(request),
        )
        mensagem = "Anotado. A equipe vai tratar este perfil como uma cópia."
        if quer_json:
            return JSONResponse(
                {
                    "ok": True,
                    "acao": "copia",
                    "mensagem": mensagem,
                    "ids": [int(candidato_id)],
                }
            )
        return _voltar_para_revisao(alvo["id"], mensagem)
    if acao == "sem_relacao":
        db.atualizar_status_candidato(candidato_id, alvo["id"], "not_me")
        mensagem = "Tudo bem, tiramos este perfil da sua lista."
        if quer_json:
            return JSONResponse(
                {
                    "ok": True,
                    "acao": "sem_relacao",
                    "mensagem": mensagem,
                    "ids": [int(candidato_id)],
                    "anteriores": {str(candidato_id): dados.get("status") or "pending"},
                }
            )
        return _voltar_para_revisao(alvo["id"], mensagem)
    raise HTTPException(status_code=400, detail="Ação inválida.")


@app.post("/revisao/pagina-minha", dependencies=_csrf())
def cadastrar_pagina_minha(
    request: Request,
    url: str = Form(...),
    modo: str = Form(""),
    candidato_id: int = Form(0),
    target_user_id: int = Form(0),
):
    """Cadastra uma pagina/perfil que a criadora reconheceu como dela (#34)."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    quer_json = "application/json" in request.headers.get("accept", "")
    try:
        resultado = pagina_minha_core.cadastrar(
            alvo["id"],
            url,
            modo=modo,
            candidato_id=candidato_id or None,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except ValueError as falha:
        if quer_json:
            return JSONResponse({"ok": False, "erro": str(falha)}, status_code=400)
        return _voltar_para_revisao(alvo["id"], str(falha))
    paginas_criadas = (
        [{"pagina": resultado["url"], "url": resultado["url"]}]
        if resultado.get("criado_pagina")
        else []
    )
    if quer_json:
        return JSONResponse(
            {
                "ok": True,
                **resultado,
                "paginas_criadas": paginas_criadas,
            }
        )
    return _voltar_para_revisao(
        alvo["id"],
        resultado["mensagem"],
        pagina_url=resultado["url"],
        pagina_ids=",".join(str(item) for item in resultado["ids"]),
    )


@app.post("/revisao/pagina-minha/desfazer", dependencies=_csrf())
def desfazer_pagina_minha(
    request: Request,
    url: str = Form(""),
    ids: str = Form(""),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    revertidos = 0
    for candidato_id in _ids_do_formulario(ids):
        if db.atualizar_status_candidato(candidato_id, alvo["id"], "pending") is not False:
            revertidos += 1
    if url:
        db.remover_pagina_oficial(alvo["id"], pontuacao.normalizar_url(url))
    db.registrar_auditoria(
        "pagina_minha_desfeita",
        actor=request.state.user,
        alvo_tipo="criadora",
        alvo_id=str(alvo["id"]),
        detalhe=f"url {url} · {revertidos} item(ns) reaberto(s)",
        ip=seguranca.ip_do_cliente(request),
    )
    return _voltar_para_revisao(
        alvo["id"], f"Desfeito. {revertidos} item(ns) voltaram para a sua lista."
    )


@app.post("/operador/pagina-minha", dependencies=_operador_csrf())
def operador_cadastrar_pagina(
    request: Request,
    criadora_id: int = Form(...),
    url: str = Form(...),
    modo: str = Form(""),
):
    """Operador cadastra pagina/perfil em nome da criadora, com auditoria."""
    alvo = _criadora_do_operador(request, int(criadora_id))
    try:
        resultado = pagina_minha_core.cadastrar(
            alvo["id"],
            url,
            modo=modo,
            ator=request.state.user,
            em_nome_de=alvo["id"],
            ip=seguranca.ip_do_cliente(request),
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/operador?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/operador?mensagem={quote(resultado['mensagem'])}", status_code=303
    )


@app.get("/admin/dominios", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)])
def admin_dominios(
    request: Request,
    busca: str = "",
    tipo: str = "",
    status: str = "",
    foco: str = "",
    ativo: str = "",
    vistos: str = "",
    pagina: str = "1",
    mensagem: str = "",
    erro: str = "",
):
    """Console único de domínios: grid enxuto; cada item abre o cadastro."""
    if status == "observado":
        status = ""
        vistos = "so"
    if vistos not in {"sim", "so"}:
        vistos = ""
    if vistos == "so":
        status = ""
    ignorados = set(db.listar_dominios_ignorados())
    # Tudo o que apareceu nas buscas fica visivel; omitir so tira o dominio
    # das proximas buscas e marca o item na lista.
    todos = [dict(item) for item in db.listar_dominios_suspeitos(None)]
    for item in todos:
        item["omitido"] = item["dominio"] in ignorados
    contagens = {"todos": len(todos)}
    for chave in db.STATUS_DOMINIO:
        contagens[chave] = sum(1 for item in todos if item["status"] == chave)
    itens = dominios_admin.filtrar(
        todos, busca=busca, tipo=tipo, status=status, foco=foco, ativo=ativo
    )
    if vistos == "so":
        itens = [item for item in itens if item["status"] == "observado"]
    itens.sort(
        key=lambda item: (
            -int(item.get("foco") or 0),
            -int(item.get("prioridade") or 0),
            -int(item.get("nota") or 0),
            item["dominio"],
        )
    )
    por_pagina = 24
    total = len(itens)
    total_paginas = max(1, -(-total // por_pagina))
    pagina_atual = min(max(1, _inteiro(pagina, 1)), total_paginas)
    inicio = (pagina_atual - 1) * por_pagina
    focos = db.dominios_foco()
    return templates.TemplateResponse(
        request,
        "admin_dominios.html",
        {
            "dominios": itens[inicio : inicio + por_pagina],
            "total": total,
            "contagens": contagens,
            "pagina": pagina_atual,
            "total_paginas": total_paginas,
            "tipos": db.TIPOS_DOMINIO,
            "status_opcoes": db.STATUS_DOMINIO,
            "filtros": {
                "busca": busca,
                "tipo": tipo,
                "status": status,
                "foco": foco,
                "ativo": ativo,
                "vistos": vistos,
            },
            "mensagem": mensagem,
            "erro": erro,
            "coletor_disponivel": coletor_disponivel(),
            "coletor_config": coletor.configuracao(),
            "coletor_logs": db.listar_coleta_log(15),
            "focos": focos,
            "cota_focos": min(len(focos), consultas_vazamento.MAXIMO_FOCOS),
            "telegram": telegram.situacao(),
            "telegram_canais": db.listar_canais_telegram(),
            "criadoras": db.listar_usuarios_para_busca(),
        },
    )


@app.get(
    "/admin/dominios/{dominio}",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_dominio_detalhe(
    request: Request, dominio: str, mensagem: str = "", erro: str = ""
):
    """Um domínio por vez, com todos os dados e o formulário de edição."""
    registro = db.obter_dominio_suspeito(dominio)
    if registro is None:
        raise HTTPException(status_code=404, detail="Domínio não encontrado.")
    item = dict(registro)
    item["omitido"] = db.dominio_ignorado(item["dominio"])
    item["contadores"] = dominios_admin.contadores(item["dominio"])
    return templates.TemplateResponse(
        request,
        "admin_dominio.html",
        {
            "dominio": item,
            "tipos": db.TIPOS_DOMINIO,
            "status_opcoes": db.STATUS_DOMINIO,
            "mensagem": mensagem,
            "erro": erro,
        },
    )


def coletor_disponivel() -> bool:
    return coletor.disponivel()


@app.post("/admin/coletor", dependencies=_admin_csrf())
def admin_coletor_salvar(
    request: Request,
    ativo: str = Form("nao"),
    backend: str = Form("auto"),
    dominios_nunca: str = Form(""),
    max_por_execucao: str = Form("50"),
    intervalo: str = Form("5"),
):
    """Liga/desliga e limita o coletor seguro (card K0)."""
    try:
        coletor.salvar_configuracao(
            ativo_ligado=ativo.strip().lower() in {"sim", "1", "on", "true"},
            backend=backend,
            dominios_nunca_texto=dominios_nunca,
            max_por_execucao=int(max_por_execucao or 50),
            intervalo=int(intervalo or 0),
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except (ValueError, TypeError) as falha:
        return RedirectResponse(
            f"/admin/dominios?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote('Coletor atualizado.')}", status_code=303
    )


@app.post("/admin/dominios/importar", dependencies=_admin_csrf())
def admin_dominios_importar(request: Request, lista: str = Form("")):
    relatorio = dominios_admin.importar(
        lista, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
    )
    mensagem = (
        f"{len(relatorio['criados'])} criado(s), "
        f"{len(relatorio['mantidos'])} mantido(s), "
        f"{len(relatorio['invalidos'])} inválido(s)."
    )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote(mensagem)}", status_code=303
    )


@app.post("/admin/dominios/lote", dependencies=_admin_csrf())
def admin_dominios_lote(
    request: Request, dominios: list[str] = Form([]), acao: str = Form("")
):
    mapa = {
        "foco_sim": {"foco": 1},
        "foco_nao": {"foco": 0},
        "aprovar": {"status": "aprovado"},
        "rejeitar": {"status": "rejeitado"},
        "uso_misto_sim": {"uso_misto": 1},
        "uso_misto_nao": {"uso_misto": 0},
    }
    if acao == "ignorar":
        total = dominios_admin.ignorar_lote(
            dominios,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
        return RedirectResponse(
            f"/admin/dominios?mensagem={quote(f'{total} domínio(s) omitido(s) das próximas buscas.')}",
            status_code=303,
        )
    if acao == "nao_ignorar":
        total = dominios_admin.desomitir_lote(
            dominios,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
        return RedirectResponse(
            f"/admin/dominios?mensagem={quote(f'{total} domínio(s) voltaram a aparecer nas buscas.')}",
            status_code=303,
        )
    campos = mapa.get(acao)
    if campos is None:
        raise HTTPException(status_code=400, detail="Ação em lote inválida.")
    total = dominios_admin.alterar_lote(
        dominios, campos, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
    )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote(f'{total} domínio(s) atualizado(s).')}",
        status_code=303,
    )


@app.post("/admin/dominios/{dominio}/verificar", dependencies=_admin_csrf())
def admin_dominio_verificar(request: Request, dominio: str):
    try:
        resultado = dominios_admin.verificar(
            dominio, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/dominios?erro={quote(str(falha))}", status_code=303
        )
    if resultado.get("estado") != "ok":
        return RedirectResponse(
            f"/admin/dominios?erro={quote(resultado.get('motivo') or 'Coletor indisponível.')}",
            status_code=303,
        )
    destino = resultado.get("redireciona_para") or ""
    mensagem = "Domínio verificado."
    if destino:
        mensagem = f"Domínio verificado. Redireciona para {destino}."
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote(mensagem)}", status_code=303
    )


@app.post("/admin/dominios/{dominio}/ignorar", dependencies=_admin_csrf())
def admin_dominio_ignorar(request: Request, dominio: str):
    try:
        dominios_admin.ignorar(
            dominio, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/dominios?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote('Domínio omitido das próximas buscas. Ele continua na lista.')}",
        status_code=303,
    )


@app.post("/admin/dominios/{dominio}/mostrar", dependencies=_admin_csrf())
def admin_dominio_mostrar(request: Request, dominio: str):
    try:
        dominios_admin.desomitir(
            dominio, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/dominios?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote('Domínio voltou a aparecer nas buscas.')}",
        status_code=303,
    )


@app.post("/admin/dominios/{dominio}", dependencies=_admin_csrf())
def admin_dominio_alterar(
    request: Request,
    dominio: str,
    tipo: str = Form(""),
    status: str = Form(""),
    foco: str = Form(""),
    uso_misto: str = Form(""),
    prioridade: str = Form(""),
    observacao: str = Form(""),
    ativo: str = Form(""),
):
    campos = {}
    if tipo:
        campos["tipo"] = tipo
    if status:
        campos["status"] = status
    if foco in {"sim", "nao"}:
        campos["foco"] = 1 if foco == "sim" else 0
    if uso_misto in {"sim", "nao"}:
        campos["uso_misto"] = 1 if uso_misto == "sim" else 0
    if prioridade.strip():
        campos["prioridade"] = prioridade
    if observacao.strip():
        campos["observacao"] = observacao
    if ativo:
        campos["ativo"] = ativo
    try:
        dominios_admin.alterar(
            dominio, campos, ator=request.state.user, ip=seguranca.ip_do_cliente(request)
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/dominios?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/admin/dominios?mensagem={quote('Domínio atualizado.')}", status_code=303
    )


@app.get(
    "/admin/links-persistentes",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_operador)],
)
def admin_links_persistentes(
    request: Request, status: str = "ativo", mensagem: str = "", erro: str = ""
):
    """Links que nao caem: nivel de atividade e pedidos de link (K3)."""
    if status not in {"ativo", "encerrado", "todos"}:
        status = "ativo"
    itens = db.listar_links_persistentes(None if status == "todos" else status)
    return templates.TemplateResponse(
        request,
        "links_persistentes.html",
        {
            "links": itens,
            "status_atual": status,
            "mensagem": mensagem,
            "erro": erro,
            "niveis": atividade_core.NIVEIS,
            "coletor_disponivel": coletor_disponivel(),
            "limite_crescimento": atividade_core.limite_crescimento(),
        },
    )


@app.post("/admin/links-persistentes/{candidato_id}", dependencies=_operador_csrf())
def admin_link_persistente_acao(
    request: Request, candidato_id: int, acao: str = Form("")
):
    candidato = db.obter_candidato_por_id(candidato_id)
    if candidato is None:
        raise HTTPException(status_code=404, detail="Candidato não encontrado.")
    dados = dict(candidato)
    if acao == "marcar":
        db.marcar_link_persistente(
            candidato_id,
            dados.get("user_id"),
            url=dados.get("url") or "",
            dominio=dados.get("dominio") or "",
            titulo=dados.get("title") or "",
            motivo="marcado pelo operador",
        )
    elif acao == "desmarcar":
        db.atualizar_link_persistente(candidato_id, {"status": "encerrado"})
    else:
        raise HTTPException(status_code=400, detail="Ação inválida.")
    db.registrar_auditoria(
        "link_persistente",
        actor=request.state.user,
        alvo_tipo="candidato",
        alvo_id=str(candidato_id),
        detalhe=acao,
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/admin/links-persistentes?mensagem={quote('Link atualizado.')}",
        status_code=303,
    )


@app.get("/analise", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)])
def analise_dados(request: Request):
    por_usuario = {}
    for candidato in db.listar_todos_candidatos():
        por_usuario.setdefault(candidato["user_id"], []).append(candidato)
    vazados = db.contar_sites_vazados_por_usuario()
    relatorios = []
    for usuario in db.listar_usuarios_para_busca():
        lista = por_usuario.get(usuario["id"], [])
        if not lista and not vazados.get(usuario["id"]):
            continue
        referencias = _referencias_do_usuario(usuario)
        relatorio = analise.analisar_usuario(
            lista,
            referencias,
            sum(1 for h in db.listar_hashes_oficiais(usuario["id"]) if h["phash"]),
        )
        relatorios.append(
            {
                "usuario": usuario,
                "vazados_registrados": vazados.get(usuario["id"], 0),
                **relatorio,
            }
        )
    return templates.TemplateResponse(
        request,
        "analise.html",
        {
            "relatorios": relatorios,
            "status_nomes": STATUS_VALIDA,
            "pontuacao_atencao": imagens.pontuacao(imagens.LIMITE_PROVAVEL),
            "pontuacao_possivel": imagens.pontuacao(imagens.LIMITE_POSSIVEL),
        },
    )


@app.get(
    "/dominios",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def dominios_suspeitos_pagina(request: Request):
    """Só existe um conceito de domínio: esta rota leva ao console único."""
    consulta = request.url.query
    destino = "/admin/dominios" + (f"?{consulta}" if consulta else "")
    return RedirectResponse(destino, status_code=303)


@app.post("/dominios/{dominio}/status", dependencies=_admin_csrf())
def atualizar_dominio_suspeito(
    request: Request,
    dominio: str,
    acao: str = Form(...),
    tipo: str = Form(""),
):
    if acao not in {"aprovar", "rejeitar"}:
        raise HTTPException(status_code=400, detail="Ação inválida.")
    if acao == "aprovar":
        # Aprovar exige o tipo escolhido pelo revisor; sem isso nada e gravado.
        if tipo not in dominios_core.TIPOS:
            raise HTTPException(status_code=400, detail="Tipo de domínio inválido.")
        atualizado = db.atualizar_status_dominio(
            dominio, "aprovado", tipo=tipo
        )
        texto = "Domínio aprovado."
    else:
        atualizado = db.atualizar_status_dominio(dominio, "rejeitado")
        texto = "Domínio rejeitado."
    if not atualizado:
        raise HTTPException(status_code=404, detail="Domínio não encontrado.")
    db.registrar_auditoria(
        "dominio_status",
        actor=request.state.user,
        alvo_tipo="dominio",
        alvo_id=dominio,
        detalhe=f"{acao} · tipo {tipo or '-'}",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/admin/dominios/{quote(dominio)}?mensagem={quote(texto)}", status_code=303
    )


@app.get("/candidatos-imagem")
def candidatos_imagem_legado():
    return RedirectResponse("/valida", status_code=307)


@app.get(
    "/execucoes",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def execucoes_de_busca(request: Request):
    """Historico por consulta: qual modelo trouxe o que em cada execucao."""
    return templates.TemplateResponse(
        request,
        "execucoes.html",
        {
            "execucoes": db.listar_execucoes(),
            "rendimento": db.rendimento_por_modelo(),
            "limiar": pontuacao.limiar_revisao(),
        },
    )


@app.get("/buscar-web")
def buscar_web_legado():
    return RedirectResponse("/busca-web", status_code=307)


@app.get(
    "/buscar-google",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def buscar_google_formulario():
    return RedirectResponse("/busca-web", status_code=307)


@app.post("/buscar-web", response_class=HTMLResponse, dependencies=_admin_csrf())
@app.post("/buscar-google", response_class=HTMLResponse, dependencies=_admin_csrf())
async def buscar_google_na_web(
    request: Request,
    conteudo_id: int = Form(...),
    consentimento: str = Form(""),
    provedor: str = Form("google_vision"),
    target_user_id: int = Form(0),
):
    if not isinstance(provedor, str):
        provedor = "google_vision"
    alvo = _usuario_alvo_busca(request, target_user_id)
    target_user_id = alvo["id"]
    contexto = {
        "target_user_id": target_user_id,
        "erro": "",
        "paginas": [],
        "imagens": [],
        "pesquisa_realizada": False,
        "conteudo_selecionado": conteudo_id,
        "provedor_imagem_selecionado": provedor,
    }
    if provedor != "google_vision":
        contexto["erro"] = "Este provedor ainda não está integrado nesta busca."
        return _contexto_google(request, **contexto)
    if consentimento != "on":
        contexto["erro"] = (
            "Confirme o envio da imagem ao Google Cloud Vision para iniciar a busca."
        )
        return _contexto_google(request, **contexto)

    conteudo = db.obter_conteudo(conteudo_id)
    if conteudo is None or conteudo["id"] not in {
        c["id"] for c in db.listar_conteudos(target_user_id)
    }:
        contexto["erro"] = "Conteúdo não encontrado no catálogo desta criadora."
        return _contexto_google(request, **contexto)

    nome_arquivo = conteudo["arquivo"]
    if Path(nome_arquivo).name != nome_arquivo:
        contexto["erro"] = "O caminho da imagem cadastrada é inválido."
        return _contexto_google(request, **contexto)
    caminho_arquivo = PASTA_OFICIAIS / nome_arquivo

    try:
        if caminho_arquivo.stat().st_size > TAMANHO_MAXIMO:
            raise ValueError("A imagem cadastrada é maior que 20 MB.")
        dados = caminho_arquivo.read_bytes()
        imagens.calcular_phash(dados)
    except OSError:
        logger.exception("Não foi possível ler a imagem do conteúdo %s", conteudo_id)
        contexto["erro"] = "Não foi possível ler a imagem selecionada no catálogo."
        return _contexto_google(request, **contexto)
    except ValueError as erro:
        contexto["erro"] = str(erro)
        return _contexto_google(request, **contexto)

    try:
        contexto["paginas"], contexto["imagens"] = await run_in_threadpool(
            busca_web.buscar_na_web, dados
        )
    except GoogleAuthError:
        logger.exception("Credenciais do Google Cloud Vision indisponíveis ou inválidas")
        contexto["erro"] = (
            "A busca não está configurada. O servidor precisa de credenciais "
            "do Google Cloud com acesso ao Vision API."
        )
    except GoogleAPIError:
        logger.exception("Falha na consulta ao Google Cloud Vision")
        contexto["erro"] = (
            "O Google Cloud Vision não concluiu a busca. Confira a API, as "
            "permissões e o faturamento do projeto."
        )
    except busca_web.ErroBuscaWeb:
        logger.exception("O Google Cloud Vision retornou um erro na busca")
        contexto["erro"] = "O Google Cloud Vision retornou um erro ao buscar a imagem."
    else:
        contexto["pesquisa_realizada"] = True

    if contexto["pesquisa_realizada"]:
        resultados = [
            {
                "link": pagina["url"],
                "titulo": pagina["titulo"],
                "miniatura": pagina["miniatura"],
            }
            for pagina in contexto["paginas"]
        ] + [
            {"link": imagem["url"], "titulo": imagem["tipo"], "miniatura": imagem["url"]}
            for imagem in contexto["imagens"]
        ]
        contexto["resumo_busca"] = await run_in_threadpool(
            _enviar_para_valida, alvo, resultados, "google_vision"
        )
    contexto["paginas"] = contexto["imagens"] = []
    return _contexto_google(request, **contexto)


def _enviar_para_valida(alvo, resultados, engine):
    """Filtra os resultados da API e envia os candidatos à página Valida.

    Omite páginas oficiais (ou filhas delas), as já marcadas como "não sou eu"
    e repetições. Só o hash da miniatura é guardado; a imagem é descartada.
    """
    user_id = alvo["id"]
    paginas_oficiais = [
        {"user_id": user_id, "url": pagina["url"]}
        for pagina in db.listar_paginas_oficiais(user_id)
    ]
    existentes = {c["url"]: c["status"] for c in db.listar_candidatos(user_id)}
    hashes_oficiais = {h["url"] for h in db.listar_hashes_oficiais(user_id)}
    posts_oficiais = {
        sites_oficiais.shortcode_instagram(u) for u in hashes_oficiais
    } - {""}
    resumo = {
        "total": len(resultados),
        "novos": 0,
        "oficiais": 0,
        "nao_sou_eu": 0,
        "repetidos": 0,
        "sem_hash": 0,
    }
    vistos = set()
    novos = []
    oficiais_proprios = []
    for resultado in resultados:
        url = sites_oficiais.url_pagina_da_busca(
            resultado.get("link") or resultado.get("url") or ""
        )
        if not url:
            continue
        if url in vistos:
            resumo["repetidos"] += 1
            continue
        vistos.add(url)
        dono = sites_oficiais.proprietario_pagina_oficial(
            url, paginas_oficiais, user_id
        )
        if dono != "nao_oficial":
            resumo["oficiais"] += 1
            if dono == "proprio" and url not in hashes_oficiais:
                oficiais_proprios.append((url, resultado))
            continue
        if sites_oficiais.shortcode_instagram(url) in posts_oficiais:
            resumo["oficiais"] += 1
            continue
        status = existentes.get(url)
        if status == "not_me":
            resumo["nao_sou_eu"] += 1
        elif status is not None:
            resumo["repetidos"] += 1
        else:
            novos.append((url, resultado))

    if comparacao_imagem_ativa():
        hashes = candidatos_core.calcular_hashes(
            [r["miniatura"] for _, r in novos + oficiais_proprios if r.get("miniatura")]
        )
    else:
        # Comparacao desligada: nenhuma midia e baixada nem processada.
        hashes = {}
        resumo["sem_hash"] = 0
    for url, resultado in oficiais_proprios:
        phash = hashes.get(resultado.get("miniatura"), "")
        if phash:
            db.adicionar_hash_oficial(user_id, url, phash)
    for url, resultado in novos:
        phash = hashes.get(resultado.get("miniatura"), "")
        if not phash:
            resumo["sem_hash"] += 1
        db.adicionar_candidato(
            user_id,
            url,
            (resultado.get("titulo") or "Resultado")[:500],
            (resultado.get("origem") or "")[:200],
            (resultado.get("resumo") or "")[:4000],
            resultado.get("miniatura") or "",
            engine,
            phash,
        )
        resumo["novos"] += 1
    return resumo


SERPAPI_ENGINES = {"google"}
SERPAPI_ENGINE_NAMES = {"google": "Google Search API"}


def _formatar_status_vazamento(status):
    if not status:
        return None
    formatado = dict(status)
    for chave in ("iniciado", "fim"):
        if isinstance(status.get(chave), (int, float)):
            formatado[chave] = datas.formatar(status[chave])
    limite = status.get("tempo_maximo") or TEMPO_MAXIMO_BUSCA_VAZAMENTO
    if (
        status.get("estado") == "rodando"
        and time.time() - status.get("iniciado", 0) > limite
    ):
        formatado["estado"] = "erro"
        formatado["erro"] = "A busca não terminou (o servidor pode ter reiniciado)."
    return formatado


def _config_vazamentos():
    """Termos e sites da estratégia padrão (compatibilidade da busca manual)."""
    config = db.resolver_estrategia_busca()["config"]
    return list(config["termos"]), list(config["sites"])


def _arroba_para_busca(alvo) -> str:
    """@ que a busca usa: o do perfil de busca ou o que ja existe na conta.

    O passo 1 guarda o @ no perfil monitorado. Quando ele ainda nao foi
    copiado para o perfil de busca, a busca usa o que existe em vez de
    recusar a criadora por falta de arroba.
    """
    propria = (dict(alvo).get("public_handle") or "").strip().lstrip("@")
    if propria:
        return propria
    do_instagram = perfis_core.arroba_instagram(alvo["id"])
    if do_instagram:
        return do_instagram
    arrobas = _arrobas_para_busca(alvo)
    return arrobas[0] if arrobas else ""


def _perfil_pronto_para_busca(alvo) -> bool:
    """Nome publico e algum @ conhecido: e o que a busca manual exige."""
    nome = (dict(alvo).get("public_name") or "").strip()
    return bool(nome and _arroba_para_busca(alvo))


def _termos_busca(usuario):
    return f"{usuario['public_name']} @{_arroba_para_busca(usuario)}"


def _usuarios_para_busca():
    """Contas da lista do admin, com o @ que a busca vai usar de fato."""
    alvos = []
    for usuario in db.listar_usuarios_para_busca():
        dados = dict(usuario)
        dados["arroba_busca"] = _arroba_para_busca(dados)
        dados["perfil_completo"] = _perfil_pronto_para_busca(dados)
        alvos.append(dados)
    return alvos


def _contexto_busca_web(request: Request, target_user_id: int = 0, **valores):
    alvo = _usuario_alvo_busca(request, target_user_id)
    target_user_id = alvo["id"]
    fotos = db.listar_fotos_busca(target_user_id)
    try:
        buscas_hoje = db.contar_execucoes_desde(
            target_user_id, datas.inicio_do_dia().isoformat()
        )
    except Exception:
        logger.warning("Não foi possível contar as buscas de hoje", exc_info=True)
        buscas_hoje = 0
    limite_dia = db.limite_buscas_por_dia(target_user_id)
    contexto = {
        "erro": "",
        "mensagem": "",
        "api_ativa": "",
        "resultados": [],
        "query": "",
        "api_key_configurada": busca_provedores.configurado("serpapi"),
        "tinyfish_configurada": busca_provedores.configurado("tinyfish"),
        "comparacao_imagem_ativa": comparacao_imagem_ativa(),
        "nota_minima": pontuacao.limiar_revisao(),
        "arrobas_descobertos": db.listar_arrobas_descobertos(target_user_id),
        "pesquisa_realizada": False,
        "nomes_apis": {**SERPAPI_ENGINE_NAMES, **INSTAGRAM_ENGINE_NAMES},
        "fonte": "serpapi",
        "paginas": [],
        "imagens": [],
        "conteudos": db.listar_conteudos(target_user_id),
        "resumo_busca": None,
        "conteudo_selecionado": None,
        "username": "",
        "keyword": "",
        "perfil": {},
        "posts": [],
        "target_user": alvo,
        "target_user_id": target_user_id,
        "target_users": (
            _usuarios_para_busca()
            if request.state.user["role"] == "admin"
            else []
        ),
        "perfil_busca_completo": _perfil_pronto_para_busca(alvo),
        "fotos": fotos,
        "sites_vazados": db.listar_sites_vazados(target_user_id),
        "paginas_oficiais": db.listar_paginas_oficiais(target_user_id),
        "perfis_monitorados": db.listar_perfis_monitorados(target_user_id),
        "vazamento_status": _formatar_status_vazamento(
            _status_vazamento(target_user_id)
        ),
        "buscas_hoje": buscas_hoje,
        "buscas_limite_dia": limite_dia,
        "buscas_restantes_hoje": max(0, limite_dia - buscas_hoje),
        "query_perfil": (
            _termos_busca(alvo) if _perfil_pronto_para_busca(alvo) else ""
        ),
    }
    contexto.update(valores)
    _persistir_ou_restaurar_busca(request, contexto, valores)
    return templates.TemplateResponse(request, "busca_web.html", contexto)


CHAVES_SNAPSHOT_BUSCA = (
    "fonte", "api_ativa", "pesquisa_realizada", "resultados", "query",
    "paginas", "imagens", "perfil", "posts", "username",
    "keyword", "conteudo_selecionado", "resumo_busca",
)
# Chamadas que só mudam avisos não devem apagar a última busca.
CHAVES_SEM_BUSCA = {"erro", "mensagem"}


def _persistir_ou_restaurar_busca(request: Request, contexto: dict, valores: dict):
    usuario_id = request.state.user["id"]
    alvo_id = contexto["target_user_id"]

    if valores.get("pesquisa_realizada"):
        dados = {chave: contexto[chave] for chave in CHAVES_SNAPSHOT_BUSCA}
        dados["target_user_id"] = alvo_id
        db.salvar_snapshot_busca(usuario_id, "busca", dados)
        return
    if set(valores) - CHAVES_SEM_BUSCA:
        return

    ultima = db.obter_snapshot_busca(usuario_id, "busca")
    if not ultima or ultima["dados"].get("target_user_id") != alvo_id:
        return
    dados = ultima["dados"]
    for chave in CHAVES_SNAPSHOT_BUSCA:
        if chave in dados:
            contexto[chave] = dados[chave]
    contexto["busca_restaurada_em"] = ultima["updated_at"]


def _contexto_serpapi(request: Request, target_user_id: int = 0, **valores):
    return _contexto_busca_web(request, target_user_id, **valores)


def _contexto_google(request: Request, **valores):
    return _contexto_busca_web(
        request, valores.pop("target_user_id", 0), fonte="google", **valores
    )


@app.get(
    "/buscar-serpapi",
    response_class=HTMLResponse,
)
def buscar_serpapi_formulario():
    return RedirectResponse("/busca-web", status_code=307)


@app.get(
    "/busca-web",
    response_class=HTMLResponse,
)
def pagina_busca_na_web(
    request: Request,
    target_user_id: int = 0,
    mensagem: str = "",
    erro: str = "",
):
    # A criadora não escolhe provedor nem vê cotas: a busca é invisível para ela.
    if request.state.user["role"] == "cliente":
        return RedirectResponse("/revisao", status_code=303)
    return _contexto_serpapi(
        request,
        target_user_id=target_user_id,
        mensagem=mensagem,
        erro=erro,
    )


LIMITES_REGISTROS_TINYFISH = 50


def _cache_limites(usuario_id, tipo):
    return db.obter_snapshot_busca(usuario_id, f"limite_{tipo}")


def _serpapi_limites(usuario_id, atualizar: bool):
    cache = _cache_limites(usuario_id, "serpapi")
    if cache and not atualizar:
        return cache["dados"], cache["updated_at"], ""
    try:
        dados = serpapi.obter_status_conta()
    except serpapi.SerpApiNaoConfigurada as erro:
        return None, None, str(erro)
    except serpapi.ErroSerpApi:
        logger.exception("Falha ao consultar o uso da conta SerpApi")
        if cache:
            return (
                cache["dados"],
                cache["updated_at"],
                "Não foi possível atualizar o saldo SerpApi agora; "
                "mostrando o último valor consultado.",
            )
        return None, None, (
            "Não foi possível consultar a conta SerpApi. "
            "Confira se a chave está correta e tente novamente."
        )
    db.salvar_snapshot_busca(usuario_id, "limite_serpapi", dados)
    return dados, datetime.now(timezone.utc).isoformat(), ""


def _tinyfish_limites(usuario_id, atualizar: bool):
    cache = _cache_limites(usuario_id, "tinyfish")
    if cache and not atualizar:
        return cache["dados"], cache["updated_at"], ""
    inicio = datas.inicio_do_dia().isoformat()
    try:
        dados = tinyfish.obter_uso(
            limite=LIMITES_REGISTROS_TINYFISH, desde=inicio
        )
    except tinyfish.TinyFishNaoConfigurada as erro:
        return None, None, str(erro)
    except tinyfish.ErroTinyFish as erro:
        logger.exception("Falha ao consultar o uso do TinyFish")
        if cache:
            return (
                cache["dados"],
                cache["updated_at"],
                "Não foi possível atualizar o uso do TinyFish agora; "
                "mostrando o último valor consultado.",
            )
        return None, None, f"Não foi possível consultar o uso do TinyFish: {erro}"
    db.salvar_snapshot_busca(usuario_id, "limite_tinyfish", dados)
    return dados, datetime.now(timezone.utc).isoformat(), ""


def _contexto_limites(
    request: Request, atualizar: bool = False, mensagem: str = "", erro: str = ""
):
    usuario_id = request.state.user["id"]
    serpapi_configurada = busca_provedores.configurado("serpapi")
    tinyfish_configurada = busca_provedores.configurado("tinyfish")

    serpapi_dados, serpapi_em, serpapi_erro = None, None, ""
    if serpapi_configurada:
        serpapi_dados, serpapi_em, serpapi_erro = _serpapi_limites(
            usuario_id, atualizar
        )

    tinyfish_dados, tinyfish_em, tinyfish_erro = None, None, ""
    if tinyfish_configurada:
        tinyfish_dados, tinyfish_em, tinyfish_erro = _tinyfish_limites(
            usuario_id, atualizar
        )

    try:
        consumo_hoje = db.consumo_api_hoje()
    except Exception:
        logger.warning("Não foi possível ler o consumo de hoje", exc_info=True)
        consumo_hoje = {"serpapi": 0, "tinyfish_search": 0, "tinyfish_fetch": 0}
    # O contador do dia fica no PostgreSQL e vale para todos os processos e
    # deploys; `consumo_api` guarda o consumo por etapa. A tela mostra o maior
    # entre os dois.
    uso_dia_app = max(
        limite_taxa.uso_do_dia(), int(consumo_hoje.get("tinyfish_search", 0))
    )
    uso_dia_fetch_app = max(
        limite_taxa.uso_do_dia_fetch(), int(consumo_hoje.get("tinyfish_fetch", 0))
    )
    return templates.TemplateResponse(
        request,
        "limites.html",
        {
            "titulo": "Limites",
            "mensagem": mensagem,
            "erro": erro,
            "serpapi_configurada": serpapi_configurada,
            "serpapi": serpapi_dados,
            "serpapi_consultado_em": serpapi_em,
            "serpapi_erro": serpapi_erro,
            "tinyfish_configurada": tinyfish_configurada,
            "tinyfish": tinyfish_dados,
            "tinyfish_consultado_em": tinyfish_em,
            "tinyfish_erro": tinyfish_erro,
            "limitador": limite_taxa.estatisticas(),
            "limite_minuto": limite_taxa.limite_por_minuto(),
            "limite_dia": limite_taxa.limite_por_dia(),
            "tinyfish_paginas": tinyfish.paginas_por_consulta(),
            "tinyfish_por_pagina": tinyfish.RESULTADOS_POR_PAGINA,
            "limitador_fetch": limite_taxa.estatisticas_fetch(),
            "limite_fetch_minuto": limite_taxa.limite_fetch_por_minuto(),
            "limite_fetch_dia": limite_taxa.limite_fetch_por_dia(),
            # O numero que vale e o que o proprio app conta: e ele que barra a
            # busca quando chega no teto. O total da API e outra conta e pode
            # estar velho.
            "uso_dia_app": uso_dia_app,
            "uso_dia_fetch_app": uso_dia_fetch_app,
            "consumo_hoje": consumo_hoje,
        },
    )


@app.get(
    "/limites",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def limites(request: Request):
    return _contexto_limites(request)


@app.post(
    "/limites/atualizar",
    response_class=HTMLResponse,
    dependencies=_admin_csrf(),
)
def atualizar_limites(request: Request):
    return _contexto_limites(
        request, atualizar=True, mensagem="Limites atualizados agora."
    )


@app.post("/buscar-serpapi", response_class=HTMLResponse, dependencies=_csrf())
async def buscar_serpapi(
    request: Request,
    api: str = Form("google"),
    consentimento: str = Form(""),
    target_user_id: int = Form(0),
    provedor: str = Form("serpapi"),
):
    if not isinstance(provedor, str):
        provedor = "serpapi"
    alvo = _usuario_alvo_busca(request, target_user_id)
    target_user_id = alvo["id"]
    query = _termos_busca(alvo) if _perfil_pronto_para_busca(alvo) else ""
    contexto = {
        "api_ativa": api,
        "provedor_selecionado": provedor,
        "query": query,
    }
    if api not in SERPAPI_ENGINES:
        return _contexto_serpapi(
            request, target_user_id, erro="API selecionada inválida.", **contexto
        )
    if provedor != "serpapi":
        provedor_info = provedores_busca.obter_provedor(provedor)
        nome_provedor = provedor_info["nome"] if provedor_info else "desconhecido"
        return _contexto_serpapi(
            request,
            target_user_id,
            erro=(
                f"O provedor {nome_provedor} ainda não está integrado nesta busca."
            ),
            **contexto,
        )
    if consentimento != "on":
        return _contexto_serpapi(
            request,
            target_user_id,
            erro="Confirme o envio da consulta à SerpApi.",
            **contexto,
        )
    if not query:
        return _contexto_serpapi(
            request,
            target_user_id,
            erro="Complete seu nome público e arroba no perfil de busca.",
            **contexto,
        )
    try:
        dados = await run_in_threadpool(
            serpapi.pesquisar, api, q=query, gl="br", hl="pt", safe="off"
        )
    except serpapi.SerpApiNaoConfigurada as erro:
        return _contexto_serpapi(
            request, target_user_id, erro=str(erro), **contexto
        )
    except serpapi.ErroSerpApi as erro:
        logger.exception("Falha na consulta SerpApi (%s)", api)
        return _contexto_serpapi(
            request, target_user_id, erro=str(erro), **contexto
        )

    resultados = serpapi.normalizar_resultados(dados, api)
    resumo_busca = await run_in_threadpool(
        _enviar_para_valida, alvo, resultados, api
    )
    return _contexto_serpapi(
        request,
        target_user_id,
        pesquisa_realizada=True,
        resumo_busca=resumo_busca,
        query=query,
        api_ativa=api,
    )


TEMPO_MAXIMO_BUSCA_VAZAMENTO = 900


def _tempo_maximo_da_busca(provedor: str, total_consultas: int) -> int:
    """Teto de tempo do status, contando as paginas do TinyFish."""
    paginas = 1
    if provedor in ("tinyfish", estrategias_busca.PROVEDOR_PARALELO):
        paginas = max(1, tinyfish.paginas_por_consulta())
    try:
        por_minuto = max(1, limite_taxa.limite_por_minuto())
    except Exception:
        por_minuto = 30
    espera = int(max(1, total_consultas) * paginas * 60 / por_minuto)
    return max(TEMPO_MAXIMO_BUSCA_VAZAMENTO, espera + TEMPO_MAXIMO_BUSCA_VAZAMENTO)


def _chave_status_vazamento(user_id):
    return f"vazamento_status_{user_id}"


def _status_vazamento(user_id):
    try:
        dados = json.loads(db.obter_configuracao(_chave_status_vazamento(user_id), "{}"))
    except ValueError:
        return {}
    return dados if isinstance(dados, dict) else {}


def _salvar_status_vazamento(user_id, dados):
    if not db.salvar_status_busca_usuario(
        user_id, _chave_status_vazamento(user_id), json.dumps(dados)
    ):
        logger.info("Status de busca descartado: usuário %s foi excluído", user_id)


def _progresso_do_status(user_id, base):
    """Callback do fluxo de busca: grava a etapa em `vazamento_status`."""

    def registrar(etapa, concluidas, total, resultados):
        _salvar_status_vazamento(
            user_id,
            {
                **base,
                "estado": "rodando",
                "etapa": etapa,
                "concluidas": concluidas,
                "total": total,
                "resultados": resultados,
            },
        )

    return registrar


@app.get("/buscar-vazamentos")
def buscar_vazamentos_formulario(target_user_id: int = 0):
    """Atualizar a página depois do POST volta para a página de busca."""
    return RedirectResponse(
        "/busca-web?" + urlencode({"target_user_id": target_user_id}),
        status_code=303,
    )


@app.post(
    "/buscar-vazamentos",
    response_class=HTMLResponse,
    dependencies=_csrf(),
)
async def buscar_vazamentos(
    request: Request,
    tarefas: BackgroundTasks,
    target_user_id: int = Form(0),
):
    """A única busca do site: onboarding, página web e agendador no mesmo caminho.

    O provedor, o período, os termos e os sites não vêm da tela: são os mesmos
    que o onboarding usa, escolhidos pelo servidor. A resposta é um
    redirecionamento (POST/Redirect/GET): atualizar a página não reenvia o
    formulário e não começa outra busca; só mostra o progresso já salvo.
    """
    alvo = _usuario_alvo_busca(request, target_user_id)
    target_user_id = alvo["id"]

    def voltar(**parametros):
        return RedirectResponse(
            "/busca-web?"
            + urlencode({"target_user_id": target_user_id, **parametros}),
            status_code=303,
        )

    if not _perfil_pronto_para_busca(alvo):
        return voltar(
            erro="Complete o nome público e a arroba no perfil de busca."
        )
    ok, mensagem = _iniciar_busca_de_vazamentos(alvo, tarefas)
    if not ok:
        return voltar(erro=mensagem)
    return voltar(mensagem=mensagem)


@app.get("/busca-vazamentos/status")
def status_busca_vazamentos(request: Request, target_user_id: int = 0):
    """Progresso da busca em andamento, consultado pela página de busca."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    bruto = _status_vazamento(alvo["id"])
    status = _formatar_status_vazamento(bruto) or {}
    return JSONResponse(
        {
            "estado": status.get("estado", ""),
            "etapa": status.get("etapa", ""),
            "concluidas": status.get("concluidas") or 0,
            "total": status.get("total") or len(status.get("consultas") or []),
            "resultados": status.get("resultados") or 0,
            "erro": status.get("erro", ""),
            # Epoch do comeco: a tela mostra ha quanto tempo a busca roda.
            "iniciado": bruto.get("iniciado") or 0,
        }
    )


def _limite_consultas_busca() -> int:
    """Teto da estratégia padrão; cada conta usa o teto da sua estratégia."""
    return int(db.resolver_estrategia_busca()["config"]["maximo_consultas"])


def _arrobas_para_busca(alvo) -> list[str]:
    """Arrobas dos perfis configurados; contas antigas seguem como antes."""
    arrobas = perfis_core.arrobas_monitoradas(alvo["id"])
    if arrobas:
        return arrobas
    propria = (dict(alvo).get("public_handle") or "").strip().lstrip("@")
    if propria:
        arrobas.append(propria)
    for item in db.listar_arrobas_descobertos(alvo["id"]):
        arroba = (item.get("arroba") or "").strip().lstrip("@")
        if arroba and arroba.lower() not in {a.lower() for a in arrobas}:
            arrobas.append(arroba)
    return arrobas


def _iniciar_busca_de_vazamentos(
    alvo,
    tarefas,
    *,
    provedor: str = "",
    api: str = "",
    periodo: str = "",
    primeira: bool = False,
) -> tuple[bool, str]:
    """O único começo de busca do site: onboarding, página web e autorização.

    Usa a estratégia vinculada à conta: termos, sites, modelos, limite de
    consultas, provedor, país, idioma, período e pós-busca. A busca inicial, a
    da página web e a do agendador partem da mesma regra e rodam uma por vez.
    """
    estrategia = db.resolver_estrategia_busca(alvo["id"])
    config = estrategia["config"]
    provedor = provedor or config["provedor"] or agendamento.provedor_padrao()
    if provedor != estrategias_busca.PROVEDOR_PARALELO and (
        provedor not in busca_provedores.PROVEDORES_TEXTO
        and provedor != "telegram"
    ):
        return False, "A busca ainda não está disponível. Fale com a equipe."
    mecanismo = api or config["mecanismo"]
    if provedor in {"serpapi", estrategias_busca.PROVEDOR_PARALELO} and (
        mecanismo not in SERPAPI_ENGINES and provedor == "serpapi"
    ):
        return False, "API selecionada inválida para o SerpAPI."
    if periodo and periodo not in consultas_vazamento.PERIODOS:
        return False, "Período inválido."
    if provedor == estrategias_busca.PROVEDOR_PARALELO:
        if (
            not estrategias_busca.provedores_da_estrategia(
                {**config, "provedor": provedor}
            )
            and not telegram.disponivel()
        ):
            return False, "Configure ao menos uma chave de provedor no servidor."
    elif provedor == "telegram":
        if not telegram.ativo():
            return False, "O Telegram está desligado nas configurações."
        if not telegram.disponivel():
            return False, (
                "Configure a conta dedicada do Telegram ou ligue a prévia "
                "pública em Domínios."
            )
    elif not busca_provedores.configurado(provedor):
        variavel = (
            "SERPAPI_API_KEY" if provedor == "serpapi" else "TINYFISH_API_KEY"
        )
        return False, f"Configure {variavel} no ambiente do servidor."

    conta = db.dados_estrategia_do_usuario(alvo["id"])
    pendente = conta.get("escalada_pendente") or {}
    modo = (
        "inicial"
        if pendente.get("acao") == "varredura_inicial"
        else db.modo_busca_da_conta(alvo["id"])
    )
    config = estrategias_busca.config_efetiva(config, modo)
    termos, sites = list(config["termos"]), list(config["sites"])
    limite = int(config["maximo_consultas"])
    planos = estrategias_busca.gerar_planos(
        config,
        _arrobas_para_busca(alvo),
        alvo["public_name"] or "",
        perfil_nome=conta["perfil_nome"],
        termos_exclusao=conta["termos_exclusao"],
        termos_contexto=conta["termos_contexto"],
    )
    consultas = [plano["consulta"] for plano in planos]
    if not consultas:
        return False, "Ainda não há uma busca configurada. Fale com a equipe."

    atual = _status_vazamento(alvo["id"])
    limite_atual = atual.get("tempo_maximo") or TEMPO_MAXIMO_BUSCA_VAZAMENTO
    if atual.get("estado") == "rodando" and (
        time.time() - atual.get("iniciado", 0) < limite_atual
    ):
        return False, "Já existe uma busca em andamento para esta criadora."

    parametros = estrategias_busca.parametros_busca(config)
    if periodo:
        parametros["tbs"] = f"qdr:{periodo}"
    _salvar_status_vazamento(
        alvo["id"],
        {
            "estado": "rodando",
            "iniciado": time.time(),
            "consultas": consultas,
            "api": mecanismo,
            "provedor": provedor,
            "modo": modo,
            "tempo_maximo": _tempo_maximo_da_busca(provedor, len(consultas)),
        },
    )
    tarefas.add_task(
        _executar_busca_provedor,
        alvo,
        provedor,
        termos,
        sites,
        limite,
        mecanismo,
        parametros,
        primeira_busca=primeira,
        estrategia={
            **estrategia["config"],
            "id": estrategia.get("id"),
            "nome": estrategia.get("nome", ""),
        },
        modo=modo,
    )
    if primeira:
        return True, "Sua busca inicial começou. Os resultados aparecem na Revisão."
    return True, (
        "Busca iniciada em segundo plano. O Instagram é consultado primeiro "
        "e os candidatos aparecem na Valida."
    )


def _executar_busca_provedor(
    alvo,
    provedor,
    termos,
    sites,
    limite,
    engine,
    parametros,
    primeira_busca=False,
    consultas=None,
    estrategia=None,
    modo="",
):
    """Roda em segundo plano: Instagram, consultas, pontuacao e persistencia."""
    user_id = alvo["id"]
    anterior = _status_vazamento(user_id)
    inicio = anterior.get("iniciado", time.time())
    base = {"iniciado": inicio, "api": engine, "provedor": provedor}
    if anterior.get("tempo_maximo"):
        base["tempo_maximo"] = anterior["tempo_maximo"]
    try:
        resumo = fluxo_busca.executar(
            alvo,
            provedor,
            termos=termos,
            sites=sites,
            limite=limite,
            engine=engine,
            parametros=parametros,
            consultas=consultas,
            estrategia=estrategia,
            modo=modo,
            progresso=_progresso_do_status(user_id, base),
            primeira_busca=primeira_busca,
        )
    except Exception as erro:
        logger.exception("Falha na busca de vazamentos (%s)", provedor)
        _salvar_status_vazamento(
            user_id,
            {
                "estado": "erro",
                "iniciado": inicio,
                "erro": str(erro)[:300],
                "fim": time.time(),
                "api": engine,
                "provedor": provedor,
            },
        )
        return
    estado = "erro" if resumo.get("erro") else "ok"
    _salvar_status_vazamento(
        user_id,
        {
            **resumo,
            "estado": estado,
            "iniciado": inicio,
            "fim": time.time(),
            "api": engine,
            "provedor": provedor,
            "resumo": resumo,
            "erro": resumo.get("erro", ""),
        },
    )
    # A busca unica so e consumida quando a execucao termina sem erro;
    # falha do provedor devolve a chance de tentar de novo.
    if primeira_busca and estado == "ok":
        db.salvar_configuracao(f"primeira_busca_disparada:{user_id}", "1")


def _executar_busca_vazamentos(alvo, api, consultas, parametros):
    """Compatibilidade: reaproveita o mesmo executor único da busca."""
    termos, sites = _config_vazamentos()
    _executar_busca_provedor(
        alvo,
        "serpapi",
        termos,
        sites,
        max(1, len(consultas)),
        api,
        parametros,
        consultas=consultas,
    )


MAXIMO_PAGINAS_INSTAGRAM = 30

INSTAGRAM_ENGINE_NAMES = {
    "instagram_profile": "Instagram Profile API",
    "instagram_popular": "Instagram Popular API",
}


def _contexto_instagram(request: Request, **valores):
    return _contexto_busca_web(request, fonte="instagram", **valores)


@app.get(
    "/buscar-instagram",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def buscar_instagram_formulario():
    return RedirectResponse("/busca-web", status_code=307)


@app.post(
    "/instagram/importar-oficiais",
    response_class=HTMLResponse,
    dependencies=_admin_csrf(),
)
async def importar_posts_oficiais_instagram(
    request: Request,
    consentimento: str = Form(""),
    target_user_id: int = Form(0),
    username: str = Form(""),
    max_paginas: int = Form(MAXIMO_PAGINAS_INSTAGRAM),
):
    """Registra os posts do Instagram oficial da criadora (URL + hash)."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    target_user_id = alvo["id"]
    contexto = {"api_ativa": "instagram_profile", "target_user_id": target_user_id}
    if consentimento != "on":
        return _contexto_instagram(
            request, erro="Confirme o envio da consulta à SerpApi.", **contexto
        )
    posts, paginas, token = [], 0, ""
    try:
        usuario = username.strip() or next(
            (
                u
                for u in (
                    sites_oficiais.usuario_instagram(p["url"])
                    for p in db.listar_paginas_oficiais(alvo["id"])
                )
                if u
            ),
            "",
        )
        if not usuario:
            raise ValueError(
                "Cadastre o Instagram oficial da criadora ou informe o usuário."
            )
        usuario = serpapi.validar_usuario_instagram(usuario)
        max_paginas = max(1, min(max_paginas, MAXIMO_PAGINAS_INSTAGRAM))
        vistos = set()
        while paginas < max_paginas:
            parametros = {"profile_id": usuario}
            if token:
                parametros["next_page_token"] = token
            dados = await run_in_threadpool(
                serpapi.pesquisar, "instagram_profile", **parametros
            )
            paginas += 1
            _, da_pagina = serpapi.normalizar_perfil_instagram(dados)
            novos = [p for p in da_pagina if p["link"] not in vistos]
            vistos.update(p["link"] for p in novos)
            posts.extend(novos)
            paginacao = dados.get("serpapi_pagination")
            proximo = paginacao.get("next_page_token") if isinstance(paginacao, dict) else ""
            if not novos or not isinstance(proximo, str) or not proximo:
                token = ""
                break
            token = proximo
    except (ValueError, serpapi.SerpApiNaoConfigurada, serpapi.ErroSerpApi) as erro:
        if not posts:
            return _contexto_instagram(request, erro=str(erro), **contexto)
        aviso_parcial = f"Importação interrompida: {erro}"
    else:
        aviso_parcial = ""

    if not posts:
        return _contexto_instagram(
            request,
            erro="A API não retornou publicações (o perfil pode ser privado).",
            **contexto,
        )
    hashes = await run_in_threadpool(
        candidatos_core.calcular_hashes,
        [p["miniatura"] for p in posts if p["miniatura"]],
    )
    codigos = set()
    for post in posts:
        codigo = sites_oficiais.shortcode_instagram(post["link"])
        codigos.add(codigo)
        db.adicionar_hash_oficial(
            alvo["id"], post["link"].rstrip("/"), hashes.get(post["miniatura"], "")
        )
    for candidato in db.listar_candidatos(alvo["id"], "pending"):
        if sites_oficiais.shortcode_instagram(candidato["url"]) in codigos:
            db.atualizar_status_candidato(candidato["id"], alvo["id"], "official")
    return _contexto_instagram(
        request,
        mensagem=(
            f"{len(posts)} publicações de @{usuario} registradas como oficiais "
            f"({paginas} crédito(s)); candidatos pendentes iguais foram marcados "
            "como oficiais."
            + (" Ainda há mais páginas: aumente o máximo de páginas." if token else "")
            + (f" {aviso_parcial}" if aviso_parcial else "")
        ),
        username=usuario,
        **contexto,
    )


@app.post("/buscar-instagram", response_class=HTMLResponse, dependencies=_admin_csrf())
async def buscar_instagram(
    request: Request,
    api: str = Form(...),
    consentimento: str = Form(""),
    username: str = Form(""),
    keyword: str = Form(""),
):
    contexto = {
        "api_ativa": api,
        "username": username.strip(),
        "keyword": keyword.strip(),
    }
    if api not in INSTAGRAM_ENGINE_NAMES:
        return _contexto_instagram(request, erro="API selecionada inválida.", **contexto)
    if consentimento != "on":
        return _contexto_instagram(
            request,
            erro="Confirme o envio da consulta à SerpApi.",
            **contexto,
        )

    try:
        if api == "instagram_profile":
            username_normalizado = serpapi.validar_usuario_instagram(username)
            dados = await run_in_threadpool(
                serpapi.pesquisar,
                api,
                profile_id=username_normalizado,
            )
            perfil, posts = serpapi.normalizar_perfil_instagram(dados)
        else:
            if not contexto["keyword"]:
                raise ValueError("Digite uma palavra-chave para pesquisar.")
            dados = await run_in_threadpool(
                serpapi.pesquisar,
                api,
                keyword=contexto["keyword"],
            )
            perfil = {}
            posts = serpapi.normalizar_instagram_popular(dados)
    except ValueError as erro:
        return _contexto_instagram(request, erro=str(erro), **contexto)
    except serpapi.SerpApiNaoConfigurada as erro:
        return _contexto_instagram(request, erro=str(erro), **contexto)
    except serpapi.ErroSerpApi as erro:
        logger.exception("Falha na consulta SerpApi Instagram (%s)", api)
        return _contexto_instagram(request, erro=str(erro), **contexto)

    sites_cadastrados = db.listar_todas_paginas_oficiais()
    posts = sites_oficiais.marcar_resultados(posts, sites_cadastrados)
    if perfil.get("link"):
        perfil = sites_oficiais.marcar_resultados(
            [perfil], sites_cadastrados
        )[0]
    return _contexto_instagram(
        request,
        pesquisa_realizada=True,
        perfil=perfil,
        posts=posts,
        api_ativa=api,
        username=contexto["username"],
        keyword=contexto["keyword"],
    )

# --- Kit de remocao e acompanhamento ---------------------------------------


def _cadeia_do_dominio(dominio, *, forcar=False):
    """Le a cadeia em cache e, se preciso, consulta DNS/RDAP.

    Qualquer falha de rede/RDAP volta como a consulta anterior: a tela Remover
    nunca deixa de abrir por causa da cadeia.
    """
    atual = db.obter_cadeia_dominio(dominio)
    if atual and not forcar and not cadeia_core.cache_vencido(atual.get("expira_em")):
        return atual
    if not (forcar or cadeia_core.consulta_automatica()):
        return atual
    try:
        dados = cadeia_core.resolver(dominio)
        return db.salvar_cadeia_dominio(dominio, dados) or atual
    except Exception:
        logger.exception("Falha ao consultar a cadeia de %s", dominio)
        return atual


def _detalhes_da_cadeia(pedido, contato):
    cadeia = _cadeia_do_dominio(pedido["dominio"])
    historico = db.listar_historico_cadeia(pedido["dominio"], 5)
    return {
        "cadeia": cadeia,
        "camadas": cadeia_core.camadas(cadeia, contato),
        "historico_cadeia": historico,
        "cadeia_vencida": bool(
            cadeia and cadeia_core.cache_vencido(cadeia.get("expira_em"))
        ),
        "fuso_consulta": (
            datas.formatar(cadeia.get("resolvido_em")) if cadeia else ""
        ),
    }


def _pedidos_com_prazo(pedidos):
    for pedido in pedidos:
        pedido["vencido"] = (
            pedido["status"] in remocao_core.STATUS_ATIVOS
            and remocao_core.prazo_vencido(pedido.get("proxima_checagem_em"))
        )
    return pedidos


@app.get("/remocao", response_class=HTMLResponse)
def lista_de_remocoes(
    request: Request,
    target_user_id: int = 0,
    status: str = "",
    mensagem: str = "",
):
    """Pedidos de remocao da criadora, com status e prazos de checagem."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    if status and status not in remocao_core.STATUS:
        status = ""
    todos = _pedidos_com_prazo(db.listar_pedidos_remocao(alvo["id"]))
    pedidos = [pedido for pedido in todos if not status or pedido["status"] == status]
    contagens = {chave: 0 for chave in remocao_core.STATUS}
    for pedido in todos:
        contagens[pedido["status"]] = contagens.get(pedido["status"], 0) + 1
    acoes = db.listar_acoes_remocao(alvo["id"])
    metricas_escada = escada_core.metricas(acoes)
    return templates.TemplateResponse(
        request,
        "remocao_lista.html",
        {
            "titulo": "Remoções",
            "target_user": alvo,
            "target_user_id": alvo["id"],
            "target_users": (
                db.listar_usuarios_para_busca()
                if request.state.user["role"] == "admin"
                else []
            ),
            "pedidos": pedidos,
            "total": len(todos),
            "contagens": contagens,
            "status_atual": status,
            "status_nomes": remocao_core.STATUS,
            "dominios": db.dominios_confirmados(alvo["id"]),
            "dias_checagem": remocao_core.dias_checagem(),
            "mensagem": mensagem,
            "tarefas_escada": escada_core.tarefas(acoes),
            "metricas_escada": metricas_escada,
            "sugestoes_dominio": escada_core.sugerir_dominio(
                metricas_escada["dominios"]
            ),
            "escada_rotulos": escada_core.ROTULOS_CAMADA,
            "escada_status": escada_core.STATUS,
            "escada_limiar": escada_core.limiar_dominio(),
            "metricas_reupload": reupload_core.metricas(alvo["id"]),
            "dominios_reincidentes": db.dominios_reincidentes(alvo["id"]),
        },
    )


@app.get("/remocao/novo", response_class=HTMLResponse)
def nova_remocao(
    request: Request,
    url: str = "",
    target_user_id: int = 0,
    modelo: str = "pt",
    erro: str = "",
):
    """Texto do pedido para um link confirmado, com contato do site."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    if not url:
        return RedirectResponse(
            f"/revisao?status=leaked&target_user_id={alvo['id']}"
            f"&mensagem={quote('Escolha um link confirmado para pedir a remoção.')}",
            status_code=303,
        )
    leak = db.obter_leak(alvo["id"], url)
    if leak is None:
        raise HTTPException(status_code=404, detail="Link confirmado não encontrado.")
    dominio = leak["dominio"]
    links = db.listar_leaks_por_dominio(alvo["id"], dominio)
    contato = db.obter_contato_abuso(dominio)
    if modelo not in remocao_core.MODELOS:
        modelo = "pt"
    nome = alvo["public_name"] or alvo["username"]
    arroba = (alvo["public_handle"] or "").lstrip("@")
    textos = {
        codigo: remocao_core.gerar_texto(
            codigo,
            nome=nome,
            arroba=arroba,
            urls=[item["url"] for item in links],
        )
        for codigo in remocao_core.MODELOS
    }
    return templates.TemplateResponse(
        request,
        "remocao_nova.html",
        {
            "titulo": "Pedir remoção",
            "target_user": alvo,
            "target_user_id": alvo["id"],
            "leak": leak,
            "dominio": dominio,
            "links": links,
            "contato": contato,
            "modelo": modelo,
            "modelos": remocao_core.MODELOS,
            "textos": textos,
            "nome": nome,
            "arroba": arroba,
            "aviso_modelo": remocao_core.AVISO_MODELO,
            "google_url": remocao_core.GOOGLE_REMOCAO_URL,
            "google_texto": remocao_core.GOOGLE_REMOCAO_TEXTO,
            "descricao_padrao": remocao_core.DESCRICAO_PADRAO,
            "pedidos_dominio": [
                pedido
                for pedido in db.listar_pedidos_remocao(alvo["id"])
                if pedido["dominio"] == dominio
            ],
            "erro": erro,
        },
    )


@app.post("/remocao", dependencies=_csrf())
def criar_pedido_de_remocao(
    request: Request,
    url: str = Form(""),
    modelo: str = Form("pt"),
    nome: str = Form(""),
    arroba: str = Form(""),
    descricao: str = Form(""),
    urls: list[str] = Form([]),
    notas: str = Form(""),
    target_user_id: int = Form(0),
):
    """Um pedido pode cobrir varios links do mesmo dominio."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    leak = db.obter_leak(alvo["id"], url)
    if leak is None:
        raise HTTPException(status_code=404, detail="Link confirmado não encontrado.")
    dominio = leak["dominio"]
    links = {
        item["url"]: item
        for item in db.listar_leaks_por_dominio(alvo["id"], dominio)
    }
    escolhidas = [item for item in urls if item in links]
    if not escolhidas:
        escolhidas = [leak["url"]]
    if modelo not in remocao_core.MODELOS:
        raise HTTPException(status_code=400, detail="Modelo de pedido inválido.")
    texto = remocao_core.gerar_texto(
        modelo,
        nome=nome or alvo["public_name"] or alvo["username"],
        arroba=arroba or alvo["public_handle"] or "",
        urls=escolhidas,
        descricao=descricao,
    )
    contato = db.obter_contato_abuso(dominio)
    provedor = (
        leak["engine"]
        if (leak["engine"] or "") in busca_provedores.PROVEDORES_TEXTO
        else "serpapi"
    )
    pedido_id = db.criar_pedido_remocao(
        alvo["id"],
        dominio,
        modelo,
        texto,
        contato["email"] if contato else "",
        contato["url_formulario"] if contato else "",
        provedor,
        [
            {"url": item, "titulo": (links[item]["title"] or "")[:500]}
            for item in escolhidas
        ],
        notas=notas,
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote('Pedido criado. Copie o texto antes de enviar.')}",
        status_code=303,
    )


@app.get("/remocao/{pedido_id}", response_class=HTMLResponse)
def detalhe_da_remocao(
    request: Request,
    pedido_id: int,
    target_user_id: int = 0,
    mensagem: str = "",
    erro: str = "",
    camada: str = "",
    degrau: str = "",
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    pedido["vencido"] = (
        pedido["status"] in remocao_core.STATUS_ATIVOS
        and remocao_core.prazo_vencido(pedido.get("proxima_checagem_em"))
    )
    contato = db.obter_contato_abuso(pedido["dominio"])
    detalhes = _detalhes_da_cadeia(pedido, contato)
    try:
        escada_core.garantir_degras(pedido, detalhes["cadeia"], contato, alvo=alvo)
    except Exception:
        logger.exception("Falha ao montar a escada do pedido %s", pedido_id)
    acoes = db.listar_acoes_remocao(alvo["id"], pedido_id=pedido_id)
    degraus, acoes_manuais = escada_core.montar_tela(
        pedido, detalhes["cadeia"], contato, acoes
    )
    acao_ativa = next(
        (
            item
            for item in acoes
            if degrau
            and (str(item["id"]) == str(degrau) or item["degrau"] == degrau)
        ),
        None,
    )
    metricas_escada = escada_core.metricas(db.listar_acoes_remocao(alvo["id"]))
    resumo_dominio = next(
        (
            item
            for item in metricas_escada["dominios"]
            if item["dominio"] == pedido["dominio"]
        ),
        None,
    )
    camada_ativa = None
    texto_camada = ""
    pedida = cadeia_core.camada_por_chave(camada)
    if pedida:
        camada_ativa = next(
            (item for item in detalhes["camadas"] if item["chave"] == pedida["chave"]),
            None,
        )
        if camada_ativa:
            destinatario = camada_ativa["nome"]
            if camada_ativa["contato"]:
                destinatario = f"{destinatario} ({camada_ativa['contato']})"
            texto_camada = remocao_core.gerar_texto_camada(
                pedido["modelo"],
                camada_ativa["rotulo"],
                destinatario,
                nome=alvo["public_name"] or alvo["username"],
                arroba=(alvo["public_handle"] or "").lstrip("@"),
                urls=[item["url"] for item in pedido["itens"]],
                descricao=remocao_core.DESCRICAO_PADRAO,
            )
    return templates.TemplateResponse(
        request,
        "remocao_detalhe.html",
        {
            "titulo": f"Pedido — {pedido['dominio']}",
            "target_user": alvo,
            "target_user_id": alvo["id"],
            "pedido": pedido,
            "contato": contato,
            "pode_editar": request.state.user["role"] != "cliente",
            "status_nomes": remocao_core.STATUS,
            "status_ordem": remocao_core.STATUS_PEDIDO,
            "aviso_modelo": remocao_core.AVISO_MODELO,
            "google_url": remocao_core.GOOGLE_REMOCAO_URL,
            "google_texto": remocao_core.GOOGLE_REMOCAO_TEXTO,
            "dias_checagem": remocao_core.dias_checagem(),
            "camada_ativa": camada_ativa,
            "texto_camada": texto_camada,
            "mensagem": mensagem,
            "erro": erro,
            "degraus": degraus,
            "acoes": acoes,
            "acoes_manuais": acoes_manuais,
            "acao_ativa": acao_ativa,
            "texto_acao": (acao_ativa or {}).get("texto") or "",
            "declaracao_texto": escada_core.DECLARACAO_TITULARIDADE,
            "tarefas_pedido": escada_core.tarefas(acoes),
            "resumo_dominio": resumo_dominio,
            "sugestao_dominio": bool(
                resumo_dominio
                and resumo_dominio["pendentes"] >= escada_core.limiar_dominio()
            ),
            "escada_status": escada_core.STATUS,
            "escada_rotulos": escada_core.ROTULOS_CAMADA,
            "escada_camadas_manuais": escada_core.CAMADAS_MANUAIS,
            "escada_proximas": {
                chave: escada_core.proxima_etapa(chave) for chave in escada_core.STATUS
            },
            "escada_limiar": escada_core.limiar_dominio(),
            "escada_hoje": escada_core.hoje().isoformat(),
            "aviso_repasse": escada_core.AVISO_REPASSE,
            "aviso_telegram": escada_core.AVISO_TELEGRAM,
            "aviso_modelo_escada": escada_core.AVISO_MODELO_ESCADA,
            "representacao_painel": representacao_core.situacao_para_tela(
                alvo["id"]
            ),
            "operadores_criadora": db.operadores_da_criadora(alvo["id"]),
            "dominio_reincidente": db.dominio_reincidente(
                alvo["id"], pedido["dominio"]
            ),
            "reuploads_pedido": [
                item
                for item in db.listar_possiveis_reuploads(alvo["id"], "novo")
                if (item.get("novo_dominio") or "") == pedido["dominio"]
            ],
            **detalhes,
        },
    )


@app.post("/remocao/{pedido_id}/cadeia", dependencies=_csrf())
def atualizar_cadeia_do_pedido(
    request: Request,
    pedido_id: int,
    target_user_id: int = Form(0),
):
    """Botao Atualizar: repete DNS e RDAP, ignorando o cache."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    try:
        dados = cadeia_core.resolver(pedido["dominio"], atualizar_faixas=True)
        db.salvar_cadeia_dominio(pedido["dominio"], dados)
        mensagem = "Cadeia consultada por DNS e RDAP."
        if dados.get("erro"):
            mensagem = (
                "Consulta concluída com pendências: a tela mostra só o que veio "
                "do DNS/RDAP."
            )
    except Exception:
        logger.exception("Falha ao atualizar a cadeia de %s", pedido["dominio"])
        mensagem = (
            "Não foi possível consultar agora. A tela continua com o dado anterior."
        )
    db.registrar_auditoria(
        "cadeia",
        actor=request.state.user,
        alvo_tipo="dominio",
        alvo_id=pedido["dominio"],
        detalhe="Consulta de DNS/RDAP pela tela Remover.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote(mensagem)}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/cadeia/host", dependencies=_csrf())
def salvar_host_informado_pela_cdn(
    request: Request,
    pedido_id: int,
    host: str = Form(""),
    target_user_id: int = Form(0),
):
    """Campo manual: a hospedagem que a CDN informou depois do aviso."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    try:
        db.salvar_host_informado_pela_cdn(pedido["dominio"], host)
    except ValueError as falha:
        raise HTTPException(status_code=400, detail=str(falha))
    db.registrar_auditoria(
        "cadeia_host",
        actor=request.state.user,
        alvo_tipo="dominio",
        alvo_id=pedido["dominio"],
        detalhe="Hospedagem informada pela CDN registrada.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote('Hospedagem informada pela CDN salva.')}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/escada/{acao_id}/status", dependencies=_csrf())
def atualizar_status_da_acao(
    request: Request,
    pedido_id: int,
    acao_id: int,
    status: str = Form(...),
    nota: str = Form(""),
    target_user_id: int = Form(0),
):
    """Muda o status de um degrau. O app nunca envia; so registra."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    acao = db.obter_acao_remocao(alvo["id"], acao_id)
    if acao is None or acao["pedido_id"] != pedido_id:
        raise HTTPException(status_code=404, detail="Degrau não encontrado.")
    if status not in escada_core.STATUS:
        raise HTTPException(status_code=400, detail="Status inválido.")
    try:
        db.atualizar_status_acao(alvo["id"], acao_id, status, nota)
    except ValueError as falha:
        return RedirectResponse(
            f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
            f"&erro={quote(str(falha))}",
            status_code=303,
        )
    db.registrar_auditoria(
        "escada_status",
        actor=request.state.user,
        alvo_tipo="acao",
        alvo_id=acao_id,
        detalhe=f"Degrau {acao['degrau']}: {acao['status']} → {status}.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote('Status do degrau atualizado.')}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/escada/{acao_id}/confirmar", dependencies=_csrf())
def confirmar_link_na_escada(
    request: Request,
    pedido_id: int,
    acao_id: int,
    resultado: str = Form(...),
    target_user_id: int = Form(0),
):
    """Botao da criadora: o link ainda esta no ar ou ja saiu (sem abrir o site)."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    acao = db.obter_acao_remocao(alvo["id"], acao_id)
    if acao is None or acao["pedido_id"] != pedido_id:
        raise HTTPException(status_code=404, detail="Degrau não encontrado.")
    if resultado not in ("no_ar", "saiu"):
        raise HTTPException(status_code=400, detail="Resposta inválida.")
    db.registrar_confirmacao_acao(
        alvo["id"], acao_id, no_ar=resultado == "no_ar", nota="Confirmado pela criadora."
    )
    mensagem = (
        "Anotado: o link continua no ar. A escada segue com o prazo."
        if resultado == "no_ar"
        else "Anotado: o link saiu. Confirme marcando o degrau como removido."
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote(mensagem)}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/escada/{acao_id}/declarar", dependencies=_csrf())
def declarar_titularidade_da_acao(
    request: Request,
    pedido_id: int,
    acao_id: int,
    declarar: str = Form(""),
    target_user_id: int = Form(0),
):
    """Checkbox obrigatorio: so depois dele o texto e gerado e gravado."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    acao = db.obter_acao_remocao(alvo["id"], acao_id)
    if acao is None or acao["pedido_id"] != pedido_id:
        raise HTTPException(status_code=404, detail="Degrau não encontrado.")
    if declarar not in ("1", "on", "true"):
        return RedirectResponse(
            f"/remocao/{pedido_id}?target_user_id={alvo['id']}&degrau={acao_id}"
            f"&erro={quote('Marque a declaração de titularidade para gerar o texto.')}",
            status_code=303,
        )
    usuario = request.state.user
    dados_usuario = usuario if isinstance(usuario, dict) else dict(usuario or {})
    nome_usuario = str(
        dados_usuario.get("username") or dados_usuario.get("email") or ""
    )
    try:
        escada_core.declarar_titularidade(pedido, acao, str(nome_usuario))
    except ValueError as falha:
        return RedirectResponse(
            f"/remocao/{pedido_id}?target_user_id={alvo['id']}&degrau={acao_id}"
            f"&erro={quote(str(falha))}",
            status_code=303,
        )
    db.registrar_auditoria(
        "escada_declaracao",
        actor=usuario,
        alvo_tipo="acao",
        alvo_id=acao_id,
        detalhe=f"Declaração de titularidade aceita para o degrau {acao['degrau']}.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}&degrau={acao_id}"
        f"&mensagem={quote('Declaração registrada. O texto está pronto para copiar.')}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/escada/adicionar", dependencies=_csrf())
def adicionar_degrau_manual(
    request: Request,
    pedido_id: int,
    camada: str = Form(...),
    destino: str = Form(""),
    target_user_id: int = Form(0),
):
    """Camada avulsa (CDN, indice, rede social) escolhida pela criadora."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    try:
        acao_id = escada_core.adicionar_acao_manual(
            pedido, camada, destino, alvo=alvo
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
            f"&erro={quote(str(falha))}",
            status_code=303,
        )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}&degrau={acao_id}"
        f"&mensagem={quote('Camada adicionada. O texto ja esta pronto para copiar.')}",
        status_code=303,
    )


@app.get("/remocao-metricas.csv")
def exportar_metricas_escada_csv(request: Request, target_user_id: int = 0):
    """CSV da escada so com metadados: sem URL, titulo, trecho ou destinatario."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    acoes = db.listar_acoes_remocao(alvo["id"])
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(
        [
            "dominio",
            "camada",
            "degrau",
            "status",
            "canal",
            "criado_em",
            "enviado_em",
            "proximo_passo_em",
            "removido_em",
            "dias_ate_remocao",
            "checagem_resultado",
        ]
    )
    for acao in acoes:
        escritor.writerow(
            [
                acao["dominio"],
                escada_core.ROTULOS_CAMADA.get(acao["camada"], acao["camada"]),
                acao["degrau"],
                escada_core.STATUS.get(acao["status"], acao["status"]),
                acao["canal"],
                _data_curta(acao.get("criado_em")),
                _data_curta(acao.get("enviado_em")),
                _data_curta(acao.get("proximo_passo_em")),
                _data_curta(acao.get("removido_em")),
                escada_core._dias_entre(
                    acao.get("enviado_em"), acao.get("removido_em")
                )
                or "",
                acao.get("checagem_resultado") or "",
            ]
        )
    db.registrar_auditoria(
        "exportacao",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=alvo["id"],
        detalhe="Exportação CSV da escada (metadados).",
        ip=seguranca.ip_do_cliente(request),
    )
    return Response(
        content="\ufeff" + saida.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="escada-metadados-{alvo["id"]}.csv"'
            )
        },
    )


@app.post("/remocao/{pedido_id}/status", dependencies=_csrf())
def atualizar_status_pedido(
    request: Request,
    pedido_id: int,
    status: str = Form(...),
    nota: str = Form(""),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    if status not in remocao_core.STATUS:
        raise HTTPException(status_code=400, detail="Status inválido.")
    prazo = (
        remocao_core.proxima_checagem()
        if status in remocao_core.STATUS_ATIVOS
        else None
    )
    try:
        pedido = db.atualizar_pedido_status(
            alvo["id"], pedido_id, status, nota, prazo
        )
    except ValueError as falha:
        raise HTTPException(status_code=400, detail=str(falha))
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote('Status atualizado.')}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/texto", dependencies=_csrf())
def salvar_texto_do_pedido(
    request: Request,
    pedido_id: int,
    texto: str = Form(""),
    target_user_id: int = Form(0),
):
    alvo = _usuario_alvo_busca(request, target_user_id)
    if not db.salvar_texto_pedido(alvo["id"], pedido_id, texto):
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote('Texto salvo.')}",
        status_code=303,
    )


@app.post("/remocao/{pedido_id}/checar", dependencies=_csrf())
def checar_pedido_de_remocao(
    request: Request,
    pedido_id: int,
    target_user_id: int = Form(0),
):
    """Roda uma busca pelas URLs do pedido; nunca abre a pagina do site.

    Cada URL consome uma consulta do provedor (limitado a 5 por checagem).
    """
    alvo = _usuario_alvo_busca(request, target_user_id)
    pedido = db.obter_pedido_remocao(alvo["id"], pedido_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    if pedido["status"] not in remocao_core.STATUS_ATIVOS:
        return RedirectResponse(
            f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
            f"&mensagem={quote('Marque o pedido como enviado antes de checar.')}",
            status_code=303,
        )
    provedor = pedido["provedor"]
    if provedor not in busca_provedores.PROVEDORES_TEXTO:
        provedor = "serpapi"
    detalhes = {}
    encontrados = 0
    erros = 0
    itens = pedido["itens"][:5]
    for item in itens:
        try:
            achados = busca_provedores.buscar(provedor, item["url"])
        except Exception as falha:
            logger.warning("Checagem de remoção falhou para %s: %s", item["url"], falha)
            detalhes[item["url"]] = {
                "resultado": "erro",
                "mensagem": str(falha)[:300],
            }
            erros += 1
            continue
        alvo_url = pontuacao.normalizar_url(item["url"])
        presente = any(
            pontuacao.normalizar_url(candidato.url) == alvo_url
            for candidato in achados
        )
        detalhes[item["url"]] = {
            "resultado": "presente" if presente else "ausente",
            "resultados": len(achados),
        }
        if presente:
            encontrados += 1
    if itens and erros == len(itens):
        resultado = "erro"
    elif encontrados:
        resultado = "presente"
    else:
        resultado = "ausente"
    resumo = remocao_core.resumo_checagem(resultado, detalhes)
    db.registrar_checagem_pedido(
        alvo["id"],
        pedido_id,
        resultado,
        detalhes,
        remocao_core.proxima_checagem(),
        resumo,
    )
    db.registrar_auditoria(
        "verificacao",
        actor=request.state.user,
        alvo_tipo="pedido",
        alvo_id=pedido_id,
        detalhe=f"Resultado: {resultado}; {len(itens)} link(s); {erros} erro(s).",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/remocao/{pedido_id}?target_user_id={alvo['id']}"
        f"&mensagem={quote(resumo)}",
        status_code=303,
    )


@app.get(
    "/contatos-abuso",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def contatos_abuso_admin(
    request: Request,
    mensagem: str = "",
    erro: str = "",
    dominio: str = "",
):
    """Cadastro manual dos contatos de abuso, sempre preenchido pelo admin."""
    return templates.TemplateResponse(
        request,
        "contatos_abuso.html",
        {
            "titulo": "Contatos de abuso",
            "contatos": db.listar_contatos_abuso(),
            "dominio_prefill": dominio,
            "dias_checagem": remocao_core.dias_checagem(),
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/contatos-abuso", dependencies=_admin_csrf())
def salvar_contato_de_abuso(
    request: Request,
    dominio: str = Form(...),
    url_formulario: str = Form(""),
    email: str = Form(""),
    observacao: str = Form(""),
    dias: str = Form(""),
):
    try:
        db.salvar_contato_abuso(dominio, url_formulario, email, observacao)
    except ValueError as falha:
        return RedirectResponse(
            f"/contatos-abuso?erro={quote(str(falha))}", status_code=303
        )
    if dias.strip():
        try:
            db.salvar_configuracao(
                "remocao_dias_checagem", str(max(1, int(dias.strip())))
            )
        except ValueError:
            return RedirectResponse(
                f"/contatos-abuso?erro={quote('Prazo de checagem inválido.')}",
                status_code=303,
            )
    db.registrar_auditoria(
        "contato_abuso",
        actor=request.state.user,
        alvo_tipo="dominio",
        alvo_id=dominio,
        detalhe="Contato cadastrado ou atualizado.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/contatos-abuso?mensagem={quote('Contato salvo.')}", status_code=303
    )


@app.post("/contatos-abuso/{contato_id}/excluir", dependencies=_admin_csrf())
def excluir_contato_de_abuso(request: Request, contato_id: int):
    db.excluir_contato_abuso(contato_id)
    db.registrar_auditoria(
        "contato_abuso",
        actor=request.state.user,
        alvo_tipo="contato",
        alvo_id=contato_id,
        detalhe="Contato de abuso removido.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/contatos-abuso?mensagem={quote('Contato removido.')}", status_code=303
    )


# --- Admin: visao geral, uso, planos, modelos e auditoria -------------------


def _apagar_arquivos_do_usuario(arquivos):
    falha = False
    for pasta, nomes in ((PASTA_FOTOS_BUSCA, arquivos[0]), (PASTA_OFICIAIS, arquivos[1])):
        for nome in nomes:
            if Path(nome).name != nome:
                logger.error("Arquivo de usuário com caminho inválido: %s", nome)
                falha = True
                continue
            try:
                (pasta / nome).unlink(missing_ok=True)
            except OSError:
                logger.exception("Falha ao remover arquivo de usuário: %s", nome)
                falha = True
    return falha


def _contexto_dados_conta(request: Request, erro: str = "", mensagem: str = ""):
    return {
        "titulo": "Minha conta",
        "dados": db.contar_dados_conta(request.state.user["id"]),
        "retencao_dias": db.dias_retencao_auditoria(),
        "erro": erro,
        "mensagem": mensagem,
    }


@app.get("/configuracoes/conta", response_class=HTMLResponse)
def configuracao_conta(request: Request, erro: str = "", mensagem: str = ""):
    if request.state.user["role"] == "cliente":
        return _ir_para_conta("dados", erro, mensagem)
    return templates.TemplateResponse(
        request,
        "conta_dados.html",
        _contexto_dados_conta(request, erro, mensagem),
    )


@app.post("/configuracoes/conta/excluir", dependencies=_csrf())
def excluir_minha_conta(
    request: Request,
    senha: str = Form(...),
    confirmacao: str = Form(""),
):
    usuario = request.state.user
    atual = db.obter_usuario_por_login(usuario["username"])
    if not atual or not autenticacao.verificar_senha(atual["password_hash"], senha):
        return RedirectResponse(
            "/configuracoes/conta?erro="
            + quote("A senha está incorreta; nada foi excluído."),
            status_code=303,
        )
    if (confirmacao or "").strip() != "EXCLUIR":
        return RedirectResponse(
            "/configuracoes/conta?erro="
            + quote("Digite EXCLUIR para confirmar."),
            status_code=303,
        )
    ip = seguranca.ip_do_cliente(request)
    db.registrar_auditoria(
        "conta_excluida",
        actor=usuario,
        alvo_tipo="usuario",
        alvo_id=usuario["id"],
        detalhe="Autoexclusão pela tela Minha conta.",
        ip=ip,
    )
    try:
        arquivos = db.excluir_usuario(usuario["id"])
    except ValueError as falha:
        return RedirectResponse(
            "/configuracoes/conta?erro=" + quote(str(falha)), status_code=303
        )
    if arquivos is None:
        return RedirectResponse(
            "/configuracoes/conta?erro=" + quote("Conta não encontrada."),
            status_code=303,
        )
    falha_arquivo = _apagar_arquivos_do_usuario(arquivos)
    request.session.clear()
    mensagem = (
        "Conta e dados excluídos. Alguns arquivos não puderam ser removidos; "
        "fale com o suporte."
        if falha_arquivo
        else "Conta e dados excluídos. A trilha de auditoria fica anônima por "
        f"{db.dias_retencao_auditoria()} dias."
    )
    return RedirectResponse(
        "/login?" + ("erro=" if falha_arquivo else "mensagem=") + quote(mensagem),
        status_code=303,
    )


@app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)])
def admin_painel(request: Request, mensagem: str = ""):
    db.purgar_auditoria()
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "titulo": "Admin",
            "mensagem": mensagem,
            "usuarios": db.listar_usuarios(),
            "dominios_pendentes": len(db.listar_dominios_suspeitos("sugerido")),
            "contatos": len(db.listar_contatos_abuso()),
            "sinais": db.sinais_abuso(),
            "auditoria": db.listar_auditoria(10),
            "acoes": db.ACAO_AUDITORIA,
            "retencao_dias": db.dias_retencao_auditoria(),
            "versao_schema": db.versao_schema(),
        },
    )


@app.get(
    "/admin/funil", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)]
)
def admin_funil(request: Request):
    """Funil inteiro: resultado da busca -> revisao -> pedido -> remocao."""
    dados = db.contar_funil()
    etapas = []
    anterior = None
    for chave, titulo, ajuda in (
        (
            "encontrados",
            "Resultados guardados",
            "Tudo o que as buscas já guardaram, mesmo o que ainda não foi revisado.",
        ),
        (
            "revisados",
            "Resultados revisados",
            "Resultados em que alguém já marcou vazado, página sua, outra pessoa ou não sei.",
        ),
        (
            "confirmados",
            "Confirmados como vazados",
            "Links que a criadora confirmou e que entraram na fila de remoção.",
        ),
        (
            "pedidos",
            "Pedidos de remoção",
            "Pedidos criados para tirar um ou mais links do ar.",
        ),
        (
            "pedidos_enviados",
            "Pedidos enviados",
            "Pedidos que já saíram de “A enviar”.",
        ),
        (
            "removidos",
            "Links removidos",
            "Links marcados como removidos no acompanhamento.",
        ),
    ):
        valor = int(dados.get(chave) or 0)
        taxa = None
        if anterior:
            taxa = round(100 * valor / anterior)
        etapas.append(
            {
                "chave": chave,
                "titulo": titulo,
                "ajuda": ajuda,
                "valor": valor,
                "taxa": taxa,
            }
        )
        anterior = valor
    return templates.TemplateResponse(
        request,
        "admin_funil.html",
        {"titulo": "Funil", "dados": dados, "etapas": etapas},
    )


@app.get(
    "/admin/perfis", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)]
)
def admin_perfis(
    request: Request, mensagem: str = "", erro: str = "", dias: int = 7
):
    """Sites oficiais do TinyFish Fetch e a reserva de perfil no SerpApi."""
    dias = 7 if dias not in {1, 7, 30} else dias
    try:
        cota = serpapi.obter_status_conta()
        cota_erro = ""
    except serpapi.ErroSerpApi as falha:
        cota = {}
        cota_erro = str(falha)
    try:
        uso_fetch_dia = max(
            limite_taxa.uso_do_dia_fetch(),
            int(db.consumo_api_hoje().get("tinyfish_fetch", 0)),
        )
    except Exception:
        uso_fetch_dia = limite_taxa.uso_do_dia_fetch()
    return templates.TemplateResponse(
        request,
        "admin_perfis.html",
        {
            "titulo": "Perfis e plataformas",
            "mensagem": mensagem,
            "erro": erro,
            "dias": dias,
            "plataformas": plataformas_perfil.registro(),
            "estrategias_catalogo": plataformas_perfil.ESTRATEGIAS,
            "resolucoes": db.listar_resolucoes_perfil(100),
            "resumo": db.resumo_resolucoes_perfil(dias),
            "cota": cota,
            "cota_erro": cota_erro,
            "uso_fetch_dia": uso_fetch_dia,
            "limite_fetch_dia": limite_taxa.limite_fetch_por_dia(),
            "limite_fetch_minuto": limite_taxa.limite_fetch_por_minuto(),
        },
    )


@app.post("/admin/perfis/plataformas/{plataforma}", dependencies=_admin_csrf())
def admin_salvar_plataforma_perfil(
    request: Request,
    plataforma: str,
    estrategias_ordem: str = Form(""),
    ativo: str = Form(""),
    modelo: str = Form(""),
    marcador: str | None = Form(None),
):
    """Liga, desliga, reordena estratégias, troca o modelo e o marcador."""
    escolhidas = [item.strip() for item in (estrategias_ordem or "").split(",") if item.strip()]
    try:
        plataformas_perfil.salvar_ajustes(
            plataforma,
            estrategias_escolhidas=escolhidas,
            ativo=(ativo or "").strip().lower() in {"1", "on", "sim", "true"},
            modelo=modelo,
            marcador=marcador,
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/perfis?erro={quote(str(falha))}", status_code=303
        )
    db.registrar_auditoria(
        "plataforma_perfil_ajustada",
        actor=request.state.user,
        alvo_tipo="plataforma",
        alvo_id=plataforma,
        detalhe=", ".join(escolhidas)[:200],
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/perfis?mensagem=" + quote("Plataforma atualizada."), status_code=303
    )


@app.post("/admin/perfis/reexecutar", dependencies=_admin_csrf())
def admin_reexecutar_perfil(
    request: Request, plataforma: str = Form(""), arroba: str = Form("")
):
    """Refaz a consulta de um perfil, ignorando o cache, para o operador."""
    try:
        perfil = perfil_publico.consultar(plataforma, arroba, forcar=True)
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/perfis?erro={quote(str(falha))}", status_code=303
        )
    mensagem = f"Consulta refeita: {perfil.get('estado', 'erro')}."
    return RedirectResponse(
        "/admin/perfis?mensagem=" + quote(mensagem), status_code=303
    )


@app.get(
    "/admin/uso", response_class=HTMLResponse, dependencies=[Depends(exigir_admin)]
)
def admin_uso(request: Request, dias: int = 7):
    dias = 7 if dias not in {1, 7, 30} else dias
    return templates.TemplateResponse(
        request,
        "admin_uso.html",
        {
            "titulo": "Uso e custo",
            "uso": db.uso_buscas(dias),
            "consumo": db.consumo_api_por_cadastro(dias),
            "dias": dias,
            "limite_minuto": limite_taxa.limite_por_minuto(),
            "limitador": limite_taxa.estatisticas(),
            "limite_fetch_minuto": limite_taxa.limite_fetch_por_minuto(),
            "uso_fetch_dia": limite_taxa.uso_do_dia_fetch(),
        },
    )


@app.get(
    "/admin/planos",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_planos(request: Request, mensagem: str = "", erro: str = ""):
    return templates.TemplateResponse(
        request,
        "admin_planos.html",
        {
            "titulo": "Planos e limites",
            "planos": db.listar_planos(),
            "usuarios": db.listar_usuarios(),
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/admin/planos", dependencies=_admin_csrf())
def salvar_plano_admin(
    request: Request,
    plano: str = Form(...),
    nome: str = Form(...),
    max_perfis: int = Form(...),
    buscas_dia: int = Form(...),
    frequencia_horas: int = Form(...),
    descricao: str = Form(""),
    permite_remocao: str = Form(""),
    limite_remocao: int = Form(0),
):
    try:
        db.salvar_plano(
            plano,
            nome,
            max_perfis,
            buscas_dia,
            frequencia_horas,
            descricao,
            permite_remocao=permite_remocao,
            limite_remocao=limite_remocao,
        )
    except (ValueError, TypeError) as falha:
        return RedirectResponse(
            "/admin/planos?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "plano_alterado",
        actor=request.state.user,
        alvo_tipo="plano",
        alvo_id=plano,
        detalhe=f"{max_perfis} perfis, {buscas_dia}/dia, {frequencia_horas} h",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/planos?mensagem=" + quote("Limites do plano salvos."), status_code=303
    )


@app.post("/admin/planos/usuarios/{usuario_id}", dependencies=_admin_csrf())
def mudar_plano_do_usuario(
    request: Request, usuario_id: int, plano: str = Form(...)
):
    try:
        db.atualizar_plano_usuario(usuario_id, plano)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/planos?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "plano_alterado",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=usuario_id,
        detalhe=f"Plano alterado para {plano}.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/planos?mensagem=" + quote("Plano da conta atualizado."),
        status_code=303,
    )


# ------------------------------------------------------------ fila de derrubada


def _url_derrubadas(filtros=None, **extra) -> str:
    filtros = filtros or {}
    params = {}
    for chave in ("criadora", "status", "host", "situacao", "tipo"):
        valor = filtros.get(chave)
        if valor not in (None, "", 0, "0"):
            params[chave] = valor
    if filtros.get("agrupar"):
        params["agrupar"] = "1"
    for chave, valor in extra.items():
        if valor in (None, "", 0, "0"):
            params.pop(chave, None)
        else:
            params[chave] = valor
    return "/admin/derrubadas" + ("?" + urlencode(params) if params else "")


@app.get(
    "/admin/derrubadas",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_derrubadas(
    request: Request,
    criadora: int = 0,
    status: str = "",
    host: str = "",
    situacao: str = "",
    tipo: str = "",
    agrupar: int = 0,
    pagina: int = 1,
    mensagem: str = "",
    erro: str = "",
):
    """Fila de derrubada: links confirmados e o que o admin pode fazer."""
    filtros = {
        "criadora": criadora or "",
        "status": status if status in derrubadas_core.STATUS else "",
        "host": host,
        "situacao": situacao if situacao in {"liberado", "bloqueado"} else "",
        "tipo": tipo if tipo in derrubadas_core.TIPOS else "",
        "agrupar": 1 if agrupar else 0,
    }
    dados = derrubadas_core.listar_fila(filtros, pagina=pagina)
    pagina_atual = dados["pagina"]
    return templates.TemplateResponse(
        request,
        "admin_derrubadas.html",
        {
            "titulo": "Fila de derrubada",
            "mensagem": mensagem,
            "erro": erro,
            "filtros": filtros,
            "agrupar": bool(agrupar),
            "criadora_atual": filtros["criadora"],
            "status_atual": filtros["status"],
            "host_atual": filtros["host"],
            "situacao_atual": filtros["situacao"],
            "tipo_atual": filtros["tipo"],
            "link_limpar": "/admin/derrubadas",
            "link_agrupar": _url_derrubadas(
                filtros, agrupar=0 if agrupar else 1, pagina=1
            ),
            "link_pagina_anterior": (
                _url_derrubadas(filtros, pagina=pagina_atual - 1)
                if pagina_atual > 1
                else ""
            ),
            "link_proxima_pagina": (
                _url_derrubadas(filtros, pagina=pagina_atual + 1)
                if pagina_atual < dados["total_paginas"]
                else ""
            ),
            "aviso_modelo": remocao_core.AVISO_MODELO,
            "telegram_situacao": telegram.situacao(),
            "telegram_denuncias": db.listar_denuncias_telegram(limite=50),
            "telegram_criadoras": db.listar_usuarios_para_busca(),
            **dados,
        },
    )


@app.post(
    "/admin/derrubadas/{item_id:int}/status", dependencies=_admin_csrf()
)
def admin_derrubada_status(
    request: Request,
    item_id: int,
    status: str = Form(...),
    canal: str = Form(""),
    nota: str = Form(""),
):
    try:
        derrubadas_core.executar_status(
            item_id,
            status,
            ator=request.state.user,
            canal=canal,
            nota=nota,
        )
    except derrubadas_core.Bloqueado as falha:
        return RedirectResponse(
            "/admin/derrubadas?erro=" + quote(f"Bloqueado: {falha.mensagem}"),
            status_code=303,
        )
    except (ValueError, LookupError) as falha:
        return RedirectResponse(
            "/admin/derrubadas?erro=" + quote(str(falha)), status_code=303
        )
    return RedirectResponse(
        "/admin/derrubadas?mensagem=" + quote(f"Item #{item_id} atualizado."),
        status_code=303,
    )


@app.post(
    "/admin/derrubadas/{item_id:int}/nota", dependencies=_admin_csrf()
)
def admin_derrubada_nota(
    request: Request,
    item_id: int,
    nota: str = Form(""),
    canal: str = Form(""),
):
    try:
        derrubadas_core.adicionar_nota(
            item_id, nota, ator=request.state.user, canal=canal
        )
    except (ValueError, LookupError) as falha:
        return RedirectResponse(
            "/admin/derrubadas?erro=" + quote(str(falha)), status_code=303
        )
    return RedirectResponse(
        "/admin/derrubadas?mensagem=" + quote("Nota salva no histórico."),
        status_code=303,
    )


@app.post("/admin/derrubadas/lote", dependencies=_admin_csrf())
def admin_derrubada_lote(
    request: Request,
    item_ids: list[int] = Form([]),
    canal: str = Form(""),
    nota: str = Form(""),
):
    try:
        total = derrubadas_core.executar_lote(
            item_ids,
            ator=request.state.user,
            canal=canal,
            nota=nota,
        )
    except derrubadas_core.Bloqueado as falha:
        return RedirectResponse(
            "/admin/derrubadas?erro=" + quote(f"Bloqueado: {falha.mensagem}"),
            status_code=303,
        )
    except (ValueError, LookupError) as falha:
        return RedirectResponse(
            "/admin/derrubadas?erro=" + quote(str(falha)), status_code=303
        )
    return RedirectResponse(
        "/admin/derrubadas?mensagem="
        + quote(f"{total} item(ns) marcados como em andamento."),
        status_code=303,
    )


# ------------------------------------------------------------ Telegram (admin)


def _url_dominios_telegram(mensagem: str = "", erro: str = "") -> str:
    parametros = {}
    if mensagem:
        parametros["mensagem"] = mensagem
    if erro:
        parametros["erro"] = erro
    consulta = ("?" + urlencode(parametros)) if parametros else ""
    return "/admin/dominios" + consulta + "#telegram"


@app.post("/admin/telegram/canais", dependencies=_admin_csrf())
def admin_telegram_canal_adicionar(
    request: Request,
    entrada: str = Form(""),
    status: str = Form("novo"),
):
    if telegram.eh_link_privado(entrada):
        return RedirectResponse(
            _url_dominios_telegram(erro=telegram.AVISO_GRUPO_PAGO), status_code=303
        )
    canal = telegram.normalizar_canal(entrada)
    if not canal:
        return RedirectResponse(
            _url_dominios_telegram(
                erro=(
                    "Informe @canal ou link t.me/canal (3 a 64 letras, números ou _). "
                    "Convites e grupos privados ficam para tratamento manual."
                )
            ),
            status_code=303,
        )
    if status not in telegram.STATUS_CANAL:
        status = "novo"
    try:
        registro = db.salvar_canal_telegram(
            canal, origem="manual", status=status
        )
        db.registrar_auditoria(
            "telegram_canal_adicionado",
            actor=request.state.user,
            alvo_tipo="telegram_canal",
            alvo_id=registro.get("id", ""),
            detalhe=f"@{canal}; status={status}",
            ip=seguranca.ip_do_cliente(request),
            canal="telegram",
        )
    except ValueError as falha:
        return RedirectResponse(
            _url_dominios_telegram(erro=str(falha)), status_code=303
        )
    mensagem = (
        f"Canal @{canal} adicionado à lista."
        if registro.get("criado")
        else f"Canal @{canal} já estava na lista; dados atualizados."
    )
    return RedirectResponse(_url_dominios_telegram(mensagem=mensagem), status_code=303)


@app.post(
    "/admin/telegram/canais/{canal_id:int}/status", dependencies=_admin_csrf()
)
def admin_telegram_canal_status(
    request: Request,
    canal_id: int,
    status: str = Form("novo"),
):
    canal = db.obter_canal_telegram(canal_id=canal_id)
    if not canal:
        raise HTTPException(status_code=404, detail="Canal não encontrado.")
    if status not in telegram.STATUS_CANAL:
        return RedirectResponse(
            _url_dominios_telegram(erro="Status de canal inválido."), status_code=303
        )
    db.atualizar_canal_telegram(canal_id, {"status": status})
    db.registrar_auditoria(
        "telegram_canal_status",
        actor=request.state.user,
        alvo_tipo="telegram_canal",
        alvo_id=canal_id,
        detalhe=f"@{canal['username']}: {canal['status']} -> {status}",
        ip=seguranca.ip_do_cliente(request),
        canal="telegram",
        resultado=status,
    )
    return RedirectResponse(
        _url_dominios_telegram(
            mensagem=f"Canal @{canal['username']} agora está como {telegram.STATUS_CANAL[status]}."
        ),
        status_code=303,
    )


@app.post("/admin/telegram/canais/{canal_id:int}/ler", dependencies=_admin_csrf())
def admin_telegram_canal_ler(
    request: Request,
    canal_id: int,
    metodo: str = Form(""),
):
    forcar = metodo if metodo in {"previa", "mtproto"} else ""
    try:
        resultado = telegram.ler_canal_agora(canal_id, forcar_metodo=forcar)
    except LookupError as falha:
        raise HTTPException(status_code=404, detail=str(falha))
    except Exception:
        logger.exception("Falha ao ler o canal %s do Telegram", canal_id)
        return RedirectResponse(
            _url_dominios_telegram(erro="Falha inesperada ao ler o canal."), status_code=303
        )
    if not resultado.get("ok"):
        return RedirectResponse(
            _url_dominios_telegram(erro=resultado.get("motivo") or "Falha ao ler o canal."),
            status_code=303,
        )
    mensagem = (
        f"@{resultado['canal']}: {resultado['posts']} post(s) lidos, "
        f"{resultado['novos']} novo(s) no canal, "
        f"{resultado['candidatos_novos']} candidato(s) novo(s) "
        f"({resultado['metodo']})."
    )
    return RedirectResponse(_url_dominios_telegram(mensagem=mensagem), status_code=303)


@app.post("/admin/telegram/canais/{canal_id:int}/dados", dependencies=_admin_csrf())
def admin_telegram_canal_dados(
    request: Request,
    canal_id: int,
):
    try:
        resultado = telegram.atualizar_dados_canal(canal_id)
    except LookupError as falha:
        raise HTTPException(status_code=404, detail=str(falha))
    except Exception:
        logger.exception("Falha ao atualizar o canal %s do Telegram", canal_id)
        return RedirectResponse(
            _url_dominios_telegram(erro="Falha inesperada ao atualizar o canal."),
            status_code=303,
        )
    if not resultado.get("ok"):
        return RedirectResponse(
            _url_dominios_telegram(erro=resultado.get("motivo") or "Falha ao ler o canal."),
            status_code=303,
        )
    return RedirectResponse(
        _url_dominios_telegram(mensagem="Dados do canal atualizados."), status_code=303
    )


@app.post("/admin/telegram/config", dependencies=_admin_csrf())
def admin_telegram_config(
    request: Request,
    ativo: str = Form("0"),
    previa_ativa: str = Form("0"),
    mtproto_ativo: str = Form("0"),
):
    def _ligado(valor: str) -> str:
        return "1" if str(valor or "").strip().lower() in {"1", "sim", "on", "true"} else "0"

    db.salvar_configuracao("telegram_ativo", _ligado(ativo))
    db.salvar_configuracao("telegram_previa_ativa", _ligado(previa_ativa))
    db.salvar_configuracao("telegram_mtproto_ativo", _ligado(mtproto_ativo))
    db.registrar_auditoria(
        "telegram_config",
        actor=request.state.user,
        alvo_tipo="configuracao",
        alvo_id="telegram",
        detalhe=(
            f"ativo={_ligado(ativo)}; previa={_ligado(previa_ativa)}; "
            f"mtproto={_ligado(mtproto_ativo)}"
        ),
        ip=seguranca.ip_do_cliente(request),
        canal="telegram",
    )
    return RedirectResponse(
        _url_dominios_telegram(mensagem="Configurações do Telegram salvas."),
        status_code=303,
    )


@app.post("/admin/telegram/descobrir", dependencies=_admin_csrf())
def admin_telegram_descobrir(
    request: Request,
    criadora_id: int = Form(0),
    limite_consultas: str = Form(""),
):
    if not criadora_id:
        return RedirectResponse(
            _url_dominios_telegram(erro="Escolha a criadora para descobrir canais."),
            status_code=303,
        )
    limite = None
    if str(limite_consultas or "").strip().isdigit():
        limite = max(1, min(30, int(str(limite_consultas).strip())))
    try:
        resultado = telegram.descobrir_canais(
            criadora_id,
            limite_consultas=limite,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except LookupError as falha:
        return RedirectResponse(
            _url_dominios_telegram(erro=str(falha)), status_code=303
        )
    except Exception:
        logger.exception("Falha na descoberta de canais do Telegram")
        return RedirectResponse(
            _url_dominios_telegram(erro="Falha inesperada na descoberta de canais."),
            status_code=303,
        )
    if not resultado.get("ok"):
        return RedirectResponse(
            _url_dominios_telegram(erro=resultado.get("motivo") or "Falha na descoberta."),
            status_code=303,
        )
    mensagem = (
        f"Descoberta: {resultado['consultas']} consulta(s), "
        f"{resultado['encontrados']} canal(is) encontrado(s), "
        f"{resultado['criados']} novo(s)."
    )
    if resultado.get("erros"):
        mensagem += f" {len(resultado['erros'])} consulta(s) falharam."
    return RedirectResponse(_url_dominios_telegram(mensagem=mensagem), status_code=303)


@app.post("/admin/telegram/sessao", dependencies=_admin_csrf())
def admin_telegram_sessao(
    request: Request,
    sessao: str = Form(""),
):
    if not sessao.strip():
        return RedirectResponse(
            _url_dominios_telegram(erro="Cole a StringSession da conta dedicada."),
            status_code=303,
        )
    try:
        telegram.guardar_sessao(sessao)
    except (ValueError, telegram.ErroTelegram) as falha:
        return RedirectResponse(
            _url_dominios_telegram(erro=str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "telegram_sessao_salva",
        actor=request.state.user,
        alvo_tipo="telegram_sessao",
        alvo_id="1",
        detalhe="Sessão da conta dedicada guardada cifrada no banco.",
        ip=seguranca.ip_do_cliente(request),
        canal="telegram",
    )
    return RedirectResponse(
        _url_dominios_telegram(mensagem="Sessão da conta dedicada guardada cifrada."),
        status_code=303,
    )


@app.post("/admin/telegram/sessao/apagar", dependencies=_admin_csrf())
def admin_telegram_sessao_apagar(request: Request):
    db.apagar_sessao_telegram()
    db.registrar_auditoria(
        "telegram_sessao_apagada",
        actor=request.state.user,
        alvo_tipo="telegram_sessao",
        alvo_id="1",
        detalhe="Sessão da conta dedicada removida do banco.",
        ip=seguranca.ip_do_cliente(request),
        canal="telegram",
    )
    return RedirectResponse(
        _url_dominios_telegram(mensagem="Sessão da conta dedicada apagada do banco."),
        status_code=303,
    )


# --- Denúncias do Telegram (registro e acompanhamento) ----------------------


def _url_derrubadas_telegram(mensagem: str = "", erro: str = "") -> str:
    parametros = {}
    if mensagem:
        parametros["mensagem"] = mensagem
    if erro:
        parametros["erro"] = erro
    consulta = ("?" + urlencode(parametros)) if parametros else ""
    return "/admin/derrubadas" + consulta + "#telegram-denuncias"


@app.post("/admin/derrubadas/telegram/denuncias", dependencies=_admin_csrf())
def admin_telegram_denuncia_criar(
    request: Request,
    criadora_id: int = Form(...),
    leak_id: str = Form(""),
    post_url: str = Form(""),
    canal: str = Form(""),
    tipo: str = Form("dmca"),
    status: str = Form("registrada"),
    observacao: str = Form(""),
):
    if not db.obter_usuario_por_id(criadora_id):
        return RedirectResponse(
            _url_derrubadas_telegram(erro="Criadora não encontrada."), status_code=303
        )
    numero_leak = int(leak_id) if str(leak_id or "").strip().isdigit() else None
    try:
        denuncia = telegram.registrar_denuncia(
            criadora_id,
            leak_id=numero_leak,
            post_url=post_url,
            canal=canal,
            tipo=tipo,
            status=status,
            observacao=observacao,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except ValueError as falha:
        return RedirectResponse(
            _url_derrubadas_telegram(erro=str(falha)), status_code=303
        )
    except Exception:
        logger.exception("Falha ao registrar denúncia do Telegram")
        return RedirectResponse(
            _url_derrubadas_telegram(erro="Falha inesperada ao registrar a denúncia."),
            status_code=303,
        )
    return RedirectResponse(
        _url_derrubadas_telegram(
            mensagem=(
                f"Denúncia #{denuncia['id']} registrada como "
                f"{telegram.STATUS_DENUNCIA.get(denuncia['status'], denuncia['status'])}. "
                "O app não envia e-mail: use o endereço mostrado."
            )
        ),
        status_code=303,
    )


@app.post(
    "/admin/derrubadas/telegram/denuncias/{denuncia_id:int}/status",
    dependencies=_admin_csrf(),
)
def admin_telegram_denuncia_status(
    request: Request,
    denuncia_id: int,
    status: str = Form(...),
    nota: str = Form(""),
):
    try:
        telegram.atualizar_status_denuncia(
            denuncia_id,
            status,
            nota=nota,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except LookupError as falha:
        raise HTTPException(status_code=404, detail=str(falha))
    except ValueError as falha:
        return RedirectResponse(
            _url_derrubadas_telegram(erro=str(falha)), status_code=303
        )
    return RedirectResponse(
        _url_derrubadas_telegram(
            mensagem=f"Denúncia #{denuncia_id} marcada como {telegram.STATUS_DENUNCIA.get(status, status)}."
        ),
        status_code=303,
    )


@app.post(
    "/admin/derrubadas/telegram/denuncias/{denuncia_id:int}/checar",
    dependencies=_admin_csrf(),
)
def admin_telegram_denuncia_checar(
    request: Request,
    denuncia_id: int,
):
    try:
        resultado = telegram.verificar_denuncia(
            denuncia_id,
            ator=request.state.user,
            ip=seguranca.ip_do_cliente(request),
        )
    except LookupError as falha:
        raise HTTPException(status_code=404, detail=str(falha))
    except Exception:
        logger.exception("Falha ao conferir denúncia do Telegram")
        return RedirectResponse(
            _url_derrubadas_telegram(erro="Falha inesperada ao conferir o post."),
            status_code=303,
        )
    rotulos = {
        "presente": "O post ainda aparece no canal.",
        "ausente": "O post não foi encontrado na leitura. Confirme e marque como removida se for o caso.",
        "manual": "Link de grupo privado ou convite: confira manualmente.",
        "nao_verificavel": "Não foi possível conferir agora.",
        "erro": "A conferência falhou.",
    }
    resultado_texto = resultado.get("resultado") or "nao_verificavel"
    return RedirectResponse(
        _url_derrubadas_telegram(
            mensagem=f"Denúncia #{denuncia_id}: {rotulos.get(resultado_texto, resultado_texto)}"
        ),
        status_code=303,
    )


# ------------------------------------------------------------ estrategia de busca


def _contexto_estrategia(estrategia: dict) -> dict:
    return {
        "estrategia": estrategia,
        "modelos_rotulos": estrategias_busca.MODELOS_ROTULOS,
        "modelos_ajuda": estrategias_busca.MODELOS_AJUDA,
        "origens_site": estrategias_busca.ORIGENS_SITE,
        "perfis_nome": estrategias_busca.PERFIS_NOME,
        "condicoes_escalada": estrategias_busca.CONDICOES_ESCALADA,
        "acoes_escalada": estrategias_busca.ACOES_ESCALADA,
        "provedores": estrategias_busca.PROVEDORES,
        "mecanismos": estrategias_busca.MECANISMOS,
        "safe_opcoes": estrategias_busca.SAFE,
        "periodos": consultas_vazamento.PERIODOS,
        "maximo_consultas": estrategias_busca.MAXIMO_CONSULTAS,
        "maximo_termos_m1": estrategias_busca.MAXIMO_TERMOS_M1,
        "maximo_lens": estrategias_busca.MAXIMO_LENS,
        "maximo_exclusao": estrategias_busca.MAXIMO_TERMOS_EXCLUSAO,
        "maximo_retencao": estrategias_busca.MAXIMO_RETENCAO_BIOMETRIA,
        "estrategias": db.listar_estrategias_busca(),
        "previa": estrategias_busca.previa(estrategia["config"]),
    }


@app.get(
    "/admin/estrategias",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_estrategias(request: Request, mensagem: str = "", erro: str = ""):
    estrategias = db.listar_estrategias_busca()
    return templates.TemplateResponse(
        request,
        "admin_estrategias.html",
        {
            "titulo": "Estratégias de busca",
            "estrategias": estrategias,
            "resumos": {
                item["id"]: estrategias_busca.resumo_curto(item["config"])
                for item in estrategias
            },
            "perfis_nome": estrategias_busca.PERFIS_NOME,
            "perfis_sugeridos": db.mapa_perfil_estrategia(),
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.get(
    "/admin/estrategias/nova",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_estrategia_nova(request: Request, erro: str = ""):
    padrao = db.estrategia_padrao_busca()
    base = padrao["config"] if padrao else estrategias_busca.config_padrao()
    estrategia = {
        "id": 0,
        "nome": "",
        "descricao": "",
        "padrao": 0,
        "contas": 0,
        "config": base,
    }
    contexto = {
        "titulo": "Nova estratégia de busca",
        "nova": True,
        "erro": erro,
        "mensagem": "",
    }
    contexto.update(_contexto_estrategia(estrategia))
    return templates.TemplateResponse(request, "admin_estrategia_form.html", contexto)


@app.get(
    "/admin/estrategias/{estrategia_id:int}",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_estrategia_editar(
    request: Request, estrategia_id: int, mensagem: str = "", erro: str = ""
):
    estrategia = db.obter_estrategia_busca(estrategia_id)
    if estrategia is None:
        raise HTTPException(status_code=404, detail="Estratégia não encontrada.")
    contexto = {
        "titulo": estrategia["nome"],
        "nova": False,
        "mensagem": mensagem,
        "erro": erro,
    }
    contexto.update(_contexto_estrategia(estrategia))
    return templates.TemplateResponse(request, "admin_estrategia_form.html", contexto)


@app.post(
    "/admin/estrategias/previa", dependencies=_admin_csrf()
)
async def admin_estrategia_previa(request: Request):
    """Prévia viva: o formulário atual vira consultas, sem salvar nada."""
    form = await request.form()
    config = estrategias_busca.config_do_formulario(form)
    arroba = str(form.get("amostra_arroba") or "exemplo")
    nome = str(form.get("amostra_nome") or "Exemplo")
    previa = estrategias_busca.previa(
        config,
        arroba,
        nome,
        perfil_nome=str(form.get("perfil_nome") or "nao_definido"),
    )

    def serializar(planos):
        return [
            {
                "modelo": plano["modelo"],
                "rotulo": estrategias_busca.MODELOS_ROTULOS.get(
                    plano["modelo"], plano["modelo"]
                ),
                "consulta": plano["consulta"],
                "origem_site": plano["parametros"].get("origem_site", ""),
                "origem": estrategias_busca.ORIGENS_SITE.get(
                    plano["parametros"].get("origem_site", ""), ""
                ),
                "cortada": bool(plano["parametros"].get("termos_cortados")),
            }
            for plano in planos
        ]

    inicial = serializar(previa["inicial"])
    return JSONResponse(
        {
            "total": len(inicial),
            "consultas": inicial,
            "modos": {
                "inicial": inicial,
                "continuo": serializar(previa["continuo"]),
            },
            "avisos": previa["avisos"],
            "provedores": previa.get("provedores", []),
            "chamadas": previa.get("chamadas", {}),
        }
    )


@app.post("/admin/estrategias", dependencies=_admin_csrf())
async def admin_criar_estrategia(request: Request):
    form = await request.form()
    nome = str(form.get("nome") or "")
    descricao = str(form.get("descricao") or "")
    config = estrategias_busca.config_do_formulario(form)
    try:
        estrategia_id = db.criar_estrategia_busca(nome, descricao, config)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/estrategias/nova?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "estrategia_criada",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id=estrategia_id,
        detalhe=" ".join(nome.split())[:120],
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/admin/estrategias/{estrategia_id}?mensagem="
        + quote("Estratégia criada."),
        status_code=303,
    )


@app.post("/admin/estrategias/{estrategia_id:int}", dependencies=_admin_csrf())
async def admin_salvar_estrategia(request: Request, estrategia_id: int):
    form = await request.form()
    nome = str(form.get("nome") or "")
    descricao = str(form.get("descricao") or "")
    config = estrategias_busca.config_do_formulario(form)
    try:
        atualizada = db.atualizar_estrategia_busca(
            estrategia_id, nome, descricao, config
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/estrategias/{estrategia_id}?erro=" + quote(str(falha)),
            status_code=303,
        )
    if not atualizada:
        raise HTTPException(status_code=404, detail="Estratégia não encontrada.")
    db.registrar_auditoria(
        "estrategia_alterada",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id=estrategia_id,
        detalhe=" ".join(nome.split())[:120],
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/admin/estrategias/{estrategia_id}?mensagem="
        + quote("Estratégia salva."),
        status_code=303,
    )


@app.post(
    "/admin/estrategias/{estrategia_id:int}/duplicar", dependencies=_admin_csrf()
)
def admin_duplicar_estrategia(request: Request, estrategia_id: int):
    try:
        nova_id = db.duplicar_estrategia_busca(estrategia_id)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/estrategias?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "estrategia_duplicada",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id=nova_id,
        detalhe=f"Cópia da estratégia {estrategia_id}.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        f"/admin/estrategias/{nova_id}?mensagem="
        + quote("Cópia criada. Ajuste o que precisar e salve."),
        status_code=303,
    )


@app.post(
    "/admin/estrategias/{estrategia_id:int}/padrao", dependencies=_admin_csrf()
)
def admin_definir_estrategia_padrao(request: Request, estrategia_id: int):
    try:
        db.definir_estrategia_padrao(estrategia_id)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/estrategias?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "estrategia_padrao",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id=estrategia_id,
        detalhe="Nova estratégia padrão da busca.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/estrategias?mensagem="
        + quote("Estratégia padrão atualizada. Contas novas já nascem nela."),
        status_code=303,
    )


@app.post(
    "/admin/estrategias/{estrategia_id:int}/excluir", dependencies=_admin_csrf()
)
def admin_excluir_estrategia(request: Request, estrategia_id: int):
    estrategia = db.obter_estrategia_busca(estrategia_id)
    try:
        db.excluir_estrategia_busca(estrategia_id)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/estrategias?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "estrategia_excluida",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id=estrategia_id,
        detalhe=(estrategia or {}).get("nome", "")[:120],
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/estrategias?mensagem=" + quote("Estratégia excluída."),
        status_code=303,
    )


@app.post("/admin/estrategias/perfis", dependencies=_admin_csrf())
async def admin_perfis_estrategia(request: Request):
    """Perfil do nome -> estratégia sugerida; só sugere, nunca troca sozinho."""
    form = await request.form()
    try:
        for perfil in ("nome_raro", "nome_comum", "homonimo_famoso"):
            db.definir_estrategia_do_perfil(
                perfil, int(str(form.get(f"perfil_{perfil}") or "0"))
            )
    except (ValueError, TypeError) as falha:
        return RedirectResponse(
            "/admin/estrategias?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "estrategia_perfis",
        actor=request.state.user,
        alvo_tipo="estrategia",
        alvo_id="perfis",
        detalhe="Sugestão por perfil do nome atualizada.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/estrategias?mensagem="
        + quote("Sugestões por perfil do nome atualizadas."),
        status_code=303,
    )


@app.get(
    "/admin/estrategias/rendimento",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_rendimento(
    request: Request,
    desde: str = "",
    ate: str = "",
    estrategia_id: int = 0,
    mensagem: str = "",
    erro: str = "",
):
    linhas = db.rendimento_consultas(desde, ate)
    if estrategia_id:
        linhas = [
            linha for linha in linhas if int(linha.get("estrategia_id") or 0) == estrategia_id
        ]
    total = {
        "chamadas": sum(int(linha["chamadas"]) for linha in linhas),
        "resultados": sum(int(linha["resultados"]) for linha in linhas),
        "candidatos": sum(int(linha["candidatos"]) for linha in linhas),
        "confirmados": sum(int(linha["confirmados"]) for linha in linhas),
    }
    total["taxa"] = (
        round(100 * total["confirmados"] / total["candidatos"], 1)
        if total["candidatos"]
        else None
    )
    total["custo"] = (
        round(total["chamadas"] / total["confirmados"], 1)
        if total["confirmados"]
        else None
    )
    # Aviso para bloco que gasta cota e não confirma nada (card 10).
    por_bloco: dict[str, dict[str, int]] = {}
    for linha in linhas:
        bloco = por_bloco.setdefault(
            linha.get("modelo") or "", {"chamadas": 0, "confirmados": 0}
        )
        bloco["chamadas"] += int(linha.get("chamadas") or 0)
        bloco["confirmados"] += int(linha.get("confirmados") or 0)
    avisos = []
    for modelo, dados in por_bloco.items():
        if dados["chamadas"] >= 10 and dados["confirmados"] == 0:
            rotulo = estrategias_busca.MODELOS_ROTULOS.get(modelo, modelo)
            avisos.append(
                f"{rotulo}: {dados['chamadas']} chamada(s) e nenhum vazamento "
                "confirmado. Vale rever se este bloco continua na estratégia."
            )
    return templates.TemplateResponse(
        request,
        "admin_rendimento.html",
        {
            "titulo": "Rendimento das estratégias",
            "linhas": linhas,
            "total": total,
            "calibracao": db.calibracao_notas(),
            "modelos_rotulos": estrategias_busca.MODELOS_ROTULOS,
            "estrategias": db.listar_estrategias_busca(),
            "desde": desde,
            "ate": ate,
            "estrategia_id": estrategia_id,
            "avisos": avisos,
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.get(
    "/admin/estrategias/rendimento.csv",
    dependencies=[Depends(exigir_admin)],
)
def admin_rendimento_csv(request: Request, desde: str = "", ate: str = ""):
    import csv
    import io

    saida = io.StringIO()
    escritor = csv.writer(saida)
    escritor.writerow(
        [
            "estrategia",
            "bloco",
            "provedor",
            "modo",
            "escalada",
            "criadora",
            "chamadas",
            "resultados",
            "candidatos",
            "confirmados",
        ]
    )
    for linha in db.rendimento_consultas(desde, ate):
        escritor.writerow(
            [
                linha.get("estrategia_nome") or "",
                estrategias_busca.MODELOS_ROTULOS.get(
                    linha.get("modelo") or "", linha.get("modelo") or ""
                ),
                linha.get("provedor") or "",
                linha.get("modo") or "",
                linha.get("escalada") or "",
                linha.get("public_name") or "",
                linha.get("chamadas") or 0,
                linha.get("resultados") or 0,
                linha.get("candidatos") or 0,
                linha.get("confirmados") or 0,
            ]
        )
    return Response(
        content=saida.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename=rendimento-estrategias.csv"
        },
    )


@app.get(
    "/admin/modelos",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_modelos(request: Request, mensagem: str = "", erro: str = ""):
    modelos = []
    for codigo, nome in remocao_core.MODELOS.items():
        salvo = db.obter_modelo_texto(codigo)
        modelos.append(
            {
                "codigo": codigo,
                "nome": nome,
                "titulo": (salvo or {}).get("titulo") or f"Modelo em {nome}",
                "conteudo": (salvo or {}).get("conteudo")
                or remocao_core.carregar_modelo(codigo),
                "personalizado": bool(salvo),
                "atualizado_em": (salvo or {}).get("atualizado_em"),
            }
        )
    return templates.TemplateResponse(
        request,
        "admin_modelos.html",
        {
            "titulo": "Modelos de texto",
            "modelos": modelos,
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/admin/modelos", dependencies=_admin_csrf())
def salvar_modelo_admin(
    request: Request,
    codigo: str = Form(...),
    titulo: str = Form(""),
    conteudo: str = Form(...),
):
    if codigo not in remocao_core.MODELOS:
        raise HTTPException(status_code=400, detail="Modelo inválido.")
    try:
        db.salvar_modelo_texto(codigo, titulo, conteudo)
    except ValueError as falha:
        return RedirectResponse(
            "/admin/modelos?erro=" + quote(str(falha)), status_code=303
        )
    db.registrar_auditoria(
        "modelo_texto",
        actor=request.state.user,
        alvo_tipo="modelo",
        alvo_id=codigo,
        detalhe=f"Modelo {codigo} salvo.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/modelos?mensagem=" + quote("Modelo salvo. Revise com o advogado."),
        status_code=303,
    )


@app.post("/admin/modelos/{codigo}/restaurar", dependencies=_admin_csrf())
def restaurar_modelo_admin(request: Request, codigo: str):
    if codigo not in remocao_core.MODELOS:
        raise HTTPException(status_code=400, detail="Modelo inválido.")
    db.restaurar_modelo_texto(codigo)
    db.registrar_auditoria(
        "modelo_texto",
        actor=request.state.user,
        alvo_tipo="modelo",
        alvo_id=codigo,
        detalhe="Modelo restaurado para o arquivo padrão.",
        ip=seguranca.ip_do_cliente(request),
    )
    return RedirectResponse(
        "/admin/modelos?mensagem=" + quote("Modelo padrão restaurado."),
        status_code=303,
    )


@app.get(
    "/admin/auditoria",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def admin_auditoria(request: Request, acao: str = "", mensagem: str = ""):
    db.purgar_auditoria()
    return templates.TemplateResponse(
        request,
        "admin_auditoria.html",
        {
            "titulo": "Auditoria",
            "eventos": db.listar_auditoria(200, acao),
            "acoes": db.ACAO_AUDITORIA,
            "acao_atual": acao,
            "retencao_dias": db.dias_retencao_auditoria(),
            "mensagem": mensagem,
        },
    )


@app.post("/admin/auditoria/purgar", dependencies=_admin_csrf())
def purgar_auditoria_admin(request: Request):
    """A trilha é append-only; a rotina só limpa tentativas de login antigas."""
    db.purgar_auditoria()
    return RedirectResponse(
        "/admin/auditoria?mensagem="
        + quote(
            "A trilha de auditoria é append-only: nada foi removido. "
            "Só as tentativas de login antigas são limpas."
        ),
        status_code=303,
    )


# --- Linha do tempo, indicadores e exportacao -------------------------------


def _data_curta(valor) -> str:
    return str(valor)[:10] if valor else ""


@app.get("/linha-do-tempo", response_class=HTMLResponse)
def linha_do_tempo(
    request: Request,
    target_user_id: int = 0,
    mensagem: str = "",
):
    """Historico por link (detectado, revisado, enviado, removido) e por perfil."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    linhas = db.dados_linha_do_tempo(alvo["id"])
    return templates.TemplateResponse(
        request,
        "linha_do_tempo.html",
        {
            "titulo": "Linha do tempo",
            "target_user": alvo,
            "target_user_id": alvo["id"],
            "target_users": (
                db.listar_usuarios_para_busca()
                if request.state.user["role"] == "admin"
                else []
            ),
            "linhas": linhas[:200],
            "total_linhas": len(linhas),
            "indicadores": db.indicadores_remocao(alvo["id"]),
            "perfis": db.listar_perfis_monitorados(alvo["id"]),
            "avisos": db.listar_avisos_usuario(alvo["id"]),
            "avisos_tipos": avisos_core.TIPOS,
            "status_revisao": revisao_core.STATUS,
            "status_pedido": remocao_core.STATUS,
            "mensagem": mensagem,
        },
    )


def _exportacao_linhas(user_id):
    return db.dados_linha_do_tempo(user_id)


@app.get("/linha-do-tempo.csv")
def exportar_linha_do_tempo_csv(request: Request, target_user_id: int = 0):
    """CSV com metadados apenas: sem trecho, imagem ou link do site."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(
        [
            "dominio",
            "url",
            "titulo",
            "status_revisao",
            "situacao_remocao",
            "detectado_em",
            "revisado_em",
            "confirmado_em",
            "pedido_id",
            "status_pedido",
            "enviado_em",
            "removido_em",
        ]
    )
    for item in _exportacao_linhas(alvo["id"]):
        escritor.writerow(
            [
                item["dominio"],
                item["url"],
                item["titulo"],
                revisao_core.STATUS.get(item["status_revisao"], item["status_revisao"]),
                item["situacao"],
                _data_curta(item["detectado_em"]),
                _data_curta(item["revisado_em"]),
                _data_curta(item["confirmado_em"]),
                item["pedido_id"] or "",
                remocao_core.STATUS.get(item["pedido_status"], item["pedido_status"]),
                _data_curta(item["enviado_em"]),
                _data_curta(item["removido_em"]),
            ]
        )
    db.registrar_auditoria(
        "exportacao",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=alvo["id"],
        detalhe="Exportação CSV da linha do tempo.",
        ip=seguranca.ip_do_cliente(request),
    )
    return Response(
        content="\ufeff" + saida.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="monitoramento-metadados-{alvo["id"]}.csv"'
            )
        },
    )


@app.get("/linha-do-tempo.pdf")
def exportar_linha_do_tempo_pdf(request: Request, target_user_id: int = 0):
    """PDF com os mesmos metadados do CSV, para levar ao advogado."""
    alvo = _usuario_alvo_busca(request, target_user_id)
    indicadores = db.indicadores_remocao(alvo["id"])
    blocos = [
        "Conta: {} (@{})".format(
            alvo["public_name"] or alvo["username"], alvo["public_handle"] or ""
        ),
        "Links: {} | confirmados: {} | removidos: {} | taxa: {:.0%}".format(
            indicadores["total_links"],
            indicadores["confirmados"],
            indicadores["removidos"],
            indicadores["taxa_remocao"],
        ),
        "",
    ]
    for item in _exportacao_linhas(alvo["id"]):
        blocos.append(f"{item['dominio']} - {item['url']}")
        blocos.append(f"Titulo: {item['titulo']}")
        blocos.append(
            "Deteccao: {} | revisao: {} em {} | confirmacao: {}".format(
                _data_curta(item["detectado_em"]) or "-",
                revisao_core.STATUS.get(item["status_revisao"], item["status_revisao"]),
                _data_curta(item["revisado_em"]) or "-",
                _data_curta(item["confirmado_em"]) or "-",
            )
        )
        blocos.append(
            "Pedido: {} | enviado: {} | removido: {}".format(
                f"#{item['pedido_id']} ({remocao_core.STATUS.get(item['pedido_status'], item['pedido_status'])})"
                if item["pedido_id"]
                else "-",
                _data_curta(item["enviado_em"]) or "-",
                _data_curta(item["removido_em"]) or "-",
            )
        )
        blocos.append("")
    pdf = pdf_simples.gerar_pdf(
        "Linha do tempo e pedidos de remocao",
        pdf_simples.subtitulo_padrao(),
        blocos,
    )
    db.registrar_auditoria(
        "exportacao",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=alvo["id"],
        detalhe="Exportação PDF da linha do tempo.",
        ip=seguranca.ip_do_cliente(request),
    )
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="monitoramento-metadados-{alvo["id"]}.pdf"'
            )
        },
    )

# --- Fase R: autorizacao, console do operador e transparencia ---------------


def _pasta_contratos() -> Path:
    return Path(representacao_core.pasta_contratos())


def _salvar_pdf_contrato(arquivo: UploadFile) -> tuple[str, str]:
    """Guarda o PDF assinado na pasta privada do servidor.

    Nunca vai para `/static`: só sai por rota autenticada da criadora, do
    operador atribuído ou do admin.
    """
    if arquivo is None or not (arquivo.filename or "").strip():
        return "", ""
    nome = Path(arquivo.filename).name
    conteudo = arquivo.file.read(representacao_core.TAMANHO_MAXIMO_CONTRATO + 1)
    if len(conteudo) > representacao_core.TAMANHO_MAXIMO_CONTRATO:
        raise ValueError("O PDF passa de 10 MB.")
    if not conteudo.startswith(b"%PDF"):
        raise ValueError("O arquivo enviado não é um PDF.")
    destino = _pasta_contratos() / f"{uuid.uuid4().hex}.pdf"
    destino.write_bytes(conteudo)
    return destino.name, nome


def _modos_do_formulario(formulario) -> dict:
    return {
        item["chave"]: str(formulario.get(f"modo_{item['chave']}") or "").strip()
        for item in representacao_core.ESCOPOS
    }


def _autorizacao_da_criadora(request: Request, autorizacao_id: int):
    criadora_id = request.state.user["id"]
    autorizacao = db.obter_autorizacao(autorizacao_id, criadora_id)
    if autorizacao is None:
        raise HTTPException(status_code=404, detail="Autorização não encontrada.")
    return autorizacao


def _autorizacao_visivel(request: Request, autorizacao_id: int):
    """Criadora dona, operador atribuído ou admin."""
    usuario = request.state.user
    if usuario["role"] == "admin":
        autorizacao = db.obter_autorizacao(autorizacao_id)
    elif usuario["role"] == "operador":
        autorizacao = db.obter_autorizacao(autorizacao_id)
        if autorizacao and not db.criadora_atribuida(
            usuario["id"], autorizacao["criadora_id"]
        ):
            raise HTTPException(status_code=403, detail="Criadora não atribuída a você.")
    else:
        autorizacao = db.obter_autorizacao(autorizacao_id, usuario["id"])
    if autorizacao is None:
        raise HTTPException(status_code=404, detail="Autorização não encontrada.")
    return autorizacao


def _contexto_referencias(criadora_id: int) -> dict:
    """Contadores, consentimento, jobs e lista da base de referência (V1)."""
    return {
        "base_referencia": referencias_core.resumo(criadora_id),
        "referencias_lista": db.listar_referencias_imagem(
            criadora_id, incluir_inativas=True, limite=20
        ),
    }


def _contexto_autorizacao(request: Request, erro: str = "", mensagem: str = ""):
    criadora_id = request.state.user["id"]
    autorizacoes = db.listar_autorizacoes(criadora_id)
    # Uma autorização por criadora; revogada libera criar outra (D98).
    pode_criar = not any(item["status"] != "revogada" for item in autorizacoes)
    eventos = {
        item["id"]: db.listar_eventos_autorizacao(item["id"]) for item in autorizacoes
    }
    return {
        "titulo": "Autorização de representação",
        "autorizacoes": autorizacoes,
        "pode_criar": pode_criar,
        "eventos": eventos,
        "escopos": representacao_core.ESCOPOS,
        "modos": representacao_core.MODOS,
        "modos_padrao": representacao_core.modos_padrao(),
        "status_autorizacao": representacao_core.STATUS_AUTORIZACAO,
        "situacao": representacao_core.situacao_para_tela(criadora_id),
        "perfis": db.listar_perfis_monitorados(criadora_id),
        "operadores": db.operadores_da_criadora(criadora_id),
        "aviso_ciencia": representacao_core.AVISO_CIENCIA,
        "aviso_anonimato": representacao_core.AVISO_ANONIMATO,
        "aviso_contrato": representacao_core.AVISO_CONTRATO,
        "retencao_meses": representacao_core.meses_retencao_contrato(),
        "consentimentos": consentimento_core.situacao(criadora_id),
        "mensagem": mensagem,
        "erro": erro,
    }


@app.get("/autorizacao", response_class=HTMLResponse)
def autorizacao_da_criadora(request: Request, mensagem: str = "", erro: str = ""):
    """Contrato de representação: escopos, perfis, PDF e linha do tempo."""
    usuario = request.state.user
    if usuario["role"] == "operador":
        return RedirectResponse("/operador", status_code=303)
    if usuario["role"] == "cliente":
        return _ir_para_conta("autorizacao", erro, mensagem)
    return templates.TemplateResponse(
        request,
        "autorizacao.html",
        _contexto_autorizacao(request, erro, mensagem),
    )


@app.post("/autorizacao", dependencies=_csrf())
async def criar_autorizacao_da_criadora(request: Request):
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Só a criadora cria a autorização.")
    criadora_id = usuario["id"]
    existentes = db.listar_autorizacoes(criadora_id)
    if any(item["status"] != "revogada" for item in existentes):
        return RedirectResponse(
            "/autorizacao?erro="
            + quote(
                "Você já tem uma autorização. Edite a existente em vez de criar outra."
            ),
            status_code=303,
        )
    formulario = await request.form()
    escopo = formulario.getlist("escopo")
    perfis = formulario.getlist("perfil")
    versao = str(formulario.get("contrato_versao") or "").strip()
    referencia = str(formulario.get("contrato_referencia") or "").strip()
    if not escopo:
        return RedirectResponse(
            "/autorizacao?erro=" + quote("Ligue pelo menos um escopo."),
            status_code=303,
        )
    if not versao:
        return RedirectResponse(
            "/autorizacao?erro=" + quote("Informe a versão do contrato."),
            status_code=303,
        )
    autorizacao_id = db.criar_autorizacao(
        criadora_id,
        escopo,
        perfis,
        _modos_do_formulario(formulario),
        contrato_versao=versao,
        contrato_referencia=referencia,
        criado_por=criadora_id,
    )
    arquivo = formulario.get("arquivo")
    if getattr(arquivo, "filename", ""):
        try:
            caminho, nome = _salvar_pdf_contrato(arquivo)
        except ValueError as falha:
            return RedirectResponse(
                f"/autorizacao?erro={quote(str(falha))}", status_code=303
            )
        db.anexar_contrato(
            autorizacao_id,
            criadora_id,
            caminho,
            nome,
            contrato_versao=versao,
            contrato_referencia=referencia,
            ator=usuario,
        )
    db.registrar_auditoria(
        "autorizacao_criada",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe=(
            "Escopos: "
            + ", ".join(representacao_core.normalizar_escopo(escopo))
        ),
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
        autorizacao_id=autorizacao_id,
        autorizacao_versao=versao,
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Autorização criada. Falta assinar para valer.')}",
        status_code=303,
    )


@app.post("/autorizacao/{autorizacao_id}/escopo", dependencies=_csrf())
async def salvar_escopo_da_autorizacao(request: Request, autorizacao_id: int):
    usuario = request.state.user
    autorizacao = _autorizacao_da_criadora(request, autorizacao_id)
    formulario = await request.form()
    try:
        db.atualizar_escopo_autorizacao(
            autorizacao_id,
            usuario["id"],
            formulario.getlist("escopo"),
            formulario.getlist("perfil"),
            _modos_do_formulario(formulario),
            ator=usuario,
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/autorizacao?erro={quote(str(falha))}", status_code=303
        )
    db.registrar_auditoria(
        "autorizacao_escopo",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="Escopos, perfis e modos atualizados.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario["id"],
        autorizacao_id=autorizacao_id,
        autorizacao_versao=autorizacao.get("contrato_versao") or "",
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Escopos atualizados.')}", status_code=303
    )


@app.post("/autorizacao/{autorizacao_id}/contrato", dependencies=_csrf())
async def anexar_contrato_assinado(request: Request, autorizacao_id: int):
    usuario = request.state.user
    autorizacao = _autorizacao_da_criadora(request, autorizacao_id)
    formulario = await request.form()
    arquivo = formulario.get("arquivo")
    if not getattr(arquivo, "filename", ""):
        return RedirectResponse(
            "/autorizacao?erro=" + quote("Escolha o PDF assinado."), status_code=303
        )
    try:
        caminho, nome = _salvar_pdf_contrato(arquivo)
    except ValueError as falha:
        return RedirectResponse(
            f"/autorizacao?erro={quote(str(falha))}", status_code=303
        )
    db.anexar_contrato(
        autorizacao_id,
        usuario["id"],
        caminho,
        nome,
        contrato_versao=str(formulario.get("contrato_versao") or ""),
        contrato_referencia=str(formulario.get("contrato_referencia") or ""),
        ator=usuario,
    )
    db.registrar_auditoria(
        "autorizacao_contrato",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="PDF assinado anexado na pasta privada.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario["id"],
        autorizacao_id=autorizacao_id,
        autorizacao_versao=autorizacao.get("contrato_versao") or "",
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('PDF assinado anexado.')}", status_code=303
    )


@app.post("/autorizacao/{autorizacao_id}/assinar", dependencies=_csrf())
async def assinar_autorizacao_da_criadora(
    request: Request, autorizacao_id: int, tarefas: BackgroundTasks
):
    usuario = request.state.user
    autorizacao = _autorizacao_da_criadora(request, autorizacao_id)
    formulario = await request.form()
    ciencia = str(formulario.get("ciencia") or "").strip().lower()
    if ciencia not in {"1", "on", "true", "sim"}:
        return RedirectResponse(
            f"/autorizacao?erro={quote('Marque o aviso de ciência antes de assinar.')}",
            status_code=303,
        )
    resultado = db.assinar_autorizacao(
        autorizacao_id,
        usuario["id"],
        str(formulario.get("metodo_assinatura") or "upload_assinado"),
        contrato_versao=str(formulario.get("contrato_versao") or ""),
        contrato_referencia=str(formulario.get("contrato_referencia") or ""),
        ator=usuario,
    )
    if resultado is None:
        return RedirectResponse(
            "/autorizacao?erro="
            + quote("Só uma autorização pendente pode ser assinada."),
            status_code=303,
        )
    db.registrar_auditoria(
        "autorizacao_assinada",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="Aviso de ciência aceito e contrato assinado por fora do app.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario["id"],
        autorizacao_id=autorizacao_id,
        autorizacao_versao=resultado.get("contrato_versao") or "",
    )
    # Sem contrato a primeira busca não roda; ao ativar, ela começa aqui.
    if perfis_core.estado(usuario["id"])["concluido"]:
        _disparar_primeira_busca(usuario["id"], tarefas)
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Autorização ativa.')}", status_code=303
    )


def _mudar_status_autorizacao(
    request: Request, autorizacao_id: int, novo_status: str, motivo: str
):
    usuario = dict(request.state.user)
    autorizacao = _autorizacao_da_criadora(request, autorizacao_id)
    resultado = db.mudar_status_autorizacao(
        autorizacao_id, usuario["id"], novo_status, motivo, ator=usuario
    )
    if resultado is None:
        raise HTTPException(status_code=404, detail="Autorização não encontrada.")
    for operador in db.operadores_da_criadora(usuario["id"]):
        db.criar_notificacao_operador(
            operador["id"],
            f"autorizacao_{novo_status}",
            f"A criadora {usuario.get('username') or usuario['id']} mudou a autorização"
            f" {autorizacao_id} para {novo_status}."
            f" {resultado['canceladas']} ação(ões) na fila foram canceladas.",
            usuario["id"],
        )
    db.registrar_auditoria(
        f"autorizacao_{novo_status}",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe=(
            f"{resultado['canceladas']} ação(ões) cancelada(s)."
            f" Motivo: {motivo or 'não informado'}."
        ),
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario["id"],
        autorizacao_id=autorizacao_id,
        autorizacao_versao=autorizacao.get("contrato_versao") or "",
        resultado=novo_status,
    )
    texto = (
        "Autorização suspensa e fila cancelada."
        if novo_status == "suspensa"
        else "Autorização revogada e fila cancelada."
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote(texto)}", status_code=303
    )


@app.post("/autorizacao/{autorizacao_id}/suspender", dependencies=_csrf())
def suspender_autorizacao(request: Request, autorizacao_id: int, motivo: str = Form("")):
    return _mudar_status_autorizacao(request, autorizacao_id, "suspensa", motivo)


@app.post("/autorizacao/{autorizacao_id}/reativar", dependencies=_csrf())
def reativar_autorizacao(request: Request, autorizacao_id: int, motivo: str = Form("")):
    usuario = dict(request.state.user)
    resultado = db.mudar_status_autorizacao(
        autorizacao_id, usuario["id"], "ativa", motivo, ator=usuario
    )
    if resultado is None:
        raise HTTPException(status_code=404, detail="Autorização não encontrada.")
    db.registrar_auditoria(
        "autorizacao_reativada",
        actor=usuario,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe=motivo or "Suspensão levantada pela criadora.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=usuario["id"],
        autorizacao_id=autorizacao_id,
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Autorização reativada.')}", status_code=303
    )


@app.post("/autorizacao/{autorizacao_id}/revogar", dependencies=_csrf())
def revogar_autorizacao(request: Request, autorizacao_id: int, motivo: str = Form("")):
    return _mudar_status_autorizacao(request, autorizacao_id, "revogada", motivo)


@app.post("/consentimento/{tipo}", dependencies=_csrf())
async def registrar_consentimento_da_criadora(request: Request, tipo: str):
    """A criadora aceita um dos consentimentos de imagem/rosto."""
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(
            status_code=403, detail="O operador registra pelo console, em nome dela."
        )
    if not consentimento_core.normalizar_tipo(tipo):
        raise HTTPException(status_code=404, detail="Consentimento desconhecido.")
    formulario = await request.form()
    aceite = str(formulario.get("aceite") or "").strip().lower()
    titularidade = str(formulario.get("titularidade") or "").strip().lower()
    if aceite not in {"1", "on", "true", "sim"}:
        return RedirectResponse(
            "/autorizacao?erro="
            + quote("Marque a caixa de aceite antes de registrar o consentimento."),
            status_code=303,
        )
    try:
        consentimento_core.registrar(
            usuario["id"],
            tipo,
            ator=usuario,
            metodo="propria_criadora",
            titularidade=titularidade in {"1", "on", "true", "sim"},
        )
    except ValueError as falha:
        return RedirectResponse(
            f"/autorizacao?erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Consentimento registrado. Você pode suspender ou revogar quando quiser.')}",
        status_code=303,
    )


@app.post("/consentimento/{tipo}/suspender", dependencies=_csrf())
def suspender_consentimento(
    request: Request, tipo: str, motivo: str = Form("")
):
    usuario = dict(request.state.user)
    if not consentimento_core.suspender(
        usuario["id"], tipo, ator=usuario, motivo=motivo
    ):
        return RedirectResponse(
            "/autorizacao?erro=" + quote("Não há consentimento ativo para suspender."),
            status_code=303,
        )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Consentimento suspenso. Nada mais é usado com ele.')}",
        status_code=303,
    )


@app.post("/consentimento/{tipo}/reativar", dependencies=_csrf())
def reativar_consentimento(
    request: Request, tipo: str, motivo: str = Form("")
):
    usuario = dict(request.state.user)
    if not consentimento_core.reativar(
        usuario["id"], tipo, ator=usuario, motivo=motivo
    ):
        return RedirectResponse(
            "/autorizacao?erro="
            + quote("Só um consentimento suspenso pode ser reativado."),
            status_code=303,
        )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote('Consentimento reativado.')}", status_code=303
    )


@app.post("/consentimento/{tipo}/revogar", dependencies=_csrf())
def revogar_consentimento(
    request: Request, tipo: str, motivo: str = Form("")
):
    usuario = dict(request.state.user)
    resultado = consentimento_core.revogar(
        usuario["id"], tipo, ator=usuario, motivo=motivo
    )
    if resultado is None:
        return RedirectResponse(
            "/autorizacao?erro=" + quote("Não há consentimento ativo para revogar."),
            status_code=303,
        )
    texto = (
        f"Consentimento revogado. {resultado['canceladas']} tarefa(s) cancelada(s) "
        f"e {resultado['apagado']} referência(s) apagada(s)."
        if not resultado["agendado"]
        else "Consentimento revogado. O apagamento será feito no prazo informado."
    )
    return RedirectResponse(
        f"/autorizacao?mensagem={quote(texto)}", status_code=303
    )


@app.post("/consentimento/{tipo}/apagar", dependencies=_csrf())
def apagar_base_consentimento(request: Request, tipo: str):
    usuario = dict(request.state.user)
    if not consentimento_core.normalizar_tipo(tipo):
        raise HTTPException(status_code=404, detail="Consentimento desconhecido.")
    quantidade = consentimento_core.apagar(usuario["id"], tipo, ator=usuario)
    return RedirectResponse(
        f"/autorizacao?mensagem={quote(f'{quantidade} referência(s) apagada(s). Nenhuma foto é guardada por aqui.')}",
        status_code=303,
    )


# --- Base de referência da criadora (card V1) -------------------------------


async def _receber_referencia(
    criadora_id: int,
    arquivo: UploadFile,
    *,
    origem: str,
    ator: dict,
    em_nome_de: int,
    background_tasks: BackgroundTasks,
) -> str:
    """Valida pelo conteúdo real e manda imagem (na hora) ou vídeo (fila)."""
    dados = await arquivo.read(referencias_core.limite_video_bytes() + 1)
    if not dados:
        raise referencias_core.ErroMidia("Escolha um arquivo para enviar.")
    tipo = referencias_core.detectar_tipo(dados)
    if tipo == "imagem":
        resultado = referencias_core.adicionar_imagem(
            criadora_id,
            dados,
            origem=origem,
            ator=ator,
            em_nome_de=em_nome_de,
        )
        if resultado["duplicada"]:
            return "Essa imagem já estava na base de referência."
        return "Imagem adicionada à base de referência."
    if tipo == "video":
        job_id = referencias_core.enfileirar_video(
            criadora_id,
            dados,
            origem=origem,
            ator=ator,
            em_nome_de=em_nome_de,
        )
        background_tasks.add_task(
            referencias_core.processar_job,
            job_id,
            ator=ator,
            em_nome_de=em_nome_de,
        )
        return "Vídeo recebido. Os quadros entram na base em instantes."
    raise referencias_core.ErroMidia(
        "Formato não aceito. Envie JPG, PNG, WEBP, MP4 ou MOV."
    )


@app.post("/conta/imagens", dependencies=_csrf())
async def adicionar_referencia_da_criadora(
    request: Request, background_tasks: BackgroundTasks, arquivo: UploadFile = File(...)
):
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    try:
        texto = await _receber_referencia(
            usuario["id"],
            arquivo,
            origem="upload_criadora",
            ator=dict(usuario),
            em_nome_de=usuario["id"],
            background_tasks=background_tasks,
        )
    except referencias_core.SemConsentimento as erro:
        return _ir_para_conta("imagens", erro=str(erro))
    except referencias_core.ErroMidia as erro:
        return _ir_para_conta("imagens", erro=str(erro))
    return _ir_para_conta("imagens", mensagem=texto)


@app.post("/conta/imagens/apagar", dependencies=_csrf())
def apagar_referencias_da_criadora(request: Request):
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    quantidade = referencias_core.apagar_tudo(
        usuario["id"], ator=dict(usuario), em_nome_de=usuario["id"]
    )
    return _ir_para_conta(
        "imagens",
        mensagem=f"{quantidade} referência(s) apagada(s). Nenhuma foto é guardada.",
    )


@app.post("/conta/imagens/perfil", dependencies=_csrf())
def ler_imagens_do_perfil_da_criadora(request: Request, tarefas: BackgroundTasks):
    """A criadora pede a leitura do @ dela sem depender do operador (D142)."""
    usuario = request.state.user
    if usuario["role"] == "operador":
        raise HTTPException(status_code=403, detail="Use o console do operador.")
    try:
        job_id = referencias_core.enfileirar_perfil(
            usuario["id"], ator=dict(usuario), em_nome_de=usuario["id"]
        )
    except referencias_core.SemConsentimento as erro:
        return _ir_para_conta("imagens", erro=str(erro))
    except referencias_core.ErroMidia as erro:
        return _ir_para_conta("imagens", erro=str(erro))
    tarefas.add_task(
        referencias_core.processar_job,
        job_id,
        ator=dict(usuario),
        em_nome_de=usuario["id"],
    )
    return _ir_para_conta(
        "imagens",
        mensagem="Lendo as fotos públicas do perfil. A base atualiza em instantes.",
    )


@app.post("/operador/referencias", dependencies=_operador_csrf())
async def operador_adicionar_referencia(
    request: Request,
    background_tasks: BackgroundTasks,
    criadora_id: int = Form(...),
    arquivo: UploadFile = File(...),
):
    usuario = request.state.user
    _criadora_do_operador(request, criadora_id)
    destino = f"/operador?criadora_id={criadora_id}"
    try:
        texto = await _receber_referencia(
            criadora_id,
            arquivo,
            origem="upload_operador",
            ator=dict(usuario),
            em_nome_de=criadora_id,
            background_tasks=background_tasks,
        )
    except referencias_core.SemConsentimento as erro:
        return RedirectResponse(
            f"{destino}&erro={quote(str(erro))}", status_code=303
        )
    except referencias_core.ErroMidia as erro:
        return RedirectResponse(
            f"{destino}&erro={quote(str(erro))}", status_code=303
        )
    return RedirectResponse(f"{destino}&mensagem={quote(texto)}", status_code=303)


@app.post("/operador/referencias/perfil", dependencies=_operador_csrf())
def operador_importar_referencias_do_perfil(
    request: Request, background_tasks: BackgroundTasks, criadora_id: int = Form(...)
):
    usuario = request.state.user
    _criadora_do_operador(request, criadora_id)
    destino = f"/operador?criadora_id={criadora_id}"
    try:
        job_id = referencias_core.enfileirar_perfil(
            criadora_id, ator=dict(usuario), em_nome_de=criadora_id
        )
    except referencias_core.SemConsentimento as erro:
        return RedirectResponse(
            f"{destino}&erro={quote(str(erro))}", status_code=303
        )
    except referencias_core.ErroMidia as erro:
        return RedirectResponse(
            f"{destino}&erro={quote(str(erro))}", status_code=303
        )
    background_tasks.add_task(
        referencias_core.processar_job,
        job_id,
        ator=dict(usuario),
        em_nome_de=criadora_id,
    )
    return RedirectResponse(
        f"{destino}&mensagem={quote('Lendo as imagens públicas do perfil. Os contadores atualizam em instantes.')}",
        status_code=303,
    )


@app.post("/operador/imagens-candidatos/processar", dependencies=_operador_csrf())
def operador_processar_imagens_candidatos(
    request: Request, background_tasks: BackgroundTasks, criadora_id: int = Form(...)
):
    """Coloca a fila de imagens dos candidatos para andar (prioridade média)."""
    _criadora_do_operador(request, criadora_id)
    destino = f"/operador?criadora_id={criadora_id}"
    resumo = candidatos_imagem_core.resumo(criadora_id)
    if not resumo["consentimento"]["ok"]:
        return RedirectResponse(
            f"{destino}&erro={quote('Sem consentimento de imagem ativo para esta criadora.')}",
            status_code=303,
        )
    if not resumo["coletor_ativo"]:
        return RedirectResponse(
            f"{destino}&erro={quote('Ligue o coletor antes de baixar imagens.')}",
            status_code=303,
        )
    background_tasks.add_task(
        candidatos_imagem_core.processar_pendentes, criadora_id
    )
    return RedirectResponse(
        f"{destino}&mensagem={quote('Coletando as imagens dos candidatos. Os contadores atualizam em instantes.')}",
        status_code=303,
    )


@app.post("/operador/referencias/{referencia_id}/desativar", dependencies=_operador_csrf())
def operador_desativar_referencia(
    request: Request, referencia_id: int, criadora_id: int = Form(...)
):
    _criadora_do_operador(request, criadora_id)
    feito = referencias_core.desativar(
        criadora_id, referencia_id, ator=dict(request.state.user)
    )
    destino = f"/operador?criadora_id={criadora_id}"
    if not feito:
        return RedirectResponse(
            f"{destino}&erro={quote('Referência não encontrada.')}", status_code=303
        )
    return RedirectResponse(
        f"{destino}&mensagem={quote('Referência desativada.')}", status_code=303
    )


@app.post("/operador/referencias/{referencia_id}/apagar", dependencies=_operador_csrf())
def operador_apagar_referencia(
    request: Request, referencia_id: int, criadora_id: int = Form(...)
):
    _criadora_do_operador(request, criadora_id)
    feito = referencias_core.apagar_referencia(
        criadora_id, referencia_id, ator=dict(request.state.user)
    )
    destino = f"/operador?criadora_id={criadora_id}"
    if not feito:
        return RedirectResponse(
            f"{destino}&erro={quote('Referência não encontrada.')}", status_code=303
        )
    return RedirectResponse(
        f"{destino}&mensagem={quote('Hashes da referência apagados.')}", status_code=303
    )


@app.post("/operador/consentimento/{criadora_id}/{tipo}", dependencies=_operador_csrf())
def operador_registrar_consentimento(
    request: Request,
    criadora_id: int,
    tipo: str,
    referencia: str = Form(""),
    confirmacao: str = Form(""),
):
    """Operador registra a pedido da criadora, com a referência do pedido."""
    usuario = dict(request.state.user)
    if usuario["role"] != "admin" and not db.criadora_atribuida(
        usuario["id"], criadora_id
    ):
        raise HTTPException(status_code=403, detail="Criadora não atribuída a você.")
    destino = f"/operador?criadora_id={criadora_id}"
    if confirmacao not in {"1", "on", "true", "sim"}:
        return RedirectResponse(
            f"{destino}&erro={quote('Confirme que a criadora autorizou o uso das imagens dela.')}",
            status_code=303,
        )
    if not (referencia or "").strip():
        return RedirectResponse(
            f"{destino}&erro={quote('Informe a referência do pedido da criadora.')}",
            status_code=303,
        )
    try:
        consentimento_core.registrar(
            criadora_id,
            tipo,
            ator=usuario,
            em_nome_de=criadora_id,
            metodo="operador_a_pedido",
            referencia=referencia,
            titularidade=True,
        )
    except ValueError as falha:
        return RedirectResponse(
            f"{destino}&erro={quote(str(falha))}", status_code=303
        )
    return RedirectResponse(
        f"{destino}&mensagem={quote('Consentimento registrado em nome da criadora, com a referência do pedido.')}",
        status_code=303,
    )


@app.get("/autorizacao/{autorizacao_id}/contrato.pdf")
def baixar_contrato(request: Request, autorizacao_id: int):
    autorizacao = _autorizacao_visivel(request, autorizacao_id)
    if not autorizacao.get("contrato_arquivo"):
        raise HTTPException(status_code=404, detail="Contrato não anexado.")
    caminho = _pasta_contratos() / Path(autorizacao["contrato_arquivo"]).name
    if not caminho.is_file():
        raise HTTPException(status_code=404, detail="Arquivo do contrato não encontrado.")
    db.registrar_auditoria(
        "contrato_acesso",
        actor=request.state.user,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="PDF assinado baixado.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=autorizacao["criadora_id"],
        autorizacao_id=autorizacao_id,
        autorizacao_versao=autorizacao.get("contrato_versao") or "",
    )
    return FileResponse(caminho, media_type="application/pdf")


@app.get("/autorizacao/{autorizacao_id}/exportar.csv")
def exportar_autorizacao_csv(request: Request, autorizacao_id: int):
    autorizacao = _autorizacao_visivel(request, autorizacao_id)
    eventos = db.listar_eventos_autorizacao(autorizacao_id)
    saida = io.StringIO()
    escritor = csv.writer(saida)
    escritor.writerow(["data", "tipo", "autor", "em_nome_de", "detalhe"])
    for evento in eventos:
        escritor.writerow(
            [
                evento.get("criado_em"),
                evento.get("tipo"),
                evento.get("ator_label"),
                evento.get("em_nome_de"),
                evento.get("detalhe"),
            ]
        )
    db.registrar_auditoria(
        "autorizacao_exportada",
        actor=request.state.user,
        alvo_tipo="autorizacao",
        alvo_id=autorizacao_id,
        detalhe="Exportação só de metadados (CSV).",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=autorizacao["criadora_id"],
        autorizacao_id=autorizacao_id,
    )
    return Response(
        content=saida.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="autorizacao-{autorizacao_id}.csv"'
            )
        },
    )

@app.get("/acompanhar", response_class=HTMLResponse)
def acompanhar(request: Request, mensagem: str = ""):
    """Acompanhamento somente leitura: pedidos, prazos e o que já aconteceu."""
    usuario = request.state.user
    if usuario["role"] == "operador":
        return RedirectResponse("/operador", status_code=303)
    criadora_id = usuario["id"]
    pedidos = _pedidos_com_prazo(db.listar_pedidos_remocao(criadora_id))
    return templates.TemplateResponse(
        request,
        "acompanhar.html",
        {
            "titulo": "Acompanhar",
            "pedidos": pedidos,
            "status_nomes": remocao_core.STATUS,
            "eventos": dashboard_core.eventos_recentes(
                db.dados_linha_do_tempo(criadora_id), limite=20
            ),
            "whatsapp_equipe": _link_whatsapp(
                "Preciso de ajuda com o meu monitoramento"
            ),
            "mensagem": mensagem,
        },
    )


@app.get("/precisa-de-voce", response_class=HTMLResponse)
def precisa_de_voce(request: Request, mensagem: str = "", erro: str = ""):
    """Poucos itens: confirmar perfis, decidir mídia, aprovar e responder."""
    usuario = request.state.user
    criadora_id = usuario["id"]
    perfis = [dict(item) for item in db.listar_perfis_monitorados(criadora_id)]
    pendencias = db.contar_pendencias_criadora(criadora_id)
    revisao = db.contar_painel_revisao(criadora_id, pontuacao.limiar_revisao())
    aprovacoes = [
        acao
        for acao in db.listar_acoes_remocao(criadora_id)
        if acao.get("status") == "a_enviar"
        and acao.get("aprovacao_status") == "pendente"
    ]
    return templates.TemplateResponse(
        request,
        "precisa_de_voce.html",
        {
            "titulo": "Precisa de você",
            "situacao": representacao_core.situacao_para_tela(criadora_id),
            "perfis_para_confirmar": representacao_core.perfis_para_confirmar(perfis),
            "lembrete_dias": db.dias_lembrete_perfis(),
            "perfis": perfis,
            "pendencias": pendencias,
            "revisao": revisao,
            "aprovacoes": aprovacoes,
            "pedidos_operador": db.listar_pedidos_acao(
                criadora_id, status="aberto", origem="operador"
            ),
            "pedidos_criadora": db.listar_pedidos_acao(
                criadora_id, status="aberto", origem="criadora"
            ),
            "escopos_rotulos": {
                item["chave"]: item["rotulo"] for item in representacao_core.ESCOPOS
            },
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/perfis/confirmar", dependencies=_csrf())
def confirmar_perfis_da_criadora(request: Request):
    criadora_id = request.state.user["id"]
    confirmados = db.confirmar_perfis_criadora(
        criadora_id, db.dias_lembrete_perfis()
    )
    db.registrar_auditoria(
        "perfis_confirmados",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=criadora_id,
        detalhe=f"{confirmados} perfil(is) confirmado(s) pela criadora.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
    )
    return RedirectResponse(
        f"/precisa-de-voce?mensagem={quote('Perfis confirmados. O lembrete reiniciou.')}",
        status_code=303,
    )


@app.post("/pedir-acao", dependencies=_csrf())
def pedir_acao_ao_operador(
    request: Request,
    descricao: str = Form(...),
    alvo_tipo: str = Form(""),
    alvo_id: str = Form(""),
    voltar_para: str = Form("/precisa-de-voce"),
):
    """Pedido avulso da criadora: registrado com data e autor, fora do escopo."""
    criadora_id = request.state.user["id"]
    if not descricao.strip():
        raise HTTPException(status_code=400, detail="Descreva o pedido.")
    db.criar_pedido_acao(
        criadora_id, criadora_id, "criadora", descricao, alvo_tipo, alvo_id
    )
    db.notificar_operadores_da_criadora(
        criadora_id,
        "pedido_criadora",
        "A criadora pediu uma ação avulsa. Veja em Precisa de você.",
    )
    db.registrar_auditoria(
        "pedido_acao",
        actor=request.state.user,
        alvo_tipo=alvo_tipo or "usuario",
        alvo_id=alvo_id or criadora_id,
        detalhe=descricao.strip()[:500],
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
    )
    destino = voltar_para if voltar_para.startswith("/") else "/precisa-de-voce"
    return RedirectResponse(
        f"{destino}?mensagem={quote('Pedido registrado. O operador vai responder.')}",
        status_code=303,
    )


@app.post("/pedido-acao/{pedido_id}/responder", dependencies=_operador_csrf())
def responder_pedido_da_criadora(
    request: Request,
    pedido_id: int,
    resposta: str = Form(""),
    status: str = Form("atendido"),
):
    usuario = dict(request.state.user)
    pedidos = [
        item
        for item in db.listar_pedidos_acao(status="aberto", limite=200)
        if item["id"] == pedido_id
    ]
    if not pedidos:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    pedido = pedidos[0]
    if usuario["role"] != "admin" and not db.criadora_atribuida(
        usuario["id"], pedido["criadora_id"]
    ):
        raise HTTPException(status_code=403, detail="Criadora não atribuída a você.")
    db.responder_pedido_acao(pedido_id, resposta, status)
    db.criar_pedido_acao(
        pedido["criadora_id"],
        usuario["id"],
        "operador",
        f"Resposta ao pedido #{pedido_id}: {resposta}".strip(),
        "pedido_acao",
        pedido_id,
    )
    db.registrar_auditoria(
        "pedido_acao_resposta",
        actor=usuario,
        alvo_tipo="pedido_acao",
        alvo_id=pedido_id,
        detalhe=(resposta or "")[:500],
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=pedido["criadora_id"],
    )
    return RedirectResponse(
        f"/operador?mensagem={quote('Resposta registrada.')}", status_code=303
    )


@app.post("/aprovacao/{acao_id}", dependencies=_csrf())
def aprovar_acao_da_criadora(request: Request, acao_id: int):
    """Aprovação explícita da criadora para as ações de maior impacto."""
    criadora_id = request.state.user["id"]
    acao = db.obter_acao_remocao(criadora_id, acao_id)
    if acao is None:
        raise HTTPException(status_code=404, detail="Ação não encontrada.")
    pedido = db.obter_pedido_remocao(criadora_id, acao["pedido_id"])
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    avaliacao = representacao_core.avaliacao_da_acao(
        criadora_id,
        acao["camada"],
        urls=[item["url"] for item in pedido.get("itens") or []],
    )
    if not avaliacao["ok"]:
        return RedirectResponse(
            f"/precisa-de-voce?erro={quote(avaliacao['mensagem'])}", status_code=303
        )
    db.aprovar_acao(
        criadora_id,
        acao_id,
        request.state.user,
        avaliacao["autorizacao"],
        nota="Aprovação explícita da criadora.",
    )
    db.registrar_auditoria(
        "acao_aprovada",
        actor=request.state.user,
        alvo_tipo="acao",
        alvo_id=acao_id,
        detalhe=f"Aprovação de {acao['camada']} no pedido {acao['pedido_id']}.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
        autorizacao_id=avaliacao["autorizacao"]["id"],
        autorizacao_versao=avaliacao["autorizacao"].get("contrato_versao") or "",
        camada=acao["camada"],
        canal=acao.get("canal") or "",
        resultado="aprovada",
    )
    return RedirectResponse(
        f"/precisa-de-voce?mensagem={quote('Ação aprovada.')}", status_code=303
    )


@app.get("/operador", response_class=HTMLResponse)
def console_do_operador(
    request: Request,
    criadora_id: int = 0,
    mensagem: str = "",
    erro: str = "",
):
    """Fila por criadora e prazo, com a trava visível item a item."""
    usuario = request.state.user
    if usuario["role"] == "admin":
        criadoras = [
            dict(item)
            for item in db.listar_usuarios()
            if item["role"] in {"cliente", "admin"}
        ]
        fila = db.listar_fila_operador(usuario["id"], todas=True)
    else:
        criadoras = db.criadoras_do_operador(usuario["id"])
        fila = db.listar_fila_operador(usuario["id"])
    linhas = []
    for item in fila:
        if criadora_id and item["criadora_id"] != criadora_id:
            continue
        pedido = db.obter_pedido_remocao(item["criadora_id"], item["pedido_id"])
        urls = [parte["url"] for parte in (pedido or {}).get("itens") or []]
        item["avaliacao"] = representacao_core.avaliacao_da_acao(
            item["criadora_id"], item["camada"], urls=urls
        )
        item["pedido"] = pedido
        linhas.append(item)
    return templates.TemplateResponse(
        request,
        "operador_console.html",
        {
            "titulo": "Console do operador",
            "criadoras": criadoras,
            "criadora_id": criadora_id,
            "linhas": linhas,
            "indicadores": db.indicadores_operador(usuario["id"]),
            "notificacoes": db.listar_notificacoes_operador(usuario["id"]),
            "pedidos": db.listar_pedidos_acao(status="aberto", limite=200),
            "escopos_rotulos": {
                item["chave"]: item["rotulo"] for item in representacao_core.ESCOPOS
            },
            "status_escada": escada_core.STATUS,
            "motivos_bloqueio": representacao_core.MOTIVOS_BLOQUEIO,
            "consentimentos_operador": (
                consentimento_core.situacao(criadora_id) if criadora_id else None
            ),
            "base_referencia": (
                referencias_core.resumo(criadora_id) if criadora_id else None
            ),
            "imagens_candidatos": (
                candidatos_imagem_core.resumo(criadora_id) if criadora_id else None
            ),
            "referencias_lista": (
                db.listar_referencias_imagem(
                    criadora_id, incluir_inativas=True, limite=20
                )
                if criadora_id
                else []
            ),
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/operador/acao/{acao_id}/enviar", dependencies=_operador_csrf())
def registrar_envio_do_operador(
    request: Request, acao_id: int, resultado: str = Form("enviado"), nota: str = Form("")
):
    """Registra o envio que o operador fez por fora, com a trava reavaliada."""
    usuario = dict(request.state.user)
    criadora_id = 0
    if usuario["role"] == "admin":
        with db.conexao() as conn:
            linha = conn.execute(
                "SELECT criadora_id FROM acao_remocao WHERE id = ?", (acao_id,)
            ).fetchone()
        if linha:
            criadora_id = linha["criadora_id"]
    else:
        for criadora in db.criadoras_do_operador(usuario["id"]):
            if db.obter_acao_remocao(criadora["id"], acao_id):
                criadora_id = criadora["id"]
                break
    if not criadora_id:
        raise HTTPException(
            status_code=404, detail="Ação não encontrada nas suas criadoras."
        )
    acao = db.obter_acao_remocao(criadora_id, acao_id)
    pedido = db.obter_pedido_remocao(criadora_id, acao["pedido_id"])
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    avaliacao = representacao_core.avaliacao_da_acao(
        criadora_id,
        acao["camada"],
        urls=[item["url"] for item in pedido.get("itens") or []],
    )
    if not avaliacao["ok"]:
        db.registrar_auditoria(
            "envio_bloqueado",
            actor=usuario,
            alvo_tipo="acao",
            alvo_id=acao_id,
            detalhe=avaliacao["mensagem"],
            ip=seguranca.ip_do_cliente(request),
            em_nome_de=criadora_id,
            camada=acao["camada"],
            canal=acao.get("canal") or "",
            resultado="bloqueado",
        )
        return RedirectResponse(
            f"/operador?erro={quote(avaliacao['mensagem'])}", status_code=303
        )
    if avaliacao["exige_aprovacao"] and acao.get("aprovacao_status") != "aprovada":
        return RedirectResponse(
            f"/operador?erro={quote(representacao_core.MOTIVOS_BLOQUEIO['aprovacao'])}",
            status_code=303,
        )
    db.marcar_acao_enviada_pelo_operador(
        criadora_id, acao_id, usuario, avaliacao["autorizacao"], resultado, nota
    )
    db.registrar_auditoria(
        "envio_representacao",
        actor=usuario,
        alvo_tipo="acao",
        alvo_id=acao_id,
        detalhe=(
            f"Envio registrado para {acao['degrau']} ({acao.get('canal')})."
            f" {nota}"
        ).strip(),
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
        autorizacao_id=avaliacao["autorizacao"]["id"],
        autorizacao_versao=avaliacao["autorizacao"].get("contrato_versao") or "",
        camada=acao["camada"],
        canal=acao.get("canal") or "",
        resultado=resultado,
    )
    return RedirectResponse(
        f"/operador?mensagem={quote('Envio registrado em nome da criadora.')}",
        status_code=303,
    )


@app.post("/operador/perfis/{perfil_id}/conferir", dependencies=_operador_csrf())
def conferir_perfil_monitorado(
    request: Request,
    perfil_id: int,
    criadora_id: int = Form(0),
    como: str = Form("manual"),
):
    """Conferência manual do operador: data, como e quem. Sem código na bio."""
    usuario = dict(request.state.user)
    if not criadora_id:
        raise HTTPException(status_code=400, detail="Informe a criadora.")
    _criadora_do_operador(request, criadora_id)
    db.registrar_conferencia_perfil(
        perfil_id,
        criadora_id,
        usuario.get("username") or usuario.get("public_name") or "",
        como,
    )
    db.registrar_auditoria(
        "perfil_conferido",
        actor=usuario,
        alvo_tipo="perfil",
        alvo_id=perfil_id,
        detalhe="Conferência manual do operador.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
        resultado=como,
    )
    return RedirectResponse(
        f"/operador?mensagem={quote('Perfil conferido.')}", status_code=303
    )


@app.post("/operador/notificacoes/{notificacao_id}/ler", dependencies=_operador_csrf())
def ler_notificacao_do_operador(request: Request, notificacao_id: int):
    db.marcar_notificacao_lida(notificacao_id, request.state.user["id"])
    return RedirectResponse("/operador", status_code=303)


@app.get(
    "/admin/atribuicoes",
    response_class=HTMLResponse,
    dependencies=[Depends(exigir_admin)],
)
def atribuicoes_do_operador(request: Request, mensagem: str = "", erro: str = ""):
    return templates.TemplateResponse(
        request,
        "admin_atribuicoes.html",
        {
            "titulo": "Atribuições do operador",
            "atribuicoes": db.listar_atribuicoes(),
            "operadores": db.listar_operadores(),
            "criadoras": [
                dict(item)
                for item in db.listar_usuarios()
                if item["role"] in {"cliente", "admin"}
            ],
            "mensagem": mensagem,
            "erro": erro,
        },
    )


@app.post("/admin/atribuicoes", dependencies=_admin_csrf())
def criar_atribuicao(
    request: Request, operador_id: int = Form(...), criadora_id: int = Form(...)
):
    try:
        criada = db.atribuir_operador(operador_id, criadora_id)
    except ValueError as falha:
        return RedirectResponse(
            f"/admin/atribuicoes?erro={quote(str(falha))}", status_code=303
        )
    if criada:
        db.registrar_auditoria(
            "atribuicao_criada",
            actor=request.state.user,
            alvo_tipo="usuario",
            alvo_id=criadora_id,
            detalhe=f"Operador {operador_id} atribuído à criadora {criadora_id}.",
            ip=seguranca.ip_do_cliente(request),
            em_nome_de=criadora_id,
        )
    texto = "Atribuição salva." if criada else "Essa atribuição já existia."
    return RedirectResponse(
        f"/admin/atribuicoes?mensagem={quote(texto)}", status_code=303
    )


@app.post("/admin/atribuicoes/remover", dependencies=_admin_csrf())
def excluir_atribuicao(
    request: Request, operador_id: int = Form(...), criadora_id: int = Form(...)
):
    db.remover_atribuicao(operador_id, criadora_id)
    db.registrar_auditoria(
        "atribuicao_removida",
        actor=request.state.user,
        alvo_tipo="usuario",
        alvo_id=criadora_id,
        detalhe=f"Operador {operador_id} removido da criadora {criadora_id}.",
        ip=seguranca.ip_do_cliente(request),
        em_nome_de=criadora_id,
    )
    return RedirectResponse(
        "/admin/atribuicoes?mensagem=" + quote("Atribuição removida."), status_code=303
    )
