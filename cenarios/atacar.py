"""Ataca um cenário com uma ferramenta de clonagem e mede o resultado.

Fluxo de cada execução:
  1. cria uma pasta de clone nova e vazia
  2. (cenário C) aquece o proxy abrindo cada página uma vez
  3. roda a ferramenta (wget) contra o cenário
  4. acha a pasta que a ferramenta criou
  5. serve essa pasta em 127.0.0.1:9000
  6. abre o clone no Chromium, bloqueando as portas 8001, 8002 e 8003
  7. compara o screenshot com o do cenário A
  8. grava uma linha em cenarios/resultados.csv

Modo controle (--ferramenta controle): captura o cenário A duas vezes e compara
as duas capturas, para medir o ruído natural da renderização.

Modo singlefile_manual: o clone é um arquivo só, capturado à mão pelo usuário
(cenarios/singlefile_manual/<cenario>_<pagina>). Não baixa nada: serve o arquivo,
renderiza, compara com o A e grava a linha. Recusa se a combinação já está no CSV.

Antes de rodar, o cenário escolhido e o cenário A precisam estar no ar
(A=8001, B=8002, C=8003).

Como usar:
    .venv/bin/python cenarios/atacar.py --cenario B --pagina todas \\
        --fase piloto --repeticoes 3 --timeout 120
    .venv/bin/python cenarios/atacar.py --cenario A --ferramenta controle \\
        --pagina todas --fase piloto --repeticoes 3 --timeout 120

Também grava cenarios/ambiente.txt com as versões das ferramentas.
"""
import argparse
import csv
import hashlib
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image
from playwright.sync_api import sync_playwright

from comparar import capturar, comparar_imagens

RAIZ = Path(__file__).resolve().parent
PASTA_CLONES = RAIZ / "clones"
PASTA_CAPTURAS = RAIZ / "capturas"
ARQ_CSV = RAIZ / "resultados.csv"
ARQ_AMBIENTE = RAIZ / "ambiente.txt"

CENARIOS = {"A": 8001, "B": 8002, "C": 8003}
PAGINAS = ["index.html", "dashboard.html", "boletim.html"]
PORTA_CLONE = 9000                      # onde o clone é servido para o Playwright
PORTAS_BLOQUEADAS = tuple(CENARIOS.values())    # o clone não pode buscar nada na origem
FASES = ["piloto", "oficial"]
CONTROLE = "controle"                   # "ferramenta" do modo controle

# Captura manual: o clone já existe em cenarios/singlefile_manual/<cenario>_<pagina>
# (um arquivo só, com tudo embutido). Não há nada para baixar.
SINGLEFILE = "singlefile_manual"
PASTA_SINGLEFILE = RAIZ / "singlefile_manual"
AVISO_SINGLEFILE = ("captura manual com a extensão SingleFile 1.41.1 no Chrome, com outras "
                    "extensões ativas (elemento injetado por uma delas aparece nas cópias)")

# Captura manual no DevTools (aba anônima): C_index.html (Copy outerHTML) + "0" (a fonte).
# Só vale para C x index.html. Os dois arquivos são copiados sem mudar nenhum byte.
DEVTOOLS = "devtools_manual"
PASTA_DEVTOOLS = RAIZ / "devtools_manual" / "C_index_anonimo"
AVISO_DEVTOOLS = ("captura manual com DevTools em aba anônima (Copy outerHTML + fonte salva "
                  "à mão), sem correção da URL da fonte")

COLUNAS_CSV = ["data_hora", "fase", "cenario", "ferramenta", "pagina", "execucao",
               "diferenca_pixels_pct", "arquivos_baixados", "css_baixado", "observacoes"]

