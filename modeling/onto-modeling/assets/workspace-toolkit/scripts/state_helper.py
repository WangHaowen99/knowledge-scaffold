#!/usr/bin/env python3
"""
State helper — 单一文件管理所有命令的执行锁与进度快照。

所有状态保存在 `.ontology-state/` 下：
    lock-{command}.json     每个正在执行的命令的锁（含开始时间、阶段、PID，
                            持有者为 owner（Web 后端托管的引擎实例）或 owner_pid）
    progress.json           各阶段完整进度快照（全体命令共用）
另有 `.onto/run/active.json`：正在执行的命令所属节点与写入范围（节点声明的 produces、writes），
acquire 时写、release 时删；内核守卫只放行这些路径（方案 D11）。

锁的持有者：Web 后端每次连接引擎时把实例标识写进 `.onto/run/engine.json`，本进程是
该后端的子孙时，持有者就是这个引擎实例——同一实例的多次 Bash 调用可续写锁，实例换了
（回收、重启、改配置、切引擎）旧锁即过期，与后端是不是 1 号进程、引擎是 CLI 子进程
还是进程内运行都无关。不在后端托管下（终端里直接跑 CLI）时退回按长寿祖先进程号判断。

子命令：
    check-lock <command>                查询锁状态；输出 ok / own:{ts}:{phase}（本会话自己拿的）/
                                        locked:{ts}:{phase} /
                                        stale:{ts}:{phase}（持有者已不在或锁超 24h）
    acquire <command> <phase>           写入锁；同会话（持有者相同）覆盖以支持
                                        阶段切换；若另一活跃会话已持有则输出
                                        conflict:{ts}:{phase} 并退出码 2
    recover <command>                   check-lock 输出 locked 时由平台定续做还是重来（不问用户）：
                                        resume:{phase}（锁归本会话，从该阶段接着做）/ restart（已清理）/ ok
    force-release <command>             强制删除锁（清理残留）
    begin <command> [phase] [--knowledge global|objects|all]
                                        命令开场一次做完（ADR-0112）：查锁（残留自动清、上次没做完
                                        按 recover 定）、查前置、取锁、
                                        取北京时间、建 reports/、按范围加载业务知识；逐行输出
                                        lock / prereq / [stage] / phase / time / ts / [knowledge]。
                                        前置缺时不取锁（命令说一句缺什么就停）；流程里没声明等回复（没有
                                        lock_waits）的只读命令不取锁
    release <command> [--stamp <key> …] [--no-changes] 正常结束时释放锁；update 的 --no-changes 记录本次空分析结果
    update-progress <key> <value> …     键值对更新 progress.json
    show-progress                       打印 progress.json
    detect-stage                        按主流程定义推断当前建模阶段
    check-prereq <command>              命令前置：ok 或 missing:{阶段},{阶段}
    next-step [阶段]                    /ontology 的「下一步建议」条目（缺省取当前阶段）
    suggest                             统一下一步（JSON：mode、primary、最多 2 个 secondary），与界面
                                        建议条、宿主注入同一份（后端写的 .onto/run/flow-state.json）

阶段、命令前置与下一步建议都来自主流程定义 `.claude/flow.yaml`（flow_state.py 解释），
本文件不再自带阶段表（方案 D12；命令模板按 detect-stage 的 8 个阶段名分支，名字不变）。
"""

import logging
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import flow_state


