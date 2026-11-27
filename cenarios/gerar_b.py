"""Cenário B: gera o portal-b/ a partir do portal/ (CSS minificado + classes curtas).

Passo 1: copia o portal para portal-b/.
Passo 2: minifica todos os CSS do portal-b/.
Passo 3: descobre todas as classes e cria o mapa (nome original -> a, b, c...).
Passo 4: troca as classes no CSS e nos HTML do portal-b/.

Como usar (na raiz do projeto):
    .venv/bin/python cenarios/gerar_b.py

LIMITAÇÃO: o index-cdn.html é PULADO. Ele carrega o Bootstrap de um CDN
(site de terceiros), e não temos como trocar os nomes de classe dentro de um
CSS que não está no nosso disco. Se trocássemos só as classes do HTML, a
página quebraria. Ou seja: CSS de terceiros não é alcançado pela ofuscação.
"""
import json
import re
import shutil
from pathlib import Path

# Pasta do projeto = a pasta acima de "cenarios/" (onde este arquivo está)
RAIZ = Path(__file__).resolve().parent.parent
ORIGEM = RAIZ / "portal"      # cenário A (original, não é alterado)
DESTINO = RAIZ / "portal-b"   # cenário B (gerado por este script)
MAPA_JSON = RAIZ / "cenarios" / "mapa_classes.json"   # o mapa fica versionado

# Arquivos do portal que NÃO vão para o portal-b (e o motivo de cada um)
PULAR = {"index-cdn.html": "usa CSS de um CDN externo (terceiros)"}


# ---------------------------------------------------------------------------
# Passo 1: copiar
# ---------------------------------------------------------------------------
def copiar_portal():
    """Apaga o portal-b antigo (se existir) e copia o portal inteiro de novo."""
    if DESTINO.exists():
        shutil.rmtree(DESTINO)   # recomeça do zero: rodar 2x dá o mesmo resultado

    copiados = 0
    for arquivo in sorted(ORIGEM.rglob("*")):        # sorted = ordem sempre igual
        if arquivo.is_dir():
            continue                                  # pastas são criadas ao copiar
        relativo = arquivo.relative_to(ORIGEM)        # ex.: css/main.css
        if relativo.as_posix() in PULAR:
            print(f"AVISO: pulei {relativo} ({PULAR[relativo.as_posix()]})")
            continue
        saida = DESTINO / relativo
        saida.parent.mkdir(parents=True, exist_ok=True)   # cria a pasta se faltar
        shutil.copy2(arquivo, saida)                  # copia o arquivo sem mudar nada
        copiados += 1
    return copiados


# ---------------------------------------------------------------------------
# Proteção: pedaços do CSS que nunca podem ser alterados
# ---------------------------------------------------------------------------
#   1) comentários  /* ... */   -> esses são apagados
#   2) textos entre aspas       -> "UTF-8", "InterLocal", 'abc'
#   3) url(...) sem aspas       -> url(img/a.png)
PROTEGIDOS = re.compile(
    r"(?P<comentario>/\*.*?\*/)"             # comentário (.*? = o menor trecho possível)
    r"|\"(?:\\.|[^\"\\])*\""                  # texto entre aspas duplas
    r"|'(?:\\.|[^'\\])*'"                     # texto entre aspas simples
    r"|url\(\s*[^\"'\s)][^)]*\)",             # url( sem aspas )
    re.DOTALL | re.IGNORECASE,
)


def proteger(css):
    """Troca comentários/textos/url() por marcas. Devolve (css_com_marcas, guardados)."""
    guardados = []   # os pedaços protegidos ficam aqui enquanto mexemos no resto

    def guardar(m):
        if m.group("comentario"):
            return " "                       # comentário some (vira um espaço)
        guardados.append(m.group(0))         # texto/url: guarda o original
        return f"\x00{len(guardados) - 1}\x00"   # e deixa uma marca no lugar

    return PROTEGIDOS.sub(guardar, css), guardados


def restaurar(css, guardados):
    """Devolve cada pedaço protegido para o lugar da sua marca."""
    return re.sub(r"\x00(\d+)\x00", lambda m: guardados[int(m.group(1))], css)


