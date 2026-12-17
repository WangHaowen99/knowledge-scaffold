"""Check the installed enterprise runtime against the pinned protocol and mask provider."""

import hashlib
from importlib.metadata import version
from pathlib import Path
import tomllib

import e2a
from security_mask import stream_mask


def main() -> None:
    protocol = Path(e2a.__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(protocol.read_text(encoding="utf-8"))["project"]["version"]
    if version("openjiuwen-e2a") != expected or e2a.__version__ != expected:
        raise ValueError("Installed E2A does not match pinned protocol")
    digest = hashlib.sha256(Path(stream_mask.__file__).read_bytes()).hexdigest()
    if version("openjiuwen-security") != "0.0.1b2" or digest != "9ad748ab3443ba4615200675e233fa40f73cab42b57b33467ca9d8d0b120b47a":
        raise ValueError("Unqualified stream mask provider")
    patterns = ["SYNTH123"]
    masker = stream_mask.StreamSensitiveMask(patterns)
    sample = "example SYNTH123"
    output = masker.push(sample[:-3]) + masker.push(sample[-3:]) + masker.finish()
    if not output or output == sample or output != stream_mask.mask_complete(sample, patterns):
        raise ValueError("Stream mask provider failed its compatibility check")


if __name__ == "__main__":
    main()
