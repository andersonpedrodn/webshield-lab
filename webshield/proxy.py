"""Passo 5: o proxy remove os <link rel="stylesheet"> do HTML."""
import requests
from bs4 import BeautifulSoup
from flask import Flask, Response, request

ORIGEM = "http://localhost:8001"   # o portal fictício
PORTA = 8003                       # onde o proxy escuta

IGNORAR = {"content-encoding", "content-length", "transfer-encoding", "connection"}

app = Flask(__name__)


def tirar_links_de_css(html_bytes):
    """Recebe o HTML original e devolve o HTML sem as tags <link rel="stylesheet">."""
    soup = BeautifulSoup(html_bytes, "html.parser")
    for tag in soup.find_all("link", rel="stylesheet"):
        tag.decompose()          # remove a tag do HTML
    return soup.decode().encode("utf-8")


@app.route("/", defaults={"caminho": ""}, methods=["GET", "POST"])
@app.route("/<path:caminho>", methods=["GET", "POST"])
def repassar(caminho):
    try:
        resp = requests.request(
            method=request.method,
            url=f"{ORIGEM}/{caminho}",
            params=request.args,
            headers={k: v for k, v in request.headers if k.lower() != "host"},
            data=request.get_data(),
            allow_redirects=False,
        )
    except requests.exceptions.ConnectionError:
        return Response("Origem indisponível", status=502)

    corpo = resp.content
    # Só mexe se a resposta for HTML; CSS, fontes e imagens passam direto.
    if "text/html" in resp.headers.get("Content-Type", ""):
        corpo = tirar_links_de_css(corpo)

    cabecalhos = [(k, v) for k, v in resp.headers.items() if k.lower() not in IGNORAR]
    return Response(corpo, status=resp.status_code, headers=cabecalhos)


if __name__ == "__main__":
    app.run(port=PORTA)