# Cada ferramenta é uma função que recebe (url, pasta) e devolve o comando.
# O HTTrack roda com a configuração padrão, sem nenhuma opção extra.
FERRAMENTAS = {
    "wget": lambda url, pasta: ["wget", "-m", "-p", "-k", "-P", pasta, url],
    "httrack": lambda url, pasta: ["httrack", url, "-O", pasta],
    # navegador headless (Playwright): salva o HTML renderizado e o que a página carregou
    "headless": lambda url, pasta: [sys.executable, str(RAIZ / "clonar_headless.py"), url, pasta],
    # script próprio (requests + regex), sem navegador
    "script": lambda url, pasta: [sys.executable, str(RAIZ / "clonar_script.py"), url, pasta],
}


# ---------------------------------------------------------------- etapa 1 ---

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
            stderr=subprocess.PIPE,         # guardamos o stderr só para explicar uma falha
            timeout=timeout,                # se passar disso, o subprocess mata a ferramenta
            text=True,
            errors="replace",               # caracteres estranhos não derrubam o script
        )
    except subprocess.TimeoutExpired:
        return None, "tempo esgotado"
    except FileNotFoundError:
        raise SystemExit(f"PARE: não achei o programa '{comando[0]}' no PATH.")

    if resultado.returncode != 0:
        aviso = f"{ferramenta} saiu com código {resultado.returncode}"
        ultimas = [l.strip() for l in resultado.stderr.strip().splitlines() if l.strip()][-3:]
        if ultimas:                         # só as 3 últimas linhas, em texto curto
            aviso += f" (stderr: {' | '.join(ultimas)[-300:]})"
        return resultado.returncode, aviso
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


# Assinaturas (primeiros bytes) dos arquivos sem extensão que sabemos reconhecer.
ASSINATURAS = [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"wOFF", "font/woff"),
    (b"wOF2", "font/woff2"),
]


def tipo_pelos_bytes(caminho):
    """Reconhece o tipo de um arquivo pelos primeiros bytes. Devolve None se não souber."""
    try:
        with open(caminho, "rb") as f:
            inicio = f.read(512)
    except OSError:
        return None
    for assinatura, tipo in ASSINATURAS:
        if inicio.startswith(assinatura):
            return tipo
    texto = inicio.lstrip()
    if texto.startswith(b"<svg") or (texto.startswith(b"<?xml") and b"<svg" in inicio):
        return "image/svg+xml"
    return None


class ServidorDoClone(SimpleHTTPRequestHandler):
    """Servidor de arquivos comum, mas arquivos SEM extensão têm o tipo reconhecido pelos bytes.

    Arquivos com extensão seguem o comportamento normal do http.server.
    """

    def guess_type(self, path):
        if not os.path.splitext(path)[1]:                   # sem extensão
            tipo = tipo_pelos_bytes(path)
            if tipo:
                return tipo
        return super().guess_type(path)

    def log_message(self, *args):
        pass                                                # sem log no terminal


@contextmanager
def servir_pasta(pasta, porta=PORTA_CLONE):
    """Serve `pasta` em 127.0.0.1:<porta> enquanto o bloco `with` roda.

    O servidor roda numa thread deste mesmo programa e é sempre encerrado no
    final, mesmo se der erro lá dentro.
    """
    if porta_ocupada(porta):
        raise SystemExit(f"PARE: a porta {porta} já está em uso. Feche o que está nela.")

    servidor = ThreadingHTTPServer(("127.0.0.1", porta),
                                   partial(ServidorDoClone, directory=str(pasta)))
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    try:
        yield                               # aqui o código de dentro do `with` roda
    finally:
        servidor.shutdown()                 # para de atender
        servidor.server_close()             # libera a porta
        thread.join(timeout=5)


# ---------------------------------------------------------------- etapa 2 ---

def nome_base(pagina):
    """'index.html' -> 'index' (usado nos nomes dos arquivos de captura)."""
    return pagina.replace(".html", "")


