"""Private version history for the built-in two-project Compose deployment."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess

import employee
import build_plan
import enterprise_images as images
import first_install
from enterprise_cli import run


DEFAULT_PLATFORM = "linux/amd64"


def report_platform(docker, ids, log):
    """Report mixed images without restricting explicitly selected platforms."""
    target = os.getenv("DOCKER_DEFAULT_PLATFORM") or DEFAULT_PLATFORM
    refs = sorted(set(ids.values()))
    if not refs:
        return
    result = run(  # NOSONAR(S4721) Resolved Docker binary, image IDs passed after the option terminator.
        docker, "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", "--", *refs, capture=True, check=False,
    )
    if result.returncode:
        log.warning("Could not inspect all image platforms. Target: %s", target)
        return
    platforms = dict(zip(refs, result.stdout.decode().splitlines()))
    mismatched = [name for name, ref in ids.items() if platforms.get(ref) != target]
    if mismatched:
        log.warning("以下镜像与目标平台 %s 不同，请确认自定义镜像或平台设置：%s", target, ", ".join(mismatched))
    else:
        log.info("Docker images: %s (%d services)", target, len(ids))


@contextmanager
def exclusive(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "deploy.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Another enterprise deployment is in progress") from exc
        yield


def save(path, obj):
    tmp = path.with_suffix("." + secrets.token_hex(6))
    first_install.private_write(tmp, json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def inventory(docker, projects):
    """Inspect the two projects in bulk, including previously stopped containers."""
    ids = []
    for project in projects:
        result = run(docker, "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project,
                     "--filter", "label=com.docker.compose.oneoff=False", capture=True)
        ids.extend(result.stdout.decode().split())
    if not ids:
        return {}
    fmt = '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}} {{.State.Status}}'
    rows = run(docker, "inspect", "--format", fmt, *ids, capture=True).stdout.decode().splitlines()
    found = {}
    for row in rows:
        name, image, status = row.split()
        if name in found:
            raise ValueError(f"Multiple containers found for {name}")
        found[name] = (image, status)
    return found


def image_ids(docker, names):
    refs = sorted(set(names))
    if not refs:
        return {}
    result = run(docker, "image", "inspect", "--format", "{{.Id}}", "--", *refs, capture=True, check=False)
    if result.returncode:
        if len(refs) == 1:
            return {}
        mid = len(refs) // 2
        return image_ids(docker, refs[:mid]) | image_ids(docker, refs[mid:])
    return dict(zip(refs, result.stdout.decode().splitlines(), strict=True))


def signature(service, configs=None):
    mounts = {}
    for mount in service.get("volumes", []):
        if mount["type"] == "bind" and mount["target"] != "/app/config/knowledge-service.json":
            source = Path(mount["source"])
            if not source.exists() and mount["target"] in ("/run/enterprise-federation", "/run/demo"):
                mounts[mount["target"]] = "pending"
                continue
            mounts[mount["target"]] = [(file.relative_to(source).as_posix(), hashlib.sha256(file.read_bytes()).hexdigest())
                                       for file in images.input_files(source)]
    definitions = {}
    for ref in service.get("configs", []):
        name = ref["source"]
        definition = (configs or {})[name]
        definitions[name] = (hashlib.sha256(Path(definition["file"]).read_bytes()).hexdigest()
                             if "file" in definition else definition)
    return build_plan.digest([service, mounts, definitions])


def volumes(config, names):
    result = {}
    for name in names:
        for mount in config["services"][name].get("volumes", []):
            if mount["type"] != "volume":
                continue
            volume = config["volumes"][mount["source"]]
            if mount["source"] in {"hub-trust", "hub-presets"} and volume.get("external"):
                continue
            result[f"{name}:{mount['target']}"] = volume["name"]
    return result


def changed(old, new, running):
    targets = set()
    previous = old.get("config", {})
    for name, image in new["ids"].items():
        if name not in running:
            continue
        if running[name][0] != image or previous.get(name) != new["config"][name]:
            targets.add(name)
    return targets


def restore_check(docker, release, names, existing):
    if release["projects"] != names or not set(release["volumes"].values()) <= existing:
        raise ValueError("Deployment projects or persistent volumes changed. Restore the matching data first.")
    expected = set(release["ids"].values())
    if set(image_ids(docker, expected).values()) != expected:
        raise ValueError("Missing rollback image. Restore the recorded image IDs before switching versions.")


def tag_for(image):
    return "kb-suite/installed:" + image.removeprefix("sha256:")


def pin(docker, ids):
    tags = {tag_for(image): image for image in ids.values()}
    available = run(docker, "image", "ls", "kb-suite/installed", "--no-trunc", "--format",
                    "{{.Repository}}:{{.Tag}} {{.ID}}", capture=True)
    present = dict(line.split() for line in available.stdout.decode().splitlines())
    for tag, image in tags.items():
        if present.get(tag) != image:
            run(docker, "image", "tag", image, tag)


def copy_mounts(directory, name, service, spec):
    for index, mount in enumerate(service.get("volumes", [])):
        if mount["type"] != "bind":
            continue
        if not mount.get("read_only"):
            raise ValueError(f"Cannot snapshot writable bind mount for {name}")
        source = spec if mount["target"] == "/app/config/knowledge-service.json" else Path(mount["source"])
        dest = directory / f"{name}-{index}" / source.name
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(source, dest)
            if os.name != "nt" and os.geteuid() == 0 and source.name == "s3.json":
                os.chown(dest, 0, 1000)
                dest.chmod(0o640)
        mount["source"] = dest.as_posix()


def snapshot(directory, configs, groups, release, spec):
    """Keep private runtime files separate from the non-secret version index."""
    for index, (config, names) in enumerate(zip(configs, groups, strict=True)):
        # The migration is a one-off command, never part of the running inventory.
        # Keep its image locked to the corresponding server across upgrades.
        if "openfga" in names:
            names = (*names, "authz-migrate")
        config["services"] = {name: config["services"][name] for name in names}
        for name, definition in config.get("configs", {}).items():
            if "file" in definition:
                dest = directory / f"config-{index}-{name}"
                shutil.copy2(definition["file"], dest)
                definition["file"] = dest.as_posix()
        for name, item in config["services"].items():
            item["image"] = tag_for(release["ids"]["openfga" if name == "authz-migrate" else name])
            item["pull_policy"] = "never"
            item.pop("profiles", None)
            copy_mounts(directory, name, item, spec)
        save(directory / f"project{index}.json", config)
    if spec.exists() and not (directory / "knowledge-service.json").exists():
        shutil.copy2(spec, directory / "knowledge-service.json")


def release_commands(api, root, release):
    directory = root / release["version"]
    if directory.parent != root or directory.is_symlink():
        raise ValueError("Invalid deployment directory")
    cli = api.compose_command()
    return [cli + ["-p", name, "-f", api.required(directory / f"project{index}.json")]
            for index, name in enumerate(release["projects"])]


def verify(api, release):
    found = inventory(api.docker_path(), release["projects"])
    failed = [name for name, image in release["ids"].items() if found.get(name) != (image, "running")]
    if failed:
        raise ValueError("Unexpected container version or state: " + ", ".join(failed))


def update_group(command, names, targets, timeout):
    selected = [name for name in names if name in targets]
    if selected:
        flags = ["--no-deps", "--force-recreate"]
        if os.getenv("KBS_OFFLINE_BUNDLE"):
            flags.extend(["--no-build", "--pull", "never"])
        run(  # NOSONAR(S4721) Explicit Compose argv and validated service list.
            *command, "up", "-d", *flags, "--wait", "--wait-timeout", str(timeout), *selected,
        )


def platform_names(api, release):
    return api.PLATFORM + tuple(name for name in (employee.DEMO_SERVICE, "desktop-https") if name in release["images"])


def release_backends(api, release):
    """Authorization knowledge backends recorded for a release; older records only ran DA."""
    if "authz" not in release["images"]:
        return ()
    return tuple(release.get("backends") or api.MANAGED_BACKENDS)


def knowledge_names(api, release):
    backends = release_backends(api, release)
    return api.stores_for(backends) + api.ENGINES + (api.AUTHORIZATION if backends else ())


def stop_service(docker, project, service):
    ids = run(  # NOSONAR(S4721) Resolved Docker binary and Compose label filters.
        docker, "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}",
        "--filter", f"label=com.docker.compose.service={service}", capture=True,
    ).stdout.split()
    for container in ids:
        run(  # NOSONAR(S4721) Resolved Docker binary and container ID from docker ps.
            docker, "rm", "-f", container.decode("ascii"),
        )
    return bool(ids)


def activate(api, root, release, targets, *, abandon_pending=None):
    report_platform(api.docker_path(), release["ids"], api.LOG)
    app, kb = release_commands(api, root, release)
    platform = api.read_project(app, api.PLATFORM)
    knowledge = api.read_project(kb, knowledge_names(api, release))
    backends = release_backends(api, release)
    if backends:
        api.check_authorization(platform, knowledge, backends)
    api.check_networks(platform, knowledge)
    port = release.get("skillhub_port")
    if port:
        api.skillhub.prepare(api, root.parent / "skillhub", platform, port)
    timeout = api.start_timeout(True)
    gateway = "desktop-https"
    if gateway not in release["images"] and gateway in targets:
        api.desktop_tls.stop_gateway(api.docker_path(), app)
    if employee.DEMO_SERVICE not in release["images"] and employee.DEMO_SERVICE in targets:
        stop_service(api.docker_path(), platform["name"], employee.DEMO_SERVICE)
    groups = [(app, api.PLATFORM[:5])]
    if employee.DEMO_SERVICE in release["images"]:
        groups.append((app, (employee.DEMO_SERVICE,)))
        if "identity" in targets:
            targets = set(targets) | {employee.DEMO_SERVICE}
            # Remove the old demo container before recreating identity so shared network_mode cleanly rebinds.
            stop_service(api.docker_path(), platform["name"], employee.DEMO_SERVICE)
    if backends:
        groups.extend((kb, names) for names in (("authz-postgres",), ("openfga",), ("authz", "authz-admin")))
    groups.extend(((app, ("manager-web",)), (kb, api.stores_for(backends)),
                   (kb, api.ENGINES), (app, api.PLATFORM[6:])))
    for command, names in groups:
        if names == api.PLATFORM[6:]:
            api.seed_plugins(app)
        if names == ("openfga",) and "openfga" in targets:
            migrate_flags = ["--pull", "never"] if os.getenv("KBS_OFFLINE_BUNDLE") else []
            run(  # NOSONAR(S4721) Fixed migration service and explicit Compose argv.
                *kb, "run", "--rm", "--no-deps", *migrate_flags, "authz-migrate",
            )
        update_group(command, names, targets, timeout)
        api.run_up(command, names, timeout)
    if gateway in release["images"]:
        update_group(app, (gateway,), targets, timeout)
        api.run_up(app, (gateway,), timeout)
    api.check_ports(app, platform, timeout)
    if backends:
        api.check_knowledge(app, platform, timeout, backends, knowledge)
    user, _ = api.check_http(platform, timeout, True, authorized=bool(backends), app=app)
    identity = platform["services"]["identity"]
    source = None
    for mount in identity.get("volumes", []):
        if mount["target"] == "/run/enterprise-federation":
            source = mount["source"]
            break
    if source and identity.get("environment", {}).get("IDENTITY_FEDERATION_ONLY") == "true":
        employee.check_entry(user, employee.read_connection(Path(source)))
    verify(api, release)
    if port:
        api.provision.connect_hub_sources(app, root.parent.parent, platform, api.LOG)
    else:
        api.skillhub.stop(api, root.parent / "skillhub", platform["name"])
    api.provision.ensure_manual(kb, knowledge, timeout, api.LOG, abandon_pending=abandon_pending)


def switch(api, root, current, candidate, targets, *, rollback=False):
    """Record the recovery intent before the first replacement, commit only after readiness."""
    index = root / "history.json"
    pending = root / "pending.json"
    if ("desktop-https" in current.get("images", {})) != ("desktop-https" in candidate.get("images", {})):
        targets = targets | {"desktop-https", "user-web"}
    if (employee.DEMO_SERVICE in current.get("images", {})) != (employee.DEMO_SERVICE in candidate.get("images", {})):
        targets = targets | {employee.DEMO_SERVICE, "identity"}
    save(pending, {"from": current["version"], "to": candidate["version"], "targets": sorted(targets)})
    try:
        # Recovery belongs only to the target version. Never forward it to a restored gateway.
        reference = None if rollback else os.getenv("KBS_MANUAL_ABANDON_PENDING")
        activate(api, root, candidate, targets, abandon_pending=reference)
        save(index, {"current": candidate, "previous": current})
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        api.LOG.error("Switch failed; restoring %s", current["version"])
        activate(api, root, current, targets)
        pending.unlink()
        raise ValueError("Switch failed; previous release restored and verified") from exc
    pending.unlink()


def role_of(image):
    repository, _, tag = image.rpartition(":")
    if repository.startswith("workswarm-enterprise/"):
        return repository.split("/")[-1]
    if repository.startswith("kb-suite/") and tag in ("current", "dev", "knowledge"):
        return repository.split("/")[-1]
    return None


def describe(api, configs, refs, *, offline=None):
    record = {"version": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S-") + secrets.token_hex(4),
              "projects": [project["name"] for project in configs], "refs": refs,
              "inputs": offline if offline is not None else build_plan.inputs(refs, authz=employee.authz_enabled(),
                                          backends=employee.knowledge_backends() if employee.authz_enabled() else None),
              "backends": list(employee.knowledge_backends()) if employee.authz_enabled() else [],
              "config": {}, "volumes": {}, "images": {}, "ids": {}}
    for project, names in zip(configs, api.managed_groups(configs[0]), strict=True):
        record["volumes"].update(volumes(project, names))
        for name in names:
            item = project["services"][name]
            record["config"][name] = signature(item, project.get("configs"))
            record["images"][name] = item["image"]
    return record


def select(current, candidate, local, spec):
    targets = set()
    for name, image in candidate["images"].items():
        role = role_of(image)
        if current.get("images", {}).get(name) == image:
            candidate["ids"][name] = current["ids"][name]
            if role and current["inputs"].get(role) != candidate["inputs"][role]:
                targets.add(role)
        elif image in local:
            candidate["ids"][name] = local[image]
        elif role in build_plan.AUTHZ_ROLES:
            targets.add(role)
        elif role:
            targets.add(role)
    if not spec.is_file():
        if role_of(candidate["images"]["da-engine"]) != "deepanalyze-java":
            raise ValueError("Missing DA tool specification for a custom DA image")
        targets.add("deepanalyze-java")
    return targets


def report(log, current, candidate, targets, running):
    replace = changed(current, candidate, running)
    replace.update(name for name, ref in candidate["images"].items() if role_of(ref) in targets and name in running)
    resume = [name for name in candidate["images"] if name not in replace and running.get(name, (None, ""))[1] != "running"]
    log.info("Current: %s", current.get("version", "first installation"))
    for label, group in (("Build", targets), ("Replace", replace), ("Start", resume)):
        log.info("%s: %s", label, ", ".join(sorted(group)) or "none")
    if not (replace or targets or resume):
        log.info("No changes. Checking existing services only.")


def check_gateway(docker, candidate, targets):
    """A retained or retagged gateway may predate the bundled manual."""
    name = "kb-gateway"
    if name in targets or role_of(candidate["images"].get(name, "")) != name:
        return
    if not build_qualified(docker, candidate["ids"][name], name, candidate["inputs"][name]):
        targets.add(name)


def build_cache_path(root):
    return root / "build-cache.json"


def role_image(candidate, role):
    for name, image in candidate["images"].items():
        if role_of(image) == role:
            return name, image
    return None, None


def record_built_images(docker, root, candidate, tag, roles):
    """Remember successfully built images so a failed first install can resume without rebuilding."""
    cache = load(build_cache_path(root))
    changed = False
    for role in roles:
        name, image = role_image(candidate, role)
        if not name:
            continue
        ref = image.rsplit(":", 1)[0] + ":" + tag
        ids = image_ids(docker, [ref])
        if ref in ids:
            cache[role] = {"inputs": candidate["inputs"].get(role), "image": ids[ref]}
            changed = True
    if changed:
        save(build_cache_path(root), cache)


def reuse_built_images(docker, root, candidate):
    """Tag cached images matching this installation's inputs so select() does not rebuild them."""
    cache = load(build_cache_path(root))
    for role, entry in cache.items():
        if not isinstance(entry, dict) or entry.get("inputs") != candidate["inputs"].get(role):
            continue
        name, image = role_image(candidate, role)
        image_id = entry.get("image")
        if not name or not image_id:
            continue
        if image_ids(docker, [image_id]):
            run(  # NOSONAR(S4721) Fixed Docker CLI arguments built from recorded image IDs.
                docker, "image", "tag", image_id, image, capture=True,
            )
            candidate["ids"][name] = image_id


