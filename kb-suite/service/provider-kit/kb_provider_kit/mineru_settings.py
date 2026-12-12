"""MinerU backend selection from adapter settings."""

from dataclasses import dataclass
MODES = ("pipeline", "hybrid", "vlm")
BACKENDS = {"pipeline": "pipeline", "hybrid": "hybrid-auto-engine", "vlm": "vlm-auto-engine"}


@dataclass(frozen=True)
class Mineru:
    enabled: bool
    api_url: str
    mode: str
    # the mineru-api backend sent with each task
    backend: str
    # "settings" (saved on the page) or "deployment" (KBS_MINERU_*)
    source: str

    def setting(self) -> dict:
        return {"enabled": self.enabled, "api_url": self.api_url, "mode": self.mode}


def from_saved(value: dict) -> Mineru:
    mode = value.get("mode") if value.get("mode") in MODES else "pipeline"
    return Mineru(bool(value.get("enabled")), str(value.get("api_url") or ""), mode, BACKENDS[mode], "settings")
