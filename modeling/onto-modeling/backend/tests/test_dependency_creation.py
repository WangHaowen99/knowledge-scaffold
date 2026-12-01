"""New dependency creation uses only artificial packages and identities."""

import hashlib
import shutil
from pathlib import Path

import pytest

from app import config
from app.services import hub_packages
from app.services.dependencies import DependencyCatalog, load_lock
from app.services.dependencies.creation import create, create_options
from app.services.packs import checks, lockfile, project_settings, registry, ui
from app.services.workspace import WorkspaceManager, WorkspaceError, _git
from tests.pack_helpers import make_assets, make_pack

APP_ROOT = Path(__file__).resolve().parents[2]
BUILTIN_SCENARIO = APP_ROOT / "assets/packs/scenario-builder"
MINIMAL_FLOW = (
    "flow_api: 1\nnodes:\n"
    "  - {id: core.research, title: 资料分析, need: required, done: []}\n"
    "  - {id: core.update, title: 增量更新, need: {when: materials_added}, done: []}\n"
)
OBJECT = "# 对象描述\n\n合成对象\n\n# 对象属性清单\n\n| 中文名称 | 英文名称 | 类型 |\n| --- | --- | --- |\n| 编号 | item_id | string |\n"


@pytest.fixture
def creation(tmp_path, monkeypatch, request):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    builtin_scenario = getattr(request, "param", None) == "builtin"
    if builtin_scenario:
        assets = make_assets(tmp_path, version="0.7.1", flow=MINIMAL_FLOW)
        shutil.copytree(BUILTIN_SCENARIO, assets / "packs/scenario-builder")
    else:
        assets = make_assets(tmp_path)
    manager = WorkspaceManager(tmp_path / "data", assets)
    source_id = manager.create_project("project_alpha", owner="operator_a")["id"]
    declarations = {
        "settings": [{"key": "mode", "type": "enum", "choices": ["extend", "custom"],
                      "default": "extend", "one_way": True}],
        "protect": {"dependency": "public", "level_from": "mode",
                    "levels": {"extend": "readonly", "custom": "retain"}, "state_format": 1},
        "create_options": [{"id": "inherit", "title": "继承公共本体", "dependency": "public",
                            "init": "/synthetic-builder-init"}],
    }
    if not builtin_scenario:
        pack = make_pack(tmp_path / "pack", "synthetic-builder", "1.0.0",
                         files={"commands/synthetic-builder-init.md": "合成初始化\n"}, contributes=declarations)
        manager.packs.repository.install(pack, origin="upload", by="operator_a")
        manager.packs.repository.set_channel("synthetic-builder", "stable", "1.0.0")
    payload = b"synthetic-package-content"
    reference = {"pack": "scenario-builder" if builtin_scenario else "synthetic-builder",
                 "ontology_id": "package_demo", "release_id": "release_a",
                 "source_project_id": source_id, "version": "0.1.0",
                 "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}
    monkeypatch.setattr(hub_packages, "association", lambda *_: {"ontology_id": "package_demo"})
    monkeypatch.setattr(hub_packages, "call", lambda *_: {"package_digest": reference["digest"].removeprefix("sha256:"), "version": reference["version"]})
    monkeypatch.setattr(hub_packages, "download", lambda _p, _r, _t, dest: Path(dest).write_bytes(payload))
    def materialize(_archive, root):
        target = root / "ontology/object/item_a.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(OBJECT, encoding="utf-8")
    from app.services.dependencies import creation as service

    monkeypatch.setattr(service.ADAPTER, "materialize", materialize)
    DependencyCatalog(manager).transition(source_id, reference, action="notify", request_id="notify_a")
    body = {"request_id": "create_a", "name": "project_beta", "option": "inherit", "source": reference,
            "settings": {"mode": "customizable" if builtin_scenario else "custom"}}
    return manager, body, source_id


def test_new_project_initial_commit_contains_base_and_plugin(creation):
    manager, body, _ = creation
    meta = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    root = manager.project_root(meta["id"])
    assert _git(root, "rev-list", "--count", "HEAD").strip() == "1"
    assert load_lock(root)["deps"]["public"]["release_id"] == "release_a"
    assert (root / ".onto/base/public/object/item_a.md").read_text(encoding="utf-8") == OBJECT
    assert lockfile.read(root).get("synthetic-builder").enabled
    assert (root / ".claude/commands/synthetic-builder-init.md").is_file()
    assert manager.packs.assembler.active(root) is not None
    manifest = manager.packs.repository.manifest("synthetic-builder", "1.0.0")
    assert project_settings.get(manager, meta["id"], manifest)["values"]["mode"] == "custom"
    assert create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")["id"] == meta["id"]
    assert len(list(manager._project_dirs())) == 2


def test_failed_initialization_does_not_expose_project(creation, monkeypatch):
    manager, body, _ = creation
    from app.services.dependencies import creation as service

    monkeypatch.setattr(service.ADAPTER, "materialize",
                        lambda *_: (_ for _ in ()).throw(WorkspaceError("synthetic failure")))
    with pytest.raises(WorkspaceError):
        create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    assert len(list(manager._project_dirs())) == 1


@pytest.mark.parametrize("interrupt_move", [False, True])
def test_imported_word_requeued_after_workspace_becomes_visible(creation, monkeypatch, interrupt_move):
    """Synthetic Word: consume staging event immediately, including crash recovery."""
    import io
    from docx import Document
    from app.kernel.writepath import events
    from app.services import uploads
    from app.services.dependencies import creation as service
    from app.services.material_conversion import service as conversion

    manager, body, _ = creation
    payload = io.BytesIO()
    document = Document()
    document.add_paragraph("Synthetic material for project_alpha.")
    document.save(payload)
    upload = uploads.create("operator_a", "material", "material_a.docx", payload.getvalue())
    body["materials"] = [{"upload_id": upload["upload_id"]}]
    monkeypatch.setattr(conversion, "_manager", lambda: manager)
    observed = []

    def consume_staging(event):
        for path in event.paths:
            if path.endswith("material_a.docx"):
                assert conversion.process(event.project_id, path) is None
                observed.append("early")

    def queue_visible(pid, path):
        assert (manager.project_root(pid) / path).read_bytes() == payload.getvalue()
        observed.append("visible")

    monkeypatch.setattr(conversion, "enqueue", queue_visible)
    unsubscribe = events.subscribe(consume_staging)
    move = service._move_staged
    if interrupt_move:
        monkeypatch.setattr(service, "_move_staged",
                            lambda *_: (_ for _ in ()).throw(RuntimeError("synthetic interruption")))
    try:
        if interrupt_move:
            with pytest.raises(RuntimeError, match="synthetic interruption"):
                create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
            assert observed == ["early"]
            monkeypatch.setattr(service, "_move_staged", move)
        first = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
        assert observed == ["early", "visible"]
        repeated = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
        assert first["id"] == repeated["id"]
        assert observed == ["early", "visible"]
    finally:
        unsubscribe()


def test_stop_recommendation_prevents_new_project(creation):
    manager, body, source = creation
    DependencyCatalog(manager).transition(source, body["source"], action="stop",
        request_id="stop_a", reason="synthetic version correction")
    with pytest.raises(WorkspaceError) as caught:
        create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    assert caught.value.code == "version_not_selectable"
    assert len(list(manager._project_dirs())) == 1


def test_successful_creation_retry_does_not_require_source_or_hub(creation, monkeypatch):
    manager, body, source = creation
    first = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    manager.delete_project(source)
    monkeypatch.setattr(hub_packages, "call", lambda *_: (_ for _ in ()).throw(AssertionError("unexpected network")))
    repeated = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    assert first["id"] == repeated["id"]
    assert first["inheritance_init"] == repeated["inheritance_init"]


def test_inherited_creation_keeps_initial_materials_pending_after_move(creation, monkeypatch):
    """合成继承项目带两份资料创建：整批事件随工作区搬迁保留，重试不重复触发。"""
    from app.services import uploads
    from app.services.dependencies import creation as service
    from app.services.flow import activation

    manager, body, _ = creation
    materialize = service.ADAPTER.materialize

    def with_operation(archive, root):
        materialize(archive, root)
        operation = root / "ontology/operation/operation_a.md"
        operation.parent.mkdir(parents=True, exist_ok=True)
        operation.write_text("# 合成操作\n读取合成对象。\n", encoding="utf-8")

    monkeypatch.setattr(service.ADAPTER, "materialize", with_operation)
    body["materials"] = [
        {"upload_id": uploads.create("operator_a", "material", name, "# 合成新增需求\n".encode("utf-8"))["upload_id"]}
        for name in ("material_a.md", "material_b.md")
    ]
    meta = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    root = manager.project_root(meta["id"])
    pending = activation.load(root)[activation.KERNEL_MATERIALS]
    assert pending["files"] == ["resource/others/material_a.md", "resource/others/material_b.md"]
    assert "handled" not in pending
    assert not (root / "research/report_a.md").exists()
    assert create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")["id"] == meta["id"]
    assert activation.load(root)[activation.KERNEL_MATERIALS] == pending



@pytest.mark.parametrize("creation", ["builtin"], indirect=True)
def test_fresh_environment_creates_inherited_project_with_builtin_scenario_builder(creation):
    manager, body, _ = creation
    [option] = create_options(manager, "operator_a")
    assert option["pack"] == "scenario-builder"
    repository = manager.packs.repository
    staged = repository.version_dir("scenario-builder", option["version"])
    _, findings = checks.run(staged, official=True)
    assert not [item for item in findings if item["result"] == "fail"], findings
    _, findings = checks.run(staged, tenant=True)
    assert any(item["id"] == "names" and item["result"] == "fail" for item in findings)

    meta = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a",
                  selected_packs=[])
    root = manager.project_root(meta["id"])
    entry = lockfile.read(root).get("scenario-builder")
    assert entry.enabled and repository.is_builtin(entry.name, entry.version)
    assert (root / ".claude/commands/scenario-builder-init.md").is_file()
    assert load_lock(root)["deps"]["public"]["pack"] == "scenario-builder"
    assert meta["inheritance_init"] == {"pack": "scenario-builder", "command": "/scenario-builder-init"}
    assert not repository.versions("ontology-inheritance")


