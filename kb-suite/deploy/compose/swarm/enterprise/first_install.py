"""Private first-install files for the built-in Compose bundle only."""

import getpass
import json
import logging
import os
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit


NATIVE = Path(__file__).resolve().parent / "native"
RANDOM_FIELDS = {
    "keys.env": ("KBS_PLUGIN_KEY", "KBS_MCP_KEY", "KBS_DA_KEY"),
    "gateway.env": ("KBGW_WEKNORA_ADAPTER_KEY", "KBGW_DAP_ADAPTER_KEY", "KBGW_OJW_ADAPTER_KEY"),
    "weknora.env": ("WEKNORA_DB_PASSWORD", "WEKNORA_REDIS_PASSWORD", "WEKNORA_AES_KEY",
                    "WEKNORA_JWT_SECRET", "WEKNORA_ADMIN_PASSWORD"),
    "da-platform.env": ("DAP_DB_PASSWORD",),
    "enterprise/enterprise.env": ("DB_PASSWORD", "READER_PASSWORD", "ADMIN_PASSWORD", "USER_PASSWORD",
                                  "OBS_ACCESS_KEY", "OBS_SECRET"),
}


def required_fields(backends=None):
    import employee
    fields = dict(RANDOM_FIELDS)
    if not employee.local_user_enabled():
        names = fields["enterprise/enterprise.env"]
        fields["enterprise/enterprise.env"] = tuple(k for k in names if k != "USER_PASSWORD")
    if employee.authz_enabled():
        selected = tuple(backends if backends is not None else employee.knowledge_backends())
        gateway = []
        for name, key in (("dap", "KBGW_DAP_ADAPTER_KEY"), ("weknora", "KBGW_WEKNORA_ADAPTER_KEY")):
            if name in selected:
                gateway.append(key)
        fields["gateway.env"] = tuple(gateway)
        if "weknora" in selected:
            fields["weknora.env"] = RANDOM_FIELDS["weknora.env"]
        else:
            fields.pop("weknora.env")
        fields["enterprise-authz.env"] = ("AUTHZ_DB_PASSWORD", "AUTHZ_MEMBERSHIP_KEY",
                                         "AUTHZ_ACCESS_KEY", "AUTHZ_ADMIN_KEY")
    return fields


def builtin(settings):
    return not (settings / "enterprise-start.json").exists() and not (settings / "enterprise/deploy").exists()


def values(path):
    if not path.is_file():
        return {}
    result = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.lstrip().startswith("#"):
            result[key.strip()] = value.strip().strip("'\"")
    return result


def private_write(path, text, *, append=False):
    if path.is_symlink():
        raise ValueError(f"Refusing to write a symbolic link: {path.name}")
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_EXCL)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8", newline="\n") as output:
        path.chmod(0o600)
        output.write(text)


def add_values(path, additions):
    if additions:
        text = "".join(f"{key}={value}\n" for key, value in additions.items())
        private_write(path, "\n" + text if path.exists() else text, append=True)


DEMO_OFFLINE = "http://127.0.0.1:1/v1"
MODEL_FIELDS = ("KBS_LLM_BASE_URL", "KBS_LLM_API_KEY")
OPTIONAL_MODEL_FIELDS = (
    "DA_MODEL_NAME", "LF_MODEL_NAME", "DA_KB_CHAT_MODEL", "DA_KB_EMBED_MODEL",
    "WEKNORA_CHAT_MODEL", "WEKNORA_EMBED_MODEL", "WEKNORA_EMBED_DIM",
)


def _prompt_model_setting(message, *, secret=False):
    # Keep the prompt on stderr and on the same line as the user's input.
    prompt = logging.Logger("enterprise.install.prompt", level=logging.INFO)
    handler = logging.StreamHandler()
    handler.terminator = ""
    prompt.addHandler(handler)
    prompt.info("%s", message)
    return (getpass.getpass("") if secret else input()).strip()


def _record_setting(additions, current, name, value, *, quote=True):
    if any(c in value for c in "\r\n'"):
        raise ValueError(f"Unsupported format for {name}")
    additions[name] = f"'{value}'" if quote else value
    current[name] = value