def _output(message, *, stream=None):
    """Keep the CLI protocol independent of the application's root logger."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    output.addHandler(handler)
    try:
        output.info('%s', message)
    finally:
        output.removeHandler(handler)
        handler.close()

STATE_DIR = Path('.ontology-state')
PROGRESS_FILE = STATE_DIR / 'progress.json'
# Web 后端写入的在线引擎实例标识（见模块说明）
ENGINE_MARKER = Path('.onto') / 'run' / 'engine.json'
# 正在执行的命令与它们的写入范围（节点声明的 produces、writes）：内核守卫只放行这些路径（方案 D11）
ACTIVE_FILE = Path('.onto') / 'run' / 'active.json'
ANCESTOR_SCAN_LIMIT = 32

# Any lock older than this many hours is assumed to come from a crashed run.
STALE_LOCK_HOURS = 24


def _ensure_dir():
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _load_progress() -> dict:
    if not PROGRESS_FILE.exists():
        return {}
    try:
        return json.loads(PROGRESS_FILE.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return {}


def _save_progress(data: dict):
    _ensure_dir()
    PROGRESS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _lock_path(command: str) -> Path:
    return STATE_DIR / f'lock-{command}.json'


def _lock_age_hours(ts_str: str):
    """Return age in hours for an ISO-ish timestamp, or None if unparseable."""
    try:
        t = time.mktime(time.strptime(ts_str, '%Y-%m-%d %H:%M:%S'))
        return (time.time() - t) / 3600
    except Exception:
        return None


def _is_pid_alive(pid) -> bool:
    """Best-effort POSIX check: is `pid` an existing process?

    Returns False for None/0/non-int input and ProcessLookupError; True when
    the process exists even if we lack permission to signal it (rare across
    same-user invocations, but conservatively keeps the lock).
    """
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _get_session_pid() -> int:
    """Return the long-lived ancestor PID that represents this session.

    Why not just `os.getppid()`: in the Claude Code harness each Bash tool
    call spawns a fresh shell, so `os.getppid()` is the shell PID which
    dies the moment the Bash call returns. The shell's parent (one level
    up) is the Claude process itself, which persists across Bash calls.
    Storing THAT pid as the lock owner makes same-session re-acquires
    detect each other, and cross-session conflicts become real.

    Walks up exactly one level via `ps -o ppid= -p`. Falls back to the
    shell pid if `ps` is unavailable or the lookup fails.
    """
    shell_pid = os.getppid()
    try:
        result = subprocess.run(
            [shutil.which('ps') or '/bin/ps', '-o', 'ppid=', '-p', str(shell_pid)],
            capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0:
            parent = result.stdout.strip()
            if parent:
                parent_int = int(parent)
                if parent_int > 1:  # treat PID 1 (init/launchd) as not-our-session
                    return parent_int
    except Exception:
        pass
    return shell_pid


def _parent_pid(pid: int):
    """父进程号；取不到返回 None。Linux 读 /proc（不起子进程），其余平台用 ps。"""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        # 第 2 列进程名可能含空格和括号：从最后一个 ')' 之后取
        return int(stat.rsplit(')', 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    try:
        result = subprocess.run(
            [shutil.which('ps') or '/bin/ps', '-o', 'ppid=', '-p', str(pid)],
            capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
    except Exception:
        pass
    return None


def _ancestor_pids() -> list:
    pids = []
    pid = os.getpid()
    for _ in range(ANCESTOR_SCAN_LIMIT):
        parent = _parent_pid(pid)
        if not parent or parent in pids:
            break
        pids.append(parent)
        if parent <= 1:
            break
        pid = parent
    return pids


def _read_engine_marker():
    try:
        data = json.loads(ENGINE_MARKER.read_text(encoding='utf-8'))
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get('engine_id'):
        return None
    return data


def _live_engine_owner():
    """工作区当前在线引擎实例的持有者标识；没有返回 None。"""
    data = _read_engine_marker()
    return f"engine:{data['engine_id']}" if data else None


def _session_owner():
    """本次调用所属会话：返回 (owner, owner_pid)，二者只有一个非空。

    本进程是写下 ENGINE_MARKER 的后端的子孙时，持有者是该引擎实例；在同一工作区里
    人工跑的脚本不是后端子孙，不会冒用引擎的锁，退回按长寿祖先进程号判断。
    """
    data = _read_engine_marker()
    if data:
        try:
            host = int(data.get('host_pid'))
        except (TypeError, ValueError):
            host = None
        if host and host in _ancestor_pids():
            return f"engine:{data['engine_id']}", None
    return None, _get_session_pid()


def _owner_alive(data: dict):
    """锁的持有者是否还在：True / False；不带持有者信息的旧锁返回 None。"""
    owner = data.get('owner')
    if owner:
        return owner == _live_engine_owner()
    owner_pid = data.get('owner_pid')
    if owner_pid is None:
        return None
    try:
        owner_pid = int(owner_pid)
    except (TypeError, ValueError):
        return False
    # 1 号进程从来不是会话：要么是 init/tini，要么是没加 init 的容器里的后端自己
    # （那时 Jiuwen 引擎写下的锁持有者就是 1，按孤儿锁处理）
    if owner_pid <= 1:
        return False
    return _is_pid_alive(owner_pid)


def _owner_label(data: dict) -> str:
    return data.get('owner') or f"owner_pid={data.get('owner_pid')}"


def _read_lock(path: Path):
    """Return parsed lock dict or None if missing/corrupt."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None


