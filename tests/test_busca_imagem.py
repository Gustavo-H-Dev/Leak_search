from app.core import busca_imagem, reupload, serpapi


def test_lens_normaliza_somente_exact_matches():
    dados = {
        "exact_matches": [
            {
                "link": "https://site-a.example/a/1",
                "title": "Ana Clara",
                "source": "site-a",
                "thumbnail": "https://img.example/1.jpg",
            }
        ],
        "visual_matches": [
            {"link": "https://loja-b.example/meia-calca", "title": "produto", "source": "loja-b"},
            {"title": "sem link"},
        ],
    }

    itens = serpapi.normalizar_resultados(dados, "google_lens")

    # Imagem só parecida não entra: loja/manequim deixa de virar candidato.
    assert [item["link"] for item in itens] == ["https://site-a.example/a/1"]
    assert itens[0]["miniatura"] == "https://img.example/1.jpg"


def test_limite_de_chamadas_vem_do_ambiente(monkeypatch):
    monkeypatch.setenv("BUSCA_IMAGEM_LIMITE", "0")
    assert busca_imagem.limite_por_execucao() == 0
    monkeypatch.setenv("BUSCA_IMAGEM_LIMITE", "3")
    assert busca_imagem.limite_por_execucao() == 3
    monkeypatch.setenv("BUSCA_IMAGEM_LIMITE", "abc")
    assert busca_imagem.limite_por_execucao() == busca_imagem.LIMITE_PADRAO


def test_planos_usam_uma_foto_por_consulta(monkeypatch):
    monkeypatch.setattr(
        busca_imagem.db,
        "listar_postagens_instagram",
        lambda criadora_id: [
            {"miniatura": "https://cdn.example/a.jpg"},
            {"miniatura": "https://cdn.example/b.jpg"},
            {"miniatura": ""},
        ],
    )

    planos = busca_imagem.planos(1, limite=1)

    assert len(planos) == 1
    assert planos[0]["modelo"] == "L1"
    assert planos[0]["imagem_url"] == "https://cdn.example/a.jpg"
    assert planos[0]["parametros"]["engine"] == "google_lens"


def test_situacao_da_url_recusa_endereco_invalido():
    assert reupload.situacao_da_url("javascript:alert(1)") == "erro"
