"""Install the enterprise login entry hook in a generated Lite Web page."""
from pathlib import Path
import sys


def render(entry: Path, enabled: bool) -> None:
    html = entry.read_text(encoding="utf-8")
    original = html
    for tag, suffix in (("style", ""), ("script", "-script")):
        marker = f'<{tag} id="enterprise-employee-login{suffix}">'
        before, found, rest = html.partition(marker)
        if found:
            _, end, after = rest.partition(f"</{tag}>")
            if not end:
                raise ValueError("Invalid employee login markup in generated index")
            html = before + after
    if enabled:
        if html.count("</head>") != 1:
            raise ValueError("Unexpected Lite Web entry point")
        css = Path(__file__).with_name("employee-login.css").read_text(encoding="utf-8")
        js = Path(__file__).with_name("employee-login.js").read_text(encoding="utf-8")
        html = html.replace("</head>", f'<style id="enterprise-employee-login">{css}</style>'
                            f'<script id="enterprise-employee-login-script">{js}</script></head>')
    if html != original:
        entry.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    render(Path(sys.argv[1]), sys.argv[2] == "true")