def materialize(api, candidate, targets, directory, spec):
    docker = api.docker_path()
    root = directory.parent
    tag = "deploy-" + candidate["version"]
    if not targets and not (root / "history.json").exists():
        api.check_storage(8)
    if targets:
        heavy = targets.intersection(build_plan.TREES)
        api.check_storage(30 if heavy else 18 if targets.intersection(build_plan.GROUPS["build-enterprise"]) else 3)
        output = directory / "knowledge-service.json"
        try:
            build_plan.build(targets, candidate["refs"], tag, output, input_hashes=candidate.get("inputs"))
        finally:
            record_built_images(docker, root, candidate, tag, targets)
        if "deepanalyze-java" in targets:
            spec = output
    names = {}
    pull_queue = []
    for name, image in candidate["images"].items():
        if role_of(image) in targets:
            names[name] = image.rsplit(":", 1)[0] + ":" + tag
        elif name not in candidate["ids"]:
            pull_queue.append((name, image))
            names[name] = image
    if pull_queue:
        unique_pulls = list(dict.fromkeys(image for _, image in pull_queue))
        for idx, image in enumerate(unique_pulls, start=1):
            api.LOG.info("[拉取镜像 %d/%d] 正在拉取 %s ...", idx, len(unique_pulls), image)
            run(  # NOSONAR(S4721) Resolved Docker executable pulling manifest-defined image.
                docker, "pull", image,
            )
    ids = image_ids(docker, names.values())
    for name, ref in names.items():
        if ref not in ids:
            raise ValueError(f"Candidate image is missing: {name}")
        candidate["ids"][name] = ids[ref]
    for name, role in images.ROLES.items():
        if role in targets and not qualified(docker, candidate["ids"][name], role, candidate["inputs"][role]):
            raise ValueError(f"Image inputs changed during the build: {role}")
    if "kb-gateway" in targets and not build_qualified(
            docker, candidate["ids"]["kb-gateway"], "kb-gateway", candidate["inputs"]["kb-gateway"]):
        raise ValueError("Knowledge gateway build inputs do not match the release")
    pin(docker, candidate["ids"])
    return spec


