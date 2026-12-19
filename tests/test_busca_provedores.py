import os
import unittest
from unittest.mock import call, patch

from app.core import busca_provedores


class TinyFishAdapterTest(unittest.TestCase):
    def test_converte_results_em_candidatos(self):
        dados = {
            "query": "ana vazado",
            "results": [
                {
                    "position": 1,
                    "site_name": "erome.com",
                    "title": "Ana @ana vazado",
                    "snippet": "download",
                    "url": "https://www.erome.com/a/xyz?utm_source=x",
                },
                {"position": 2, "title": "Inválido", "url": "javascript:alert(1)"},
            ],
            "total_results": 2,
        }
        with patch("app.core.busca_provedores.tinyfish.pesquisar", return_value=dados):
            candidatos = busca_provedores.buscar_tinyfish("ana vazado")

        self.assertEqual(len(candidatos), 1)
        candidato = candidatos[0]
        self.assertEqual(candidato.url, "https://erome.com/a/xyz")
        self.assertEqual(candidato.dominio, "erome.com")
        self.assertEqual(candidato.titulo, "Ana @ana vazado")
        self.assertEqual(candidato.trecho, "download")
        self.assertEqual(candidato.miniatura_url, "")
        self.assertEqual(candidato.provedor, "tinyfish")
        self.assertEqual(candidato.resposta_bruta["query"], "ana vazado")

    @staticmethod
    def _pagina(inicio, quantidade):
        return {
            "results": [
                {
                    "position": i,
                    "title": f"Resultado {inicio + i}",
                    "snippet": "trecho",
                    "url": f"https://erome.com/a/{inicio + i}",
                }
                for i in range(quantidade)
            ]
        }

    def test_paginacao_busca_ate_100_resultados_e_para_na_pagina_curta(self):
        paginas = [self._pagina(0, 10), self._pagina(10, 10), self._pagina(20, 2)]
        with (
            patch.dict(os.environ, {"TINYFISH_PAGINAS_POR_CONSULTA": "10"}),
            patch(
                "app.core.busca_provedores.tinyfish.pesquisar",
                side_effect=paginas,
            ) as pesquisar,
        ):
            candidatos = busca_provedores.buscar_tinyfish("ana vazado")

        self.assertEqual(len(candidatos), 22)
        self.assertEqual(
            pesquisar.call_args_list,
            [call("ana vazado", pagina=0), call("ana vazado", pagina=1), call("ana vazado", pagina=2)],
        )

    def test_pagina_repetida_para_e_informa_o_progresso(self):
        mesma_pagina = self._pagina(0, 10)
        eventos = []
        with (
            patch.dict(os.environ, {"TINYFISH_PAGINAS_POR_CONSULTA": "10"}),
            patch(
                "app.core.busca_provedores.tinyfish.pesquisar",
                return_value=mesma_pagina,
            ) as pesquisar,
        ):
            candidatos = busca_provedores.buscar_tinyfish(
                "ana vazado",
                progresso=lambda feitas, total: eventos.append((feitas, total)),
            )

        self.assertEqual(len(candidatos), 10)
        self.assertEqual(pesquisar.call_count, 2)
        self.assertEqual(eventos, [(1, 10), (2, 10)])

    def test_configuracao_reduz_paginas_para_voltar_a_10_resultados(self):
        with (
            patch.dict(os.environ, {"TINYFISH_PAGINAS_POR_CONSULTA": "1"}),
            patch(
                "app.core.busca_provedores.tinyfish.pesquisar",
                return_value=self._pagina(0, 10),
            ) as pesquisar,
        ):
            candidatos = busca_provedores.buscar_tinyfish("ana vazado")

        self.assertEqual(len(candidatos), 10)
        pesquisar.assert_called_once_with("ana vazado", pagina=0)


class SerpApiAdapterTest(unittest.TestCase):
    def test_parametros_da_estrategia_nao_duplicam_gl_hl_safe(self):
        with patch(
            "app.core.busca_provedores.serpapi.pesquisar", return_value={}
        ) as pesquisar:
            busca_provedores.buscar_serpapi(
                "ana vazado",
                parametros={"gl": "us", "hl": "en", "safe": "active", "tbs": "qdr:w"},
            )

        pesquisar.assert_called_once_with(
            "google", q="ana vazado", gl="us", hl="en", safe="active", tbs="qdr:w", num="100"
        )

    def test_sem_parametros_mantem_os_padroes(self):
        with patch(
            "app.core.busca_provedores.serpapi.pesquisar", return_value={}
        ) as pesquisar:
            busca_provedores.buscar_serpapi("ana vazado")

        pesquisar.assert_called_once_with(
            "google", q="ana vazado", gl="br", hl="pt", safe="off", num="100"
        )


if __name__ == "__main__":
    unittest.main()