def _lock_status(command: str) -> str:
    """ok / own:{ts}:{phase} / locked:{ts}:{phase} / stale:{ts}:{phase}（check-lock 的输出）。"""
    path = _lock_path(command)
    data = _read_lock(path)
    if data is None:
        # Either no lock, or a corrupt one. Distinguish so caller can react:
        # missing file → ok; corrupt JSON → treat as stale so callers recover.
        return 'stale:unknown:unknown' if path.exists() else 'ok'
    ts = data.get('started_at', 'unknown')
    phase = data.get('phase', 'unknown')
    age = _lock_age_hours(ts)
    # Owner gone → lock is orphaned regardless of age.
    if _owner_alive(data) is False:
        return f'stale:{ts}:{phase}'
    owner, _ = _session_owner()
    if owner and data.get('owner') == owner:
        # 本会话自己拿的锁（上下文压缩后记不清了再查到的就是它）：接着做，不当残留清掉
        return f'own:{ts}:{phase}'
    if age is not None and age > STALE_LOCK_HOURS:
        return f'stale:{ts}:{phase}'
    return f'locked:{ts}:{phase}'


def check_lock(command: str) -> int:
    _output(_lock_status(command))
    return 0


def acquire(command: str, phase: str) -> int:
    ok, message, detail = _acquire(command, phase)
    _output(message)
    if not ok:
        _output(detail, stream=sys.stderr)
        return 2
    return 0


def _acquire(command: str, phase: str) -> tuple:
    """Write the lock for this command.

    Behavior:
    - No existing lock → create one.
    - Same session (same engine instance under the Web backend, otherwise
      owner_pid matches the long-lived ancestor returned by
      `_get_session_pid()`, typically the Claude process) → overwrite to
      update the phase in place (supports phase transitions across the
      multiple Bash calls that make up a single command run).
    - Existing lock from a dead owner / no owner info (legacy lock) / corrupt
      JSON → treat as stale and overwrite (auto-recover from crashes).
    - Existing lock from a different LIVE session → refuse with
      `conflict:{ts}:{phase}` on stdout, recovery hint on stderr, exit code 2.

    Returns (ok, stdout 那一行, 冲突时给 stderr 的说明)。
    """
    _ensure_dir()
    path = _lock_path(command)
    owner, ppid = _session_owner()
    existing = _read_lock(path)
    if existing is not None:
        same_session = (
            existing.get('owner') == owner if owner
            else not existing.get('owner') and existing.get('owner_pid') == ppid
        )
        # Same-session re-acquire (phase transition) is always permitted.
        if same_session or _owner_alive(existing) is not True:
            pass  # fall through to overwrite
        else:
            ts = existing.get('started_at', 'unknown')
            existing_phase = existing.get('phase', 'unknown')
            detail = (
                f'另一活跃会话正在持有 {command} 锁'
                f'（{_owner_label(existing)}, phase={existing_phase}, started={ts}）。\n'
                f'若确认无其他会话在跑，执行：'
                f'python3 .claude/scripts/state_helper.py force-release {command}'
            )
            return False, f'conflict:{ts}:{existing_phase}', detail
    payload = {
        'command': command,
        'phase': phase,
        'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'pid': os.getpid(),
    }
    if owner:
        payload['owner'] = owner
    else:
        payload['owner_pid'] = ppid
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    _mark_active(command, phase)
    return True, 'ok', ''