def _prompt_interactive_models(current, additions, *, path, weknora_enabled):
    if not current.get("KBS_LLM_BASE_URL"):
        value = os.getenv("KBS_LLM_BASE_URL", "").strip()
        if not value:
            value = _prompt_model_setting(
                f"WorkSwarm 首次部署，请输入 KBS_LLM_BASE_URL [{DEMO_OFFLINE}，回车使用演示占位]: "
            ) or DEMO_OFFLINE
        _record_setting(additions, current, "KBS_LLM_BASE_URL", value)
    placeholder = current["KBS_LLM_BASE_URL"] == DEMO_OFFLINE
    if not current.get("KBS_LLM_API_KEY"):
        value = os.getenv("KBS_LLM_API_KEY", "").strip()
        if not value:
            hint = "留空自动生成随机占位密钥" if placeholder else "不回显，必填"
            value = _prompt_model_setting(
                f"WorkSwarm 首次部署，请输入 KBS_LLM_API_KEY [{hint}]: ", secret=True
            )
            if not value and placeholder:
                value = secrets.token_urlsafe(32)
        if not value:
            raise ValueError(f"Set KBS_LLM_API_KEY in {path} or the environment, then run ./kbsuite.sh again")
        _record_setting(additions, current, "KBS_LLM_API_KEY", value)
    chat_default = "login-only" if placeholder else "qwen-plus"
    embed_default = "login-only" if placeholder else "text-embedding-v4"
    chat_entered = None
    if not current.get("DA_KB_CHAT_MODEL") and not os.getenv("DA_KB_CHAT_MODEL", "").strip():
        chat_entered = _prompt_model_setting(
            f"WorkSwarm 首次部署，请输入对话模型名 DA_KB_CHAT_MODEL [{chat_default}]: "
        )
        chat_value = chat_entered or chat_default
        _record_setting(additions, current, "DA_KB_CHAT_MODEL", chat_value)
        if weknora_enabled or chat_entered or placeholder:
            for alias in ("DA_MODEL_NAME", "LF_MODEL_NAME", "WEKNORA_CHAT_MODEL"):
                if not current.get(alias) and not os.getenv(alias, "").strip():
                    _record_setting(additions, current, alias, chat_value)
    if not current.get("DA_KB_EMBED_MODEL") and not os.getenv("DA_KB_EMBED_MODEL", "").strip():
        embed_entered = _prompt_model_setting(
            f"WorkSwarm 首次部署，请输入向量模型名 DA_KB_EMBED_MODEL [{embed_default}]: "
        )
        embed_value = embed_entered or embed_default
        _record_setting(additions, current, "DA_KB_EMBED_MODEL", embed_value)
        if not current.get("WEKNORA_EMBED_MODEL") and not os.getenv("WEKNORA_EMBED_MODEL", "").strip():
            _record_setting(additions, current, "WEKNORA_EMBED_MODEL", embed_value)


def model_settings(settings):
    path = settings / "secrets.env"
    current = values(path)
    additions = {}
    import employee
    missing_core = any(not (current.get(n) or os.getenv(n, "").strip()) for n in MODEL_FIELDS)
    if sys.stdin.isatty() and missing_core:
        weknora_enabled = (not employee.authz_enabled()) or ("weknora" in employee.knowledge_backends())
        _prompt_interactive_models(current, additions, path=path, weknora_enabled=weknora_enabled)
    elif employee.demonstration() and not any(current.get(n) or os.getenv(n) for n in MODEL_FIELDS):
        additions.update(KBS_LLM_BASE_URL=DEMO_OFFLINE, KBS_LLM_API_KEY=secrets.token_urlsafe(32),
                         DA_KB_CHAT_MODEL="login-only", DA_KB_EMBED_MODEL="login-only")
        current.update(additions)
    for name in MODEL_FIELDS:
        if current.get(name):
            continue
        value = os.getenv(name, "").strip()
        if not value:
            raise ValueError(f"Set {name} in {path} or the environment, then run ./kbsuite.sh again")
        if any(c in value for c in "\r\n'"):
            raise ValueError(f"Unsupported format for {name}; set it in {path}")
        additions[name] = f"'{value}'"
        current[name] = value
    for name in OPTIONAL_MODEL_FIELDS:
        value = os.getenv(name, "").strip()
        if value and not current.get(name):
            _record_setting(additions, current, name, value)
    url = urlsplit(current["KBS_LLM_BASE_URL"])
    if url.scheme not in ("http", "https") or not url.hostname:
        raise ValueError("KBS_LLM_BASE_URL must be an HTTP(S) model endpoint")
    if not current.get("DA_ENGINE_SECRET"):
        additions["DA_ENGINE_SECRET"] = secrets.token_hex(32)
    add_values(path, additions)


