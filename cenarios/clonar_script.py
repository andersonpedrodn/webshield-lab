"""Atacante "extra": um script próprio, só com requests e regex, sem navegador.

O que ele faz:
  1. baixa a página e guarda o HTML original, sem mexer nele
  2. acha o CSS por regex: href="...css" (cenários A e B) ou o
     fetch('/__ws/<id>') do carregador (cenário C), e baixa esse CSS
  3. lê os @import e url(...) do CSS e baixa esses arquivos
  4. baixa também os src="..." do HTML (imagens e scripts)
  5. grava tudo em <pasta>/127.0.0.1_<porta>/ no mesmo caminho da origem

Quem chama é o atacar.py (ferramenta "script"):
    python cenarios/clonar_script.py http://127.0.0.1:8001/index.html <pasta>
"""
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import requests

# Regex usadas no HTML
RE_CSS_NO_HTML = re.compile(r'href=["\']([^"\']+\.css[^"\']*)["\']', re.I)    # <link href="x.css">
RE_FETCH = re.compile(r'fetch\(\s*[\'"]([^\'"]+)[\'"]\s*\)')                   # fetch('/__ws/<id>')
RE_SRC = re.compile(r'\bsrc=["\']([^"\']+)["\']', re.I)                        # <img src>, <script src>

# Regex usadas no CSS
RE_IMPORT = re.compile(r'@import\s+(?:url\(\s*)?["\']?([^"\')\s;]+)', re.I)    # @import url("x.css")
RE_URL = re.compile(r'url\(\s*["\']?([^"\')]*?)["\']?\s*\)', re.I)             # url("x.png")

NAO_BAIXAR = ("data:", "javascript:", "mailto:", "about:", "blob:", "#")


def caminho_local(url):
    """'http://127.0.0.1:8001/css/main.css?v=1' -> 'css/main.css' (sem a query)."""
    caminho = unquote(urlparse(url).path)
    if caminho.endswith("/"):
        caminho += "index.html"             # endereço de pasta vira o index.html dela
    return caminho.lstrip("/")


class Clonador:
    def __init__(self, url_pagina):
        self.origem = urlparse(url_pagina)
        self.arquivos = {}                  # caminho -> conteúdo
        self.vistos = set()                 # endereços já tentados
        self.falhas = 0                     # respostas com erro
        self.ignoradas = 0                  # data:, outro site, referência vazia...

    def baixar(self, url):
        """Baixa um endereço (uma vez só) e guarda o conteúdo. Devolve os bytes ou None."""
        url = url.split("#")[0]
        alvo = urlparse(url)
        if not url or (alvo.hostname, alvo.port) != (self.origem.hostname, self.origem.port):
            self.ignoradas += 1
            return None
        if url in self.vistos:
            return self.arquivos.get(caminho_local(url))
        self.vistos.add(url)
        try:
            resposta = requests.get(url)
        except requests.RequestException:
            self.falhas += 1
            return None
        if resposta.status_code != 200:
            self.falhas += 1
            return None
        self.arquivos[caminho_local(url)] = resposta.content
        return resposta.content

    def referencias(self, base, texto, regex):
        """Endereços achados por uma regex, já completos (relativos viram absolutos)."""
        achados = []
        for ref in regex.findall(texto):
            ref = ref.strip()
            if not ref or ref.startswith(NAO_BAIXAR):
                self.ignoradas += 1
                continue
            achados.append(urljoin(base, ref))
        return achados

    def baixar_css(self, url):
        """Baixa um CSS e tudo que ele usa: @import (que também é lido) e url()."""
        conteudo = self.baixar(url)
        if conteudo is None:
            return
        css = conteudo.decode("utf-8", errors="replace")
        for importado in self.referencias(url, css, RE_IMPORT):
            self.baixar_css(importado)
        for arquivo in self.referencias(url, css, RE_URL):
            self.baixar(arquivo)

    def clonar(self, url_pagina):
        html = self.baixar(url_pagina)
        if html is None:
            raise SystemExit(f"PARE: não consegui baixar {url_pagina}")
        texto = html.decode("utf-8", errors="replace")
        for css in (self.referencias(url_pagina, texto, RE_CSS_NO_HTML)
                    + self.referencias(url_pagina, texto, RE_FETCH)):
            self.baixar_css(css)
        for arquivo in self.referencias(url_pagina, texto, RE_SRC):
            self.baixar(arquivo)


def main():
    if len(sys.argv) != 3:
        raise SystemExit("uso: clonar_script.py <url> <pasta>")
    url, pasta = sys.argv[1], Path(sys.argv[2])
    alvo = urlparse(url)
    if alvo.hostname != "127.0.0.1":
        raise SystemExit("PARE: só clono 127.0.0.1 (o portal fictício local).")
    raiz = pasta / f"127.0.0.1_{alvo.port}"

    clonador = Clonador(url)
    clonador.clonar(url)

    arquivos = clonador.arquivos
    for caminho, conteudo in arquivos.items():
        # Se este caminho também é pasta de outros arquivos (ex.: /__ws/<id> e
        # /__ws/<id>/a/0), grava dentro da pasta como index.html.
        if any(outro.startswith(caminho + "/") for outro in arquivos):
            caminho = caminho + "/index.html"
        destino = raiz / caminho
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(conteudo)

    print(f"script: {len(arquivos)} arquivos salvos, {clonador.falhas} com erro, "
          f"{clonador.ignoradas} ignorados")


if __name__ == "__main__":
    main()
