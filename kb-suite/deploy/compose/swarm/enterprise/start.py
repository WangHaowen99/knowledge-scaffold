"""Plan and start an enterprise installation or an existing external bundle."""

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import ProxyHandler, build_opener

from enterprise_cli import executable, run
import desktop_tls
import employee
import enterprise_images
import first_install
import provision
import releases
import skillhub
import verify_control_plane


LOG = logging.Logger("enterprise.start", level=logging.INFO)
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLATFORM = ("postgres", "redis", "minio", "identity", "manager", "manager-web",
            "agentserver", "gateway", "web-server", "user-web")
STORES = ("kbs-redis", "weknora-postgres", "weknora-redis", "weknora-docreader",
          "weknora-app", "weknora-adapter", "dap-postgres", "dap-knowledge",
          "dap-adapter", "ojw-knora", "ojw-adapter")
ENGINES = ("kb-gateway", "da-engine", "lf-engine")
KNOWLEDGE = STORES + ENGINES
AUTHORIZATION = ("authz-postgres", "openfga", "authz", "authz-admin")
# Kept for the legacy helpers below; built-in installations select backends via employee.knowledge_backends().
MANAGED_BACKENDS = ("dap",)
PROVIDERS = {
    "dap": ("da-platform", ("dap-postgres", "dap-knowledge", "dap-adapter"), "DA 知识管线"),
    "weknora": ("weknora", ("weknora-postgres", "weknora-redis", "weknora-docreader", "weknora-app",
                            "weknora-adapter"), "WeKnora"),
    "ojw": ("ojw", ("ojw-knora", "ojw-adapter"), "OJW-Knora"),
}
PREFIXES = {"dap": "dap_", "weknora": "wk_", "ojw": "ojw_"}
ADAPTER_KEY_ENVS = {"dap": "DA_KB_ADAPTER_KEY", "weknora": "WEKNORA_ADAPTER_KEY", "ojw": "OJW_ADAPTER_KEY"}
CHECK_PORTS = """import socket, sys, time
pending = [('agentserver', int(sys.argv[1]) + index) for index in range(int(sys.argv[4]))]
pending.append(('gateway', int(sys.argv[2])))
started = time.monotonic()
last_log = started
deadline = started + int(sys.argv[3])
while pending:
    try:
        with socket.create_connection(pending[0], timeout=2):
            pending.pop(0)
    except OSError:
        now = time.monotonic()
        if now >= deadline:
            sys.exit('Not ready: %s:%s' % pending[0])
        if now - last_log >= 10:
            print('  [等待] 仍在等待 %s:%s 就绪（已等待 %ds）...' % (pending[0][0], pending[0][1], int(now - started)),
                  file=sys.stderr, flush=True)
            last_log = now
        time.sleep(2)
"""

CHECK_KNOWLEDGE = """import json, sys, time, urllib.request
client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def get(url):
    with client.open(url, timeout=4) as response:
        return json.load(response)
plugins = get(f'http://gateway:{sys.argv[1]}/api/application-plugins')['plugins']
if not any(p.get('plugin_id') == 'kb-manager' and p.get('enabled') and p.get('entry_url') for p in plugins):
    sys.exit('Gateway did not load kb-manager. Check EXTENSION_DIRS and the execution image.')
started = time.monotonic()
last_log = started
deadline = started + int(sys.argv[2])
while True:
    try:
        health = get('http://kb-gateway:8080/healthz')
    except OSError:
        health = None
    pending = [name for name in sys.argv[4:] if not health or health.get('backends', {}).get(name) != 'ok']
    if not pending:
        if health.get('authz_mode') != sys.argv[3]:
            print('Knowledge gateway mode differs from Compose:', health.get('authz_mode'), file=sys.stderr)
        print('Knowledge gateway: authz_mode=%s, ready=%s' % (health.get('authz_mode'), ','.join(sys.argv[4:])))
        break
    now = time.monotonic()
    if now >= deadline:
        sys.exit('Knowledge backends not ready: ' + ', '.join(pending))
    if now - last_log >= 10:
        print('  [等待] 知识后端尚未全部就绪（待就绪：%s，已等待 %ds）...' % (','.join(pending), int(now - started)),
              file=sys.stderr, flush=True)
        last_log = now
    time.sleep(2)
"""  # NOSONAR(S5332) Service discovery and health checks on private Compose networks.


def docker_path():
    return str(executable("docker.exe" if os.name == "nt" else "docker"))


def compose_command():
    docker = docker_path()
    if run(docker, "compose", "version", capture=True, check=False).returncode == 0:
        return [docker, "compose"]
    return [str(executable("docker-compose.exe" if os.name == "nt" else "docker-compose"))]


