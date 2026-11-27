import re
import secrets
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import Flask, Response, request

ORIGEM = "http://localhost:8001"   # o portal fictício
PORTA = 8003                       # onde o proxy escuta
TEMPO_DE_VIDA = 60                 # segundos que um ID continua válido

IGNORAR = {"content-encoding", "content-length", "transfer-encoding", "connection"}
# Cabeçalhos do pedido que NÃO repassamos à origem (host e os de cache condicional)
NAO_REPASSAR = {"host", "if-modified-since", "if-none-match"}

app = Flask(__name__)

# ID -> {"css": [endereços dos CSS], "expira_em": instante}
ids_validos = {}


def criar_id(enderecos_css):
    """Gera um ID aleatório, guarda a lista de CSS e o prazo de validade."""
    agora = time.time()
    for antigo in [i for i, d in ids_validos.items() if d["expira_em"] < agora]:
        del ids_validos[antigo]          # limpeza dos vencidos
    novo = secrets.token_urlsafe(16)
    ids_validos[novo] = {"css": enderecos_css, "expira_em": agora + TEMPO_DE_VIDA}
    return novo


def caminho_publico(url):
    """Se a URL aponta pra origem, devolve só o caminho (passa pelo proxy)."""
    if url.startswith(ORIGEM):
        return urlparse(url).path
    return url


def resolver_css(css, css_url):
    """Deixa os url() absolutos e embute os @import dentro do próprio CSS."""
    def acertar_url(m):
        alvo = m.group(2)
        if alvo.startswith(("data:", "http:", "https:", "//", "#")):
            return m.group(0)
        return f'url("{caminho_publico(urljoin(css_url, alvo))}")'

    css = re.sub(r'url\((["\']?)([^"\')]+)\1\)', acertar_url, css)

    def embutir(m):
        alvo = urljoin(css_url, m.group(1))
        completo = alvo if alvo.startswith("http") else ORIGEM + alvo
        r = requests.get(completo)
        return resolver_css(r.text, completo) if r.ok else ""

    return re.sub(r'@import\s+url\(["\']?([^"\')]+)["\']?\)\s*;', embutir, css)


def reescrever_html(html_bytes, url_da_pagina):
    """Tira os <link> de CSS e coloca o carregador com um ID temporário."""
    soup = BeautifulSoup(html_bytes, "html.parser")
    enderecos = []
    for tag in soup.find_all("link", rel="stylesheet"):
        enderecos.append(urljoin(url_da_pagina, tag["href"]))
        tag.decompose()
    if enderecos and soup.head:
        id_ = criar_id(enderecos)
        carregador = soup.new_tag("script")
        carregador.string = (
            f"fetch('/__ws/{id_}').then(function(r){{return r.text()}})"
            ".then(function(css){var s=document.createElement('style');"
            "s.textContent=css;document.head.appendChild(s)});"
        )
        soup.head.append(carregador)
    return soup.decode().encode("utf-8")


@app.route("/__ws/<id_>")
def entregar_css(id_):
    dados = ids_validos.get(id_)
    if not dados or dados["expira_em"] < time.time():
        return Response("ID inválido ou expirado", status=403)
    pedacos = []
    for url in dados["css"]:
        r = requests.get(url)
        if r.ok:
            pedacos.append(resolver_css(r.text, url))
    return Response("\n".join(pedacos), mimetype="text/css",
                    headers={"Cache-Control": "no-store"})


@app.route("/", defaults={"caminho": ""}, methods=["GET", "POST"])
@app.route("/<path:caminho>", methods=["GET", "POST"])
def repassar(caminho):
    try:
        resp = requests.request(
            method=request.method,
            url=f"{ORIGEM}/{caminho}",
            params=request.args,
            headers={k: v for k, v in request.headers if k.lower() not in NAO_REPASSAR},
            data=request.get_data(),
            allow_redirects=False,
        )
    except requests.exceptions.ConnectionError:
        return Response("Origem indisponível", status=502)

    corpo = resp.content
    eh_html = "text/html" in resp.headers.get("Content-Type", "")
    if eh_html:
        corpo = reescrever_html(corpo, f"{ORIGEM}/{caminho}")

    cabecalhos = [(k, v) for k, v in resp.headers.items() if k.lower() not in IGNORAR]
    if eh_html:
        # HTML tem ID temporário dentro: o navegador não pode guardar cópia
        cabecalhos = [(k, v) for k, v in cabecalhos if k.lower() != "cache-control"]
        cabecalhos.append(("Cache-Control", "no-store"))
    return Response(corpo, status=resp.status_code, headers=cabecalhos)


if __name__ == "__main__":
    app.run(port=PORTA)