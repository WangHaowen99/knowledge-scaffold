"""A MinerU mode check (contract 9.9): one synthetic page parsed for real, with the mode's backend."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from conftest import auth, make_client

from kb_gateway import mineru_trial
from kb_gateway.mineru import Checks

URL = "https://mineru.example.com:8000"
NO_WEIGHTS = "Repo id must be in the form 'repo_name' or 'namespace/repo_name': '/models/missing-vlm'."


class FakeMinerU:
    """mineru-api 3.x: tasks per backend end as ``outcomes`` says (completed / failed / running)."""

    def __init__(self, outcomes: dict[str, str]) -> None:
        self.outcomes = outcomes
        self.submitted: list[str] = []
        self.tasks: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/tasks":
            backend = next(
                name for name in ("hybrid-auto-engine", "vlm-auto-engine", "pipeline")
                if name.encode() in request.content
            )
            self.submitted.append(backend)
            self.tasks[f"t{len(self.submitted)}"] = backend
            return httpx.Response(202, json={"task_id": f"t{len(self.submitted)}", "status": "pending"})
        backend = self.tasks[request.url.path.split("/")[2]]
        outcome = self.outcomes[backend]
        if outcome == "failed":
            return httpx.Response(200, json={"status": "failed", "error": NO_WEIGHTS})
        return httpx.Response(200, json={"status": "processing" if outcome == "running" else "completed"})


@pytest.fixture
def checks(tmp_path):
    return Checks(str(tmp_path / "checks"))


@pytest.fixture
def mineru(monkeypatch):
    def install(**outcomes: str) -> FakeMinerU:
        fake = FakeMinerU({"pipeline": "completed", "hybrid-auto-engine": "completed", "vlm-auto-engine": "completed",
                           **{k.replace("_", "-"): v for k, v in outcomes.items()}})
        monkeypatch.setattr(mineru_trial, "_transport", httpx.MockTransport(fake))
        monkeypatch.setattr(mineru_trial, "POLL_S", 0.01)
        return fake

    return install


def test_the_trial_page_is_a_valid_one_page_pdf():
    pdf = mineru_trial.mini_pdf()
    assert pdf.startswith(b"%PDF-1.4") and b"/Count 1" in pdf and pdf.rstrip().endswith(b"%%EOF")


def test_a_mode_that_parses_is_supported(mineru, checks):
    fake = mineru()
    result = asyncio.run(mineru_trial.trial(URL, "pipeline", checks))
    assert result["supported"] is True and not result["slow"] and result["message"] is None
    assert fake.submitted == ["pipeline"]


def test_missing_vlm_weights_are_named(mineru, checks):
    mineru(hybrid_auto_engine="failed")
    result = asyncio.run(mineru_trial.trial(URL, "hybrid", checks))
    assert result["supported"] is False and "视觉大模型权重" in result["message"]


def test_a_page_that_does_not_finish_in_time_means_the_mode_is_too_slow(mineru, monkeypatch, checks):
    mineru(vlm_auto_engine="running")
    monkeypatch.setattr(mineru_trial, "WAIT_S", 0.05)
    result = asyncio.run(mineru_trial.trial(URL, "vlm", checks))
    assert result["supported"] is None and result["slow"] and "GPU / NPU" in result["message"]


def test_a_mineru_without_the_task_api_is_named(monkeypatch, checks):
    monkeypatch.setattr(mineru_trial, "_transport", httpx.MockTransport(lambda request: httpx.Response(404)))
    assert "3.x" in asyncio.run(mineru_trial.trial(URL, "pipeline", checks))["message"]


def test_results_are_kept_until_checked_again(mineru, checks, tmp_path):
    fake = mineru()
    asyncio.run(mineru_trial.trial(URL, "pipeline", checks))
    # kept in the state file: another process reads the same result, MinerU is not asked again
    again = Checks(str(tmp_path / "checks"))
    assert asyncio.run(mineru_trial.trial(URL, "pipeline", again))["supported"] is True
    assert fake.submitted == ["pipeline"]
    asyncio.run(mineru_trial.trial(URL, "pipeline", checks, fresh=True))
    assert fake.submitted == ["pipeline", "pipeline"]


def test_the_page_checks_a_mode_and_saving_a_mode_found_unsupported_is_refused(env, providers, tmp_path, monkeypatch,
                                                                                mineru):
    mineru(hybrid_auto_engine="failed")
    providers["kbs"].features.append("mineru.settings")
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        r = c.post(
            "/v1/mineru/check", json={"api_url": "https://mineru.example.com:8000/", "mode": "hybrid"}, headers=auth(),
        )
        assert r.status_code == 200 and r.json()["api_url"] == URL and r.json()["supported"] is False
        refused = c.put("/v1/mineru", json={"enabled": True, "api_url": URL, "mode": "hybrid"}, headers=auth())
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "mode_unsupported"
        assert c.put(
            "/v1/mineru", json={"enabled": True, "api_url": URL, "mode": "pipeline"}, headers=auth(),
        ).status_code == 200
        assert c.post("/v1/mineru/check", json={"api_url": URL, "mode": "fast"}, headers=auth()).status_code == 400
        assert c.post(
            "/v1/mineru/check", json={"api_url": URL, "mode": "vlm"}, headers=auth("mcp-key"),
        ).status_code == 403


def test_a_mode_found_unsupported_stays_refused_after_a_restart(env, providers, tmp_path, monkeypatch, mineru):
    mineru(vlm_auto_engine="failed")
    providers["kbs"].features.append("mineru.settings")
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        c.post("/v1/mineru/check", json={"api_url": URL, "mode": "vlm"}, headers=auth())
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        kept = c.get("/v1/mineru", headers=auth()).json()["checks"][URL]["modes"]["vlm"]
        assert kept["supported"] is False
        refused = c.put("/v1/mineru", json={"enabled": True, "api_url": URL, "mode": "vlm"}, headers=auth())
        assert refused.status_code == 400
        # checked again after MinerU got its weights: saving works
        mineru(vlm_auto_engine="completed")
        assert c.post(
            "/v1/mineru/check", json={"api_url": URL, "mode": "vlm", "fresh": True}, headers=auth(),
        ).json()["supported"]
        assert c.put(
            "/v1/mineru", json={"enabled": True, "api_url": URL, "mode": "vlm"}, headers=auth(),
        ).status_code == 200
