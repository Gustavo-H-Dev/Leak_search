import unittest

from app.core import pontuacao


class NormalizacaoTest(unittest.TestCase):
    def test_remove_rastreio_maiusculas_e_barras_finais(self):
        a = pontuacao.normalizar_url(
            "https://WWW.Exemplo.com/post/1/?utm_source=x&b=2&a=1#topo"
        )
        b = pontuacao.normalizar_url("http://exemplo.com/post/1?a=1&b=2")
        self.assertEqual(a, b)
        self.assertEqual(a, "https://exemplo.com/post/1?a=1&b=2")

    def test_descarta_url_sem_http_ou_dominio(self):
        self.assertEqual(pontuacao.normalizar_url("javascript:alert(1)"), "")
        self.assertEqual(pontuacao.normalizar_url(""), "")


class AvaliacaoTest(unittest.TestCase):
    def test_perfil_oficial_da_criadora(self):
        resultado = pontuacao.avaliar(
            "https://www.instagram.com/ana/",
            "Ana (@ana) • Instagram",
            "",
            arrobas=["ana"],
            dominios_vazamento=["erome.com"],
        )
        self.assertEqual(resultado["classificacao"], "oficial")
        self.assertEqual(resultado["nota"], 0)

    def test_album_de_hospedagem_com_arroba_no_titulo(self):
        resultado = pontuacao.avaliar(
            "https://www.erome.com/a/xyz?utm_source=telegram",
            "Ana @ana vazado",
            "download do pack completo",
            arrobas=["ana"],
            dominios_vazamento=["erome.com"],
        )
        self.assertEqual(resultado["classificacao"], "provavel_vazamento")
        self.assertGreaterEqual(resultado["nota"], 60)
        self.assertTrue(any("@ana" in motivo for motivo in resultado["motivos"]))
        self.assertTrue(any("erome.com" in motivo for motivo in resultado["motivos"]))

    def test_dominio_de_vazamento_sem_identidade_nao_e_provavel(self):
        # 40 do domínio + 30 de palavra suspeita = nota alta, mas nada liga o
        # resultado à criadora: fica como indefinido, não como provável.
        resultado = pontuacao.avaliar(
            "https://www.erome.com/a/xyz",
            "album completo 25 files",
            "download do pack completo",
            arrobas=["ana"],
            dominios_vazamento=["erome.com"],
        )
        self.assertEqual(resultado["classificacao"], "indefinido")
        self.assertGreaterEqual(resultado["nota"], 60)
        self.assertTrue(
            any("indefinido" in motivo for motivo in resultado["motivos"])
        )

    def test_termo_porn_nao_conta_como_palavra_suspeita(self):
        resultado = pontuacao.avaliar(
            "https://www.erome.com/a/xyz",
            "Bunkr - porn videos",
            "porn download",
        )
        self.assertFalse(
            any("porn" in motivo for motivo in resultado["motivos"]), resultado
        )
        self.assertFalse(resultado["sinal_identidade"])

    def test_pagina_inicial_do_site_nao_e_conteudo_mesmo_com_o_nome(self):
        resultado = pontuacao.avaliar(
            "https://bunkrsearch.com/",
            "Morph1ne - Videos, Images & Leaks | Search Bunkr Albums",
            "Find video albums indexed from Bunkr file hosts.",
            arrobas=["morph1ne2.0"],
            nome="Morph1ne",
            variantes=["morph1ne2.0", "morph1ne"],
            nome_base="morph1ne",
            dominios_aprovados=["bunkrsearch.com"],
            tipos_aprovados={"bunkrsearch.com": "indice_albuns"},
        )
        self.assertEqual(resultado["classificacao"], "falso_positivo")
        self.assertEqual(resultado["nota"], 0)
        self.assertIn("página inicial", resultado["motivos"][0])
        self.assertFalse(resultado["sinal_identidade"])

    def test_lista_de_forum_nao_e_conteudo_da_criadora(self):
        resultado = pontuacao.avaliar(
            "https://socialmediagirls.com/forums/requests.12/",
            "Requests Breeboo onlyfans. Latest: Muddywater",
            "Requests Thyara Moira. Latest: birodoido.",
            arrobas=["ana"],
            dominios_vazamento=["socialmediagirls.com"],
        )
        self.assertEqual(resultado["classificacao"], "falso_positivo")
        self.assertEqual(resultado["nota"], 0)
        self.assertIn("busca/lista", resultado["motivos"][0])
        self.assertFalse(resultado["sinal_identidade"])

    def test_pagina_de_busca_generica(self):
        resultado = pontuacao.avaliar(
            "https://www.google.com/search?q=ana+vazado",
            "ana vazado - Google",
            "",
            arrobas=["ana"],
            dominios_vazamento=["erome.com"],
        )
        self.assertEqual(resultado["classificacao"], "falso_positivo")
        self.assertEqual(resultado["nota"], 0)

    def test_origem_imagem_nao_soma_nota(self):
        # A mesma foto achada pelo Lens é sinal de identidade, mas não ganha
        # pontos: só o texto pontua e a validação por imagem decide a faixa.
        resultado = pontuacao.avaliar(
            "https://loja.example/produto/1",
            "Meia-calça em manequim",
            "",
            origem_imagem=True,
        )
        self.assertEqual(resultado["nota"], 0)
        self.assertTrue(
            any("imagem das suas fotos" in motivo for motivo in resultado["motivos"])
        )

    def test_espelho_de_perfil(self):
        resultado = pontuacao.avaliar(
            "https://espelho.example/ana",
            "Perfil de @ana",
            "",
            arrobas=["ana"],
            dominios_vazamento=["erome.com"],
        )
        self.assertEqual(resultado["classificacao"], "falso_positivo")
        self.assertIn("espelho", resultado["motivos"][0])


if __name__ == "__main__":
    unittest.main()
