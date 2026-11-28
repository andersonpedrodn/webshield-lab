"""Mede a sobrecarga do Webshield (C) em relação ao original (A) e ao minificado (B).

Para cada página (index, dashboard, boletim) e cada cenário, com o Chromium
(Playwright) em 127.0.0.1 e SEM limitação de rede ou CPU, mede:
  - bytes transferidos e sem compressão, e número de requisições
  - TTFB do documento principal
  - FCP (first-contentful-paint)
  - só no C: t_style_ms (quando o loader acrescenta o <style>) e
    atraso_loader_ms = t_style_ms - responseEnd do documento
  - cache frio (contexto novo) e quente (2ª carga no mesmo contexto)

Não interpreta nada: grava os valores brutos, uma linha por execução.

Antes de rodar, os três servidores precisam estar no ar (8001, 8002, 8003).

Como usar:
    .venv/Scripts/python cenarios/medir_sobrecarga.py --fase piloto --repeticoes 1

Saídas (em cenarios/):
    resultados_sobrecarga.csv   uma linha por (cenário, página, cache, execução)
    sobrecarga_detalhe.csv      uma linha por requisição
    ambiente_sobrecarga.txt     versões e condições
"""
import argparse
import csv
import platform
import urllib.request
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from playwright.sync_api import sync_playwright

RAIZ = Path(__file__).resolve().parent
ARQ_CSV = RAIZ / "resultados_sobrecarga.csv"
ARQ_DETALHE = RAIZ / "sobrecarga_detalhe.csv"
ARQ_AMBIENTE = RAIZ / "ambiente_sobrecarga.txt"

CENARIOS = {"A": 8001, "B": 8002, "C": 8003}
PAGINAS = ["index.html", "dashboard.html", "boletim.html"]
CACHES = ["frio", "quente"]
FASES = ["piloto", "oficial"]
TELA = {"width": 1280, "height": 900}       # a mesma do atacar.py

COLUNAS = ["data_hora", "fase", "cenario", "pagina", "cache", "execucao",
           "requisicoes", "requisicoes_do_cache",
           "bytes_transferidos", "bytes_sem_compressao",
           "sem_comp_html", "sem_comp_css", "sem_comp_fonte", "sem_comp_imagem", "sem_comp_outros",
           "ttfb_ms", "ttfb_desde_inicio_ms", "fcp_ms", "t_style_ms", "atraso_loader_ms",
           "observacoes"]
COLUNAS_DETALHE = ["data_hora", "fase", "cenario", "pagina", "cache", "execucao",
                   "url", "tipo", "status", "mime", "bytes_transferidos",
                   "bytes_sem_compressao", "do_cache"]

# Só no C: anota quando o primeiro <style> entra no documento (o loader do Webshield).
# Roda antes de qualquer script da página; o relógio é o mesmo do responseEnd.
OBSERVAR_STYLE = """
(() => {
  const o = new MutationObserver(lista => {
    for (const m of lista) for (const n of m.addedNodes)
      if (n.nodeName === 'STYLE' && window.__ws_t_style === undefined)
        window.__ws_t_style = performance.now();
  });
  o.observe(document, {childList: true, subtree: true});
})();
"""

LER_TEMPOS = """
() => {
  const nav = performance.getEntriesByType('navigation')[0];
  const fcp = performance.getEntriesByName('first-contentful-paint')[0];
  return {
    requestStart: nav.requestStart, responseStart: nav.responseStart,
    responseEnd: nav.responseEnd, startTime: nav.startTime,
    fcp: fcp ? fcp.startTime : null,
    tStyle: window.__ws_t_style === undefined ? null : window.__ws_t_style
  };
}
"""


def categoria(req):
    """Em que grupo de bytes a requisição entra (pelo tipo que o Chromium informa)."""
    if req["tipo"] == "Document":
        return "html"
    if req["tipo"] == "Font":
        return "fonte"
    if req["tipo"] == "Image":
        return "imagem"
    if req["tipo"] == "Stylesheet" or req["mime"] == "text/css":
        return "css"            # no C o CSS chega por fetch(), o tipo é "Fetch" e o mime é text/css
    return "outros"


def arredondar(valor):
    return "" if valor is None else round(valor, 3)


