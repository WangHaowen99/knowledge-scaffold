"""Plan and start an enterprise installation or an existing external bundle."""

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, build_opener

from enterprise_cli import executable, run
import enterprise_images
import first_install
import provision
import releases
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
CHECK_PORTS = """import socket, sys, time
pending = [('agentserver', int(sys.argv[1])), ('gateway', int(sys.argv[2]))]
deadline = time.monotonic() + int(sys.argv[3])
while pending:
    try:
        with socket.create_connection(pending[0], timeout=2):
            pending.pop(0)
    except OSError:
        if time.monotonic() >= deadline:
            sys.exit('Not ready: ' + pending[0][0])
        time.sleep(2)
"""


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


def projects(settings):
    spec = settings / "enterprise-start.json"
    options = json.loads(spec.read_text(encoding="utf-8-sig")) if spec.is_file() else {}
    if not isinstance(options, dict) or set(options) - {"bundle", "knowledge_compose"}:
        raise ValueError("Invalid enterprise-start.json; expected bundle and optional knowledge_compose")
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
    for name in ("gateway.env", "weknora.env", "da-platform.env", "onto.env", "deploy.env"):
        if name in ("onto.env", "deploy.env") and not (settings / name).is_file():
            continue
        env.extend(["--env-file", required(settings / name)])

    def overlay(name):
        custom = overrides / name
        return required(custom if custom.exists() else HERE / name)

    app = common + keys + ["-f", native, "-f", overlay("compose.integration.yaml")]
    kb = common + env + keys + ["-f", required(knowledge), "-f", overlay("compose.knowledge.yaml"),
                               "--profile", "weknora", "--profile", "da-platform", "--profile", "ojw"]
    cli = compose_command()
    return cli + app, cli + kb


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
            if not source.exists() or (Path(volume["target"]).suffix and not source.is_file()):
                raise ValueError(f"Missing bind source for {name}: {volume['target']}")
    return config


def check_networks(app, kb):
    for project, other, alias in ((app, kb, "knowledge"), (kb, app, "enterprise")):
        link = project["networks"].get(alias, {})
        if not link.get("external") or link.get("name") != other["networks"]["default"]["name"]:
            raise ValueError(f"The {alias} network must reference the other Compose project's default network")


def frontend_url(config, service):
    ports = config["services"][service].get("ports", [])
    if len(ports) != 1 or not ports[0].get("published"):
        raise ValueError(f"Expected one published port for {service}")
    return "http://127.0.0.1:" + str(int(ports[0]["published"]))


def wait_http(user, manager, timeout, *, check_identity=False):
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    contexts = urljoin(user, "/api/v1/user-console/agent-contexts")
    checks = [(manager, 200), (user, 200), (contexts, 401)]
    if check_identity:
        checks.extend((urljoin(base, "/idp/v1/auth/public_key"), 200) for base in (manager, user))
    for endpoint, expected in checks:
        while True:
            try:
                with opener.open(endpoint, timeout=3) as response:
                    status = response.status
            except HTTPError as error:
                status = error.code
            except (URLError, OSError):
                status = None
            if status == expected:
                break
            if time.monotonic() >= deadline:
                raise ValueError(f"Readiness timeout: {endpoint} (HTTP {status})")
            time.sleep(2)


