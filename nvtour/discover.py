"""Neovim instance discovery, scoring, selection and the per-workspace pin cache."""

from __future__ import annotations

import getpass
import glob
import hashlib
import json
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .client import HINT, Client, id_source
from .errors import EXIT_NO_MATCH, EXIT_NO_NVIM, EXIT_RPC, NvtourError

PROBE_LUA = """
local ok, id = pcall(function()
@ID_CHUNK@
end)
local bufs = {}
for _, b in ipairs(vim.api.nvim_list_bufs()) do
  if vim.bo[b].buflisted then
    local n = vim.api.nvim_buf_get_name(b)
    if n ~= "" and n:sub(1, 1) == "/" and #bufs < 200 then bufs[#bufs + 1] = (vim.uv or vim.loop).fs_realpath(n) or n end
  end
end
local v = vim.version()
return { pid = vim.fn.getpid(), cwd = vim.fn.getcwd(), version = { v.major, v.minor, v.patch },
         buffers = bufs, tabpages = #vim.api.nvim_list_tabpages(), id = ok and id or "" }
"""


def probe_lua() -> str:
    """The probe; it also claims the nvtour ID of the nvim (DESIGN.md section 3, "nvtour ID")."""
    return PROBE_LUA.replace("@ID_CHUNK@", id_source())

SOCKET_RE = re.compile(r"nvim\.(\d+)\.\d+$")


@dataclass
class Instance:
    """One discovered nvim socket."""

    socket: str
    pid: int | None
    state: str  # live | stale | unresponsive | blocked
    cwd: str = ""
    buffers: list[str] = field(default_factory=list)
    tabpages: int = 0
    version: str = ""
    score: int = 0
    kind: str = ""
    id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def runtime_dirs(env: Mapping[str, str]) -> list[str]:
    """Glob patterns scanned for sockets, in order."""
    pats: list[str] = []
    xdg = env.get("XDG_RUNTIME_DIR")
    if xdg:
        pats.append(os.path.join(xdg, "nvim.*.0"))
    if not env.get("NVTOUR_RUNTIME_ONLY"):
        user = env.get("USER") or getpass.getuser()
        pats.append(f"/tmp/nvim.{user}/*/nvim.*.0")
        pats.append("/tmp/nvim.*.0")
    return pats


def scan_socket_paths(env: Mapping[str, str]) -> list[str]:
    """Return candidate socket paths, de-duplicated, in scan order."""
    seen: dict[str, None] = {}
    for pat in runtime_dirs(env):
        for p in sorted(glob.glob(pat)):
            if SOCKET_RE.search(p):
                seen.setdefault(p, None)
    return list(seen)


def pid_of(path: str) -> int | None:
    """Parse the pid out of ``nvim.<pid>.0``."""
    m = SOCKET_RE.search(os.path.basename(path))
    return int(m.group(1)) if m else None


def pid_alive(pid: int | None) -> bool:
    """True if ``/proc/<pid>`` exists."""
    return pid is not None and os.path.exists(f"/proc/{pid}")


def pid_is_nvim(pid: int | None) -> bool:
    """True if the process exists and is an nvim (a reused pid of another program is not)."""
    if not pid_alive(pid):
        return False
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
            return fh.read().strip().startswith("nvim")
    except OSError:
        return True


def _under(path: str, root: str) -> bool:
    return Path(path).is_relative_to(root)


def score_instance(cwd: str, workspace: str, buffers: list[str]) -> tuple[int, str]:
    """Score an instance against workspace ``W`` (see DESIGN.md section 3)."""
    if not cwd:
        return 0, ""
    cwd_r = os.path.realpath(cwd)
    if cwd_r == workspace:
        return 100, "exact match"
    if _under(cwd_r, workspace):
        return 80, "subdir"
    if _under(workspace, cwd_r):
        return 60, "parent"
    if any(_under(b, workspace) for b in buffers):
        return 40, "buffers"
    return 0, ""


