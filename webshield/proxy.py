import requests
from flask import Flask, request, Response

ORIGEM = "http://localhost:8001"  # Portal fictício
PORTA = 8003                      # Porta onde proxy escuta

IGNORAR = {"content-encoding", "content-length", "transfer-encoding", "connection"}

app = Flask(__name__)

@app.route("/", defaults={"caminho": ""}, methods=["GET", "POST"])
@app.route("/<path:caminho>", methods=["GET", "POST"])
def repassar(caminho):
    try:
        # 1) refaz o mesmo pedido para a origem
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

    # 2) devolve a resposta da origem ao navegador, igualzinha
    cabecalhos = [(k, v) for k, v in resp.headers.items() if k.lower() not in IGNORAR]
    return Response(resp.content, status=resp.status_code, headers=cabecalhos)


if __name__ == "__main__":
    app.run(port=PORTA)