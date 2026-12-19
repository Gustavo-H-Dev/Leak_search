import os
import unittest
from unittest.mock import patch

import httpx

from app import db
from app.core import limite_taxa, tinyfish


def _resposta(status, payload=None, headers=None):
    return httpx.Response(
        status,
        json=payload if payload is not None else {},
        headers=headers or {},
        request=httpx.Request("GET", tinyfish.API_URL),
    )


class TinyFishTest(unittest.TestCase):
    def test_sem_chave_nao_faz_requisicao(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("app.core.tinyfish.httpx.get") as get,
        ):
            with self.assertRaises(tinyfish.TinyFishNaoConfigurada):
                tinyfish.pesquisar("ana vazado")
        get.assert_not_called()

    def test_repetir_em_429_e_devolver_resultados(self):
        respostas = [
            _resposta(429, {"code": "RATE_LIMIT_EXCEEDED"}),
            _resposta(200, {"query": "ana", "results": [], "total_results": 0}),
        ]
        with (
            patch.dict(os.environ, {"TINYFISH_API_KEY": "segredo"}),
            patch("app.core.tinyfish.httpx.get", side_effect=respostas) as get,
            patch("app.core.tinyfish.time.sleep") as dormir,
        ):
            dados = tinyfish.pesquisar("ana vazado")

        self.assertEqual(dados["results"], [])
        self.assertEqual(get.call_count, 2)
        self.assertTrue(dormir.called)
        self.assertEqual(
            get.call_args.kwargs["headers"], {"X-API-Key": "segredo"}
        )
        self.assertEqual(
            get.call_args.kwargs["params"],
            {"query": "ana vazado", "location": "BR", "language": "pt"},
        )

    def test_pagina_vai_na_requisicao_e_configuracao_fica_entre_1_e_10(self):
        with (
            patch.dict(os.environ, {"TINYFISH_API_KEY": "segredo"}),
            patch(
                "app.core.tinyfish.httpx.get",
                return_value=_resposta(200, {"results": []}),
            ) as get,
        ):
            tinyfish.pesquisar("ana vazado", pagina=3)
        self.assertEqual(
            get.call_args.kwargs["params"],
            {"query": "ana vazado", "location": "BR", "language": "pt", "page": 3},
        )
        with patch.dict(os.environ, {"TINYFISH_PAGINAS_POR_CONSULTA": "99"}):
            self.assertEqual(tinyfish.paginas_por_consulta(), 10)
        with patch.dict(os.environ, {"TINYFISH_PAGINAS_POR_CONSULTA": "0"}):
            self.assertEqual(tinyfish.paginas_por_consulta(), 1)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(tinyfish.paginas_por_consulta(), 10)

    def test_uso_da_conta_le_registros_sem_consumir_busca(self):
        resposta = _resposta(
            200,
            {
                "items": [
                    {
                        "query": "ana",
                        "status_code": 200,
                        "result_count": 5,
                        "created_at": "2026-11-29T08:00:00Z",
                    },
                    {
                        "query": "ana falhou",
                        "status_code": 503,
                        "result_count": 0,
                        "created_at": "2026-11-29T07:00:00Z",
                    },
                ],
                "total": 12,
                "limit": 50,
                "page": 1,
                "total_pages": 1,
                "has_more": False,
            },
        )
        with (
            patch.dict(os.environ, {"TINYFISH_API_KEY": "segredo"}),
            patch("app.core.tinyfish.httpx.get", return_value=resposta) as get,
        ):
            uso = tinyfish.obter_uso(desde="2026-11-29T00:00:00+00:00")

        self.assertEqual(uso["total"], 12)
        self.assertEqual(uso["concluidas"], 1)
        self.assertEqual(uso["falhas"], 1)
        self.assertEqual(uso["registros"][0]["consulta"], "ana")
        self.assertEqual(get.call_args.args[0], tinyfish.USAGE_URL)
        self.assertEqual(get.call_args.kwargs["headers"], {"X-API-Key": "segredo"})
        self.assertEqual(
            get.call_args.kwargs["params"],
            {"limit": 50, "page": 1, "start_after": "2026-11-29T00:00:00+00:00"},
        )

    def test_uso_da_conta_sem_chave_nao_faz_requisicao(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("app.core.tinyfish.httpx.get") as get,
        ):
            with self.assertRaises(tinyfish.TinyFishNaoConfigurada):
                tinyfish.obter_uso()
        get.assert_not_called()

    def test_limite_diario_bloqueia_antes_de_chamar_a_api(self):
        with (
            patch.dict(
                os.environ,
                {
                    "TINYFISH_API_KEY": "segredo",
                    "TINYFISH_REQUISICOES_POR_DIA": "2",
                },
            ),
            patch(
                "app.core.tinyfish.httpx.get",
                return_value=_resposta(200, {"results": []}),
            ) as get,
        ):
            limite_taxa.configurar(
                limite_taxa.Limitador(limite_taxa.StoreMemoria())
            )
            try:
                tinyfish.pesquisar("ana")
                tinyfish.pesquisar("bia")
                with self.assertRaises(tinyfish.TinyFishLimiteDiario) as erro:
                    tinyfish.pesquisar("carla")
            finally:
                limite_taxa.configurar(None)

        self.assertEqual(get.call_count, 2)
        self.assertIn("limite diário de 2 buscas", str(erro.exception))
        self.assertIn("meia-noite", str(erro.exception))
        self.assertNotIn("UTC", str(erro.exception))

    def test_contador_do_dia_volta_a_zero_na_virada_do_dia(self):
        agora = {"valor": 0.0}
        limitador = limite_taxa.Limitador(
            limite_taxa.StoreMemoria(), relogio=lambda: agora["valor"]
        )
        self.assertEqual(
            [limitador.reservar_dia() for _ in range(2)], [1, 2]
        )
        agora["valor"] += 86400
        self.assertEqual(limitador.reservar_dia(), 1)

    def test_uso_do_dia_e_o_numero_que_a_tela_de_limites_mostra(self):
        agora = {"valor": 1764000000.0}
        limite_taxa.configurar(
            limite_taxa.Limitador(
                limite_taxa.StoreMemoria(), relogio=lambda: agora["valor"]
            )
        )
        try:
            self.assertEqual(limite_taxa.uso_do_dia(), 0)
            limite_taxa.reservar_dia_tinyfish()
            limite_taxa.reservar_dia_tinyfish()
            self.assertEqual(limite_taxa.uso_do_dia(), 2)
            # No dia seguinte o contador comeca zerado de novo.
            agora["valor"] += 86400
            self.assertEqual(limite_taxa.uso_do_dia(), 0)
        finally:
            limite_taxa.configurar(None)

    def test_402_explica_falta_de_creditos(self):
        with (
            patch.dict(os.environ, {"TINYFISH_API_KEY": "segredo"}),
            patch(
                "app.core.tinyfish.httpx.get",
                return_value=_resposta(402, {"code": "INSUFFICIENT_CREDITS"}),
            ),
        ):
            with self.assertRaises(tinyfish.TinyFishSemCreditos) as erro:
                tinyfish.pesquisar("ana vazado")
        self.assertIn("sem saldo", str(erro.exception))