# Only build the repository's standard tags. Release bundles may name custom
# images; Compose resolves those without silently replacing a pinned version.
BUILD_GROUPS = {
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


def missing_builds(app, kb):
    wanted = {project["services"][name]["image"] for project, names in ((app, PLATFORM), (kb, KNOWLEDGE))
              for name in names}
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


def run_up(project, services, timeout):
    LOG.info("Starting %s", ", ".join(services))
    run(*project, "up", "-d", "--no-recreate", "--wait", "--wait-timeout", str(timeout), *services)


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


def start(app, kb, *, plan_only=False, settings=None, selected=None):
    timeout = start_timeout(settings is not None)
    platform = read_project(app, PLATFORM)
    knowledge = read_project(kb, KNOWLEDGE)
    check_networks(platform, knowledge)
    services = platform["services"]
    if settings is None:
        verify_control_plane.verify_local_images({name: services[name]["image"]
                                                  for name in verify_control_plane.SERVICES})
    if settings is not None:
        volumes = run(docker_path(), "volume", "ls", "--format", "{{.Name}}", capture=True)
        first_install.verify_installation(settings, platform, knowledge, set(volumes.stdout.decode().splitlines()),
                                          claim=not plan_only)
    builds = [] if selected else missing_builds(platform, knowledge)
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
    run_up(app, PLATFORM[:6], timeout)
    verify_running(app, expected, verify_control_plane.SERVICES)
    if settings is not None:
        model = first_install.values(settings / "secrets.env")
        provision.initialize_knowledge(kb, settings, model, run_up, timeout)
    run_up(kb, STORES, timeout)
    run_up(kb, ENGINES, timeout)
    run_up(app, PLATFORM[6:], timeout)
    if settings is not None:
        verify_running(app, expected, PLATFORM[6:])
    check_ports(app, platform, timeout)
    if settings is not None:
        provision.initialize_manager(app, settings, platform, model)
        LOG.info("Initial admin password file: %s", settings / "enterprise/enterprise.env")
    user, manager = check_http(platform, timeout, settings is not None)
    if settings is not None:
        try:
            provision.verify_first_access(settings, user, min(90, timeout))
        except (URLError, OSError, KeyError, json.JSONDecodeError) as exc:
            raise ValueError("First login verification failed. Check user1, Identity and the Manager grants "
                             f"({type(exc).__name__}).") from exc
    LOG.info("WorkSwarm ready: %s  |  Manager: %s", user, manager)


def check_ports(app, platform, timeout):
    services = platform["services"]
    agent_port = int(services["agentserver"]["environment"]["AGENT_HTTP_PORT"])
    gateway_port = int(services["gateway"]["environment"]["WEB_PORT"])
    run(*app, "exec", "-T", "web-server", "python", "-c", CHECK_PORTS,
        str(agent_port), str(gateway_port), str(timeout))


def check_http(platform, timeout, managed):
    user, manager = (frontend_url(platform, name) for name in ("user-web", "manager-web"))
    wait_http(user, manager, timeout, check_identity=managed)
    return user, manager


def main():
    settings = Path(sys.argv[1]).expanduser().resolve()
    os.environ["KBS_SECRETS_DIR"] = settings.as_posix()
    action = sys.argv[2]
    if action == "check-build-space":
        check_storage(12)
        return
    if action in {"plan", "up", "rollback"} and first_install.builtin(settings):
        releases.deploy(sys.modules[__name__], settings, action)
        return
    if action == "rollback":
        raise ValueError("Use the external bundle's own rollback procedure")
    app, kb = projects(settings)
    if action in {"plan", "up"}:
        managed = settings if first_install.builtin(settings) else None
        start(app, kb, plan_only=action == "plan", settings=managed)
    elif action == "status":
        for project, names in ((app, PLATFORM), (kb, KNOWLEDGE)):
            run(*project, "ps", "-a", *names)
    elif action in {"restart", "logs"}:
        names = sys.argv[3:]
        if not names or any(n not in PLATFORM + KNOWLEDGE for n in names):
            raise ValueError(f"Specify enterprise service names for {action}")
        for project, group in ((app, PLATFORM), (kb, KNOWLEDGE)):
            selected = [n for n in names if n in group]
            if selected:
                args = ["logs", "--tail=200"] if action == "logs" else ["restart"]
                run(*project, *args, *selected)
    elif action == "stop":
        for project, names in ((app, PLATFORM[6:]), (kb, KNOWLEDGE), (app, PLATFORM[:6])):
            run(*project, "stop", *names)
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