def carregar(contexto, url, observar_style):
    """Abre a página (aba nova) e devolve (requisições, tempos, observações)."""
    pagina = contexto.new_page()
    cdp = contexto.new_cdp_session(pagina)
    cdp.send("Network.enable")
    reqs = {}                                # requestId -> dados da requisição

    def ao_pedir(e):
        if e["request"]["url"].startswith("http"):
            reqs.setdefault(e["requestId"], {
                "url": e["request"]["url"], "tipo": e.get("type", ""), "status": "",
                "mime": "", "transf": 0, "sem_comp": 0, "cache": False, "erro": ""})

    def ao_responder(e):
        r = reqs.get(e["requestId"])
        if r:
            r["status"] = e["response"]["status"]
            r["mime"] = e["response"].get("mimeType", "")
            r["tipo"] = e.get("type", r["tipo"])
            if e["response"].get("fromDiskCache") or e["response"].get("fromPrefetchCache"):
                r["cache"] = True

    def ao_receber(e):
        r = reqs.get(e["requestId"])
        if r:
            r["sem_comp"] += e["dataLength"]

    def ao_terminar(e):
        r = reqs.get(e["requestId"])
        if r:
            r["transf"] = e["encodedDataLength"]

    def ao_falhar(e):
        r = reqs.get(e["requestId"])
        if r:
            r["erro"] = e.get("errorText", "falhou")

    def do_cache_de_memoria(e):
        r = reqs.get(e["requestId"])
        if r:
            r["cache"] = True

    cdp.on("Network.requestWillBeSent", ao_pedir)
    cdp.on("Network.responseReceived", ao_responder)
    cdp.on("Network.dataReceived", ao_receber)
    cdp.on("Network.loadingFinished", ao_terminar)
    cdp.on("Network.loadingFailed", ao_falhar)
    cdp.on("Network.requestServedFromCache", do_cache_de_memoria)

    obs = []
    tempos = None
    try:
        pagina.goto(url, wait_until="networkidle")                  # espera as requisições acabarem
        pagina.evaluate("document.fonts.ready.then(() => true)")    # e as fontes
        tempos = pagina.evaluate(LER_TEMPOS)
    except Exception as erro:
        obs.append(f"erro ao carregar: {erro}")
    pagina.close()

    for r in reqs.values():
        if r["erro"]:
            obs.append(f"requisição falhou ({r['erro']}): {r['url']}")
        elif isinstance(r["status"], int) and r["status"] >= 400:
            obs.append(f"status {r['status']}: {r['url']}")
    return list(reqs.values()), tempos, obs


def linha_do_resultado(fase, cenario, pagina, cache, execucao, reqs, tempos, obs):
    linha = {"data_hora": datetime.now().isoformat(timespec="seconds"), "fase": fase,
             "cenario": cenario, "pagina": pagina, "cache": cache, "execucao": execucao,
             "requisicoes": len(reqs),
             "requisicoes_do_cache": sum(1 for r in reqs if r["cache"]),
             "bytes_transferidos": sum(r["transf"] for r in reqs),
             "bytes_sem_compressao": sum(r["sem_comp"] for r in reqs)}
    for grupo in ("html", "css", "fonte", "imagem", "outros"):
        linha["sem_comp_" + grupo] = sum(r["sem_comp"] for r in reqs if categoria(r) == grupo)
    if tempos:
        linha["ttfb_ms"] = arredondar(tempos["responseStart"] - tempos["requestStart"])
        linha["ttfb_desde_inicio_ms"] = arredondar(tempos["responseStart"] - tempos["startTime"])
        linha["fcp_ms"] = arredondar(tempos["fcp"])
        if tempos["fcp"] is None:
            obs.append("sem first-contentful-paint")
        if cenario == "C":                  # só o C tem loader
            linha["t_style_ms"] = arredondar(tempos["tStyle"])
            if tempos["tStyle"] is None:
                obs.append("nenhum <style> foi acrescentado")
            else:
                linha["atraso_loader_ms"] = arredondar(tempos["tStyle"] - tempos["responseEnd"])
    linha["observacoes"] = "; ".join(obs)
    return linha


def linhas_do_detalhe(base, reqs):
    return [dict(base, url=r["url"], tipo=r["tipo"], status=r["status"], mime=r["mime"],
                 bytes_transferidos=r["transf"], bytes_sem_compressao=r["sem_comp"],
                 do_cache="sim" if r["cache"] else "não") for r in reqs]


def gravar(arquivo, colunas, linhas):
    """Acrescenta linhas ao CSV (cria o cabeçalho se o arquivo ainda não existe)."""
    novo = not arquivo.exists()
    with open(arquivo, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=colunas)
        if novo:
            w.writeheader()
        w.writerows(linhas)


def combinacoes_gravadas(fase, repeticoes):
    """Combinações (cenario, pagina, cache, execucao) já no CSV nessa fase e dentro de 1..N."""
    if not ARQ_CSV.exists():
        return []
    with open(ARQ_CSV, newline="", encoding="utf-8") as f:
        return sorted({(l["cenario"], l["pagina"], l["cache"], l["execucao"])
                       for l in csv.DictReader(f)
                       if l["fase"] == fase and l["execucao"].isdigit()
                       and 1 <= int(l["execucao"]) <= repeticoes})