# ---- 写入范围（方案 D11）----


def _load_active() -> dict:
    try:
        data = json.loads(ACTIVE_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'commands': {}}
    if not isinstance(data, dict) or not isinstance(data.get('commands'), dict):
        return {'commands': {}}
    return data


def _save_active(data: dict) -> None:
    if not data['commands']:
        ACTIVE_FILE.unlink(missing_ok=True)
        return
    ACTIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACTIVE_FILE.with_name(f'.active.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, ACTIVE_FILE)


def _node_patterns(node: dict) -> list:
    allow = []
    for key in ('produces', 'writes'):
        for item in node.get(key) or []:
            pattern = str(item.get('path') if isinstance(item, dict) else item)
            if pattern and pattern not in allow:
                allow.append(pattern)
    return allow


def _command_scope(command: str) -> tuple:
    """命令所属节点与它的写入范围（produces + writes）；不属于任何节点时为 (None, None)：不限范围。"""
    try:
        flow = _flow()
    except (OSError, ValueError):
        return None, None
    node_id = flow_state.command_node(flow, command)
    node = next((item for item in flow.get('nodes') or [] if item.get('id') == node_id), None)
    if node is None:
        return None, None
    return node_id, _node_patterns(node)


def _mark_active(command: str, phase: str) -> None:
    node_id, allow = _command_scope(command)
    data = _load_active()
    spec = {'node': node_id, 'allow': allow, 'phase': phase, 'since': time.strftime('%Y-%m-%d %H:%M:%S')}
    data['commands'][command] = spec
    try:
        _save_active(data)
    except OSError:
        pass  # 写不了时守卫按不限范围处理，不挡命令


def _clear_active(command: str) -> None:
    data = _load_active()
    if command in data['commands']:
        data['commands'].pop(command)
        try:
            _save_active(data)
        except OSError:
            pass


# 停在这些阶段的锁看不出做到哪一步（刚开始、在等用户回复、旧锁），续不了，只能清理重来
RESTART_PHASES = {'start', 'default', 'confirm', 'unknown', ''}


def recover(command: str) -> int:
    _output(_recover(command))
    return 0


def _recover(command: str) -> str:
    """上次没做完的同名命令（check-lock 输出 locked 时）怎么办，由平台按状态定、不问用户（F4c）：
    锁停在有名字的阶段 → 续做，锁归这次调用的会话，返回 `resume:{phase}`；
    看不出做到哪 → 清理重来，返回 `restart`；没有锁 → `ok`。"""
    path = _lock_path(command)
    data = _read_lock(path)
    if data is None:
        if path.exists():
            path.unlink()
            _clear_active(command)
            return 'restart'
        return 'ok'
    phase = str(data.get('phase') or '')
    if phase in RESTART_PHASES:
        path.unlink()
        _clear_active(command)
        return 'restart'
    owner, ppid = _session_owner()
    payload = {key: value for key, value in data.items() if key not in ('owner', 'owner_pid')}
    payload['pid'] = os.getpid()
    if owner:
        payload['owner'] = owner
    else:
        payload['owner_pid'] = ppid
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    _mark_active(command, phase)
    return f'resume:{phase}'


def _drop_lock(command: str) -> None:
    path = _lock_path(command)
    if path.exists():
        path.unlink()
    _clear_active(command)


def force_release(command: str) -> int:
    _drop_lock(command)
    _output('ok')
    return 0


def _record_empty_update(command: str = 'update') -> bool:
    """Bind an explicit empty analysis result to the current host execution."""
    try:
        if (_read_lock(_lock_path(command)) or {}).get('phase') != 'analyze':
            return False
        plan = STATE_DIR / 'update-plan.json'
        if json.loads(plan.read_text(encoding='utf-8')) != []:
            return False
        marker_path = Path('.onto/run/exec.json')
        if marker_path.exists():
            marker = json.loads(marker_path.read_text(encoding='utf-8'))
            if not isinstance(marker, dict) or not marker.get('exec_id'):
                return False
            if marker.get('command_name', command) != command:
                return False
            if plan.stat().st_mtime < marker_path.stat().st_mtime:
                return False
            (STATE_DIR / 'update-no-changes.json').write_text(
                json.dumps({'exec_id': marker['exec_id']}), encoding='utf-8')
        return True
    except (OSError, ValueError):
        return False


def release(command: str, stamps: list | None = None) -> int:
    """Release the lock and snapshot current stage into progress.json.

    Doing it here (instead of leaving it to a separate update-progress call)
    guarantees progress.json always reflects the last completed command —
    commands no longer need to remember to pass explicit args.
    stamps：顺带把这些进度项记成现在的北京时间（原来要另跑一次 update-progress）。
    """
    _drop_lock(command)
    data = _load_progress()
    data['last_command'] = command
    data['stage'] = _compute_stage()
    data['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    if stamps:
        now = _now_shanghai().strftime('%Y-%m-%d %H:%M:%S')
        for key in stamps:
            data[key] = now
    _save_progress(data)
    _output('ok')
    return 0


# ---- 命令开场（ADR-0112）----
# 开场原来是五六次工具调用：check-lock、（recover / force-release）、check-prereq、acquire、
# knowledge_helper load、取时间、建目录。每次调用前模型都要先生成一次，确定性的记账却占了好几轮往返。
# begin 一次做完，输出给模型的结论；各步的判断规则不变，旧子命令保留（旧版命令文档、插件还在用）。

REPORTS_DIR = Path('reports')
KNOWLEDGE_SCOPES = ('global', 'objects', 'all')


def _now_shanghai():
    from datetime import datetime, timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo('Asia/Shanghai')
    except Exception:  # 没有时区数据库：北京时间没有夏令时，固定 +8
        zone = timezone(timedelta(hours=8))
    return datetime.now(zone)


def _holds_lock(command: str) -> bool:
    """流程里声明了的命令按 lock_waits 定（不等回复的是只读命令，不取锁）；没声明的照旧取锁。"""
    try:
        spec = (_flow().get('commands') or {}).get(command)
    except (OSError, ValueError):
        return True
    if not isinstance(spec, dict):
        return True
    return bool(spec.get('lock_waits'))


def _stems(directory: str) -> list:
    folder = Path('ontology') / directory
    if not folder.is_dir():
        return []
    return sorted(path.stem for path in folder.glob('*.md') if path.name != 'index.md')


def _knowledge(scope: str) -> str:
    """和命令文档里原来的 SCOPE_ARGS 循环同一个范围：global；objects 加全部对象；all 再加全部操作。"""
    args = ['--scope', 'global']
    if scope in ('objects', 'all'):
        for stem in _stems('object'):
            args += ['--scope', f'object:{stem}']
    if scope == 'all':
        for stem in _stems('operation'):
            args += ['--scope', f'operation:{stem}']
    script = Path(__file__).resolve().parent / 'knowledge_helper.py'
    try:
        result = subprocess.run(  # NOSONAR(S4721) 固定的解释器与脚本，参数是文件名，不经 shell
            [sys.executable, str(script), 'load', *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ''
    text = (result.stdout or '').strip() if result.returncode == 0 else ''
    return '' if text in ('', '（暂无相关业务知识）') else text


def begin(command: str, phase: str = 'start', knowledge: str | None = None) -> int:
    """命令开场：输出逐行 `键: 值`，命令文档按这些值分支。

    lock    ok / own:{phase}（本会话拿过，上下文压缩后再进来）/ resume:{phase}（上次没做完，接着做）/
            restart（上次没做完、看不出做到哪，已清理）/ conflict:{ts}:{phase}（别的会话在跑）/ none（只读命令）
    prereq  ok / missing:{阶段},…；缺时多一行 stage（detect-stage 的结果）
    phase   锁现在的阶段；前置缺时不取锁（命令说一句缺什么就停，跳步守卫），只读命令、conflict 时同样为 none
    time    北京时间；ts 是报告文件名用的 YYYYMMDD-HHMMSS
    knowledge  给了 --knowledge 才有：业务知识正文（没有时为「无」），原样贴进子任务派发提示
    """
    lines = []
    code = 0
    hold = _holds_lock(command)
    resumed = None
    if hold:
        status = _lock_status(command)
        kind = status.split(':', 1)[0]
        lock_line = 'ok'
        if kind == 'stale':
            _drop_lock(command)
        elif kind == 'locked':
            outcome = _recover(command)
            if outcome.startswith('resume:'):
                resumed = outcome.split(':', 1)[1]
            lock_line = outcome
        elif kind == 'own':
            lock_line = f"own:{status.rsplit(':', 1)[1]}"
        lines.append(f'lock: {lock_line}')
    else:
        lines.append('lock: none')
    missing = flow_state.missing_prereqs(_flow(), command, _compute_stage(), Path('.'))
    lines.append(f'prereq: missing:{",".join(missing)}' if missing else 'prereq: ok')
    if missing:
        lines.append(f'stage: {_compute_stage()}')
    goal_blocked = flow_state.goal_blocks_node(
        _flow(), flow_state.command_node(_flow(), command), Path('.'))
    cannot_start = bool(missing) and resumed is None
    if not hold or goal_blocked or cannot_start:
        lines.append('phase: none')
    elif resumed is not None:
        lines.append(f'phase: {resumed}')
    else:
        ok, message, detail = _acquire(command, phase)
        if ok:
            lines.append(f'phase: {phase}')
        else:
            lines[0] = f'lock: {message}'
            lines.append('phase: none')
            _output(detail, stream=sys.stderr)
            code = 2
    now = _now_shanghai()
    lines.append(f"time: {now.strftime('%Y-%m-%d %H:%M:%S')} 北京时间")
    lines.append(f"ts: {now.strftime('%Y%m%d-%H%M%S')}")
    try:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass  # 建不了目录不挡开场；写报告时会报出来
    if knowledge:
        block = _knowledge(knowledge)
        lines.append(f'knowledge:\n{block}' if block else 'knowledge: 无')
    _output('\n'.join(lines))
    return code


def update_progress(pairs: list) -> int:
    """Update progress.json with key/value pairs.

    If called with zero args, auto-records the current stage (release() does
    this already, so zero-arg calls are mostly a timestamp touch).
    """
    data = _load_progress()
    if len(pairs) % 2 != 0:
        _output('error:expect key value pairs', stream=sys.stderr)
        return 1
    for i in range(0, len(pairs), 2):
        key, val = pairs[i], pairs[i + 1]
        data[key] = val
    if not pairs:
        data['stage'] = _compute_stage()
    data['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    _save_progress(data)
    _output('ok')
    return 0


def show_progress() -> int:
    data = _load_progress()
    _output(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


# 阶段推断：全部按主流程定义（flow.yaml）计算，见 flow_state.py。
# `资料分析待核验`：报告已落盘但没通过 research_checker 的内容验收。报告存在不等于
# 内容可用，所以它独立成一个阶段，不并入 `资料分析完成`（见 research_review.py）。
_FLOW = None


def _flow() -> dict:
    global _FLOW
    if _FLOW is None:
        _FLOW = flow_state.load_flow()
    return _FLOW


def _compute_stage() -> str:
    # 高阶段优先：即便上游产物被删（/ontology-update 中断、用户手动清理），
    # 已抵达的最高阶段仍可见，状态机不再误退回 '未开始'。
    return flow_state.legacy_stage(_flow(), Path('.'))


def check_prereq(command: str) -> int:
    """输出 ok 或 missing:{阶段},{阶段}"""
    missing = flow_state.missing_prereqs(_flow(), command, _compute_stage(), Path('.'))
    if missing:
        _output(f'missing:{",".join(missing)}')
        return 0
    _output('ok')
    return 0


def next_step(stage: str | None = None) -> int:
    """逐行打印某阶段的「下一步建议」条目（/ontology 原样展示）。"""
    for line in flow_state.next_step_lines(_flow(), stage or _compute_stage()):
        _output(line)
    return 0


def detect_stage() -> int:
    _output(_compute_stage())
    return 0


# ---- 统一下一步（方案 D15、D16；详设 6.10）----

FLOW_STATE_FILE = Path('.onto') / 'run' / 'flow-state.json'


def _git_quiet(*args) -> str | None:
    git = shutil.which('git')
    if not git:
        return None
    try:
        result = subprocess.run(  # NOSONAR(S4721) 固定的 git 参数列表，不经 shell
            [git, *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _local_changes(mainline_head: str) -> bool:
    """这份副本里有这一轮还没合入的改动（含没提交的、没跟踪的文件）。

    和副本与主线的分叉点比，不和主线最新比：这一轮里你在网页上的保存让主线前进了，副本没有那些改动，
    不能当成副本改了东西。资料区与锁文件不算。"""
    if not mainline_head:
        return False
    base = (_git_quiet('merge-base', 'HEAD', mainline_head) or '').strip() or mainline_head
    diff = _git_quiet('diff', '--name-only', base, '--', '.', ':(exclude).onto')
    untracked = _git_quiet('ls-files', '--others', '--exclude-standard')
    return bool((diff or '').strip() or (untracked or '').strip())


def _locked_nodes(flow: dict) -> set:
    nodes = set()
    for path in STATE_DIR.glob('lock-*.json') if STATE_DIR.is_dir() else []:
        node = flow_state.command_node(flow, path.name[len('lock-'):-len('.json')])
        if node:
            nodes.add(node)
    return nodes


def _fill_missing(flow: dict, states: dict, hits: dict) -> None:
    """flow-state.json 里没有的节点（core 刚升级、后端还没按新流程算过；没有这个文件）按这份副本里的完成判定兜底：
    做完了算已确认，没做完时上游（after 链，没做的可选节点跳过）做完了算可开始。不兜底的话缺的节点按未就绪叠加，
    已经有对象的项目会被推回「提取对象」。条件节点（need.when）出不出现只有后端算得出，没记的按不出现算。"""
    nodes = flow.get('nodes') or []
    by_id = {node['id']: node for node in nodes}

    def after(node: dict):
        # 工具箱源目录里的 flow.yaml 没组装过，after 可能是列表：取第一个在流程里的
        value = node.get('after')
        return next((item for item in value if item in by_id), None) if isinstance(value, list) else value

    for node in nodes:
        if node['id'] in states:
            continue
        if flow_state.need_kind(node) == 'when':
            states[node['id']] = {'state': 'skipped', 'flags': {'hidden': True}}
            continue
        if hits.get(node['id']):
            states[node['id']] = {'state': 'confirmed', 'flags': {}}
            continue
        anchor = after(node)
        while anchor in by_id and flow_state.need_kind(by_id[anchor]) == 'optional' and (
                states.get(anchor) or {}).get('state') not in ('confirmed', 'stale'):
            anchor = after(by_id[anchor])
        upstream = (states.get(anchor) or {}).get('state') if anchor else 'confirmed'
        states[node['id']] = {'state': 'ready' if upstream in ('confirmed', 'stale') else 'not_ready', 'flags': {}}


def suggest_payload() -> dict:
    """下一步建议（契约 7.8 Suggestions）：节点状态取后端写的 `.onto/run/flow-state.json`（执行记录、变更集、
    指纹算出的那份），再叠上这份副本里这一轮还没合入的改动；算法与后端、宿主注入是同一个 flow_state.suggest。"""
    flow = _flow()
    try:
        data = json.loads(FLOW_STATE_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    states = {key: dict(value) for key, value in (data.get('nodes') or {}).items() if isinstance(value, dict)}
    context = dict(data.get('context') or {})
    root = Path('.')
    probes = flow_state.evaluate(flow, root)
    hits = flow_state.node_hits(flow, root, probes)
    context['stage'] = flow_state.legacy_stage(flow, root, probes)
    # 内核探针（{kernel: …}）工作区里算不了，恒为否：不交给动作条件，按不知道处理
    context['probes'] = {name: hit for name, hit in probes.items()
                         if not (isinstance((flow.get('probes') or {}).get(name), dict) and flow['probes'][name].get('kernel'))}
    context['produced'] = flow_state.produced(flow, root)
    _fill_missing(flow, states, hits)
    changed = _local_changes(str(data.get('mainline_head') or ''))
    flow_state.overlay_pending(flow, states, hits if changed else {}, _locked_nodes(flow))
    if changed:
        changeset = context.get('changeset') or {'id': 'current'}
        context['changeset'] = {**changeset, 'state': 'pending_confirm'}
    return flow_state.suggest(flow, states, context)


def suggest() -> int:
    """输出 JSON（1 个主推，最多 2 个次选）：和界面建议条同一份，助手只拿来判断接下来该做什么，不在回复里列出。"""
    _output(json.dumps(suggest_payload(), ensure_ascii=False))
    return 0


def main():
    if len(sys.argv) < 2:
        _output(__doc__)
        return 1
    cmd = sys.argv[1]
    args = sys.argv[2:]

    def need(usage):
        if not args:
            _output(f'用法: state_helper.py {usage}', stream=sys.stderr)
            return None
        return args[0]

    if cmd == 'check-lock':
        name = need('check-lock <command>')
        return 1 if name is None else check_lock(name)
    if cmd == 'acquire':
        name = need('acquire <command> [phase]')
        return 1 if name is None else acquire(name, args[1] if len(args) > 1 else 'default')
    if cmd == 'release':
        name = need('release <command> [--stamp <key> …]')
        if name is None:
            return 1
        rest = args[1:]
        stamps = [rest[i + 1] for i, item in enumerate(rest[:-1]) if item == '--stamp']
        if '--no-changes' in rest:
            if name not in ('update', 'scenario-builder-build') or not _record_empty_update(name):
                _output('需要本次分析的空变更清单，且更新仍在分析阶段。', stream=sys.stderr)
                return 1
        return release(name, stamps)
    if cmd == 'begin':
        name = need('begin <command> [phase] [--knowledge global|objects|all]')
        if name is None:
            return 1
        rest = args[1:]
        scope = None
        if '--knowledge' in rest:
            index = rest.index('--knowledge')
            scope = rest[index + 1] if index + 1 < len(rest) else ''
            rest = rest[:index] + rest[index + 2:]
            if scope not in KNOWLEDGE_SCOPES:
                _output(f"--knowledge 只能是 {'/'.join(KNOWLEDGE_SCOPES)}", stream=sys.stderr)
                return 1
        return begin(name, rest[0] if rest else 'start', scope)
    if cmd == 'force-release':
        name = need('force-release <command>')
        return 1 if name is None else force_release(name)
    if cmd == 'recover':
        name = need('recover <command>')
        return 1 if name is None else recover(name)
    if cmd == 'update-progress':
        return update_progress(args)
    if cmd == 'show-progress':
        return show_progress()
    if cmd == 'detect-stage':
        return detect_stage()
    if cmd == 'check-prereq':
        name = need('check-prereq <command>')
        return 1 if name is None else check_prereq(name)
    if cmd == 'next-step':
        return next_step(args[0] if args else None)
    if cmd == 'suggest':
        return suggest()
    _output(f'unknown subcommand: {cmd}', stream=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
