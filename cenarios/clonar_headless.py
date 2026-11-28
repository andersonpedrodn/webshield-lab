"""Atacante da classe (b): clona uma página com um navegador headless.

Faz o que um atacante com navegador faria sem esforço extra: abre a página no
Chromium, espera a rede ficar quieta, salva o HTML renderizado (page.content())
e todos os arquivos que a página carregou (CSS, fontes, imagens...), cada um no
mesmo caminho que tinha na origem.

Quem chama é o atacar.py (ferramenta "headless"):
    python cenarios/clonar_headless.py http://127.0.0.1:8001/index.html <pasta>

O clone fica em <pasta>/127.0.0.1_<porta>/ (o mesmo nome que o HTTrack usa).
"""
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from playwright.sync_api import sync_playwright


def caminho_local(url):
    """'http://127.0.0.1:8001/css/main.css?v=1' -> 'css/main.css' (sem a query)."""
    caminho = unquote(urlparse(url).path)
    if caminho.endswith("/"):
        caminho += "index.html"             # endereço de pasta vira o index.html dela
    return caminho.lstrip("/")


def main():
    if len(sys.argv) != 3:
        raise SystemExit("uso: clonar_headless.py <url> <pasta>")
    url, pasta = sys.argv[1], Path(sys.argv[2])
    alvo = urlparse(url)
    if alvo.hostname != "127.0.0.1":
        raise SystemExit("PARE: só clono 127.0.0.1 (o portal fictício local).")
    raiz = pasta / f"127.0.0.1_{alvo.port}"

    with sync_playwright() as p:
        navegador = p.chromium.launch()
        pagina = navegador.new_page()
        respostas = []
        pagina.on("response", lambda r: respostas.append(r))    # guarda cada resposta que a página recebe
        pagina.goto(url, wait_until="networkidle")      # espera as requisições acabarem
        html = pagina.content()                         # o HTML depois do JavaScript rodar

        arquivos = {}                                   # caminho -> conteúdo
        ignoradas = 0
        for r in respostas:
            origem = urlparse(r.url)
            if (origem.hostname, origem.port) != (alvo.hostname, alvo.port) or not r.ok:
                ignoradas += 1                          # outro site, ou resposta com erro
                continue
            try:
                arquivos[caminho_local(r.url)] = r.body()
            except Exception:                           # corpo indisponível (ex.: redirecionamento)
                ignoradas += 1
        arquivos[caminho_local(url)] = html.encode("utf-8")   # o HTML renderizado vale mais que o original
        navegador.close()

    for caminho, conteudo in arquivos.items():
        # Se este caminho também é pasta de outros arquivos (ex.: /__ws/<id> e
        # /__ws/<id>/a/0), grava dentro da pasta como index.html.
        if any(outro.startswith(caminho + "/") for outro in arquivos):
            caminho = caminho + "/index.html"
        destino = raiz / caminho
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(conteudo)

    print(f"headless: {len(arquivos)} arquivos salvos, {ignoradas} respostas ignoradas")


if __name__ == "__main__":
    main()
