"""Ataca um cenário com uma ferramenta de clonagem e mede o resultado.

ETAPA 1 (esta versão): cria a pasta do clone, roda o wget, acha a pasta que o
wget criou e serve essa pasta em 127.0.0.1:9000.

Antes de rodar, o cenário escolhido precisa estar no ar (A=8001, B=8002, C=8003).

Como usar (teste da etapa 1):
    .venv/bin/python cenarios/atacar.py --cenario A --pagina index.html --timeout 120
"""
import argparse
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
PASTA_CLONES = RAIZ / "clones"

CENARIOS = {"A": 8001, "B": 8002, "C": 8003}
PAGINAS = ["index.html", "dashboard.html", "boletim.html"]
PORTA_CLONE = 9000                      # onde o clone é servido para o Playwright

# Cada ferramenta é uma função que recebe (url, pasta) e devolve o comando.
# Para somar o HTTrack depois, basta uma linha nova aqui:
#     "httrack": lambda url, pasta: ["httrack", url, "-O", pasta],
FERRAMENTAS = {
    "wget": lambda url, pasta: ["wget", "-m", "-p", "-k", "-P", pasta, url],
}


def proxima_execucao(cenario, ferramenta, pagina):
    """Devolve o próximo número de execução (1, 2, 3...) sem sobrescrever nada."""
    base = PASTA_CLONES / cenario / ferramenta / pagina
    if not base.exists():
        return 1
    numeros = [int(p.name) for p in base.iterdir() if p.is_dir() and p.name.isdigit()]
    return max(numeros, default=0) + 1


def pasta_nova(cenario, ferramenta, pagina, n):
    """Cria cenarios/clones/<cenario>/<ferramenta>/<pagina>/<n>/ e garante que está vazia."""
    pasta = PASTA_CLONES / cenario / ferramenta / pagina / str(n)
    if pasta.exists() and any(pasta.iterdir()):
        raise SystemExit(f"PARE: a pasta {pasta} já tem arquivos. Não vou misturar execuções.")
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def rodar_ferramenta(ferramenta, url, pasta, timeout):
    """Roda a ferramenta. Devolve (codigo_de_saida, observacao).

    codigo_de_saida é None se o tempo esgotou. Um código diferente de 0 NÃO
    aborta: o wget devolve erro quando algum arquivo dá 404, mas clona o resto.
    """
    comando = FERRAMENTAS[ferramenta](url, str(pasta))
    try:
        resultado = subprocess.run(
            comando,
            stdout=subprocess.DEVNULL,      # não precisamos do texto que a ferramenta imprime
            stderr=subprocess.DEVNULL,
            timeout=timeout,                # se passar disso, o subprocess mata a ferramenta
        )
    except subprocess.TimeoutExpired:
        return None, "tempo esgotado"
    except FileNotFoundError:
        raise SystemExit(f"PARE: não achei o programa '{comando[0]}' no PATH.")

    if resultado.returncode != 0:
        return resultado.returncode, f"{ferramenta} saiu com código {resultado.returncode}"
    return 0, ""


def achar_pasta_clone(pasta_saida, pagina):
    """Acha a pasta do clone dentro da pasta da execução, sem assumir o nome.

    O wget cria "127.0.0.1+8001" (Windows) ou "127.0.0.1:8001" (macOS) e o
    HTTrack cria "127.0.0.1_8001". Todos começam com "127.0.0.1".
    Devolve o Path, ou None se não achou uma única pasta.
    """
    candidatas = [p for p in pasta_saida.iterdir() if p.is_dir() and p.name.startswith("127.0.0.1")]
    if len(candidatas) > 1:                 # desempata pela que tem a página
        candidatas = [p for p in candidatas if (p / pagina).exists()]
    if len(candidatas) == 1:
        return candidatas[0]
    return None


def porta_ocupada(porta):
    """True se alguém já está escutando nessa porta de 127.0.0.1."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", porta)) == 0   # 0 = conseguiu conectar


@contextmanager
def servir_pasta(pasta, porta=PORTA_CLONE):
    """Serve `pasta` em 127.0.0.1:<porta> enquanto o bloco `with` roda.

    O servidor é sempre encerrado no final, mesmo se der erro lá dentro.
    """
    if porta_ocupada(porta):
        raise SystemExit(f"PARE: a porta {porta} já está em uso. Feche o que está nela.")

    servidor = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(porta), "--bind", "127.0.0.1",
         "--directory", str(pasta)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):                 # espera até 5 segundos a porta abrir
            if porta_ocupada(porta):
                break
            time.sleep(0.1)
        else:
            raise SystemExit(f"PARE: o servidor do clone não abriu a porta {porta}.")
        yield                               # aqui o código de dentro do `with` roda
    finally:
        servidor.terminate()                # encerra o servidor
        servidor.wait(timeout=5)
        for _ in range(50):                 # no Windows a porta pode demorar um pouco a liberar
            if not porta_ocupada(porta):
                break
            time.sleep(0.1)


def main():
    ap = argparse.ArgumentParser(description="Etapa 1: clona, acha a pasta e serve o clone.")
    ap.add_argument("--cenario", required=True, choices=sorted(CENARIOS))
    ap.add_argument("--pagina", required=True, choices=PAGINAS)
    ap.add_argument("--ferramenta", default="wget", choices=sorted(FERRAMENTAS))
    ap.add_argument("--timeout", required=True, type=int, help="segundos para a ferramenta")
    args = ap.parse_args()

    url = f"http://127.0.0.1:{CENARIOS[args.cenario]}/{args.pagina}"
    n = proxima_execucao(args.cenario, args.ferramenta, args.pagina)
    pasta = pasta_nova(args.cenario, args.ferramenta, args.pagina, n)
    print(f"1. pasta da execução: {pasta}")

    codigo, obs = rodar_ferramenta(args.ferramenta, url, pasta, args.timeout)
    print(f"2. {args.ferramenta} terminou. código={codigo} obs='{obs}'")

    clone = achar_pasta_clone(pasta, args.pagina)
    if clone is None:
        raise SystemExit("PARE: não achei a pasta do clone.")
    arquivos = sum(1 for p in clone.rglob("*") if p.is_file())
    print(f"3. pasta do clone: {clone.name} ({arquivos} arquivos)")

    with servir_pasta(clone):
        resposta = urllib.request.urlopen(f"http://127.0.0.1:{PORTA_CLONE}/{args.pagina}")
        print(f"4. servidor do clone respondeu HTTP {resposta.status} ({len(resposta.read())} bytes)")
    print(f"5. servidor encerrado. porta {PORTA_CLONE} livre: {not porta_ocupada(PORTA_CLONE)}")


if __name__ == "__main__":
    main()
