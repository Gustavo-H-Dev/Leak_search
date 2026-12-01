"""Capturas de tela dos temas, com Playwright.

Gera uma imagem por pagina e por largura, em pastas por tema, e opcionalmente
compara duas pastas (antes/depois) contando os pixels diferentes.

Uso:
    python -m scripts.capturas_tema --saida capturas/antes
    python -m scripts.capturas_tema --saida capturas/depois --tema escuro
    python -m scripts.capturas_tema --comparar capturas/antes capturas/depois

O servidor precisa estar rodando. Para desenvolvimento local, sem PostgreSQL:

    APP_TESTES_SQLITE=1 APP_ENV=development \
        .venv/bin/uvicorn app.main:app --port 8010

Requer `pip install playwright` e `playwright install chromium`.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PAGINAS_PADRAO = (
    "/login",
    "/cadastro",
    "/",
    "/revisao",
    "/remocao",
    "/configuracoes/perfis",
    "/configuracoes/conta",
    "/autorizacao",
    "/precisa-de-voce",
    "/operador",
    "/admin",
    "/dev/componentes",
)

# Congela animacoes e esconde o cursor para a captura nao variar entre rodadas.
CONGELAR = """
*, *::before, *::after {
  animation-duration: 0s !important;
  animation-delay: 0s !important;
  transition-duration: 0s !important;
  transition-delay: 0s !important;
  caret-color: transparent !important;
}
"""


def _slug(caminho: str) -> str:
    limpo = caminho.strip("/") or "raiz"
    limpo = re.sub(r"[^a-zA-Z0-9]+", "-", limpo).strip("-")
    return limpo.lower()


def _csrf(html: str) -> str:
    achado = re.search(r'name="csrf-token" content="([^"]+)"', html)
    if not achado:
        raise SystemExit("Token CSRF nao encontrado na pagina de login.")
    return achado.group(1)


def _entrar(pagina, base_url: str, usuario: str, senha: str) -> None:
    pagina.goto(base_url + "/login", wait_until="load")
    token = _csrf(pagina.content())
    pagina.fill('input[name="username"]', usuario)
    pagina.fill('input[name="senha"]', senha)
    pagina.click('button[type="submit"]')
    pagina.wait_for_load_state("load")
    if "/login" in pagina.url:
        raise SystemExit("Login falhou: confira usuario e senha.")


def capturar(
    base_url: str,
    saida: Path,
    larguras: list[int],
    paginas: list[str],
    usuario: str,
    senha: str,
    tema: str,
) -> list[Path]:
    from playwright.sync_api import sync_playwright

    geradas: list[Path] = []
    with sync_playwright() as p:
        navegador = p.chromium.launch()
        try:
            for largura in larguras:
                contexto = navegador.new_context(
                    viewport={"width": largura, "height": 900},
                    device_scale_factor=1,
                    reduced_motion="reduce",
                )
                if tema:
                    # O tema vem do servidor: o cookie e o mesmo caminho que a
                    # pessoa usa (conta > cookie > claro).
                    contexto.add_cookies(
                        [{"name": "tema", "value": tema, "url": base_url}]
                    )
                pagina = contexto.new_page()
                _entrar(pagina, base_url, usuario, senha)
                pagina.add_style_tag(content=CONGELAR)
                for caminho in paginas:
                    pagina.goto(base_url + caminho, wait_until="load")
                    pagina.wait_for_load_state("networkidle")
                    destino = saida / str(largura) / f"{_slug(caminho)}.png"
                    destino.parent.mkdir(parents=True, exist_ok=True)
                    pagina.screenshot(path=str(destino), full_page=True)
                    geradas.append(destino)
                contexto.close()
        finally:
            navegador.close()
    return geradas


def comparar(antes: Path, depois: Path) -> int:
    """Conta pixels diferentes entre duas arvores de capturas."""
    from PIL import Image, ImageChops

    arquivos_antes = sorted(p for p in antes.rglob("*.png"))
    arquivos_depois = {p.relative_to(depois).as_posix(): p for p in depois.rglob("*.png")}
    if not arquivos_antes:
        print(f"Nenhuma captura em {antes}.")
        return 2

    diferentes = 0
    for arquivo in arquivos_antes:
        relativo = arquivo.relative_to(antes).as_posix()
        par = arquivos_depois.get(relativo)
        if par is None:
            print(f"FALTA  {relativo}")
            diferentes += 1
            continue
        antes_img = Image.open(arquivo).convert("RGB")
        depois_img = Image.open(par).convert("RGB")
        if antes_img.size != depois_img.size:
            print(f"TAMANHO {relativo}: {antes_img.size} -> {depois_img.size}")
            diferentes += 1
            continue
        dif = ImageChops.difference(antes_img, depois_img)
        pixels = sum(1 for valor in dif.convert("L").getdata() if valor)
        if pixels:
            print(f"DIFERENTE {relativo}: {pixels} pixel(s)")
            diferentes += 1
    total = len(arquivos_antes)
    print(f"\n{total - diferentes}/{total} capturas identicas.")
    return 1 if diferentes else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--saida", default="capturas")
    parser.add_argument("--larguras", default="375,1280")
    parser.add_argument("--paginas", default=",".join(PAGINAS_PADRAO))
    parser.add_argument("--usuario", default="")
    parser.add_argument("--senha", default="")
    parser.add_argument("--tema", default="")
    parser.add_argument(
        "--comparar",
        nargs=2,
        metavar=("ANTES", "DEPOIS"),
        help="Compara duas pastas de capturas em vez de capturar.",
    )
    args = parser.parse_args(argv)

    if args.comparar:
        return comparar(Path(args.comparar[0]), Path(args.comparar[1]))

    if not (args.usuario and args.senha):
        parser.error("Informe --usuario e --senha.")

    larguras = [int(valor) for valor in args.larguras.split(",") if valor.strip()]
    paginas = [valor for valor in args.paginas.split(",") if valor.strip()]
    saida = Path(args.saida) / args.tema if args.tema else Path(args.saida)
    geradas = capturar(
        args.base_url.rstrip("/"),
        saida,
        larguras,
        paginas,
        args.usuario,
        args.senha,
        args.tema,
    )
    print(f"{len(geradas)} captura(s) em {saida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