def first_start(api, settings, commands, directory, release, spec):
    # Bootstrap needs live env files: WeKnora writes its service key during this step.
    staged = []
    groups = (platform_names(api, release), knowledge_names(api, release))
    for index, (command, group) in enumerate(zip(commands, groups, strict=True)):
        services = {name: {"image": tag_for(release["ids"][name]), "pull_policy": "never"} for name in group}
        if "openfga" in services:
            services["authz-migrate"] = services["openfga"]
        if "da-engine" in services:
            local = directory / "knowledge-service.json"
            if spec != local:
                shutil.copy2(spec, local)
            services["da-engine"]["volumes"] = [{"type": "bind", "source": local.as_posix(),
                                                "target": "/app/config/knowledge-service.json", "read_only": True}]
        overlay = directory / f"initial{index}.json"
        save(overlay, {"services": services})
        staged.append(command + ["-f", str(overlay)])
    port = release.get("skillhub_port")
    if port:
        api.skillhub.prepare(api, settings / "enterprise/skillhub", api.read_project(staged[0], api.PLATFORM), port)
    api.start(*staged, settings=settings, selected=release["ids"], backends=release_backends(api, release),
              config_dir=settings)
    verify(api, release)
    return [api.read_project(cmd, names) for cmd, names in zip(commands, groups, strict=True)]