def probe(path: str, timeout: float = 2.0) -> dict[str, Any] | None:
    """Probe a socket; returns the info table or None when unresponsive."""
    client = Client(path, timeout)
    try:
        client.connect()
        mode = client.mode()
        if mode.get("blocking"):
            return {"blocked": True, "mode": mode.get("mode", "")}
        info = client.exec_lua(probe_lua(), phase="probe")
    except NvtourError:
        return None
    finally:
        client.close()
    if not isinstance(info, dict):
        return None
    if not info.get("buffers"):
        info["buffers"] = []
    return info


def inspect_all(workspace: str, env: Mapping[str, str], timeout: float = 2.0) -> list[Instance]:
    """Enumerate and probe every socket (concurrently), scoring live instances against ``workspace``."""
    paths = scan_socket_paths(env)
    alive = [p for p in paths if pid_is_nvim(pid_of(p))]
    with ThreadPoolExecutor(max_workers=8) as pool:
        infos = dict(zip(alive, pool.map(lambda p: probe(p, timeout), alive)))
    out: list[Instance] = []
    for path in paths:
        pid = pid_of(path)
        if path not in infos:
            out.append(Instance(path, pid, "stale"))
            continue
        info = infos[path]
        if info is None:
            out.append(Instance(path, pid, "unresponsive"))
            continue
        if info.get("blocked"):
            out.append(Instance(path, pid, "blocked", kind=f"waiting for input (mode {info.get('mode', '')})"))
            continue
        cwd = str(info.get("cwd", ""))
        bufs = [str(b) for b in info.get("buffers", [])]
        score, kind = score_instance(cwd, workspace, bufs)
        ver = ".".join(str(x) for x in info.get("version", []))
        out.append(
            Instance(path, int(info.get("pid", pid or 0)), "live", cwd, bufs, int(info.get("tabpages", 0)), ver, score, kind,
                     str(info.get("id") or ""))
        )
    return out


def inspect_socket(path: str, workspace: str, timeout: float = 2.0) -> Instance:
    """Probe one explicitly given socket; raise exit 5 when it does not answer."""
    info = probe(path, timeout)
    if info is None:
        raise NvtourError(EXIT_RPC, f"cannot connect to {path}; {HINT}")
    if info.get("blocked"):
        raise NvtourError(EXIT_RPC, f"nvim at {path} is waiting for input; ask the user to press <Esc> or <Enter>")
    cwd = str(info.get("cwd", ""))
    bufs = [str(b) for b in info.get("buffers", [])]
    score, kind = score_instance(cwd, workspace, bufs)
    ver = ".".join(str(x) for x in info.get("version", []))
    return Instance(path, int(info.get("pid", 0)), "live", cwd, bufs, int(info.get("tabpages", 0)), ver, score,
                    kind or "manual", str(info.get("id") or ""))