# ---------------------------------------------------------------------------
# Passo 2: minificar
# ---------------------------------------------------------------------------
def minificar_css(css):
    """Devolve o CSS sem comentários e sem espaços desnecessários."""
    css, guardados = proteger(css)

    css = re.sub(r"\s+", " ", css)            # qualquer quebra/sequência de espaços vira 1 espaço
    css = re.sub(r"\s*([{};,])\s*", r"\1", css)   # sem espaço em volta de  { } ; ,
    css = re.sub(r":\s+", ":", css)           # sem espaço DEPOIS de ":" (margin: 0 -> margin:0)
    css = re.sub(r"\s+!", "!", css)           # "red !important" -> "red!important"
    css = css.replace(";}", "}")              # o último ";" de cada regra é dispensável
    css = css.strip()

    # Não mexemos em espaços perto de + - > ~ ( ) nem entre valores:
    #   calc(1rem + 2vw), margin:0 auto e "@media (a) and (b)" continuam como estavam.
    return restaurar(css, guardados)


def minificar_todos_os_css():
    """Minifica cada .css do portal-b e mostra o tamanho antes e depois."""
    print(f"{'arquivo':<28}{'antes':>10}{'depois':>10}{'economia':>10}")
    for arquivo in sorted(DESTINO.rglob("*.css")):
        original = arquivo.read_text(encoding="utf-8")
        pequeno = minificar_css(original)
        arquivo.write_text(pequeno, encoding="utf-8")
        antes = len(original.encode("utf-8"))
        depois = len(pequeno.encode("utf-8"))
        nome = arquivo.relative_to(DESTINO).as_posix()
        print(f"{nome:<28}{antes:>10}{depois:>10}{1 - depois / antes:>10.1%}")


# ---------------------------------------------------------------------------
# Passo 3: descobrir as classes e montar o mapa
# ---------------------------------------------------------------------------
# "Prelúdio" = o que vem antes de uma "{": os seletores (.a .b) ou o @media (...).
# Só nele existem nomes de classe. Dentro das chaves ficam as declarações
# (color:red;...), onde um ponto quase nunca é classe (ex.: 0.9rem).
PRELUDIO = re.compile(r"([^{};]*)\{")

# Uma classe no CSS: ponto + nome que começa com letra, "_" ou "-".
# Por isso ".5rem" e ".98px" (ponto + número) NÃO contam como classe.
CLASSE_CSS = re.compile(r"\.(-?[_a-zA-Z][_a-zA-Z0-9-]*)")

# Seletor de atributo que olha o conteúdo de class: [class*=...], [class^=...]
ATRIBUTO_CLASSE = re.compile(r"\[\s*class\s*[~|^$*]=")

# O atributo class="..." (ou class='...') dentro do HTML
CLASSE_HTML = re.compile(r"""(?<![\w-])class\s*=\s*(["'])(.*?)\1""", re.DOTALL)


def classes_do_css(css, nome_arquivo):
    """Devolve o conjunto de classes usadas nos seletores deste CSS."""
    texto, _ = proteger(css)          # ignora textos, url() e comentários
    achadas = set()
    for prelud in PRELUDIO.findall(texto):
        if "\\" in prelud:
            raise SystemExit(f"PARE: seletor com barra invertida em {nome_arquivo}: {prelud!r}")
        if ATRIBUTO_CLASSE.search(prelud):
            print(f"AVISO: seletor de atributo sobre class em {nome_arquivo}: {prelud[:80]!r}")
        achadas.update(CLASSE_CSS.findall(prelud))
    return achadas


def classes_do_html(html):
    """Devolve o conjunto de classes usadas nos class="..." deste HTML."""
    achadas = set()
    for m in CLASSE_HTML.finditer(html):
        achadas.update(m.group(2).split())    # "a b c" vira {"a", "b", "c"}
    return achadas


def nome_curto(posicao):
    """0 -> a, 1 -> b, ... 25 -> z, 26 -> aa, 27 -> ab, ..."""
    n = posicao + 1
    letras = ""
    while n > 0:
        n, resto = divmod(n - 1, 26)
        letras = chr(ord("a") + resto) + letras
    return letras


def criar_mapa(classes):
    """Ordena os nomes e dá a, b, c... na ordem (sempre o mesmo resultado)."""
    return {nome: nome_curto(i) for i, nome in enumerate(sorted(classes))}


def verificar_sem_js_nem_style(htmls):
    """Para se algum HTML tiver <script> ou <style>: classes dentro deles ficariam sem troca."""
    for arquivo, html in htmls.items():
        if re.search(r"<(script|style)\b", html, re.IGNORECASE):
            raise SystemExit(f"PARE: {arquivo} tem <script> ou <style>; a troca de classes não cobre isso.")
    if list(DESTINO.rglob("*.js")):
        raise SystemExit("PARE: existe arquivo .js no portal-b; a troca de classes não cobre isso.")


