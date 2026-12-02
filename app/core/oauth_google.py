"""Entrada com Google (OAuth 2.0 + OpenID Connect) sem dependencia nova.

O fluxo e o authorization code com PKCE. O navegador sai por um link em
/entrar-google (nao por formulario: o CSP da aplicacao usa
``form-action 'self'``) e volta em /auth/google/callback, onde o servidor
troca o codigo pelo token e le o perfil. Quem confirma o e-mail e o proprio
Google (``email_verified``); o app pede so os escopos ``openid email
profile`` e nao guarda o token.

Credenciais: ``GOOGLE_CLIENT_ID`` e ``GOOGLE_CLIENT_SECRET`` (Google Cloud >
APIs e servicos > Credenciais > ID do cliente OAuth). O endereco de retorno e
``APP_BASE_URL`` + ``/auth/google/callback``, ou ``GOOGLE_REDIRECT_URI``
quando o proxy usa outro dominio.
"""

import base64
import hashlib
import os
import secrets
from urllib.parse import urlencode

import httpx

AUTORIZACAO_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
ESCOPO = "openid email profile"
TEMPO_LIMITE = 10


class ErroGoogle(Exception):
    """Falha ao falar com o Google ou resposta inesperada."""


def client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def client_secret() -> str:
    return os.getenv("GOOGLE_CLIENT_SECRET", "").strip()


def configurado() -> bool:
    return bool(client_id() and client_secret())


def url_retorno() -> str:
    propria = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if propria:
        return propria
    return (
        os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")
        + "/auth/google/callback"
    )


def novo_estado() -> tuple[str, str, str]:
    """Devolve (state, code_verifier, code_challenge) para uma tentativa."""
    estado = secrets.token_urlsafe(24)
    verificador = secrets.token_urlsafe(48)
    resumo = hashlib.sha256(verificador.encode("utf-8")).digest()
    desafio = base64.urlsafe_b64encode(resumo).rstrip(b"=").decode("ascii")
    return estado, verificador, desafio


def url_autorizacao(estado: str, desafio: str) -> str:
    parametros = {
        "client_id": client_id(),
        "redirect_uri": url_retorno(),
        "response_type": "code",
        "scope": ESCOPO,
        "state": estado,
        "code_challenge": desafio,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTORIZACAO_URL}?{urlencode(parametros)}"


def trocar_codigo(codigo: str, verificador: str) -> str:
    """Troca o code pelo access_token. Devolve so o token, nunca o guarda."""
    try:
        resposta = httpx.post(
            TOKEN_URL,
            data={
                "client_id": client_id(),
                "client_secret": client_secret(),
                "code": codigo,
                "code_verifier": verificador,
                "grant_type": "authorization_code",
                "redirect_uri": url_retorno(),
            },
            timeout=TEMPO_LIMITE,
        )
        resposta.raise_for_status()
        dados = resposta.json()
    except (httpx.HTTPError, ValueError) as erro:
        raise ErroGoogle("Nao foi possivel confirmar o codigo no Google.") from erro
    token = dados.get("access_token")
    if not isinstance(token, str) or not token:
        raise ErroGoogle("O Google nao devolveu o token de acesso.")
    return token


def dados_do_usuario(token: str) -> dict:
    """Le sub, e-mail confirmado e nome no endpoint de perfil do Google."""
    try:
        resposta = httpx.get(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=TEMPO_LIMITE,
        )
        resposta.raise_for_status()
        dados = resposta.json()
    except (httpx.HTTPError, ValueError) as erro:
        raise ErroGoogle("Nao foi possivel ler o perfil do Google.") from erro
    if not isinstance(dados, dict):
        raise ErroGoogle("Resposta inesperada do Google.")
    return {
        "sub": str(dados.get("sub") or ""),
        "email": str(dados.get("email") or ""),
        "email_verified": dados.get("email_verified") in (True, "true"),
        "nome": str(dados.get("name") or ""),
    }