def unlink_stale_socket(path: str) -> bool:
    """Remove ``path`` only if it is a Unix socket owned by this user."""
    try:
        st = os.lstat(path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            return False
        os.unlink(path)
        return True
    except OSError:
        return False


def format_instances(instances: list[Instance]) -> str:
    """One line per instance: ``id  pid  state  score  cwd (#buffers)`` (``-`` for no ID)."""
    lines = []
    for i in instances:
        cwd = i.cwd or "-"
        lines.append(f"{i.id or '-'}  {i.pid}  {i.state}  {i.score}  {cwd} ({len(i.buffers)})")
    return "\n".join(lines)


ASK_ID = ("ask the user for the nvtour ID of their nvim (<leader>wi in nvim copies \"Use nvtour nvim <id>.\"), "
          "then run: nvtour attach <id>")


def live_table(instances: list[Instance]) -> str:
    return "\n".join(f"  {i.id or '-'}  pid {i.pid}  score {i.score}  {i.cwd}" for i in instances if i.state == "live")


def find_id(instances: list[Instance], name: str) -> Instance:
    """The live instance with the nvtour ID ``name``, or exit 3 with the live instances."""
    for i in instances:
        if i.state == "live" and i.id == name:
            return i
    table = live_table(instances)
    raise NvtourError(EXIT_NO_MATCH, f"no live nvim with the nvtour ID {name!r}"
                      + (f"; live nvim instances:\n{table}" if table else "") + f"\n{ASK_ID}")


def select(instances: list[Instance], workspace: str) -> Instance:
    """Pick the unique best live instance or raise exit 3 / 4."""
    live = [i for i in instances if i.state == "live"]
    if not live:
        blocked = [i for i in instances if i.state == "blocked"]
        if blocked:
            pids = ", ".join(str(i.pid) for i in blocked)
            raise NvtourError(EXIT_RPC, f"nvim (pid {pids}) is waiting for input; ask the user to press <Esc> or <Enter>")
        raise NvtourError(EXIT_NO_NVIM, f"no running nvim found; open nvim in {workspace} and retry")
    if len(live) == 1 and live[0].score == 0:
        live[0].kind = "only instance"
        return live[0]
    top = max(i.score for i in live)
    best = [i for i in live if i.score == top]
    if top > 0 and len(best) == 1:
        return best[0]
    reason = "several instances match equally" if top > 0 else "no instance matches this workspace"
    raise NvtourError(EXIT_NO_MATCH, f"{reason}; live nvim instances:\n{live_table(live)}\n{ASK_ID}")


# ---------------------------------------------------------------------------
# Pin cache
# ---------------------------------------------------------------------------


def pin_path(workspace: str, env: Mapping[str, str]) -> Path:
    """Location of the pin file for ``workspace``."""
    digest = hashlib.sha256(workspace.encode()).hexdigest()[:16]
    xdg = env.get("XDG_RUNTIME_DIR")
    base = Path(xdg) / "nvtour" if xdg else Path.home() / ".cache" / "nvtour"
    return base / digest


def write_pin(workspace: str, socket: str, env: Mapping[str, str], pid: int | None = None) -> None:
    """Remember ``socket`` for ``workspace`` (atomically).

    The pid is stored only when it is visible here: a socket with a custom name, or one that belongs
    to an nvim in another pid namespace (a container), is then checked by existence alone.
    """
    if pid is None:
        pid = pid_of(socket)
    p = pin_path(workspace, env)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"socket": socket, "pid": pid if pid_alive(pid) else None}))
    os.replace(tmp, p)


def read_pin(workspace: str, env: Mapping[str, str]) -> str | None:
    """Return the pinned socket if it is still alive; otherwise drop the stale pin."""
    p = pin_path(workspace, env)
    try:
        raw = p.read_text().strip()
    except OSError:
        return None
    try:
        data = json.loads(raw)
        sock, pid = str(data.get("socket") or ""), data.get("pid")
    except (ValueError, AttributeError):  # plain-text pin written by nvtour 0.1
        sock, pid = raw, pid_of(raw)
    if sock and os.path.exists(sock) and (pid is None or pid_alive(int(pid))):
        return sock
    clear_pin(workspace, env)
    return None


def clear_pin(workspace: str, env: Mapping[str, str]) -> bool:
    """Remove the pin; returns True if one existed."""
    try:
        pin_path(workspace, env).unlink()
        return True
    except OSError:
        return False


def explicit_socket(
    socket_arg: str | None, workspace: str, env: Mapping[str, str], use_pin: bool = True
) -> tuple[str, str] | None:
    """Apply precedence rules 1-4; returns (socket, source) or None to fall back to discovery."""
    if socket_arg:
        return socket_arg, "--socket"
    for var in ("NVTOUR_SOCKET", "NVIM"):
        val = env.get(var)
        if val and os.path.exists(val):  # a stale value left in the environment is ignored
            return val, f"${var}"
    if use_pin:
        pinned = read_pin(workspace, env)
        if pinned:
            return pinned, "pin"
    return None
