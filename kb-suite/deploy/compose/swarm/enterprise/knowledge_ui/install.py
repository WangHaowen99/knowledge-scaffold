"""Install the same knowledge navigation assets in the release and enterprise Web UI."""

import shutil
import sys
from pathlib import Path


def install(root: Path, *, source: bool = False) -> None:
    index = root / "index.html"
    original = index.read_text(encoding="utf-8")
    html = original
    if html.count("</head>") != 1:
        raise ValueError("WorkSwarm Web UI index is missing a unique head")
    target = root / "public" if source else root
    target.mkdir(exist_ok=True)
    for name in ("kb-reader.js", "kb-reader.css", "kb-citations.js"):
        shutil.copyfile(Path(__file__).with_name(name), target / name)
    tags = []
    if 'href="/kb-reader.css"' not in html:
        tags.append('<link rel="stylesheet" href="/kb-reader.css">')
    for script in ("kb-reader.js", "kb-citations.js"):
        # The enterprise source build must wait for the authenticated HTTP
        # bridge. Only the standalone wheel uses the host WebSocket.
        plain = f'<script defer src="/{script}"></script>'
        tag = plain
        if source and script == "kb-citations.js":
            tag = f'<script defer data-kb-enterprise src="/{script}"></script>'
            html = html.replace(plain, tag)
        if f'src="/{script}"' not in html:
            tags.append(tag)
    if tags:
        html = html.replace("</head>", "\n".join(tags) + "\n</head>")
    if original != html:
        index.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
