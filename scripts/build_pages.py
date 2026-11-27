"""Genera docs/index.html (GitHub Pages) a partir de docs/showcase.html, agregando la estructura HTML completa."""
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
body = (DOCS / "showcase.html").read_text(encoding="utf-8")
html = ('<!doctype html>\n<html lang="es">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
        '<style>:root{padding-top:env(safe-area-inset-top,0px);padding-bottom:env(safe-area-inset-bottom,0px)}'
        'body{margin:0}img{max-width:100%;height:auto}[hidden]{display:none!important}</style>\n'
        + body.replace("<header", "</head>\n<body>\n<header", 1) + "\n</body>\n</html>\n")
(DOCS / "index.html").write_text(html, encoding="utf-8")
print("docs/index.html generado")