def aquecer_proxy(navegador, porta):
    """Abre cada página uma vez, para o proxy (cenário C) já ter o CSS em cache."""
    for pagina in PAGINAS:
        aba = navegador.new_page()
        aba.goto(f"http://127.0.0.1:{porta}/{pagina}", wait_until="networkidle")
        aba.close()


def capturar_referencia_a(navegador, pagina):
    """Tira o screenshot do cenário A desta página e devolve o caminho do arquivo."""
    destino = PASTA_CAPTURAS / f"{nome_base(pagina)}_A_ref.png"
    capturar(navegador, f"http://127.0.0.1:{CENARIOS['A']}/{pagina}", destino)
    return destino


def medir_diferenca(arq_a, arq_b, arq_diff):
    """Devolve (pct_texto, observacao). pct_texto fica vazio se os tamanhos não batem."""
    resultado = comparar_imagens(arq_a, arq_b, arq_diff)
    if resultado is None:
        tam_a, tam_b = Image.open(arq_a).size, Image.open(arq_b).size
        return "", f"tamanhos diferentes: {tam_a[0]}x{tam_a[1]} vs {tam_b[0]}x{tam_b[1]}"
    diferentes, total = resultado
    return f"{100 * diferentes / total:.3f}", ""    # diferença bruta, sem limiar


def resumo_bloqueadas(urls):
    """Texto curto com as requisições bloqueadas (porta + caminho, sem repetir)."""
    if not urls:
        return ""
    caminhos = []
    for u in urls:
        alvo = urlparse(u)
        caminho = f":{alvo.port}{alvo.path}"        # ex.: ":8001/css/main.css"
        if caminho not in caminhos:
            caminhos.append(caminho)
    return f"bloqueadas={len(urls)}: " + " ".join(caminhos[:5])