def recover(api, root, history, action, existing):
    current = history["current"]
    pending = root / "pending.json"
    if pending.exists():
        interrupted = load(pending)
        if action == "plan":
            api.LOG.warning("Interrupted deployment. Next run will recover %s", current["version"])
            return True
        if current["version"] == interrupted["from"]:
            api.LOG.warning("Recovering interrupted deployment: %s", current["version"])
            pin(api.docker_path(), current["ids"])
            activate(api, root, current, set(interrupted["targets"]))
        pending.unlink()
        return True
    if action != "rollback":
        return False
    previous = history.get("previous")
    if not previous:
        raise ValueError("No previous successful deployment to restore")
    restore_check(api.docker_path(), previous, current["projects"], existing)
    pin(api.docker_path(), current["ids"] | {"previous:" + k: v for k, v in previous["ids"].items()})
    targets = changed(current, previous, inventory(api.docker_path(), current["projects"]))
    switch(api, root, current, previous, targets, rollback=True)
    api.LOG.info("Restored and verified %s", previous["version"])
    return True


def deploy(api, settings, action):
    root = settings / "enterprise/releases"
    if action == "plan":
        if not (root.parent / "prepared").is_file() and not (root / "history.json").exists():
            port = api.skillhub.select_port(None, first_install=True)
            if port:
                api.LOG.info("Private SkillHub: separate project on loopback port %s (preview only)", port)
            desktop = api.desktop_tls.endpoint(os.environ, default_port=int(os.getenv('KBS_USER_PORT', '15199')))
            count = sum(len(group) for group in api.managed_groups())
            if desktop and desktop.auto_tls:
                count += 1
            if port:
                count += len(api.skillhub.SERVICES)
            api.LOG.info("First installation: prepare configuration, build missing images and start %d services. "
                         "Preview only; no credentials or files created.",
                         count)
            return
        execute(api, settings, root, action)
        return
    if action == "rollback" and not (root / "history.json").is_file():
        raise ValueError("No recorded enterprise deployment")
    with exclusive(root):
        execute(api, settings, root, action)


