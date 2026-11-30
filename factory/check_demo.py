import argparse
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from intake import JOBS, REPO, repository_slug, save


class Heading(HTMLParser):
    inside = False
    parts = None

    def handle_starttag(self, tag, attrs):
        if tag == "h1" and self.parts is None:
            self.parts = []
            self.inside = True

    def handle_endtag(self, tag):
        if tag == "h1":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


PAGE = Path(__file__).resolve().parents[1] / "index.html"


def read_browser_dom(page):
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    with TemporaryDirectory() as profile:
        result = subprocess.run(
            [str(chrome), "--headless", f"--user-data-dir={profile}", "--dump-dom", page.as_uri()],
            capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
        )
    return result.stdout


def check_greeting():
    if not PAGE.is_file():
        return "Aceite da issue #1 falhou: index.html ainda não existe."
    heading = Heading()
    heading.feed(read_browser_dom(PAGE))
    if "".join(heading.parts or []) != "Olá, fábrica!":
        return "Aceite da issue #1 falhou: o título no navegador deve ser “Olá, fábrica!”."


def check_subtitle():
    if not PAGE.is_file():
        return "Aceite da issue #2 falhou: index.html ainda não existe."
    dom = read_browser_dom(PAGE)
    if not re.search(r"<h1>Olá, fábrica!</h1>\s*<(p|h2)>A fábrica está funcionando\.</\1>", dom):
        return "Aceite da issue #2 falhou: falta o subtítulo “A fábrica está funcionando.” logo abaixo do título."


def check_panel_link():
    dom = read_browser_dom(PAGE)
    if not re.search(r'<a\s+href="factory/jobs/index\.html">Ver o painel</a>', dom):
        return "Aceite da issue #3 falhou: falta o link “Ver o painel” para o painel da triagem."
    if "Triagem da fábrica" not in read_browser_dom(JOBS / "index.html"):
        return "Aceite da issue #3 falhou: o destino não mostrou o painel da triagem."


def check_operation_note():
    dom = read_browser_dom(PAGE)
    if not re.search(
        r'<a\b[^>]*>Ver o painel</a>[\s\S]*?<footer\b[^>]*>\s*'
        r'<p>Acompanhe a operação na esteira da fábrica\.</p>\s*</footer>',
        dom,
    ):
        return "Aceite da issue #22 falhou: falta a nota de operação no rodapé abaixo de “Ver o painel”."


CHECKS = {1: check_greeting, 2: check_subtitle, 3: check_panel_link}
class PageDescription(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_head = False
        self.descriptions = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.in_head = True
        if self.in_head and tag == "meta":
            attributes = dict(attrs)
            if (attributes.get("name") or "").lower() == "description":
                self.descriptions.append(attributes.get("content"))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


def check_page_description():
    parser = PageDescription()
    parser.feed(PAGE.read_text(encoding="utf-8"))
    if parser.descriptions != ["Acompanhe a triagem e a esteira da fábrica de software."]:
        return "Aceite da issue #26 falhou: o cabeçalho precisa conter uma única descrição com o texto solicitado."


class MainLandmark(HTMLParser):
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                 "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.main_count = 0
        self.in_main = False
        self.main_available = False
        self.ancestors = []
        self.footer_positions = set()
        self.texts = set()
        self.tag = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = ("hidden" in attrs or "inert" in attrs
                  or (attrs.get("aria-hidden") or "").lower() == "true")
        available = not hidden and all(not blocked for _, blocked in self.ancestors)
        if tag == "main":
            self.main_count += 1
            self.in_main = True
            self.main_available = (available and attrs.get("role") in (None, "main")
                                   and all(parent != "footer" for parent, _ in self.ancestors))
        elif tag == "footer":
            self.footer_positions.add(self.in_main)
        elif self.in_main and available and (tag in ("h1", "h2", "p") or (
                tag == "a" and attrs.get("href") == "factory/jobs/index.html")):
            self.tag = tag
            self.parts = []
        if tag not in self.VOID_TAGS:
            self.ancestors.append((tag, hidden or tag == "template"))

    def handle_data(self, data):
        if self.tag is not None and all(not blocked for _, blocked in self.ancestors):
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_main = False
            self.tag = None
        elif tag == self.tag:
            self.texts.add((tag, "".join(self.parts).strip()))
            self.tag = None
        for index in range(len(self.ancestors) - 1, -1, -1):
            if self.ancestors[index][0] == tag:
                del self.ancestors[index:]
                break


def check_main_landmark():
    parser = MainLandmark()
    parser.feed(PAGE.read_text(encoding="utf-8"))
    parser.close()
    if parser.main_count != 1 or parser.in_main:
        return "Aceite falhou: a página precisa conter um único <main> completo."
    if not parser.main_available:
        return "Aceite falhou: <main> precisa estar disponível como região principal fora do rodapé."
    if ("h1", "Olá, fábrica!") not in parser.texts or not any(
            (tag, "A fábrica está funcionando.") in parser.texts for tag in ("h2", "p")):
        return "Aceite falhou: o título e o subtítulo atuais precisam estar dentro de <main>."
    if ("a", "Ver o painel") not in parser.texts or parser.footer_positions != {False}:
        return "Aceite falhou: o link do painel precisa estar dentro de <main> e o rodapé fora."


ACCEPTANCE_CHECKS = {
    22: check_operation_note,
    26: check_page_description,
    50: check_main_landmark,
}


def main():
    parser = argparse.ArgumentParser(description="Executa o teste de aceite local de uma issue.")
    parser.add_argument("issue", type=int, nargs="?", default=1)
    parser.add_argument("--repo", type=repository_slug, default=REPO)
    args = parser.parse_args()
    if args.repo.lower() != REPO.lower():
        sys.exit(f"Os testes da demonstração são específicos de {REPO}.")
    number = args.issue
    check = ACCEPTANCE_CHECKS.get(number) or CHECKS.get(number)
    if check is None:
        sys.exit(f"A issue #{number} ainda não tem teste de aceite cadastrado.")

    try:
        job = JOBS / f"{number}.json"
        ticket = json.loads(job.read_text())["ticket"] if job.is_file() else None
        failure = check()
        message = failure or f"Aceite da issue #{number} passou."
        if ticket is not None:
            save(JOBS / f"{number}-aceite.json", json.dumps({"ticket": ticket, "message": message}))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Não foi possível concluir o teste da issue #{number}: {error}")
    if failure:
        sys.exit(failure)
    print(message)


if __name__ == "__main__":
    main()
