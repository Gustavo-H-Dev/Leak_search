"""Entrada com Google: fluxo, criacao de conta e vinculo com senha."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db
from app.core import autenticacao
from app.main import app

CREDENCIAIS = {
    "GOOGLE_CLIENT_ID": "cliente-teste.apps.googleusercontent.com",
    "GOOGLE_CLIENT_SECRET": "segredo-teste",
    "APP_BASE_URL": "http://testserver",
    "EMAIL_VERIFICATION_REQUIRED": "false",
}
SENHA = "senha-cliente-teste-forte"
PERFIL = {
    "sub": "google-123",
    "email": "ana@example.com",
    "email_verified": True,
    "nome": "Ana",
}


def _csrf(resposta) -> str:
    return re.search(
        rb'name="csrf_token" value="([^"]+)"', resposta.content
    ).group(1).decode()


def _estado(destino: str) -> str:
    return re.search(r"[?&]state=([^&]+)", destino).group(1)


class LoginGoogleTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patch_db = patch.object(
            db, "CAMINHO_DB", Path(self.temp.name) / "auth.db"
        )
        patch_db.start()
        self.addCleanup(patch_db.stop)
        patch_env = patch.dict(os.environ, CREDENCIAIS)
        patch_env.start()
        self.addCleanup(patch_env.stop)
        db.iniciar_banco()
        self.client = TestClient(app)

    def _ir_ao_google(self) -> str:
        resposta = self.client.get("/entrar-google", follow_redirects=False)
        self.assertEqual(resposta.status_code, 303)
        self.assertTrue(
            resposta.headers["location"].startswith(
                "https://accounts.google.com/o/oauth2/v2/auth?"
            )
        )
        return _estado(resposta.headers["location"])

    def _voltar_do_google(self, estado: str, perfil: dict | None = None):
        with (
            patch(
                "app.core.oauth_google.trocar_codigo", return_value="token"
            ),
            patch(
                "app.core.oauth_google.dados_do_usuario",
                return_value=dict(perfil or PERFIL),
            ),
        ):
            return self.client.get(
                f"/auth/google/callback?code=codigo&state={estado}",
                follow_redirects=False,
            )

    def test_botao_aparece_so_com_credenciais(self):
        self.assertIn("Continuar com Google", self.client.get("/login").text)
        self.assertIn("Continuar com Google", self.client.get("/cadastro").text)
        with patch.dict(
            os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""}
        ):
            resposta = self.client.get("/entrar-google", follow_redirects=False)
            login = self.client.get("/login").text
        self.assertEqual(resposta.status_code, 503)
        self.assertIn("ainda não está configurada", resposta.text)
        self.assertNotIn("Continuar com Google", login)

    def test_estado_invalido_nao_cria_conta(self):
        self._ir_ao_google()
        resposta = self.client.get(
            "/auth/google/callback?code=codigo&state=forjado",
            follow_redirects=False,
        )
        self.assertEqual(resposta.status_code, 400)
        self.assertIsNone(db.obter_usuario_por_login("ana@example.com"))

    def test_conta_nova_nasce_sem_senha_e_vai_ao_onboarding(self):
        estado = self._ir_ao_google()
        resposta = self._voltar_do_google(estado)
        self.assertEqual(resposta.status_code, 303)
        self.assertEqual(resposta.headers["location"], "/onboarding")
        usuario = db.obter_usuario_por_login("ana@example.com")
        self.assertIsNotNone(usuario)
        self.assertIsNone(usuario["password_hash"])
        self.assertEqual(usuario["email_verified"], 1)
        self.assertEqual(usuario["role"], "cliente")
        identidade = db.obter_identidade_externa("google", "google-123")
        self.assertEqual(identidade["user_id"], usuario["id"])

    def test_identidade_existente_entra_direto(self):
        user_id = db.criar_usuario(
            "ana", "ana@example.com", autenticacao.hash_senha(SENHA)
        )
        db.vincular_identidade_externa(
            user_id, "google", "google-123", "ana@example.com"
        )
        estado = self._ir_ao_google()
        resposta = self._voltar_do_google(estado)
        self.assertEqual(resposta.status_code, 303)
        self.assertEqual(resposta.headers["location"], "/")
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 200)

    def test_conta_com_senha_pede_confirmacao_e_vincula(self):
        user_id = db.criar_usuario(
            "ana", "ana@example.com", autenticacao.hash_senha(SENHA)
        )
        estado = self._ir_ao_google()
        resposta = self._voltar_do_google(estado)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Confirme sua senha", resposta.text)
        self.assertIsNone(db.obter_identidade_externa("google", "google-123"))

        confirmacao = self.client.post(
            "/auth/google/vincular",
            data={"csrf_token": _csrf(resposta), "senha": SENHA},
            follow_redirects=False,
        )
        self.assertEqual(confirmacao.status_code, 303)
        self.assertEqual(confirmacao.headers["location"], "/")
        self.assertEqual(
            db.obter_identidade_externa("google", "google-123")["user_id"],
            user_id,
        )

    def test_senha_errada_nao_vincula(self):
        db.criar_usuario("ana", "ana@example.com", autenticacao.hash_senha(SENHA))
        estado = self._ir_ao_google()
        resposta = self._voltar_do_google(estado)
        recusa = self.client.post(
            "/auth/google/vincular",
            data={"csrf_token": _csrf(resposta), "senha": "senha-errada-123456"},
            follow_redirects=False,
        )
        self.assertEqual(recusa.status_code, 400)
        self.assertIn("Senha incorreta", recusa.text)
        self.assertIsNone(db.obter_identidade_externa("google", "google-123"))

    def test_email_nao_verificado_pelo_google_e_recusado(self):
        estado = self._ir_ao_google()
        resposta = self._voltar_do_google(
            estado, dict(PERFIL, email_verified=False)
        )
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("não confirmou este e-mail", resposta.text)
        self.assertIsNone(db.obter_usuario_por_login("ana@example.com"))

    def test_usuario_ocupado_ganha_sufixo(self):
        db.criar_usuario(
            "ana", "outra@example.com", autenticacao.hash_senha(SENHA)
        )
        estado = self._ir_ao_google()
        perfil = dict(PERFIL, sub="google-999")
        resposta = self._voltar_do_google(estado, perfil)
        self.assertEqual(resposta.status_code, 303)
        usuario = db.obter_usuario_por_login("ana@example.com")
        self.assertNotEqual(usuario["username"], "ana")
        self.assertTrue(usuario["username"].startswith("ana."))
        self.assertLessEqual(len(usuario["username"]), 32)