def test_builtin_scenario_page_and_flow_assemble(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    assets = make_assets(tmp_path, version="0.7.1", flow=MINIMAL_FLOW)
    shutil.copytree(BUILTIN_SCENARIO, assets / "packs/scenario-builder")
    manager = WorkspaceManager(tmp_path / "data", assets)
    options = create_options(manager, "operator_a")
    assert [option["pack"] for option in options] == ["scenario-builder"]
    repository = manager.packs.repository
    version = options[0]["version"]
    assert repository.is_builtin("scenario-builder", version)
    assert repository.manifest("scenario-builder", version).contributes["readme"] == "README.md"
    assert not repository.versions("ontology-inheritance")
    meta = manager.create_project("workspace_demo", owner="operator_a", packs=["scenario-builder"])
    root = manager.project_root(meta["id"])
    enabled = {entry.name for entry in lockfile.read(root).packs if entry.enabled}
    assert enabled == {"core", "scenario-builder"}
    assert (root / ".claude/README.md").read_text() == "# 工作区说明\n"
    pages = {page["id"] for page in registry.extensions(manager, meta["id"])["pages"]}
    assert "scenario-builder:scenario" in pages
    entry = ui.open_session(manager, meta["id"], "scenario-builder", "page", user="operator_a")
    ticket = entry["url"].removeprefix(ui.URL_PREFIX + "/").split("/", 1)[0]
    path, media_type = ui.resolve(manager, ticket, "page/index.html")
    html = path.read_text(encoding="utf-8")
    assert media_type == "text/html"
    assert "场景项目信息" in html and "开始增量构建" not in html
    assert (root / ".claude/commands/scenario-builder-build.md").is_file()
    from app.services.flow import activation, model
    from app.services.session_host import exec_records

    flow = model.assembled_for(root)
    init = exec_records.start(meta["id"], "default", root=root, flow=flow,
                              command="/scenario-builder-init", command_name="scenario-builder-init")
    assert init["node"]["id"] == "core.research"
    exec_records.update(meta["id"], init["id"], state="done")
    started_before = init["started_at"]
    build = exec_records.start(meta["id"], "default", root=root, flow=flow,
                               command="/scenario-builder-build", command_name="scenario-builder-build")
    assert build["node"]["id"] == "core.update"
    exec_records.update(meta["id"], build["id"], state="done", phases_seen=["analyze", "confirm"])
    assert not activation._updated_since(meta["id"], started_before)
    exec_records.update(meta["id"], build["id"], phases_seen=["analyze", "confirm", "apply", "validate"])
    assert activation._updated_since(meta["id"], started_before)


def test_incompatible_plugin_selection_returns_conflict_without_exposing_project(creation):
    manager, body, _ = creation
    for name in ("synthetic-first", "synthetic-second"):
        pack = make_pack(manager.data_dir / "fixtures", name, "1.0.0", files={"shared.md": "synthetic collision\n"})
        manager.packs.repository.install(pack, origin="upload", by="operator_a")
        manager.packs.repository.set_channel(name, "stable", "1.0.0")
    with pytest.raises(WorkspaceError) as caught:
        create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a",
               selected_packs=["synthetic-first", "synthetic-second"])
    assert caught.value.code == "assembly_failed"
    assert caught.value.status == 409
    assert len(list(manager._project_dirs())) == 1


def test_staged_creation_shares_project_with_agent_before_move(creation, monkeypatch):
    from app.governance import agent_identity

    manager, body, _ = creation
    shared = []

    def share(root):
        if root.name == 'resource':
            return  # Existing resource-template setup shares this subdirectory too.
        assert (root / '.claude/commands/synthetic-builder-init.md').is_file()
        assert '.onto/deps.lock' in _git(root, 'ls-files').splitlines()
        assert root.parent.parent != manager.data_dir
        shared.append(root.name)

    monkeypatch.setattr(agent_identity, 'share_writable', share)
    meta = create(manager, body, token='synthetic-token', subject='synthetic-subject', actor='operator_a')
    assert shared == [meta['id']]
    assert (manager.project_root(meta['id']) / '.claude/commands/synthetic-builder-init.md').is_file()