def offline_images(api, directory):
    manifest = load(directory / 'images.json')
    if manifest.get('revision') != api.skillhub.REVISION:
        raise ValueError('Missing or incompatible offline image manifest')
    builtin = employee.BUILTIN_BACKENDS
    raw_backends = tuple(manifest.get('backends') or ('dap',))
    if (not raw_backends or any(name not in builtin for name in raw_backends)
            or len(set(raw_backends)) != len(raw_backends)):
        raise ValueError('Invalid knowledge backends in offline image manifest')
    packaged_backends = tuple(name for name in builtin if name in raw_backends)
    expected = set().union(*api.offline_groups(packaged_backends))
    main, hub = manifest['platform'], manifest['hub']
    check_inventory('platform', expected, main)
    check_inventory('SkillHub', set(api.skillhub.SERVICES), hub)
    ids = main | hub
    local = image_ids(api.docker_path(), ids.values())
    missing = [name for name, image in ids.items() if local.get(image) != image]
    if missing:
        raise ValueError('Missing offline images: ' + ', '.join(missing))
    pin(api.docker_path(), ids)
    os.environ['KBS_POSTGRES_IMAGE'] = tag_for(main['postgres'])
    os.environ['KBS_BOOTSTRAP_REDIS_IMAGE'] = tag_for(main['kbs-redis'])
    return main, packaged_backends


