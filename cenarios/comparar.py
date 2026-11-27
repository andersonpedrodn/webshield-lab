"""Compara visualmente o cenário A (porta 8001) com o cenário B (porta 8002).

Para cada página: abre nas duas portas com o Chromium (Playwright), tira um
screenshot da página inteira e conta quantos pixels são diferentes (Pillow).

Antes de rodar, os dois servidores precisam estar no ar:
    .venv/bin/python -m http.server 8001 --bind 127.0.0.1 --directory portal
    .venv/bin/python -m http.server 8002 --bind 127.0.0.1 --directory portal-b

Como usar:
    .venv/bin/python cenarios/comparar.py

Os screenshots ficam em cenarios/capturas/ (A, B e uma imagem "diff" onde
os pixels diferentes aparecem em branco).
"""
import sys
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

PAGINAS = ["index.html", "dashboard.html", "boletim.html"]
URL_A = "http://127.0.0.1:8001"     # portal original
URL_B = "http://127.0.0.1:8002"     # portal ofuscado
LIMITE = 1.0                        # acima de 1% de pixels diferentes = falha
TELA = {"width": 1280, "height": 900}   # tamanho da janela, igual nas duas

PASTA = Path(__file__).resolve().parent / "capturas"


def capturar(navegador, url, destino, bloquear_portas=()):
    """Abre a página, espera tudo carregar (inclusive a fonte) e tira o screenshot.

    bloquear_portas (opcional): requisições para 127.0.0.1/localhost nessas
    portas são canceladas. Devolve a lista de URLs que foram bloqueadas.
    """
    bloqueadas = []
    pagina = navegador.new_page(viewport=TELA)

    if bloquear_portas:
        def filtro(rota):
            alvo = urlparse(rota.request.url)
            if alvo.hostname in ("127.0.0.1", "localhost") and alvo.port in bloquear_portas:
                bloqueadas.append(rota.request.url)
                rota.abort()                              # cancela a requisição
            else:
                rota.continue_()                          # deixa passar
        pagina.route("**/*", filtro)                      # vale para toda requisição da página

    pagina.goto(url, wait_until="networkidle")           # espera as requisições acabarem
    pagina.evaluate("document.fonts.ready.then(() => true)")   # espera as fontes
    pagina.screenshot(path=str(destino), full_page=True)       # página inteira, não só a janela
    pagina.close()
    return bloqueadas


def comparar_imagens(caminho_a, caminho_b, caminho_diff):
    """Devolve (pixels_diferentes, total_de_pixels), ou None se os tamanhos não batem."""
    a = Image.open(caminho_a).convert("RGB")
    b = Image.open(caminho_b).convert("RGB")
    if a.size != b.size:
        return None                                       # alturas diferentes = layout diferente

    dif = ImageChops.difference(a, b)                     # 0 onde igual, >0 onde diferente
    r, g, bl = dif.split()                                # separa os canais vermelho/verde/azul
    qualquer = ImageChops.lighter(ImageChops.lighter(r, g), bl)   # o maior dos 3 canais
    qualquer.point(lambda v: 255 if v else 0).save(caminho_diff)  # branco = diferente

    iguais = qualquer.histogram()[0]                      # quantos pixels têm diferença 0
    total = a.size[0] * a.size[1]
    return total - iguais, total


def main():
    PASTA.mkdir(exist_ok=True)
    falhou = False
    print(f"{'página':<18}{'tamanho':>14}{'diferentes':>12}{'diferença':>11}")

    with sync_playwright() as p:
        navegador = p.chromium.launch()                   # navegador sem janela
        for nome in PAGINAS:
            base = nome.replace(".html", "")
            arq_a, arq_b = PASTA / f"{base}_A.png", PASTA / f"{base}_B.png"
            try:
                capturar(navegador, f"{URL_A}/{nome}", arq_a)
                capturar(navegador, f"{URL_B}/{nome}", arq_b)
            except Exception as erro:
                raise SystemExit(f"PARE: não consegui abrir {nome}. Os servidores 8001/8002 estão no ar? ({erro})")

            resultado = comparar_imagens(arq_a, arq_b, PASTA / f"{base}_diff.png")
            if resultado is None:
                print(f"{nome:<18}  tamanhos diferentes: {Image.open(arq_a).size} x {Image.open(arq_b).size}")
                falhou = True
                continue
            dif, total = resultado
            pct = 100 * dif / total
            print(f"{nome:<18}{total:>14}{dif:>12}{pct:>10.3f}%")
            if pct > LIMITE:
                falhou = True
        navegador.close()

    if falhou:
        print(f"FALHOU: alguma página passou de {LIMITE}% de diferença.")
        sys.exit(1)
    print(f"OK: todas as páginas ficaram abaixo de {LIMITE}%.")


if __name__ == "__main__":
    main()
