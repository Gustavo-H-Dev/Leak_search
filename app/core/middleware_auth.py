import hashlib
import secrets
from urllib.parse import quote

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import db


ROTAS_PUBLICAS = {
    "/",
    "/login",
    "/entrar-google",
    "/auth/google/callback",
    "/auth/google/vincular",
    "/cadastro",
    "/confirmar-email",
    "/reenviar-confirmacao",
    "/esqueci-senha",
    "/redefinir-senha",
    "/verificar-instagram",
    "/debug-instagram",
    "/test-instagram",
    "/tema",
    "/saude",
}

# Caminhos que não pedem sessão: o CSS/JS das telas de visitante e o avatar
# público de um perfil (a mesma imagem que qualquer pessoa vê na plataforma).
# O avatar ficava atrás do login e, quando a sessão não chegava junto do pedido
# da imagem, o navegador recebia um redirecionamento e a conta aparecia só com
# as iniciais na busca do passo 1.
PREFIXOS_PUBLICOS = ("/static/", "/perfil-foto/")


class AutenticacaoMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request.session.setdefault("csrf_token", secrets.token_urlsafe(32))
        token_sessao = request.session.get("auth_session")
        usuario = None
        if isinstance(token_sessao, str):
            token_hash = hashlib.sha256(token_sessao.encode("utf-8")).hexdigest()
            usuario = db.obter_usuario_da_sessao(token_hash)
            if usuario is None:
                db.revogar_sessao(token_hash)
                request.session.clear()
                request.session["csrf_token"] = secrets.token_urlsafe(32)

        request.state.user = usuario
        # CSS e JS do design system precisam carregar tambem nas telas de
        # visitante (login e cadastro); o avatar público idem.
        if request.url.path.startswith(PREFIXOS_PUBLICOS):
            return await call_next(request)
        if request.url.path not in ROTAS_PUBLICAS and usuario is None:
            destino = quote(request.url.path)
            return RedirectResponse(f"/login?next={destino}", status_code=303)

        return await call_next(request)
