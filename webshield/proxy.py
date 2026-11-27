"""Passo 7.5: CSS, fontes e imagens do CSS só saem pelo ID; acesso direto é bloqueado."""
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

# Arquivos que nunca devem ser entregues pelo endereço antigo (só pelo ID).
# Vale a extensão E o tipo: alguns servidores mandam fonte como "octet-stream".
EXTENSOES_BLOQUEADAS = (".css", ".woff2", ".woff", ".ttf", ".otf", ".eot")
TIPOS_BLOQUEADOS = ("text/css", "font/", "application/font", "application/x-font")

# ID -> {"css": [endereços dos CSS], "expira_em": instante, "assets": [fontes/imagens]}
ids_validos = {}

# Caminhos de arquivos que o CSS usa (ex.: "/img/bg.svg"): pedido direto = bloqueado
caminhos_protegidos = set()


def criar_id(enderecos_css):
    """Gera um ID aleatório, guarda a lista de CSS e o prazo de validade."""
    agora = time.time()
    for antigo in [i for i, d in ids_validos.items() if d["expira_em"] < agora]:
        del ids_validos[antigo]          # limpeza dos vencidos
    novo = secrets.token_urlsafe(16)
    ids_validos[novo] = {"css": enderecos_css, "expira_em": agora + TEMPO_DE_VIDA}
    return novo


def dados_do_id(id_):
    """Devolve os dados do ID se ele ainda vale, senão None."""
    dados = ids_validos.get(id_)
    if not dados or dados["expira_em"] < time.time():
        return None
    return dados


def resolver_css(css, css_url, id_, assets):
    """Embute os @import e troca cada url() por um endereço temporário."""
    def embutir(m):
        alvo = urljoin(css_url, m.group(1))
        r = requests.get(alvo)
        return resolver_css(r.text, alvo, id_, assets) if r.ok else ""

    # 1º os @import (cada arquivo importado já volta com os url() trocados)
    css = re.sub(r'@import\s+url\(["\']?([^"\')]+)["\']?\)\s*;', embutir, css)

    def acertar_url(m):
        alvo = m.group(2)
        if alvo.startswith(("data:", "http:", "https:", "//", "#", "/__ws/")):
            return m.group(0)
        endereco = urljoin(css_url, alvo)
        assets.append(endereco)                                 # guarda o endereço real
        caminhos_protegidos.add(urlparse(endereco).path)        # e bloqueia o acesso direto
        return f'url("/__ws/{id_}/a/{len(assets) - 1}")'        # entrega o temporário

    # 2º os url() que sobraram (fontes, imagens)
    return re.sub(r'url\((["\']?)([^"\')]+)\1\)', acertar_url, css)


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
    dados = dados_do_id(id_)
    if not dados:
        return Response("ID inválido ou expirado", status=403)
    dados["assets"] = []                  # lista de fontes/imagens deste ID
    pedacos = []
    for url in dados["css"]:
        r = requests.get(url)
        if r.ok:
            pedacos.append(resolver_css(r.text, url, id_, dados["assets"]))
    return Response("\n".join(pedacos), mimetype="text/css",
                    headers={"Cache-Control": "no-store"})


@app.route("/__ws/<id_>/a/<int:n>")
def entregar_asset(id_, n):
    dados = dados_do_id(id_)
    if not dados or n >= len(dados.get("assets", [])):
        return Response("ID inválido ou expirado", status=403)
    r = requests.get(dados["assets"][n])
    if not r.ok:
        return Response("Arquivo indisponível", status=502)
    return Response(r.content,
                    mimetype=r.headers.get("Content-Type", "application/octet-stream"),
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

    tipo = resp.headers.get("Content-Type", "")
    if (caminho.lower().endswith(EXTENSOES_BLOQUEADAS)
            or tipo.startswith(TIPOS_BLOQUEADOS)
            or f"/{caminho}" in caminhos_protegidos):
        return Response("Acesso direto bloqueado", status=403)

    corpo = resp.content
    eh_html = "text/html" in tipo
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