def _select_offline_ids(candidate, offline, packaged_backends):
    if not employee.authz_enabled():
        raise ValueError('Offline mode requires knowledge authorization (KBS_KNOWLEDGE_AUTHZ=on)')
    selected_backends = employee.knowledge_backends()
    if not selected_backends or not set(selected_backends) <= set(packaged_backends):
        missing = ','.join(name for name in selected_backends if name not in packaged_backends)
        raise ValueError(
            f'Offline package does not include knowledge backend(s): {missing} '
            f'(packaged: {",".join(packaged_backends)})'
        )
    selected_ids = {}
    for service in candidate['images']:
        if service in offline:
            selected_ids[service] = offline[service]
        elif service == employee.DEMO_SERVICE and 'identity' in offline:
            selected_ids[service] = offline['identity']
        else:
            raise ValueError(f'Offline package does not contain image for service: {service}')
    return selected_ids


def check_inventory(group, expected, actual):
    missing = sorted(set(expected).difference(actual))
    unexpected = sorted(set(actual).difference(expected))
    if missing or unexpected:
        raise ValueError(f'Offline {group} service mismatch: missing={missing}, unexpected={unexpected}')


def _offline_upgrade_enabled():
    return os.getenv("KBS_OFFLINE_UPGRADE", "").strip().lower() in ("1", "true", "yes", "on")