def gravar_linha(fase, cenario, ferramenta, pagina, execucao, diferenca="",
                 arquivos="", css="", observacoes=""):
    """Acrescenta uma linha em resultados.csv (e escreve o cabeçalho se for a primeira)."""
    novo = not ARQ_CSV.exists()
    with open(ARQ_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if novo:
            w.writerow(COLUNAS_CSV)
        w.writerow([datetime.now().isoformat(timespec="seconds"), fase, cenario, ferramenta,
                    pagina, execucao, diferenca, arquivos, css, observacoes])


def proxima_execucao_controle(pagina):
    """Número da próxima linha de controle desta página (o controle não tem pasta de clone)."""
    if not ARQ_CSV.exists():
        return 1
    with open(ARQ_CSV, newline="", encoding="utf-8") as f:
        feitas = [l for l in csv.DictReader(f)
                  if l["ferramenta"] == CONTROLE and l["pagina"] == pagina]
    return len(feitas) + 1


def executar_controle(navegador, pagina, fase):
    """Captura o cenário A duas vezes e compara, para medir o ruído da renderização."""
    n = proxima_execucao_controle(pagina)
    base = nome_base(pagina)
    url = f"http://127.0.0.1:{CENARIOS['A']}/{pagina}"
    captura_1 = PASTA_CAPTURAS / f"{base}_controle_{n}_1.png"
    captura_2 = PASTA_CAPTURAS / f"{base}_controle_{n}_2.png"
    capturar(navegador, url, captura_1)
    capturar(navegador, url, captura_2)
    pct, obs = medir_diferenca(captura_1, captura_2, PASTA_CAPTURAS / f"{base}_controle_{n}_diff.png")
    gravar_linha(fase, "A", CONTROLE, pagina, n, diferenca=pct, observacoes=obs)
    return n, pct, obs


def executar(navegador, cenario, ferramenta, pagina, fase, timeout):
    """Uma execução completa de ataque. Sempre grava uma linha, mesmo se algo falhar."""
    n = proxima_execucao(cenario, ferramenta, pagina)
    pasta = pasta_nova(cenario, ferramenta, pagina, n)
    url = f"http://127.0.0.1:{CENARIOS[cenario]}/{pagina}"
    obs = []
    pct, arquivos, css = "", "", ""

    if cenario == "C":
        aquecer_proxy(navegador, CENARIOS["C"])

    _, aviso = rodar_ferramenta(ferramenta, url, pasta, timeout)
    if aviso:
        obs.append(aviso)

    clone = achar_pasta_clone(pasta, pagina)
    if clone is None or not (clone / pagina).exists():
        obs.append("página não encontrada no clone")
    else:
        arquivos = sum(1 for p in clone.rglob("*") if p.is_file())
        css = "sim" if any(clone.rglob("*.css")) else "não"
        try:
            with servir_pasta(clone):
                captura = PASTA_CAPTURAS / f"{cenario}_{ferramenta}_{nome_base(pagina)}_{n}.png"
                bloqueadas = capturar(navegador, f"http://127.0.0.1:{PORTA_CLONE}/{pagina}",
                                      captura, PORTAS_BLOQUEADAS)
            if bloqueadas:
                obs.append(resumo_bloqueadas(bloqueadas))
            referencia = capturar_referencia_a(navegador, pagina)
            pct, aviso = medir_diferenca(referencia, captura, captura.with_name(captura.stem + "_diff.png"))
            if aviso:
                obs.append(aviso)
        except Exception as erro:           # qualquer falha de render vira observação
            obs.append(f"erro ao renderizar: {erro}")

    gravar_linha(fase, cenario, ferramenta, pagina, n, pct, arquivos, css, "; ".join(obs))
    return n, pct, arquivos, css, "; ".join(obs)


def ja_gravada(fase, cenario, ferramenta, pagina):
    """True se o CSV já tem uma linha com essa combinação (cenario, ferramenta, pagina, fase)."""
    if not ARQ_CSV.exists():
        return False
    with open(ARQ_CSV, newline="", encoding="utf-8") as f:
        return any(l["fase"] == fase and l["cenario"] == cenario
                   and l["ferramenta"] == ferramenta and l["pagina"] == pagina
                   for l in csv.DictReader(f))


def executar_singlefile(navegador, cenario, pagina, fase):
    """Mede um clone que é um arquivo só (captura manual). Sempre grava uma linha."""
    n = 1                                   # só existe uma captura manual de cada página
    obs = [AVISO_SINGLEFILE]
    pct, arquivos, css = "", "", ""

    # O nome tem que bater exatamente, maiúsculas incluídas (o disco do Windows não diferencia)
    nome = f"{cenario}_{pagina}"
    existentes = os.listdir(PASTA_SINGLEFILE) if PASTA_SINGLEFILE.exists() else []
    if nome not in existentes:
        obs.append(f"arquivo não encontrado: singlefile_manual/{nome}")
    else:
        # Copia o arquivo para uma pasta de execução, igual às outras ferramentas
        pasta = pasta_nova(cenario, SINGLEFILE, pagina, n)
        clone = pasta / f"127.0.0.1_{CENARIOS[cenario]}"
        clone.mkdir()
        shutil.copyfile(PASTA_SINGLEFILE / nome, clone / pagina)
        arquivos = sum(1 for p in clone.rglob("*") if p.is_file())
        css = "sim" if any(clone.rglob("*.css")) else "não"
        try:
            with servir_pasta(clone):
                captura = PASTA_CAPTURAS / f"{cenario}_{SINGLEFILE}_{nome_base(pagina)}_{n}.png"
                bloqueadas = capturar(navegador, f"http://127.0.0.1:{PORTA_CLONE}/{pagina}",
                                      captura, PORTAS_BLOQUEADAS)
            if bloqueadas:
                obs.append(resumo_bloqueadas(bloqueadas))
            referencia = capturar_referencia_a(navegador, pagina)
            pct, aviso = medir_diferenca(referencia, captura, captura.with_name(captura.stem + "_diff.png"))
            if aviso:
                obs.append(aviso)
        except Exception as erro:           # qualquer falha de render vira observação
            obs.append(f"erro ao renderizar: {erro}")

    gravar_linha(fase, cenario, SINGLEFILE, pagina, n, pct, arquivos, css, "; ".join(obs))
    return n, pct, arquivos, css, "; ".join(obs)


def hash_do_arquivo(caminho):
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()


def executar_devtools(navegador, fase, timeout):
    """Mede a captura manual do DevTools (C x index.html). Sempre grava uma linha."""
    cenario, pagina, n = "C", "index.html", 1
    obs = [AVISO_DEVTOOLS, f"timeout informado: {timeout}s"]
    pct, arquivos, css = "", "", ""

    # Os nomes têm que bater exatamente, maiúsculas incluídas
    existentes = os.listdir(PASTA_DEVTOOLS) if PASTA_DEVTOOLS.exists() else []
    faltando = [nome for nome in ("C_index.html", "0") if nome not in existentes]
    if faltando:
        obs.append(f"arquivo não encontrado: {', '.join(faltando)}")
    else:
        pasta = pasta_nova(cenario, DEVTOOLS, pagina, n)
        clone = pasta / f"127.0.0.1_{CENARIOS[cenario]}"
        clone.mkdir()
        # C_index.html vira index.html; a fonte "0" fica ao lado, sem renomear
        shutil.copyfile(PASTA_DEVTOOLS / "C_index.html", clone / pagina)
        shutil.copyfile(PASTA_DEVTOOLS / "0", clone / "0")
        if (hash_do_arquivo(PASTA_DEVTOOLS / "C_index.html") != hash_do_arquivo(clone / pagina)
                or hash_do_arquivo(PASTA_DEVTOOLS / "0") != hash_do_arquivo(clone / "0")):
            raise SystemExit("PARE: a cópia não ficou idêntica ao original.")
        arquivos = sum(1 for p in clone.rglob("*") if p.is_file())
        css = "sim" if any(clone.rglob("*.css")) else "não"
        inicio = time.time()
        try:
            with servir_pasta(clone):
                captura = PASTA_CAPTURAS / f"{cenario}_{DEVTOOLS}_{nome_base(pagina)}_{n}.png"
                bloqueadas = capturar(navegador, f"http://127.0.0.1:{PORTA_CLONE}/{pagina}",
                                      captura, PORTAS_BLOQUEADAS)
            print(f"renderização: {time.time() - inicio:.1f}s")
            if bloqueadas:
                obs.append(resumo_bloqueadas(bloqueadas))
            referencia = capturar_referencia_a(navegador, pagina)
            pct, aviso = medir_diferenca(referencia, captura, captura.with_name(captura.stem + "_diff.png"))
            if aviso:
                obs.append(aviso)
        except Exception as erro:           # qualquer falha de render vira observação
            obs.append(f"erro ao renderizar após {time.time() - inicio:.1f}s: {erro}")

    gravar_linha(fase, cenario, DEVTOOLS, pagina, n, pct, arquivos, css, "; ".join(obs))
    return n, pct, arquivos, css, "; ".join(obs)


# ---------------------------------------------------------------- etapa 3 ---

def versao_programa(comando):
    """Primeira linha da saída de `<programa> --version`, ou 'não instalado'."""
    try:
        saida = subprocess.run(comando, capture_output=True, text=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "não instalado"
    linhas = (saida.stdout or saida.stderr).strip().splitlines()
    return linhas[0] if linhas else "versão não informada"


def gravar_ambiente(navegador):
    """Grava cenarios/ambiente.txt com as versões usadas (refeito a cada execução)."""
    linhas = [
        f"data_hora: {datetime.now().isoformat(timespec='seconds')}",
        f"sistema: {platform.platform()}",
        f"python: {platform.python_version()}",
        f"playwright: {version('playwright')}",
        f"chromium: {navegador.version}",
        f"pillow: {version('pillow')}",
        f"wget: {versao_programa(['wget', '--version'])}",
        f"httrack: {versao_programa(['httrack', '--version'])}",
    ]
    ARQ_AMBIENTE.write_text("\n".join(linhas) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Ataca um cenário com uma ferramenta e mede a diferença para o A.")
    ap.add_argument("--cenario", required=True, choices=sorted(CENARIOS))
    ap.add_argument("--pagina", required=True, choices=PAGINAS + ["todas"])
    ap.add_argument("--ferramenta", default="wget",
                    choices=sorted(FERRAMENTAS) + [CONTROLE, SINGLEFILE, DEVTOOLS])
    ap.add_argument("--fase", required=True, choices=FASES)
    ap.add_argument("--repeticoes", required=True, type=int, help="quantas vezes repetir cada página")
    ap.add_argument("--timeout", required=True, type=int,
                    help="segundos para a ferramenta (no controle não é usado)")
    args = ap.parse_args()

    if args.repeticoes < 1:
        ap.error("--repeticoes precisa ser 1 ou mais")
    if args.ferramenta == CONTROLE and args.cenario != "A":
        ap.error("o modo controle só vale para o cenário A")

    paginas = PAGINAS if args.pagina == "todas" else [args.pagina]

    if args.ferramenta == SINGLEFILE:
        if args.repeticoes != 1:
            ap.error("captura manual: só existe uma captura de cada página, use --repeticoes 1")
        repetidas = [p for p in paginas if ja_gravada(args.fase, args.cenario, SINGLEFILE, p)]
        if repetidas:                       # recusa tudo, antes de rodar qualquer página
            ap.error(f"já existe linha no CSV para {args.cenario}/{SINGLEFILE}/"
                     f"{', '.join(repetidas)} na fase {args.fase}. Não vou gravar de novo.")

    if args.ferramenta == DEVTOOLS:
        if args.repeticoes != 1:
            ap.error("captura manual: só existe uma captura, use --repeticoes 1")
        if args.cenario != "C" or args.pagina != "index.html":
            ap.error("devtools_manual só vale para --cenario C --pagina index.html")
        if ja_gravada(args.fase, "C", DEVTOOLS, "index.html"):
            ap.error(f"já existe linha no CSV para C/{DEVTOOLS}/index.html na fase "
                     f"{args.fase}. Não vou gravar de novo.")

    PASTA_CAPTURAS.mkdir(exist_ok=True)
    with sync_playwright() as p:
        navegador = p.chromium.launch()
        try:
            gravar_ambiente(navegador)
            for repeticao in range(args.repeticoes):
                for pagina in paginas:
                    if args.ferramenta == CONTROLE:
                        n, pct, obs = executar_controle(navegador, pagina, args.fase)
                        print(f"controle #{n} {pagina}: diferença={pct}% obs='{obs}'")
                    elif args.ferramenta == SINGLEFILE:
                        n, pct, arq, css, obs = executar_singlefile(navegador, args.cenario,
                                                                    pagina, args.fase)
                        print(f"{args.cenario}/{SINGLEFILE}/{pagina} #{n}: diferença={pct}% "
                              f"arquivos={arq} css={css}")
                    elif args.ferramenta == DEVTOOLS:
                        n, pct, arq, css, obs = executar_devtools(navegador, args.fase, args.timeout)
                        print(f"{args.cenario}/{DEVTOOLS}/{pagina} #{n}: diferença={pct}% "
                              f"arquivos={arq} css={css} obs='{obs}'")
                    else:
                        n, pct, arq, css, obs = executar(navegador, args.cenario, args.ferramenta,
                                                         pagina, args.fase, args.timeout)
                        print(f"{args.cenario}/{args.ferramenta}/{pagina} #{n}: diferença={pct}% "
                              f"arquivos={arq} css={css} obs='{obs}'")
        finally:
            navegador.close()


if __name__ == "__main__":
    main()
