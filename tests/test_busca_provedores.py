import unittest
from unittest.mock import patch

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
            "google", q="ana vazado", gl="us", hl="en", safe="active", tbs="qdr:w"
        )

    def test_sem_parametros_mantem_os_padroes(self):
        with patch(
            "app.core.busca_provedores.serpapi.pesquisar", return_value={}
        ) as pesquisar:
            busca_provedores.buscar_serpapi("ana vazado")

        pesquisar.assert_called_once_with(
            "google", q="ana vazado", gl="br", hl="pt", safe="off"
        )


if __name__ == "__main__":
    unittest.main()