def execute(api, settings, root, action):
    history = load(root / "history.json")
    current = history.get("current", {})
    docker = api.docker_path()
    os.environ["DOCKER_DEFAULT_PLATFORM"] = os.getenv("DOCKER_DEFAULT_PLATFORM") or DEFAULT_PLATFORM
    existing = set(run(docker, "volume", "ls", "--format", "{{.Name}}", capture=True).stdout.decode().splitlines())
    if current:
        names = [os.getenv("KBS_ENTERPRISE_PROJECT", "jiuwenswarm-enterprise"), os.getenv("KBS_PROJECT", "kb-suite")]
        restore_check(docker, current, names, existing)
        if recover(api, root, history, action, existing):
            return
    elif action == "rollback":
        raise ValueError("No successful release to restore")
    knowledge_ready = "authz.ready" if employee.authz_enabled() else "weknora.ready"
    markers = ["prepared", "projects.json", "manager.ready", knowledge_ready, "access.ready"]
    if not employee.authz_enabled() or "dap" in employee.knowledge_backends():
        markers.append("dap.ready")
    if employee.authz_enabled() and "weknora" in employee.knowledge_backends():
        markers.append("weknora.ready")
    if current and not all((root.parent / marker).is_file() for marker in markers):
        raise ValueError("Incomplete enterprise state. Restore the original configuration directory.")
    directory = os.getenv('KBS_OFFLINE_BUNDLE')
    offline, packaged_backends = offline_images(api, Path(directory)) if directory else (None, ())
    first_install.prepare(settings)
    app, knowledge = api.projects(settings, action=action)
    staged = load(root / "initial.json") if not current else {}
    recorded = current or staged
    adopting = not recorded and (root.parent / "access.ready").exists()
    port = api.skillhub.select_port(recorded.get("skillhub_port"), first_install=not recorded and not adopting)
    if port:
        api.LOG.info("Private SkillHub: managed project on loopback port %s", port)
        if adopting:
            raise ValueError("Adopt the existing deployment before enabling private SkillHub")
    commands = (api.skillhub.connect(app, root.parent / "skillhub", port, action == "plan"), knowledge)
    groups = api.managed_groups()
    configs = [api.read_project(command, names) for command, names in zip(commands, groups, strict=True)]
    api.check_networks(*configs)
    if employee.authz_enabled():
        api.check_authorization(*configs, employee.knowledge_backends())
    first_install.verify_installation(settings, *configs, existing)
    if offline:
        if not port:
            raise ValueError('Offline mode requires managed SkillHub (KBS_PRIVATE_SKILLHUB=on)')
        candidate = describe(api, configs, {}, offline=offline)
        selected_ids = _select_offline_ids(candidate, offline, packaged_backends)
        if current and current['ids'] != selected_ids and not _offline_upgrade_enabled():
            raise ValueError(
                'This installation belongs to a different release. '
                'Use its original offline package or run install.sh --upgrade to upgrade in place.'
            )
        candidate['ids'] = selected_ids
    else:
        refs = build_plan.sources(current.get("refs", {}), action == "plan", api.LOG, authz=employee.authz_enabled())
        candidate = describe(api, configs, refs)
    if port:
        candidate["skillhub_port"] = port
    if current and current["volumes"] != candidate["volumes"]:
        raise ValueError("Persistent volume mapping changed; use a reviewed data migration")
    running = inventory(docker, candidate["projects"])
    if staged:
        if staged.get("skillhub_port") != port:
            raise ValueError("Resume the first installation using the original SkillHub setting")
        resume_install(api, settings, root, action, commands, staged, candidate)
        return
    if adopting:
        adopt(api, root, configs, candidate, running, existing, action)
        return
    if offline and current and _offline_upgrade_enabled():
        spec = api.DA_SPEC
    else:
        spec = root / current["version"] / "knowledge-service.json" if current else api.DA_SPEC
    if offline:
        api.required(spec)
        report(api.LOG, current, candidate, set(), running)
        if action != 'plan':
            apply(api, settings, root, current, candidate, set(), commands, configs, running, spec)
        return
    if not current and action != "plan":
        reuse_built_images(docker, root, candidate)
    lookup = {image for name, image in candidate["images"].items() if current.get("images", {}).get(name) != image}
    local = image_ids(docker, lookup)
    targets = select(current, candidate, local, spec)
    if current and "dap" in candidate["backends"]:
        check_gateway(docker, candidate, targets)
    if not current:
        for role in build_plan.GROUPS["build-enterprise"]:
            ref = next(candidate["images"][name] for name, kind in images.ROLES.items() if kind == role)
            if ref not in local or not qualified(docker, ref, role, candidate["inputs"][role]):
                targets.add(role)
        trust_local = os.getenv("KBS_TRUST_LOCAL_IMAGES", "").strip().lower() in ("1", "true", "yes", "on")
        if not trust_local:
            for name, ref in candidate["images"].items():
                role = role_of(ref)
                if not role or role in build_plan.GROUPS["build-enterprise"] or role not in candidate["inputs"]:
                    continue
                if name in candidate["ids"] and not build_qualified(docker, ref, role, candidate["inputs"][role]):
                    targets.add(role)
    report(api.LOG, current, candidate, targets, running)
    if action != "plan":
        apply(api, settings, root, current, candidate, targets, commands, configs, running, spec)


