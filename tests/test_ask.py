"""Tests of the questions to pi: <leader>wq sends a question to a pi bridge (a fake one here), and the
answer shows in the right window, which also shows the panel (<Tab> switches)."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
from test_integration import find_buf, ok

ASK = "\\wq"  # <leader>wq with the default leader
ANSWERS = "\\wQ"


class FakeBridge:
    """A unix socket like pi/nvtour-bridge.ts: it records each request and answers with `script`, a list
    of (delay in seconds, JSON object or None to close)."""

    def __init__(self, runtime: Path, cwd: str, pid: int | None = None, script=None, name: str | None = None):
        self.dir = runtime / "nvtour" / "pi"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.pid = pid or os.getpid()
        self.sock_path = str(self.dir / f"{self.pid}.sock")
        self.registry = self.dir / f"{self.pid}.json"
        self.requests: list[dict] = []
        self.script = script
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        self.server.bind(self.sock_path)
        self.server.listen(4)
        entry = {"pid": self.pid, "cwd": cwd, "socket": self.sock_path, "session_id": "s1"}
        if name is not None:
            entry["name"] = name
        self.registry.write_text(json.dumps(entry))
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        data = b""
        while b"\n" not in data:
            chunk = conn.recv(65536)
            if not chunk:
                return
            data += chunk
        request = json.loads(data.split(b"\n", 1)[0])
        self.requests.append(request)
        qid = request["args"]["id"]
        script = self.script if self.script is not None else [
            (0, {"ok": True, "id": qid, "queued": False}),
            (0.05, {"event": "started", "id": qid}),
            (0.05, {"event": "partial", "id": qid, "text": "It reads"}),
            (0.05, {"event": "answer", "id": qid, "text": "It reads the line.\n\nSee b.txt:4-5 and a.txt:7."}),
        ]
        try:
            for delay, msg in script:
                time.sleep(delay)
                if msg is None:
                    break
                conn.sendall((json.dumps(msg) + "\n").encode())
        finally:
            conn.close()

    def close(self):
        self.server.close()
        for p in (self.sock_path, self.registry):
            if os.path.exists(p):
                os.unlink(p)


@pytest.fixture()
def ui(nv, cli):
    """The runtime is loaded; vim.notify collects in _G.msgs; vim.ui.input answers with _G.answer_text.
    At the end: the questions are cleared, the answers hidden, the tour cleared."""
    ok(cli("status"))
    nv.exec_lua(
        "_G.msgs = {}; _G.old_notify = vim.notify; vim.notify = function(m) table.insert(_G.msgs, m) end; "
        "_G.old_input = vim.ui.input; _G.prompts = {}; "
        "vim.ui.input = function(o, cb) table.insert(_G.prompts, o.prompt); cb(_G.answer_text) end"
    )
    yield lambda: nv.exec_lua("return _G.msgs")
    nv.exec_lua("vim.notify = _G.old_notify; vim.ui.input = _G.old_input")
    nv.exec_lua(
        "_G.nvtour.dispatch('answers', { mode = 'clear' }); _G.nvtour.dispatch('answers', { mode = 'hide' }); "
        "local a = _G.nvtour.state.asks; a.pinned, a.driver, a.pinned_seq, a.driver_seq = nil, nil, 0, 0; "
        "_G.nvtour.dispatch('clear', {})"
    )


@pytest.fixture()
def bridge(sandbox):
    made = []

    def make(**kw):
        b = FakeBridge(sandbox.runtime, kw.pop("cwd", str(sandbox.ws)), **kw)
        made.append(b)
        return b

    yield make
    for b in made:
        b.close()


def press(nv, keys):
    nv.api.feedkeys(nv.replace_termcodes(keys, True, False, True), "mx", False)


def wait_state(nv, state, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        got = nv.exec_lua("local l = _G.nvtour.state.asks.list; return l[#l] and l[#l].state")
        if got == state:
            return
        time.sleep(0.02)
    raise AssertionError(f"question state {got!r}, not {state!r}")


def answers_lines(nv):
    buf = find_buf(nv, "nvtour://answers")
    return list(nv.api.buf_get_lines(buf, 0, -1, False))


def right_buf(nv):
    return nv.exec_lua(
        "local w = _G.nvtour.state.panel.win; "
        "return w and vim.api.nvim_win_is_valid(w) and vim.api.nvim_buf_get_name(vim.api.nvim_win_get_buf(w)) or nil"
    )


def test_ask_key_sends_the_cursor_line_and_shows_the_answer(nv, cli, ui, bridge, sandbox):
    b = bridge()
    nv.command("edit a.txt")
    nv.api.win_set_cursor(nv.current.window, [3, 0])
    nv.exec_lua("_G.answer_text = 'what does this do?'")
    press(nv, ASK)
    wait_state(nv, "done")
    (req,) = b.requests
    assert req["cmd"] == "ask"
    qid = req["args"]["id"]
    text = req["args"]["text"]
    assert text.startswith(f"[nvtour ask {qid}] what does this do?\n")
    assert "Place: a.txt:3 (the cursor line):\n```text\nline 3 of a\n```" in text
    assert "tour" not in text.split("Place:")[1]  # no tour, no step
    assert nv.exec_lua("return _G.prompts")[0].startswith("Ask pi ws about a.txt:3")
    lines = answers_lines(nv)
    assert lines[0] == "# Questions to pi"
    assert any(line.startswith("## ") and line.endswith("· a.txt:3") for line in lines)
    assert "> what does this do?" in lines
    assert "See b.txt:4-5 and a.txt:7." in lines
    assert right_buf(nv).endswith("nvtour://answers")
    assert nv.current.buffer.name.endswith("a.txt")  # the focus stays in the file
    status = json.loads(ok(cli("--json", "status")))["asks"]
    assert (status["count"], status["waiting"], status["shown"], status["bridges"]) == (1, 0, True, 1)
    assert "questions to pi: 1 (0 waiting, answers shown)" in ok(cli("status"))


def test_visual_selection_and_the_tour_step_are_in_the_question(nv, cli, ui, bridge, sandbox):
    b = bridge()
    ok(cli("start", "Walk"))
    ok(cli("step", "b.txt:2-3", "--label", "the start", "--role", "fault", "--note", "Why `two`?"))
    nv.command("edit a.txt")
    nv.api.win_set_cursor(nv.current.window, [5, 0])
    nv.exec_lua("_G.answer_text = 'and these?'")
    press(nv, "Vj" + ASK)
    wait_state(nv, "done")
    text = b.requests[0]["args"]["text"]
    assert "Place: a.txt:5-6 (the selected lines):\n```text\nline 5 of a\nline 6 of a\n```" in text
    assert 'The tour "Walk" is at step 1/1 (fault) "the start": b.txt:2-3.\nIts note:\n> Why `two`?' in text
    assert nv.api.get_mode()["mode"] == "n"  # the selection ended


def test_the_right_window_switches_between_the_panel_and_the_answers(nv, cli, ui, bridge):
    bridge()
    ok(cli("start", "Walk"))
    ok(cli("step", "b.txt:2-3", "--note", "n"))
    ok(cli("panel"))
    assert right_buf(nv).endswith("nvtour://panel")
    wins = len(nv.windows)
    ok(cli("goto", "1"))
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q?' })")
    wait_state(nv, "done")
    assert right_buf(nv).endswith("nvtour://answers")
    assert len(nv.windows) == wins  # the same window, not a new one
    assert "`<Tab>` steps" in answers_lines(nv)[2]
    # The agent's panel command keeps the answers; the key of the user switches.
    ok(cli("panel", "hello"))
    assert right_buf(nv).endswith("nvtour://answers")
    nv.exec_lua("vim.api.nvim_set_current_win(_G.nvtour.state.panel.win)")
    press(nv, "<Tab>")
    assert right_buf(nv).endswith("nvtour://panel")
    press(nv, "<Tab>")
    assert right_buf(nv).endswith("nvtour://answers")
    nv.command("wincmd p")
    press(nv, ANSWERS)
    assert right_buf(nv).endswith("nvtour://panel")
    press(nv, ANSWERS)
    assert right_buf(nv).endswith("nvtour://answers")
    # clear ends the tour; the answers and their window stay.
    ok(cli("clear"))
    assert right_buf(nv).endswith("nvtour://answers")
    assert "q?" in "\n".join(answers_lines(nv))
    press(nv, ANSWERS)  # no tour: the key hides the answers
    assert right_buf(nv) is None


def test_enter_on_a_location_of_the_answer_opens_it(nv, cli, ui, bridge, sandbox):
    bridge()
    nv.command("edit a.txt")
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'where?' })")
    wait_state(nv, "done")
    lines = answers_lines(nv)
    row = lines.index("See b.txt:4-5 and a.txt:7.") + 1
    nv.exec_lua("vim.api.nvim_set_current_win(_G.nvtour.state.panel.win)")
    nv.api.win_set_cursor(nv.current.window, [row, 5])  # on b.txt:4-5
    press(nv, "<CR>")
    assert nv.current.buffer.name == str(sandbox.ws / "b.txt")
    assert nv.current.window.cursor[0] == 4
    nv.exec_lua("vim.api.nvim_set_current_win(_G.nvtour.state.panel.win)")
    nv.api.win_set_cursor(nv.current.window, [row, len(lines[row - 1]) - 3])  # on a.txt:7
    press(nv, "<CR>")
    assert nv.current.buffer.name == str(sandbox.ws / "a.txt")
    assert nv.current.window.cursor[0] == 7


def test_a_question_on_an_answer_quotes_its_paragraph(nv, cli, ui, bridge):
    b = bridge()
    nv.command("edit a.txt")
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'first' })")
    wait_state(nv, "done")
    first = b.requests[0]["args"]["id"]
    row = answers_lines(nv).index("It reads the line.") + 1
    nv.exec_lua("vim.api.nvim_set_current_win(_G.nvtour.state.panel.win)")
    nv.api.win_set_cursor(nv.current.window, [row, 0])
    nv.exec_lua("_G.answer_text = 'why?'")
    press(nv, ASK)
    wait_state(nv, "done")
    text = b.requests[1]["args"]["text"]
    assert f"The user quotes your answer to {first}:\n```markdown\nIt reads the line.\n```" in text


def test_a_closed_connection_without_an_answer_is_lost(nv, cli, ui, bridge):
    bridge(script=[(0, {"ok": True, "queued": True}), (0.05, None)])
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q', place = false })")
    wait_state(nv, "lost")
    assert "_No answer: the connection to pi closed._" in answers_lines(nv)


def test_a_lost_event_and_an_error_show_their_reason(nv, cli, ui, bridge):
    bridge(script=[(0, {"ok": False, "code": 2, "error": "bad question"})])
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q', place = false })")
    wait_state(nv, "lost")
    assert "_No answer: bad question._" in answers_lines(nv)


def test_no_bridge_is_an_error(nv, cli, ui):
    res = nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q' })")
    assert res["ok"] is False and res["code"] == 6 and "no pi session" in res["error"]


def test_the_bridge_whose_cwd_holds_the_file_is_chosen(nv, cli, ui, bridge, sandbox):
    other = bridge(cwd="/nowhere", pid=os.getppid())
    mine = bridge(pid=os.getpid())
    nv.command("edit a.txt")
    res = nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q' })")
    assert res["ok"], res
    wait_state(nv, "done")
    assert len(mine.requests) == 1 and other.requests == []
    # Two bridges in the same cwd: the key asks which one, and keeps the choice.
    other.close()
    twin = bridge(pid=os.getppid())
    nv.exec_lua(
        "_G.old_select = vim.ui.select; vim.ui.select = function(items, o, cb) _G.choices = #items; cb(items[1]) end"
    )
    try:
        nv.exec_lua("_G.answer_text = 'again'")
        press(nv, ASK)
        wait_state(nv, "done")
        assert nv.exec_lua("return _G.choices") == 2
        first = min(mine, twin, key=lambda x: x.pid)
        assert len(first.requests) >= 1
        assert nv.exec_lua("return _G.nvtour.state.asks.pinned") == first.pid
    finally:
        nv.exec_lua("vim.ui.select = _G.old_select")


def test_the_ask_key_loads_the_runtime_when_it_is_missing(nv, cli, ui, bridge, sandbox):
    b = bridge()
    wrapper = sandbox.root / "nvtour-cmd"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} -m nvtour.cli \"$@\"\n")
    wrapper.chmod(0o755)
    nv.command("edit a.txt")
    nv.api.win_set_cursor(nv.current.window, [2, 0])
    nv.exec_lua(f"vim.g.nvtour_cmd = '{wrapper}'; _G.answer_text = 'boot?'")
    nv.exec_lua("_G.saved_nvtour = _G.nvtour; _G.nvtour = nil")
    try:
        press(nv, ASK)
        deadline = time.time() + 20
        while time.time() < deadline and not b.requests:
            time.sleep(0.05)
        assert b.requests, nv.exec_lua("return _G.msgs")
        assert "Place: a.txt:2 (the cursor line)" in b.requests[0]["args"]["text"]
        wait_state(nv, "done")
    finally:
        nv.exec_lua("vim.g.nvtour_cmd = nil; if not _G.nvtour then _G.nvtour = _G.saved_nvtour end")


def test_the_session_that_drives_nvim_is_asked_and_the_menu_shows_the_names(nv, cli, ui, bridge, sandbox):
    """Two sessions in the same cwd: the one whose `nvtour` command ran last (NVTOUR_PI) gets the
    question with no menu; a choice in the menu later wins over it, and a newer command wins again."""
    mine = bridge(pid=os.getpid(), name="vega")
    twin = bridge(pid=os.getppid(), name="rigel")
    nv.command("edit a.txt")
    nv.exec_lua(
        "_G.old_select = vim.ui.select; _G.labels = nil; vim.ui.select = function(items, o, cb) "
        "_G.labels = vim.tbl_map(o.format_item, items); cb(items[2]) end"
    )
    try:
        ok(cli("status", env_extra={"NVTOUR_PI": str(twin.pid)}))
        assert nv.exec_lua("return _G.nvtour.state.asks.driver") == twin.pid
        nv.exec_lua("_G.answer_text = 'one'")
        press(nv, ASK)
        wait_state(nv, "done")
        assert len(twin.requests) == 1 and mine.requests == [] and nv.exec_lua("return _G.labels") is None
        assert nv.exec_lua("return _G.prompts")[-1].startswith("Ask pi rigel (ws)")
        assert "pi rigel (ws)" in nv.exec_lua(
            "local b = vim.fn.bufnr('nvtour://answers'); local m = vim.api.nvim_buf_get_extmarks(b, -1, {0, 0}, {0, -1}, "
            "{ details = true }); for _, x in ipairs(m) do if x[4].virt_text then return x[4].virt_text[1][1] end end; "
            "return ''"
        )
        # An unknown or a dead pid in NVTOUR_PI is no driver: the menu shows the names.
        nv.exec_lua("_G.nvtour.state.asks.driver = nil")
        ok(cli("status", env_extra={"NVTOUR_PI": "999999999"}))
        assert nv.exec_lua("return _G.nvtour.state.asks.driver") is None
        nv.exec_lua("_G.answer_text = 'two'")
        press(nv, ASK)
        wait_state(nv, "done")
        labels = nv.exec_lua("return _G.labels")
        assert [x.split()[0] for x in labels] == ["vega", "rigel"] if mine.pid < twin.pid else ["rigel", "vega"]
        chosen = max(mine, twin, key=lambda x: x.pid)  # items[2]: the bridges are in pid order
        assert nv.exec_lua("return _G.nvtour.state.asks.pinned") == chosen.pid
        # The pin is newer than the driver; a newer command of the other session wins again.
        other = min(mine, twin, key=lambda x: x.pid)
        ok(cli("status", env_extra={"NVTOUR_PI": str(other.pid)}))
        before = len(other.requests)
        nv.exec_lua("_G.labels = nil; _G.answer_text = 'three'")
        press(nv, ASK)
        wait_state(nv, "done")
        assert len(other.requests) == before + 1 and nv.exec_lua("return _G.labels") is None
        # `bridge` can be the name.
        res = nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q', bridge = 'rigel' })")
        assert res["ok"] and res["name"] == "rigel", res
        wait_state(nv, "done")
    finally:
        nv.exec_lua("vim.ui.select = _G.old_select")


def test_the_answers_pane_draws_rules_bars_bullets_and_a_dim_scope_line(nv, cli, ui, bridge):
    answer = "Lead.\n\n- one\n* two\n1. three\n\n```\n- code\n```\n\nI read a.txt only."
    qid = "a000001"
    bridge(script=[(0, {"ok": True, "queued": False}), (0.05, {"event": "answer", "id": qid, "text": answer})])
    nv.exec_lua("return _G.nvtour.dispatch('ask', { question = 'q?', place = false })")
    wait_state(nv, "done")
    lines = answers_lines(nv)
    assert "- one" in lines and "I read a.txt only." in lines  # the text stays as written
    marks = nv.exec_lua(
        "local b = _G.nvtour.state.asks.buf; local out = {}; "
        "for _, m in ipairs(vim.api.nvim_buf_get_extmarks(b, _G.nvtour.state.ns_panel, 0, -1, { details = true })) do "
        "  local d = m[4]; out[#out + 1] = { row = m[2] + 1, col = m[3], hl = d.hl_group or d.line_hl_group or '', "
        "    virt = d.virt_text and d.virt_text[1][1] or '', conceal = d.conceal } end; return out"
    )

    def at(row):
        return [m for m in marks if m["row"] == row]

    head = next(i for i, line in enumerate(lines, 1) if line.startswith("## "))
    assert any(m["conceal"] == "" and m["col"] == 0 for m in at(head))
    assert {"NvtourAskHead", "NvtourAskTime"} <= {m["hl"] for m in at(head)}
    assert any(m["virt"].startswith("─") for m in at(head - 1))
    assert any(m["virt"] == "▎ " for m in at(lines.index("> q?") + 1))
    assert any(m["virt"] == "•" for m in at(lines.index("- one") + 1))
    assert any(m["virt"] == "•" for m in at(lines.index("* two") + 1))
    assert any(m["hl"] == "NvtourAskBullet" for m in at(lines.index("1. three") + 1))
    assert not at(lines.index("- code") + 1)  # inside a code fence
    assert any(m["hl"] == "NvtourAskScope" for m in at(lines.index("I read a.txt only.") + 1))
    assert not any(m["hl"] == "NvtourAskScope" for m in at(lines.index("Lead.") + 1))


def test_the_answers_key_gives_the_window_back_to_what_it_showed(nv, cli, ui, bridge):
    bridge()
    ok(cli("start", "Walk"))
    ok(cli("step", "b.txt:2-3", "--note", "n"))
    ok(cli("panel", "--toggle"))  # the user closes the panel
    assert right_buf(nv) is None
    wins = len(nv.windows)
    press(nv, ANSWERS)  # no panel: a new window
    assert right_buf(nv).endswith("nvtour://answers")
    assert len(nv.windows) == wins + 1
    press(nv, ANSWERS)  # the panel was closed: the window closes, the panel does not come back
    assert right_buf(nv) is None
    assert len(nv.windows) == wins
    press(nv, ANSWERS)
    nv.exec_lua("vim.api.nvim_set_current_win(_G.nvtour.state.panel.win)")
    press(nv, "<Tab>")  # <Tab> in the answers still switches to the panel
    assert right_buf(nv).endswith("nvtour://panel")