def descobrir_classes():
    """Lê o portal-b e devolve (mapa, resumo das contagens, htmls lidos)."""
    htmls = {a: a.read_text(encoding="utf-8") for a in sorted(DESTINO.rglob("*.html"))}
    verificar_sem_js_nem_style(htmls)

    bootstrap, portal = set(), set()
    for arquivo in sorted(DESTINO.rglob("*.css")):
        achadas = classes_do_css(arquivo.read_text(encoding="utf-8"), arquivo.name)
        # o que está na pasta vendor/ é de terceiros (Bootstrap)
        (bootstrap if "vendor" in arquivo.parts else portal).update(achadas)
    for html in htmls.values():
        portal.update(classes_do_html(html))     # classes escritas nos HTML

    todas = bootstrap | portal
    resumo = {
        "total": len(todas),
        "bootstrap": len(bootstrap),
        "so_portal": len(todas - bootstrap),     # existem só no portal
        "nos_dois": len(bootstrap & portal),     # nome igual no Bootstrap e no portal
    }
    return criar_mapa(todas), resumo, htmls


def salvar_mapa(mapa):
    """Grava o mapa em cenarios/mapa_classes.json (chaves em ordem alfabética)."""
    texto = json.dumps(mapa, indent=2, ensure_ascii=False, sort_keys=True)
    MAPA_JSON.write_text(texto + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Passo 4: trocar as classes
# ---------------------------------------------------------------------------
def trocar_classes_css(css, mapa):
    """Troca .nome-original por .curto, só nos seletores."""
    texto, guardados = proteger(css)

    def trocar_prelud(m):
        novo = CLASSE_CSS.sub(lambda c: "." + mapa[c.group(1)], m.group(1))
        return novo + "{"

    texto = PRELUDIO.sub(trocar_prelud, texto)
    return restaurar(texto, guardados)


def trocar_classes_html(html, mapa):
    """Troca cada nome dentro de class="..." pelo nome curto."""
    def trocar(m):
        aspas = m.group(1)
        novas = " ".join(mapa[nome] for nome in m.group(2).split())
        return f"class={aspas}{novas}{aspas}"

    return CLASSE_HTML.sub(trocar, html)


def aplicar_mapa(mapa, htmls):
    """Reescreve os CSS e os HTML do portal-b com os nomes curtos."""
    for arquivo in sorted(DESTINO.rglob("*.css")):
        css = arquivo.read_text(encoding="utf-8")
        arquivo.write_text(trocar_classes_css(css, mapa), encoding="utf-8")
    for arquivo, html in htmls.items():
        arquivo.write_text(trocar_classes_html(html, mapa), encoding="utf-8")


def conferir_resultado(mapa):
    """Confere se sobrou algum nome antigo; se sobrar, para o script."""
    novos = set(mapa.values())
    usadas = set()
    for arquivo in sorted(DESTINO.rglob("*.css")):
        usadas |= classes_do_css(arquivo.read_text(encoding="utf-8"), arquivo.name)
    for arquivo in sorted(DESTINO.rglob("*.html")):
        usadas |= classes_do_html(arquivo.read_text(encoding="utf-8"))
    estranhas = usadas - novos
    if estranhas:
        raise SystemExit(f"PARE: sobraram classes sem trocar: {sorted(estranhas)[:10]}")
    print(f"Conferência OK: {len(usadas)} classes em uso, todas já com nome curto.")


def main():
    if not ORIGEM.is_dir():
        raise SystemExit(f"Não achei a pasta {ORIGEM}")
    total = copiar_portal()
    print(f"OK: {total} arquivos copiados para {DESTINO}")

    minificar_todos_os_css()

    mapa, resumo, htmls = descobrir_classes()
    salvar_mapa(mapa)
    print(f"Classes mapeadas: {resumo['total']} "
          f"(Bootstrap: {resumo['bootstrap']}, só do portal: {resumo['so_portal']}, "
          f"nome igual nos dois: {resumo['nos_dois']})")
    print(f"Mapa salvo em {MAPA_JSON}")

    aplicar_mapa(mapa, htmls)
    conferir_resultado(mapa)


if __name__ == "__main__":
    main()