def qualified(docker, ref, role, fingerprint):
    fmt = '{{index .Config.Labels "org.workswarm.enterprise.inputs"}} {{index .Config.Labels "org.workswarm.enterprise.role"}}'
    result = run(docker, "image", "inspect", "--format", fmt, "--", ref, capture=True, check=False)
    return not result.returncode and result.stdout.decode().strip() == fingerprint + " " + role


def build_qualified(docker, ref, role, fingerprint):
    fmt = '{{index .Config.Labels "org.workswarm.build.inputs"}} {{index .Config.Labels "org.workswarm.build.role"}}'
    result = run(  # NOSONAR(S4721) Resolved Docker executable inspecting image input labels.
        docker, "image", "inspect", "--format", fmt, "--", ref, capture=True, check=False,
    )
    return not result.returncode and result.stdout.decode().strip() == fingerprint + " " + role


def apply(api, settings, root, current, candidate, targets, commands, configs, running, spec):
    same_config = all(candidate.get(key) == current.get(key) for key in ("config", "skillhub_port", "ids"))
    if current and not targets and same_config:
        pin(api.docker_path(), current["ids"])
        activate(api, root, current, changed(current, current, running))
        api.LOG.info("WorkSwarm ready: %s", current["version"])
        return
    directory = root / candidate["version"]
    directory.mkdir(mode=0o700)
    spec = materialize(api, candidate, targets, directory, spec)
    if not current:
        if spec != directory / "knowledge-service.json":
            shutil.copy2(spec, directory / "knowledge-service.json")
        save(root / "initial.json", candidate)
        finish_install(api, settings, root, commands, candidate)
        return
    snapshot(directory, configs, (platform_names(api, candidate), knowledge_names(api, candidate)), candidate, spec)
    switch(api, root, current, candidate, changed(current, candidate, running))
    api.LOG.info("WorkSwarm ready: %s", candidate["version"])


def finish_install(api, settings, root, commands, candidate):
    directory = root / candidate["version"]
    spec = directory / "knowledge-service.json"
    configs = first_start(api, settings, commands, directory, candidate, spec)
    for group, config in zip((platform_names(api, candidate), knowledge_names(api, candidate)), configs, strict=True):
        for name in group:
            candidate["config"][name] = signature(config["services"][name], config.get("configs"))
    snapshot(directory, configs, (platform_names(api, candidate), knowledge_names(api, candidate)), candidate, spec)
    save(root / "history.json", {"current": candidate})
    (root / "initial.json").unlink(missing_ok=True)
    build_cache_path(root).unlink(missing_ok=True)
    api.LOG.info("WorkSwarm ready: %s", candidate["version"])


def resume_install(api, settings, root, action, commands, staged, candidate):
    if any(staged[key] != candidate[key] for key in ("projects", "volumes", "images")):
        raise ValueError("Resume first installation using the original projects, volumes and image references")
    api.LOG.info("Resume first installation using staged images: %s", staged["version"])
    if action == "plan":
        return
    pin(api.docker_path(), staged["ids"])
    finish_install(api, settings, root, commands, staged)
    if staged["inputs"] != candidate["inputs"]:
        api.LOG.warning("Source changes since initial build: run kbsuite.sh again for the upgrade.")


def adopt(api, root, configs, record, running, existing, action):
    """Enroll an older built-in installation without guessing which containers to replace."""
    if not set(record["images"]) <= running.keys() or not api.DA_SPEC.is_file():
        raise ValueError("Restore all original enterprise containers and DA specification before adopting the installation")
    record["ids"] = {name: running[name][0] for name in record["images"]}
    restore_check(api.docker_path(), record, record["projects"], existing)
    api.LOG.warning("Existing installation without history: verify and record its current images first. "
                    "Use the original checkout and configuration for this one-time baseline.")
    if action == "plan":
        return
    directory = root / record["version"]
    directory.mkdir(mode=0o700)
    pin(api.docker_path(), record["ids"])
    snapshot(directory, configs, (platform_names(api, record), knowledge_names(api, record)), record, api.DA_SPEC)
    activate(api, root, record, set())
    save(root / "history.json", {"current": record})
    api.LOG.info("Existing release verified: %s", record["version"])