def storage_path():
    """Resolve the host disk, not the free space reported inside the Desktop VM."""
    override = os.getenv("KBS_DOCKER_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve(strict=True)
    if os.name == "nt":
        roaming = Path(os.getenv("APPDATA", Path.home() / "AppData/Roaming"))
        store = roaming / "Docker/settings-store.json"
        if store.is_file():
            location = json.loads(store.read_text(encoding="utf-8-sig")).get("CustomWslDistroDir")
            if location:
                return Path(location)
        return Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData/Local"))
    result = run(docker_path(), "info", "--format", "{{.DockerRootDir}}", capture=True)
    location = Path(result.stdout.decode().strip())
    if not location.is_absolute():
        raise ValueError("Set KBS_DOCKER_DATA_DIR to the local Docker storage directory")
    return location


def check_storage(minimum):
    path = storage_path()
    while not path.exists() and path != path.parent:
        path = path.parent
    available = shutil.disk_usage(path).free / (1024 ** 3)
    if available < minimum:
        raise ValueError(f"Docker data disk {path}: {available:.1f} GiB free, need at least {minimum} GiB. "
                         "Free space or move Docker data before retrying.")


def required(path):
    if not path.is_file():
        raise ValueError(f"Missing {path.name}. See swarm/enterprise/README.md for the deployment bundle.")
    return str(path)


def options_for(settings):
    if first_install.builtin(settings):
        return {"knowledge_backends": employee.knowledge_backends()} if employee.authz_enabled() else {}
    spec = settings / "enterprise-start.json"
    options = json.loads(spec.read_text(encoding="utf-8-sig")) if spec.is_file() else {}
    if not isinstance(options, dict) or set(options) - {"bundle", "knowledge_compose", "knowledge_backends"}:
        raise ValueError("Invalid enterprise-start.json keys")
    if "knowledge_backends" in options:
        names = options["knowledge_backends"]
        nonempty_list = isinstance(names, list) and bool(names)
        if (not nonempty_list or not all(isinstance(n, str) and n in PROVIDERS for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("knowledge_backends expects dap, weknora and/or ojw, without duplicates")
    elif (settings / "enterprise-authz.env").exists():
        raise ValueError("Set knowledge_backends explicitly when enterprise-authz.env exists")
    return options


def _adapter_key_env(name):
    return f"KBGW_{name.upper()}_ADAPTER_KEY"


def _adapter_url(name):
    return urlunsplit(("http", f"{PROVIDERS[name][1][-1]}:8080", "", "", ""))


def registry(names):
    rows = []
    for name, provider in PROVIDERS.items():
        if name in names:
            # The bundled adapters listen on the private Compose network only.
            rows.append({"id": name, "label": provider[2], "base_url": _adapter_url(name),
                         "credential_env": _adapter_key_env(name), "id_prefix": PREFIXES[name],
                         "authz": True, "default": not rows})
    return json.dumps({"backends": rows}, ensure_ascii=False)


def weknora_ssrf_hosts(settings):
    """Hosts WeKnora must be allowed to call: its model endpoints plus any configured MinerU hosts."""
    current = os.environ.get("KBS_MINERU_SSRF_ALLOW", "host.docker.internal")
    hosts = [item.strip() for item in current.split(",") if item.strip()]
    for name in ("secrets.env", "weknora.env"):
        values = first_install.values(settings / name)
        for key in ("KBS_LLM_BASE_URL", "WEKNORA_CHAT_BASE_URL", "WEKNORA_EMBED_BASE_URL"):
            host = urlsplit(values.get(key, "").strip()).hostname
            if host and host not in hosts:
                hosts.append(host)
    return ",".join(hosts) or "host.docker.internal"


def projects(settings, options=None, *, action="status"):
    options = options_for(settings) if options is None else options
    selected = options.get("knowledge_backends")
    bundle = (settings / options.get("bundle", "enterprise")).resolve()
    knowledge = (settings / options.get("knowledge_compose", str(ROOT / "compose.yaml"))).resolve()
    deploy, overrides = bundle / "deploy", bundle / "migration"
    internal = first_install.builtin(settings)
    native = required((first_install.NATIVE if internal else deploy) / "compose.yaml")
    environment = bundle if internal else deploy
    common = ["--env-file", required(environment / "enterprise.env")]
    keys = ["--env-file", required(settings / "keys.env")]
    common += ["--env-file", required(settings / "secrets.env")]
    env = []
    files = ["gateway.env", "onto.env", "deploy.env"]
    if not selected or "weknora" in selected:
        files.insert(1, "weknora.env")
    if not selected:
        os.environ["KBS_WEKNORA_SSRF_ALLOW"] = weknora_ssrf_hosts(settings)
    if not selected or "dap" in selected:
        files.insert(-2, "da-platform.env")
    for name in files:
        if name in ("onto.env", "deploy.env") and not (settings / name).is_file():
            continue
        env.extend(["--env-file", required(settings / name)])

    def overlay(name):
        custom = overrides / name
        return required(custom if custom.exists() else HERE / name)

    app = common + keys + ["-f", native, "-f", overlay("compose.integration.yaml")]
    kb = common + env + keys + ["-f", required(knowledge), "-f", overlay("compose.knowledge.yaml")]
    federation = employee.directory(settings) if internal else settings / "federation"
    employee_only = employee.federation_only_enabled(internal=internal)
    enabled = employee.uses_oauth2() if internal else federation.exists()
    if enabled and employee_only and not federation.exists():
        raise ValueError("Employee login requires federation/connections.json")
    if enabled:
        preview_demo = action == "plan" and internal and employee.demonstration()
        if not (preview_demo and not federation.exists()):
            required(federation / "connections.json")
        os.environ["KBS_EMPLOYEE_CONNECTION_DIR"] = federation.as_posix()
        os.environ["KBS_IDENTITY_SEED_USER1"] = "true" if (internal and employee.local_user_enabled()) else "false"
        app += ["-f", str(HERE / "compose.federation.yaml")]
        if internal and employee.demonstration():
            app += ["-f", required(first_install.NATIVE / "compose.demo.yaml")]
        if employee_only:
            os.environ["KBS_EMPLOYEE_LOGIN_STYLE"] = required(HERE / "federation/employee-login.css")
            os.environ["KBS_EMPLOYEE_LOGIN_SCRIPT"] = required(HERE / "federation/employee-login.js")
            app += ["-f", str(HERE / "compose.federation-only.yaml")]
    registration = settings / "agent-registration"
    if registration.exists():
        required(registration / "registration.json")
        app += ["-f", str(HERE / "compose.agent-registration.yaml")]
    if selected:
        if "weknora" in selected:
            os.environ["KBS_WEKNORA_SSRF_ALLOW"] = weknora_ssrf_hosts(settings)
        credentials = ["--env-file", required(settings / "enterprise-authz.env")]
        os.environ["KBS_AUTHZ_BACKENDS"] = registry(selected)
        os.environ["KBS_AUTHZ_ENABLED_BACKENDS"] = ",".join(selected)
        manual = internal and "dap" in selected and provision.manual_supported(settings)
        os.environ["KBS_MANUAL_ENABLED"] = str(manual).lower()
        os.environ["AUTHZ_ADMIN_WEKNORA_ADAPTER_URL"] = _adapter_url("weknora") if "weknora" in selected else ""
        # Compose takes the ordinary adapter key from gateway.env only when the URL is enabled.
        os.environ["AUTHZ_ADMIN_WEKNORA_ADAPTER_KEY"] = ""
        os.environ["KBS_AUTHZ_INIT"] = required(ROOT.parents[2] / "authz/deploy/init-openfga.sh")
        app = credentials + app + ["-f", str(HERE / ("compose.authz-env.yaml" if internal else "compose.manager.yaml"))]
        kb = credentials + kb + ["-f", str(HERE / "compose.authz.yaml"), "--profile", "authz-admin"]
        for name in selected:
            kb.extend(["--profile", PROVIDERS[name][0]])
    else:
        kb += ["--profile", "weknora", "--profile", "da-platform", "--profile", "ojw"]
    cli = compose_command()
    state = settings / "desktop-https"
    active = state / "compose.https.json"
    if action in {"plan", "up"}:
        env_path = environment / "enterprise.env"
        target = desktop_tls.read_endpoint(env_path)
        if action == "up" and (internal or target):
            web = _published_web_port(read_project(cli + app, PLATFORM))
            if not target:
                target = desktop_tls.read_endpoint(env_path, default_port=int(web["published"]))
            if target:
                desktop_tls.prepare(state, target, port=int(web["target"]),
                                    published=int(web["published"]), bind=web.get("host_ip", ""))
        if action == "up" and not target:
            desktop_tls.clear(state)
        elif active.is_file() and (internal or target):
            app.extend(desktop_tls.compose_files(active))
    elif active.is_file():
        app.extend(desktop_tls.compose_files(active))
    return cli + app, cli + kb


def _published_web_port(config):
    ports = config["services"]["user-web"].get("ports", [])
    if len(ports) != 1 or not ports[0].get("published") or not ports[0].get("target"):
        raise ValueError("Expected one published enterprise Web port")
    return ports[0]


def read_project(command, services):
    # Compose expands credentials. Keep the rendered config in process memory only.
    result = run(*command, "config", "--format", "json", capture=True)
    config = json.loads(result.stdout)
    for name in services:
        if name not in config["services"]:
            raise ValueError(f"Enterprise deployment is missing {name}")
        for volume in config["services"][name].get("volumes", []):
            if volume["type"] != "bind":
                continue
            source = Path(volume["source"])
            if source == DA_SPEC and not source.exists():
                continue  # Generated by build-da before the first up.
            if (volume["target"] in ("/run/enterprise-federation", "/run/demo")
                    and not source.exists() and employee.demonstration()):
                continue  # Previewing a local -> oauth2-demo switch before creating demo files.
            if not source.exists() or (Path(volume["target"]).suffix and not source.is_file()):
                raise ValueError(f"Missing bind source for {name}: {volume['target']}")
    return config


def agent_instances(services):
    key = "KBS_AGENTSERVER_INSTANCES"
    counts = {str(services[name].get("environment", {}).get(key, "1")) for name in ("agentserver", "gateway")}
    if counts not in ({"1"}, {"2"}):
        raise ValueError(f"{key} must match on AgentServer and Gateway and be 1 or 2")
    return counts.pop()


def check_networks(app, kb):
    agent_instances(app["services"])
    for project, other, alias in ((app, kb, "knowledge"), (kb, app, "enterprise")):
        link = project["networks"].get(alias, {})
        if not link.get("external") or link.get("name") != other["networks"]["default"]["name"]:
            raise ValueError(f"The {alias} network must reference the other Compose project's default network")


def frontend_url(config, service):
    ports = config["services"][service].get("ports", [])
    if service == "user-web" and not ports:
        ports = config["services"].get("desktop-https", {}).get("ports", [])
    if len(ports) != 1 or not ports[0].get("published"):
        raise ValueError(f"Expected one published port for {service}")
    host = ports[0].get("host_ip") or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1" if host == "0.0.0.0" else "::1"
    authority = f"[{host}]" if ":" in host else host
    return urlunsplit(("http", f"{authority}:{int(ports[0]['published'])}", "", "", ""))


def wait_http(user, manager, timeout, *, authorized=False, check_identity=False, refresh_manager=None):
    opener = build_opener(ProxyHandler({}))
    started = time.monotonic()
    deadline = started + timeout
    contexts = urljoin(user, "/api/v1/user-console/agent-contexts")
    checks = [(manager, 200), (user, 200), (contexts, 401)]
    if authorized:
        checks.append((urljoin(manager, "/admin/authz/"), 200))
    if check_identity:
        checks.extend((urljoin(base, "/idp/v1/auth/public_key"), 200) for base in (manager, user))
    for endpoint, expected in checks:
        last_log = time.monotonic()
        while True:
            wrong_page = False
            try:
                with opener.open(endpoint, timeout=3) as response:
                    status = response.status
                    wrong_page = (endpoint.endswith("/admin/authz/")
                                  and "<title>知识权限管理</title>".encode() not in response.read(8192))
            except HTTPError as error:
                status = error.code
                error.close()
            except OSError:
                status = None
            if status == expected and not wrong_page:
                break
            if refresh_manager and endpoint.startswith(f"{manager}/"):
                # A recreated manager or authz-admin can get a new Compose address.
                # Refresh nginx's startup DNS exactly once, only on a failed route.
                refresh_manager()
                refresh_manager = None
            elif wrong_page:
                raise ValueError("Manager did not serve enterprise authz-admin. Check the nginx template mount.")
            now = time.monotonic()
            if now >= deadline:
                raise ValueError(f"Readiness timeout: {endpoint} (HTTP {status})")
            if now - last_log >= 10:
                LOG.info("  [等待] 正在探测 %s（当前状态=%s，已等待 %ds）...",
                         endpoint, status or "未响应", int(now - started))
                last_log = now
            time.sleep(2)


# Only build the repository's standard tags. Release bundles may name custom
# images; Compose resolves those without silently replacing a pinned version.
BUILD_GROUPS = {
    "build-enterprise-authz": {
        "kb-suite/authz:knowledge", "kb-suite/authz-admin:knowledge",
        "kb-suite/kb-gateway:knowledge", "workswarm-enterprise/identity:knowledge",
        "workswarm-enterprise/manager-server:knowledge", "workswarm-enterprise/manager-web:knowledge",
    },
    "build-enterprise-plugins": {"workswarm-enterprise/execution:knowledge", "workswarm-enterprise/user-web:knowledge"},
    "build-da": {"kb-suite/deepanalyze-java:current"},
    "build-lf": {"kb-suite/loop-forest:current"},
    "build-dap": {"kb-suite/da-platform-knowledge:current", "kb-suite/dap-postgres:current"},
    "build-ojw": {"kb-suite/ojw-knora:dev"},
    "build-gateway": {"kb-suite/kb-gateway:dev", "kb-suite/da-kb-adapter:dev",
                      "kb-suite/ojw-knora-adapter:dev", "kb-suite/weknora-adapter:dev"},
    "build-enterprise": {"workswarm-enterprise/execution:local", "workswarm-enterprise/user-web:local",
                         "workswarm-enterprise/management:local", "workswarm-enterprise/manager-web:local"},
}
DA_SPEC = ROOT / "da/build/knowledge-service.json"


def missing_builds(app, kb, services=KNOWLEDGE):
    wanted = set()
    for project, names in ((app, PLATFORM), (kb, services)):
        for name in names:
            wanted.add(project["services"][name]["image"])
    local = run(docker_path(), "image", "ls", "--format", "{{.Repository}}:{{.Tag}}", capture=True)
    missing = wanted.difference(local.stdout.decode("utf-8").splitlines())
    build = {command for command, images in BUILD_GROUPS.items() if images.intersection(missing)}
    mounts = kb["services"]["da-engine"].get("volumes", [])
    if any(Path(m.get("source", "")) == DA_SPEC for m in mounts) and not DA_SPEC.is_file():
        build.add("build-da")
    if "build-lf" in build:
        build.add("build-da")  # Loop Forest consumes the same Maven artifacts.
    return [command for command in BUILD_GROUPS if command in build]


def ensure_default(command, config, service, timeout):
    # The two overlays refer to one another's external network. Let each
    # base Compose project create its own network before loading either overlay.
    network = config["networks"]["default"]["name"]
    if run(docker_path(), "network", "inspect", network, capture=True, check=False).returncode:
        end = command.index("-f") + 2
        run_up(command[:end] + ["-p", config["name"]], (service,), timeout)


def run_up(project, services, timeout, *, reconcile=False):
    LOG.info("Starting %s", ", ".join(services))
    flags = ["--no-build"] if reconcile else ["--no-recreate"]
    if os.getenv('KBS_OFFLINE_BUNDLE'):
        flags.extend(['--pull', 'never'])
    run(  # NOSONAR(S4721) Compose argv with predefined services and an integer timeout
        *project, "up", "-d", *flags, "--wait", "--wait-timeout", str(timeout), *services,
    )


def seed_plugins(app):
    script = ('set -eu; base=/home/app/.jiuwenswarm/profile/application_plugins; '
              'python /opt/enterprise-migrate-plugins.py; '
              'python /opt/enterprise-migrate-plugins.py --check-only --source "$base"')
    for service in ('agentserver', 'gateway'):
        run(*app, 'run', '--rm', '--no-deps', '--pull', 'never', '-T', '--entrypoint', 'sh', service, '-c', script)


def stores_for(selected):
    if not selected:
        return STORES
    return ("kbs-redis", *(s for name in selected for s in PROVIDERS[name][1]))


def _check_adapter(services, name):
    service = services[PROVIDERS[name][1][-1]]
    if service.get("ports") or service.get("network_mode") == "host":
        raise ValueError(f"The {name} adapter must stay on the private Compose network")
    key = services["kb-gateway"]["environment"].get(_adapter_key_env(name))
    if not (key or "").strip() or key != service["environment"].get(ADAPTER_KEY_ENVS[name]):
        raise ValueError(f"Missing or inconsistent {name} adapter credentials")


def _check_weknora(services, enabled):
    admin = services["authz-admin"]["environment"]
    url = admin.get("AUTHZ_ADMIN_WEKNORA_ADAPTER_URL")
    key = admin.get("AUTHZ_ADMIN_WEKNORA_ADAPTER_KEY")
    if not enabled:
        if url or key:
            raise ValueError("Unexpected WeKnora configuration in authz-admin")
        return
    gateway = services["kb-gateway"]["environment"]
    if url != _adapter_url("weknora") or key != gateway[_adapter_key_env("weknora")]:
        raise ValueError("Inconsistent WeKnora adapter configuration in authz-admin")
    app = services["weknora-app"]["environment"]
    database = services["weknora-postgres"]["environment"]
    credentials = (database.get("POSTGRES_PASSWORD"), app.get("SYSTEM_AES_KEY"), app.get("JWT_SECRET"),
                   app.get("REDIS_PASSWORD"))
    if not all((value or "").strip() for value in credentials):
        raise ValueError("Missing WeKnora database or application credentials")
    adapter = services["weknora-adapter"]["environment"]
    if adapter.get("WEKNORA_ID_PREFIX") != PREFIXES["weknora"]:
        raise ValueError("Invalid WeKnora adapter prefix")
    legacy = ("WEKNORA_TENANT_KEYS", "WEKNORA_ADMIN_TENANT_KEYS", "WEKNORA_AUTHZ_ADMIN_KEY")
    if adapter.get("WEKNORA_AUTHZ_SYNC_ENABLED", "") not in ("", "false") or any(adapter.get(k) for k in legacy):
        raise ValueError("WeKnora permission sync and tenant channels must be disabled")


def check_authorization(platform, knowledge, selected):
    app = platform["services"]
    services = knowledge["services"]
    gateway = services["kb-gateway"]["environment"]
    authz = services["authz"]["environment"]
    admin = services["authz-admin"]["environment"]
    credentials = [authz["AUTHZ_ACCESS_KEY"], authz["AUTHZ_ADMIN_KEY"], authz["AUTHZ_MEMBERSHIP_KEY"],
                   services["authz-postgres"]["environment"]["POSTGRES_PASSWORD"]]
    if len(set(credentials)) != len(credentials) or not all(key.strip() for key in credentials):
        raise ValueError("Enterprise authorization requires independent credentials")
    if (gateway.get("KBGW_AUTHZ_KEY") != credentials[0] or admin["AUTHZ_ADMIN_AUTHZ_ADMIN_KEY"] != credentials[1]
            or app["identity"]["environment"]["IDENTITY_KNOWLEDGE_MEMBERSHIP_KEY"] != credentials[2]):
        raise ValueError("Inconsistent enterprise authorization configuration")
    if authz.get("AUTHZ_ENABLED_BACKENDS") != ",".join(selected):
        raise ValueError("Inconsistent AUTHZ_ENABLED_BACKENDS")
    if gateway.get("KBGW_AUTHZ_MODE") != "enforce":
        LOG.warning("KBGW_AUTHZ_MODE=%s；--authz 默认使用 enforce。", gateway.get("KBGW_AUTHZ_MODE"))
    for name in selected:
        _check_adapter(services, name)
    if "dap" in selected and not services["dap-postgres"]["environment"]["POSTGRES_PASSWORD"]:
        raise ValueError("Missing DA database password")
    _check_weknora(services, "weknora" in selected)


def verify_running(app, expected, names):
    containers = []
    for name in names:
        ids = run(*app, "ps", "-q", name, capture=True).stdout.decode("ascii").split()
        if len(ids) != 1:
            raise ValueError(f"Expected one running container for {name}")
        containers.extend(ids)
    result = run(docker_path(), "inspect", "--format", "{{.Image}}", *containers, capture=True)
    running = dict(zip(names, result.stdout.decode("ascii").splitlines(), strict=True))
    if expected is None:
        verify_control_plane.verify(running)
        return
    stale = [name for name in names if running[name] != expected[name]]
    if stale:
        raise ValueError("Running image differs from the selected build: " + ", ".join(stale))


def start_timeout(managed):
    timeout = int(os.getenv("KBS_START_TIMEOUT", "600" if managed else "240"))
    if timeout < 1:
        raise ValueError("KBS_START_TIMEOUT must be positive")
    return timeout


def start(app, kb, *, plan_only=False, settings=None, selected=None, backends=(), config_dir=None,
          desktop_cleared=False):
    backends = tuple(backends)
    if backends and any(name not in PROVIDERS for name in backends):
        raise ValueError("Unknown knowledge backend: " + ", ".join(backends))
    if "weknora" in backends and (config_dir is None) and not plan_only:
        raise ValueError("WeKnora requires the configuration directory")
    timeout = start_timeout(settings is not None)
    platform = read_project(app, PLATFORM)
    stores = stores_for(backends)
    components = stores + ENGINES + (AUTHORIZATION if backends else ())
    knowledge = read_project(kb, components)
    check_networks(platform, knowledge)
    if backends:
        check_authorization(platform, knowledge, backends)
    services = platform["services"]
    if settings is None and not (backends and plan_only):
        verify_control_plane.verify_local_images({name: services[name]["image"]
                                                  for name in verify_control_plane.SERVICES})
    if settings is not None:
        volumes = run(docker_path(), "volume", "ls", "--format", "{{.Name}}", capture=True)
        first_install.verify_installation(settings, platform, knowledge, set(volumes.stdout.decode().splitlines()),
                                          claim=not plan_only)
    builds = [] if selected else missing_builds(platform, knowledge, components)
    expected = selected
    if settings is not None and selected is None:
        ready = (settings / "enterprise/manager.ready").exists()
        expected = enterprise_images.inspect_images(docker_path(), run, services)
        if not expected:
            if ready:
                raise ValueError("Installed enterprise images are missing or changed. Restore the matching build "
                                 "or follow the upgrade instructions before restarting.")
            if "build-enterprise" not in builds:
                builds.append("build-enterprise")
        if builds:
            check_storage(18 if builds == ["build-enterprise"] else 30)
        elif not ready:
            check_storage(8)
    if plan_only:
        # Machine-readable output for kbsuite.sh; diagnostics stay on stderr.
        sys.stdout.writelines(f"{command}\n" for command in builds)
        return
    if builds:
        raise ValueError(f"Missing enterprise dependencies: {', '.join(builds)}")
    ensure_default(app, platform, "postgres", timeout)
    ensure_default(kb, knowledge, "kbs-redis", timeout)
    if employee.DEMO_SERVICE in services:
        run_up(app, (employee.DEMO_SERVICE,), timeout, reconcile=True)
    if backends:
        # Make the authorization page available before starting Manager Web.
        run_up(app, PLATFORM[:5], timeout, reconcile=True)
        run_up(kb, ("authz-postgres",), timeout, reconcile=True)
        LOG.info("[初始化] 正在执行知识权限库迁移（authz-migrate）...")
        migrate_flags = ["--pull", "never"] if os.getenv("KBS_OFFLINE_BUNDLE") else []
        run(  # NOSONAR(S4721) Fixed Compose migration service
            *kb, "run", "--rm", "--no-deps", *migrate_flags, "authz-migrate",
        )
        run_up(kb, ("openfga",), timeout, reconcile=True)
        run_up(kb, ("authz", "authz-admin"), timeout, reconcile=True)
        if settings is None and "dap" in backends:
            run_up(kb, ("dap-postgres",), timeout, reconcile=True)
            LOG.info("[初始化] 正在初始化 DA 知识库结构与模型配置 ...")
            provision.configure_dap(kb, knowledge["services"]["da-engine"]["environment"], preserve_existing=True)
        if "weknora" in backends:
            run_up(kb, PROVIDERS["weknora"][1][:-1], timeout, reconcile=True)
            LOG.info("[初始化] 正在初始化 WeKnora 知识后端（注册租户与模型配置）...")
            provision.configure_weknora(kb, config_dir)
            if settings is not None and not (settings / "enterprise/weknora.ready").exists():
                first_install.private_write(settings / "enterprise/weknora.ready", "1\n")
            run_up(kb, ("weknora-adapter",), timeout, reconcile=True)
        run_up(app, ("manager-web",), timeout, reconcile=True)
    else:
        run_up(app, PLATFORM[:6], timeout)
    desktop = "IDENTITY_DESKTOP_SERVER_ORIGIN" in services["identity"].get("environment", {})
    reconcile_desktop = (desktop or desktop_cleared) and settings is None and not backends
    if reconcile_desktop:
        reconcile_service(app, "identity", timeout)
    verify_running(app, expected, verify_control_plane.SERVICES)
    if settings is not None:
        model = first_install.values(settings / "secrets.env")
        LOG.info("[初始化] 正在检查并初始化知识库存储 ...")
        provision.initialize_knowledge(kb, settings, model, run_up, timeout)
    run_up(kb, stores, timeout, reconcile=bool(backends))
    run_up(kb, ENGINES, timeout, reconcile=bool(backends))
    if settings is not None:
        LOG.info("[初始化] 正在校验并同步应用插件数据（seed_plugins）...")
        seed_plugins(app)
    if (desktop or desktop_cleared) and "desktop-https" not in services:
        desktop_tls.stop_gateway(docker_path(), app, project=platform["name"], runner=run)
    run_up(app, PLATFORM[6:], timeout, reconcile=bool(backends))
    if reconcile_desktop:
        reconcile_service(app, "user-web", timeout)
    if "desktop-https" in services:
        reconcile_service(app, "desktop-https", timeout)
    if settings is not None:
        verify_running(app, expected, PLATFORM[6:])
    LOG.info("[检查] 正在等待 agentserver 与 gateway 端口就绪 ...")
    check_ports(app, platform, timeout)
    if backends:
        LOG.info("[检查] 正在等待知识网关及后端就绪（%s）...", ",".join(backends))
        check_knowledge(app, platform, timeout, backends, knowledge)
    if settings is not None:
        LOG.info("[初始化] 正在初始化管理台、默认组织与权限配置 ...")
        provision.initialize_manager(app, settings, platform, model)
        if backends:
            provision.initialize_authorization(kb, settings)
        provision.connect_hub_sources(app, settings, platform, LOG)
        LOG.info("Initial admin password file: %s", settings / "enterprise/enterprise.env")
        if employee.demonstration():
            LOG.info("Demo employee password files: %s | %s",
                     settings / "enterprise/demo/pw-owner", settings / "enterprise/demo/pw-reader")
        elif employee.external_oauth2():
            LOG.info("Enterprise OAuth 2.0 config file: %s", settings / "federation/connections.json")
    LOG.info("[检查] 正在探测用户端与管理台 HTTP 入口 ...")
    user, manager = check_http(platform, timeout, settings is not None, authorized=bool(backends), app=app)
    if settings is not None:
        LOG.info("[检查] 正在验证首次登录入口 ...")
        try:
            provision.verify_first_access(settings, user, min(90, timeout))
        except (OSError, KeyError, json.JSONDecodeError) as exc:
            raise ValueError("First login verification failed. Check KBS_AUTH_MODE, Identity and Manager grants "
                             f"({type(exc).__name__}).") from exc
        provision.ensure_manual(kb, knowledge, timeout, LOG)
    LOG.info("WorkSwarm ready: %s  |  Manager: %s", user, manager)


def check_ports(app, platform, timeout):
    services = platform["services"]
    instances = agent_instances(services)
    agent_port = int(services["agentserver"]["environment"]["AGENT_HTTP_PORT"])
    gateway_port = int(services["gateway"]["environment"]["WEB_PORT"])
    run(*app, "exec", "-T", "web-server", "python", "-c", CHECK_PORTS,
        str(agent_port), str(gateway_port), str(timeout), instances)


def reconcile_service(app, name, timeout):
    flags = ["--no-build", "--no-deps"]
    if os.getenv("KBS_OFFLINE_BUNDLE"):
        flags.extend(["--pull", "never"])
    run(  # NOSONAR(S4721) Fixed Compose service reconciliation with validated argv.
        *app, "up", "-d", *flags, "--wait", "--wait-timeout", str(timeout), name,
    )


def check_http(platform, timeout, managed, *, authorized=False, app=None):
    if "desktop-https" in platform["services"]:
        desktop_tls.wait_for_services(platform["services"], timeout)
    user, manager = (frontend_url(platform, name) for name in ("user-web", "manager-web"))
    extra = {}
    if managed and authorized and app:
        def refresh_manager():
            run(  # NOSONAR(S4721) Fixed manager-web service and nginx reload arguments.
                *app, "exec", "-T", "manager-web", "nginx", "-s", "reload", check=False,
            )
        extra["refresh_manager"] = refresh_manager
    wait_http(user, manager, timeout, check_identity=managed, authorized=authorized, **extra)
    return user, manager


def check_knowledge(app, platform, timeout, backends, knowledge):
    # The process health check may pass before the first successful adapter refresh.
    port = int(platform["services"]["gateway"]["environment"]["WEB_PORT"])
    run(  # NOSONAR(S4721) Fixed probe script with separate port, timeout, mode and backend arguments
        *app, "exec", "-T", "web-server", "python", "-c", CHECK_KNOWLEDGE,
        str(port), str(timeout), knowledge["services"]["kb-gateway"]["environment"].get("KBGW_AUTHZ_MODE", "off"),
        *backends,
    )


def offline_groups(backends=('dap',)):
    return PLATFORM + ("desktop-https",), stores_for(backends) + ENGINES + AUTHORIZATION


def managed_groups(platform_config=None):
    backends = employee.knowledge_backends() if employee.authz_enabled() else ()
    extras = (employee.DEMO_SERVICE,) if employee.demonstration() else ()
    if platform_config and "desktop-https" in platform_config["services"]:
        extras += ("desktop-https",)
    return PLATFORM + extras, stores_for(backends) + ENGINES + (AUTHORIZATION if backends else ())


def python_version_ok():
    return sys.version_info >= (3, 11, 4)


def main():
    if not python_version_ok():
        raise ValueError(
            "需要 Python 3.11.4 或更高版本（当前 %d.%d.%d）；请设置 PYTHON 指向合适的解释器后重试"
            % sys.version_info[:3])
    settings = Path(sys.argv[1]).expanduser().resolve()
    os.environ["KBS_SECRETS_DIR"] = settings.as_posix()
    action = sys.argv[2]
    if action == "check-build-space":
        check_storage(12)
        return
    if first_install.builtin(settings) or action == "configure-login":
        employee.configure(settings, action, LOG)
    if action == "configure-login":
        return
    options = options_for(settings)
    if action == "knowledge-backends":
        output = logging.Logger("enterprise.start.output", level=logging.INFO)
        output.addHandler(logging.StreamHandler(sys.stdout))
        output.info("%s", ",".join(options.get("knowledge_backends", ())))
        return
    if action in {"plan", "up", "rollback"} and first_install.builtin(settings):
        releases.deploy(sys.modules[__name__], settings, action)
        return
    if action == "rollback":
        raise ValueError("Use the external bundle's own rollback procedure")
    if action in {"plan", "up"} and os.getenv("KBS_PRIVATE_SKILLHUB", "off") != "off":
        raise ValueError("Managed SkillHub requires the built-in enterprise deployment; see private-hub/README.md")
    backends = options.get("knowledge_backends", ())
    had_desktop = (settings / "desktop-https/compose.https.json").is_file()
    app, kb = projects(settings, options, action=action)
    desktop_cleared = action == "up" and had_desktop and not (settings / "desktop-https/compose.https.json").is_file()
    platform_names = PLATFORM + ((employee.DEMO_SERVICE,) if employee.demonstration() else ())
    if Path(app[-1]).name == "compose.https.json" and "desktop-https" in json.loads(
            Path(app[-1]).read_text(encoding="utf-8"))["services"]:
        platform_names += ("desktop-https",)
    components = stores_for(backends) + ENGINES + (AUTHORIZATION if backends else ())
    groups = [(app, platform_names, None), (kb, components, None)]
    if first_install.builtin(settings):
        directory = settings / "enterprise/skillhub"
        state = releases.load(directory / "installation.json")
        current = releases.load(directory.parent / "releases/history.json").get("current", {})
        if state and (action != "restart" or current.get("skillhub_port")):
            project = os.getenv("KBS_ENTERPRISE_PROJECT", "jiuwenswarm-enterprise") + "-skills"
            if state["project"] != project:
                raise ValueError("Use the original SkillHub project")
            command, environment = skillhub.stack(sys.modules[__name__], directory, project,
                                                   state["port"], state["origin"], state.get("user_origin", ""),
                                                   state.get("site", ""), state.get("bind", ""))
            groups.append((command, skillhub.SERVICES, environment))
    if action in {"plan", "up"}:
        start(app, kb, plan_only=action == "plan", backends=backends, config_dir=settings,
              desktop_cleared=desktop_cleared)
    elif action == "status":
        for project, names, env in groups:
            run(*project, "ps", "-a", *names, env=env)
    elif action in {"restart", "logs"}:
        names = sys.argv[3:]
        available = {name for _, services, _ in groups for name in services}
        restarting_init = action == "restart" and "hub-init" in names
        if not names or not set(names) <= available or restarting_init:
            raise ValueError(f"Specify enterprise service names for {action}")
        for project, group, env in groups:
            selected = [n for n in names if n in group]
            if selected:
                args = ["logs", "--tail=200"] if action == "logs" else ["restart"]
                run(*project, *args, *selected, env=env)
    elif action == "stop":
        for project, names in ((app, platform_names[6:]), (kb, components), (app, PLATFORM[:6])):
            run(*project, "stop", *names)
        for project, _, env in groups[2:]:
            run(*project, "stop", env=env)
    else:
        raise ValueError(f"Unsupported action: {action}")


if __name__ == "__main__":
    LOG.addHandler(logging.StreamHandler())
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"WorkSwarm: Docker Compose failed (exit {exc.returncode}). Check service status and logs.")
    except (KeyError, OSError, TypeError, ValueError) as exc:
        sys.exit(f"WorkSwarm: {exc}")
