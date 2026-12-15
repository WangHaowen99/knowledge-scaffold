"""Normalize Windows checkouts inside the image before applying LF patches."""

from pathlib import Path


def normalize(source: Path) -> None:
    for path in source.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml", ".yml", ".json", ".md", ".ts", ".tsx", ".css", ".sh"}:
            content = path.read_bytes()
            if b"\r\n" in content:
                path.write_bytes(content.replace(b"\r\n", b"\n"))


if __name__ == "__main__":
    for root in ("agent-core", "jiuwenswarm", "agent-gateway"):
        normalize(Path("/src") / root)
    normalize(Path("/opt/enterprise-plugins"))