def test_contador_do_dia_fica_no_banco_e_sobrevive_a_reinicio(tmp_path):
    agora = {"valor": 1764000000.0}
    with (
        patch.object(db, "CAMINHO_DB", tmp_path / "limites.db"),
        patch.dict(os.environ, {"APP_TESTES_SQLITE": "1"}),
    ):
        db.iniciar_banco()
        primeiro = limite_taxa.Limitador(
            limite_taxa.StoreBanco(limite_taxa.StoreMemoria()),
            relogio=lambda: agora["valor"],
        )
        limite_taxa.configurar(primeiro)
        try:
            assert limite_taxa.reservar_dia_tinyfish() == 1
            assert limite_taxa.reservar_dia_tinyfish() == 2
            # Outro processo (ou o mesmo depois do deploy) ve o mesmo total.
            segundo = limite_taxa.Limitador(
                limite_taxa.StoreBanco(limite_taxa.StoreMemoria()),
                relogio=lambda: agora["valor"],
            )
            limite_taxa.configurar(segundo)
            assert limite_taxa.uso_do_dia() == 2
            assert limite_taxa.reservar_dia_tinyfish() == 3
            assert limite_taxa.uso_do_dia() == 3
        finally:
            limite_taxa.configurar(None)
        # Fetch tem contador proprio, na mesma tabela.
        fetch = limite_taxa.StoreBanco(limite_taxa.StoreMemoria())
        assert fetch.reservar_dia("tinyfish_fetch", agora["valor"]) == 1
        assert fetch.reservar_dia("tinyfish_fetch", agora["valor"]) == 2
        assert fetch.total_do_dia("tinyfish_fetch", agora["valor"]) == 2
        # No dia seguinte comeca de zero, sem apagar o historico.
        agora["valor"] += 86400
        assert fetch.total_do_dia("tinyfish_fetch", agora["valor"]) == 0
        assert fetch.reservar_dia("tinyfish_fetch", agora["valor"]) == 1


if __name__ == "__main__":
    unittest.main()
