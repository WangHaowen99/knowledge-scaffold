"""Install the same knowledge navigation assets in the release and enterprise Web UI."""

import shutil
import sys
from pathlib import Path


def install(root: Path, *, source: bool = False) -> None:
    index = root / "index.html"
    html = index.read_text(encoding="utf-8")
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
        if f'src="/{script}"' not in html:
            tags.append(f'<script defer src="/{script}"></script>')
    if tags:
        index.write_text(html.replace("</head>", "\n".join(tags) + "\n</head>"), encoding="utf-8")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