def servidor_no_ar(porta):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{porta}/index.html", timeout=5).read()
        return True
    except Exception:
        return False


def gravar_ambiente(navegador, fase, repeticoes):
    linhas = [
        f"data_hora: {datetime.now().isoformat(timespec='seconds')}",
        f"fase: {fase}",
        f"repeticoes: {repeticoes}",
        f"sistema: {platform.platform()}",
        f"python: {platform.python_version()}",
        f"playwright: {version('playwright')}",
        f"chromium: {navegador.version}",
        "navegador: headless, janela 1280x900, sem extensões",
        "throttling: nenhum (sem limitação de rede nem de CPU)",
        "rede: 127.0.0.1, sem latência nem perda simuladas",
        "servidor A e B: http.server do Python (python -m http.server)",
        f"servidor C: Flask {version('flask')} / Werkzeug {version('werkzeug')} (servidor de desenvolvimento)",
        "cache frio: contexto novo do navegador, 1ª carga",
        "cache quente: 2ª carga (aba nova) no mesmo contexto da fria",
        "C: 1 carga de aquecimento por página, descartada, antes das medições "
        "(para os caminhos do CSS já estarem protegidos no proxy)",
        "ordem: em cada repetição, página por página, A, B e C seguidos (frio e quente de cada um)",
        "atraso_loader_ms: t_style_ms - responseEnd do documento (só no C). "
        "t_style_ms: instante em que o 1º <style> entra no DOM (MutationObserver)",
    ]
    ARQ_AMBIENTE.write_text("\n".join(linhas) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Mede bytes, requisições, TTFB, FCP e atraso do loader em A, B e C.")
    ap.add_argument("--fase", required=True, choices=FASES)
    ap.add_argument("--repeticoes", required=True, type=int, help="quantas vezes repetir (sem padrão)")
    args = ap.parse_args()
    if args.repeticoes < 1:
        ap.error("--repeticoes precisa ser 1 ou mais")

    repetidas = combinacoes_gravadas(args.fase, args.repeticoes)
    if repetidas:                           # recusa tudo, antes de medir qualquer coisa
        ap.error(f"já existem {len(repetidas)} combinações no CSV na fase {args.fase} "
                 f"(ex.: {repetidas[0]}). Não vou gravar de novo.")

    for cenario, porta in CENARIOS.items():
        if not servidor_no_ar(porta):
            raise SystemExit(f"PARE: o servidor do cenário {cenario} (porta {porta}) não responde.")

    with sync_playwright() as p:
        navegador = p.chromium.launch()
        try:
            gravar_ambiente(navegador, args.fase, args.repeticoes)

            # Aquece o proxy do C: uma carga por página, descartada
            for pagina in PAGINAS:
                contexto = navegador.new_context(viewport=TELA)
                carregar(contexto, f"http://127.0.0.1:{CENARIOS['C']}/{pagina}", False)
                contexto.close()
            print("proxy do C aquecido (cargas descartadas)")

            for execucao in range(1, args.repeticoes + 1):
                for pagina in PAGINAS:
                    for cenario, porta in CENARIOS.items():
                        url = f"http://127.0.0.1:{porta}/{pagina}"
                        contexto = navegador.new_context(viewport=TELA)     # cache frio
                        if cenario == "C":
                            contexto.add_init_script(OBSERVAR_STYLE)
                        for cache in CACHES:                                # 2ª carga = quente
                            reqs, tempos, obs = carregar(contexto, url, cenario == "C")
                            linha = linha_do_resultado(args.fase, cenario, pagina, cache,
                                                       execucao, reqs, tempos, obs)
                            gravar(ARQ_CSV, COLUNAS, [linha])
                            base = {k: linha[k] for k in ("data_hora", "fase", "cenario", "pagina",
                                                          "cache", "execucao")}
                            gravar(ARQ_DETALHE, COLUNAS_DETALHE, linhas_do_detalhe(base, reqs))
                            print(f"#{execucao} {cenario} {pagina:<15}{cache:<7}"
                                  f"req={linha['requisicoes']} transf={linha['bytes_transferidos']} "
                                  f"ttfb={linha.get('ttfb_ms', '')} fcp={linha.get('fcp_ms', '')} "
                                  f"atraso={linha.get('atraso_loader_ms', '')}"
                                  + (f" obs='{linha['observacoes']}'" if linha["observacoes"] else ""))
                        contexto.close()
        finally:
            navegador.close()


if __name__ == "__main__":
    main()