def prepare(settings):
    directory = settings / "enterprise"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ready = directory / "prepared"
    if ready.exists():
        required = {**required_fields(), "secrets.env": (*MODEL_FIELDS, "DA_ENGINE_SECRET")}
        if "weknora.env" in required and (directory / "weknora.ready").exists():
            required["weknora.env"] += ("WEKNORA_API_KEY", "WEKNORA_EMBEDDING_MODEL_ID", "WEKNORA_CHAT_MODEL_ID")
        for relative, fields in required.items():
            current = values(settings / relative)
            if any(not current.get(key) for key in fields):
                raise ValueError(f"Incomplete {relative}. Restore the original configuration before starting.")
        if not (directory / "s3.json").is_file():
            raise ValueError("Restore enterprise/s3.json before starting")
        return
    if (directory / "projects.json").exists() or any(directory.glob("*.ready")):
        raise ValueError("Incomplete installation. Restore the original enterprise configuration.")
    model_settings(settings)
    for relative, fields in required_fields().items():
        path = settings / relative
        existing = values(path)
        additions = {key: secrets.token_hex(16) for key in fields if not existing.get(key)}
        for key in ("ADMIN_PASSWORD", "USER_PASSWORD", "WEKNORA_ADMIN_PASSWORD"):
            if key in additions:
                additions[key] = "Ws9!" + secrets.token_hex(12)
        add_values(path, additions)
    config = values(directory / "enterprise.env")
    credential = {"accessKey": config["OBS_ACCESS_KEY"], "secretKey": config["OBS_SECRET"]}
    account = {"name": "workswarm", "credentials": [credential], "actions": ["Admin", "Read", "Write", "List", "Tagging"]}
    s3_file = directory / "s3.json"
    if not s3_file.exists():
        private_write(s3_file, json.dumps({"identities": [account]}))
    if os.name != "nt" and os.geteuid() == 0:
        # SeaweedFS drops from root to uid/gid 1000 via su-exec; grant group read inside 0700 dir.
        os.chown(s3_file, 0, 1000)
        s3_file.chmod(0o640)
    private_write(ready, "1\n")


def verify_installation(settings, platform, knowledge, volumes, *, claim=False):
    """Only resume databases created using this configuration directory."""
    directory = settings / "enterprise"
    marker = directory / "projects.json"
    names = [platform["name"], knowledge["name"]]
    if names[0] == names[1]:
        raise ValueError("KBS_ENTERPRISE_PROJECT and KBS_PROJECT must differ")
    if not marker.exists():
        managed = set()
        for project in (platform, knowledge):
            active = None
            if "services" in project:
                active = set()
                for service in project["services"].values():
                    for mount in service.get("volumes", []):
                        if mount["type"] == "volume":
                            active.add(mount["source"])
            for key, volume in project["volumes"].items():
                if active is not None and key not in active:
                    continue
                if key in {"hub-trust", "hub-presets"} and volume.get("external"):
                    continue
                managed.add(volume["name"])
        if managed.intersection(volumes) or any(directory.glob("*.ready")):
            raise ValueError("Existing data found. Restore the matching KBS_SECRETS_DIR or use new project names.")
        if claim:
            private_write(marker, json.dumps(names))
        return
    if json.loads(marker.read_text(encoding="utf-8")) != names:
        raise ValueError("Compose project names changed. Use the original names or a new KBS_SECRETS_DIR.")
    import employee
    knowledge_store = (("authz", knowledge, "enterprise-authz-db") if employee.authz_enabled()
                       else ("weknora", knowledge, "weknora-pg"))
    checks = [("manager", platform, "postgres"), knowledge_store]
    if not employee.authz_enabled() or "dap" in employee.knowledge_backends():
        checks.append(("dap", knowledge, "dap-pg"))
    for phase, project, volume in checks:
        if (directory / (phase + ".ready")).exists() and project["volumes"][volume]["name"] not in volumes:
            raise ValueError(f"Missing {phase} database volume. Restore it with its configuration before starting.")
    if employee.authz_enabled() and "weknora" in employee.knowledge_backends():
        if (directory / "weknora.ready").exists() and knowledge["volumes"]["weknora-pg"]["name"] not in volumes:
            raise ValueError("Missing weknora database volume. Restore it with its configuration before starting.")
