"""Tests of diff steps: a step that shows its range against a base version of its file.

The engine (dv in nvtour.lua) is tested with lists of lines; the data path (CLI, tour files, Lua step
fields) with a git repository of its own: `sandbox` is not changed, so the other tests stay as they are.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from conftest import clean_env
from test_integration import find_buf, ok

from nvtour import cli as nvtour_cli
from nvtour import gitutil
from nvtour.errors import NvtourError

# a.c at the tag "base", and as it is now (HEAD and the working tree). The changes:
# - line 3: a rename (count -> total), line 7: a condition, line 9: the rename;
# - old lines 13-18 (old_helper) are deleted between new lines 12 and 13;
# - old line 21 becomes new lines 15-16 (a change and an addition).
A_OLD = """\
#include <stdio.h>

static int count = 0;

int check(int expired)
{
    if (expired)
        return -1;
    count += 1;
    return 0;
}

/* old helper */
static void old_helper(void)
{
    puts("old");
}

int main(void)
{
    return check(0);
}
"""
A_NEW = """\
#include <stdio.h>

static int total = 0;

int check(int expired)
{
    if (expired && total > 3)
        return -1;
    total += 1;
    return 0;
}

int main(void)
{
    printf("%d\\n", check(0));
    return 0;
}
"""
# m.lua: a change with a UTF-8 character on line 4, and new lines 5-8 (the diff puts the addition there).
M_OLD = """\
local M = {}

function M.greet(name)
  return "hello " .. name
end

return M
"""
M_NEW = """\
local M = {}

function M.greet(name)
  return "héllo " .. name
end

function M.bye(name)
  return "bye " .. name
end

return M
"""
NEW_C = "int added(void)\n{\n    return 1;\n}\n"  # not at "base": a new file


@pytest.fixture(scope="session")
def repo(tmp_path_factory):
    """A git repository: tag "base" has the old a.c and m.lua, HEAD the new ones and new.c."""
    root = tmp_path_factory.mktemp("diffrepo").resolve()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(git + ["init", "-q"], check=True)
    (root / "a.c").write_text(A_OLD)
    (root / "m.lua").write_text(M_OLD)
    (root / "olddir").mkdir()
    (root / "olddir" / "x.txt").write_text("x\n")
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "base"], check=True)
    subprocess.run(git + ["tag", "base"], check=True)
    (root / "a.c").write_text(A_NEW)
    (root / "m.lua").write_text(M_NEW)
    (root / "new.c").write_text(NEW_C)
    subprocess.run(git + ["add", "-A", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "new"], check=True)
    sha = subprocess.run(git + ["rev-parse", "base"], check=True, capture_output=True, text=True).stdout.strip()
    return SimpleNamespace(root=root, base=sha)


@pytest.fixture()
def dcli(sandbox, nvim_proc, repo):
    """The real CLI against the private instance, run in the diff repository (its workspace)."""

    def run(*args: str, stdin: str | None = None):
        cmd = [sys.executable, "-m", "nvtour.cli", "--socket", nvim_proc.socket, *args]
        return subprocess.run(cmd, cwd=repo.root, env=clean_env(sandbox.runtime), input=stdin, capture_output=True,
                              text=True, timeout=60, check=False)

    return run


def status(dcli):
    return json.loads(ok(dcli("--json", "status")))


def fail(r, code, text):
    assert r.returncode == code and text in r.stderr, (r.returncode, r.stdout, r.stderr)


def warnings(r):
    return [line for line in r.stderr.splitlines() if line.startswith("warning: ")]


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

def L(names):
    """Lines "line a", "line b", ...: a changed letter keeps the line similar (it pairs)."""
    return [f"line {c}" for c in names]


OLD = L("abcdefg")


@pytest.fixture()
def lua(cli, nv):
    ok(cli("start", "Engine"))  # loads the runtime

    def call(name, *args):
        return nv.exec_lua(f"return _G.nvtour.{name}(...)", *args)

    return call


def brief(r):
    """o1, o2, the items as (kind, new, old, pairs), the cut hunks and the stats of a dv.range."""
    items = [(i["kind"], i["new"], i["old"], [[p["a"], p["b"]] for p in i["pairs"]]) for i in r["items"]]
    return r["o1"], r["o2"], items, r["cut"], r["stats"]


def stats(added=0, deleted=0, changed=0):
    return {"added": added, "deleted": deleted, "changed": changed}


def test_a_change_and_a_deletion_inside_the_range(lua):
    new = L("abXdefg")
    assert brief(lua("_dv_range", OLD, new, 2, 4)) == (
        2, 4, [("change", [3, 3], [3, 3], [[3, 3]])], [], stats(changed=1))
    # the pair keeps its word spans
    assert lua("_dv_range", OLD, new, 2, 4)["items"][0]["pairs"] == [{"a": 3, "b": 3, "words": {"a": [[5, 6]], "b": [[5, 6]]}}]
    # c deleted between b (2) and d (3): vim.diff gives { 3, 1, 2, 0 }, sb = 2 is the line before it
    new = L("abdefg")
    assert brief(lua("_dv_range", OLD, new, 2, 3)) == (
        2, 4, [("delete", [3, 2], [3, 3], [])], [], stats(deleted=1))
    # several hunks: b deleted after new line 1 (in the range: 1 <= 1 < 6), c -> B, f -> F
    new = L("aBdeFg")
    r = lua("_dv_range", OLD, new, 1, 6)
    assert r["o1"] == 1 and r["o2"] == 7 and r["stats"] == stats(deleted=1, changed=2)
    assert brief(r)[2] == [
        ("delete", [2, 1], [2, 2], []), ("change", [2, 2], [3, 3], [[3, 2]]), ("change", [5, 5], [6, 6], [[6, 5]])]
    assert r["blocks"] == [{"a": 2, "b": 1, "pairs": 1}, {"a": 1, "b": 1, "pairs": 1}]  # b and c: one block


def test_deletions_at_the_edges_are_not_in_the_step(lua):
    new = L("abdefg")  # c deleted after new line 2
    assert brief(lua("_dv_range", OLD, new, 3, 4)) == (4, 5, [], [], stats())  # directly above l1
    assert brief(lua("_dv_range", OLD, new, 1, 2)) == (1, 2, [], [], stats())  # directly below l2
    new = OLD[2:]  # a and b deleted at the top: sb = 0
    assert brief(lua("_dv_range", OLD, new, 1, 2)) == (3, 4, [], [], stats())
    new = OLD[:5]  # f and g deleted at the end: sb = 5
    assert brief(lua("_dv_range", OLD, new, 4, 5)) == (4, 5, [], [], stats())
    assert brief(lua("_dv_range", OLD, new, 5, 5)) == (5, 5, [], [], stats())


def test_a_cut_hunk_shows_all_its_old_lines(lua):
    new = L("aXYZefg")  # b-d -> X-Z, paired one to one
    o1, o2, items, cut, st = brief(lua("_dv_range", OLD, new, 3, 6))
    # the old line of the pair out of the range (2) is shown too: it counts as deleted
    assert (o1, o2, cut, st) == (2, 6, [[2, 4]], stats(deleted=1, changed=2))
    assert items == [("change", [2, 4], [2, 4], [[2, 2], [3, 3], [4, 4]])]
    assert brief(lua("_dv_range", OLD, new, 1, 3))[3] == [[2, 4]]  # cut at the end
    assert brief(lua("_dv_range", OLD, new, 3, 3))[:2] == (2, 4)  # a range inside the hunk
    assert brief(lua("_dv_range", OLD, new, 2, 4))[3] == []  # the whole hunk: not cut


def test_only_additions_a_new_file_and_no_change(lua):
    new = L("abc") + ["N1", "N2"] + L("defg")
    # { 3, 0, 4, 2 }: sa = 3 is the old line before the addition; the range has no old lines (o2 = o1 - 1)
    assert brief(lua("_dv_range", OLD, new, 4, 5)) == (4, 3, [("add", [4, 5], [4, 3], [])], [], stats(added=2))
    assert brief(lua("_dv_range", OLD, new, 3, 6))[:2] == (3, 4)
    assert lua("_dv_auto", {**lua("_dv_range", OLD, new, 3, 6), "missing": False}) == "inline"
    assert brief(lua("_dv_range", [], ["x", "y"], 1, 2)) == (1, 0, [("add", [1, 2], [1, 0], [])], [], stats(added=2))
    assert brief(lua("_dv_range", OLD, OLD, 2, 4)) == (2, 4, [], [], stats())


def test_map_in_both_directions(lua):
    new = L("xabdeFg")  # x added at the top, c deleted, f changed
    assert [lua("_dv_map", OLD, new, n) for n in range(1, 8)] == [1, 1, 2, 4, 5, 6, 7]
    assert [lua("_dv_map", OLD, new, n, True) for n in range(1, 8)] == [2, 3, 4, 4, 5, 6, 7]
    # a deletion at the top (sb = 0) and an addition at the end (sa = 7)
    assert lua("_dv_map", OLD, OLD[1:], 1) == 2 and lua("_dv_map", OLD, OLD[1:], 1, True) == 1
    assert lua("_dv_map", OLD, [*OLD, "h"], 8) == 8 and lua("_dv_map", OLD, [*OLD, "h"], 7, True) == 7


def test_only_similar_lines_are_pairs(lua):
    # linematch puts these lines side by side ({ 2, 5, 2, 5 } and { 6, 0, 7, 1 }), but no two are alike:
    # a rewrite, not five changed lines
    old = ["ctx", "int a = compute(x);", "if (a > 0) return a;", "log(a);", "free(p);", "return 0;", "ctx2"]
    new = ["ctx", "for (auto & part : parts)", "    total += part.size();", "std::sort(v.begin(), v.end());",
           'throw Exception("x");', "while (true) {}", "}", "ctx2"]
    r = lua("_dv_range", old, new, 2, 7)
    assert brief(r) == (2, 6, [("change", [2, 6], [2, 6], []), ("add", [7, 7], [7, 6], [])], [],
                        stats(added=6, deleted=5))
    assert r["blocks"] == [{"a": 5, "b": 6, "pairs": 0}]
    assert lua("_dv_auto", {**r, "missing": False}) == "split"  # 5 and 6 lines, none paired
    # a renamed variable on 5 lines: all 5 are pairs, each with its words
    old = ["ctx", *(f"    int count{i} = compute(count, {i});" for i in range(5)), "ctx2"]
    new = ["ctx", *(f"    int total{i} = compute(total, {i});" for i in range(5)), "ctx2"]
    r = lua("_dv_range", old, new, 2, 6)
    assert r["stats"] == stats(changed=5) and r["blocks"] == [{"a": 5, "b": 5, "pairs": 5}]
    assert [(p["a"], p["b"], p["words"]["a"]) for p in r["items"][0]["pairs"]] == [
        (n, n, [[8, 14], [25, 30]]) for n in range(2, 7)]
    assert lua("_dv_auto", {**r, "missing": False}) == "inline"
    # one similar pair among unlike ones: only it is a pair; the others are deleted and added
    old = ["ctx", "int count = 0;", "alpha();", "ctx2"]
    new = ["ctx", "int total = 0;", "completely(different, stuff);", "ctx2"]
    r = lua("_dv_range", old, new, 2, 3)
    assert brief(r)[2] == [("change", [2, 3], [2, 3], [[2, 2]])] and r["stats"] == stats(added=1, deleted=1, changed=1)


def test_word_spans(lua):
    # a rename: the word on both sides
    assert lua("_dv_words", "static int count = 0;", "static int total = 0;") == {"a": [[11, 16]], "b": [[11, 16]]}
    # an operator: one character added
    assert lua("_dv_words", "a < b", "a <= b") == {"a": [], "b": [[3, 4]]}
    # more of the condition
    assert lua("_dv_words", "    if (expired)", "    if (expired && total > 3)") == {"a": [], "b": [[15, 28]]}
    # a UTF-8 character is one token: the span is its 3 bytes
    assert lua("_dv_words", "a -> b", "a ⇒ b") == {"a": [[2, 4]], "b": [[2, 5]]}
    # é splits the word into three tokens; the span is the word on both sides
    assert lua("_dv_words", '  return "hello " .. name', '  return "héllo " .. name') == {"a": [[10, 15]], "b": [[10, 16]]}
    assert lua("_dv_words", '"hello"', '"héllo"') is None  # 11 of 15 non-blank bytes
    # above 60 % of the non-blank bytes: no spans
    assert lua("_dv_words", "foo(bar)", "completely different text") is None
    assert lua("_dv_words", "ab cd", "ab ce") is not None  # 4 of 8 bytes: spans
    assert lua("_dv_words", "ab", "ac") is None  # 4 of 4 bytes ("ab" and "ac" are one token each)


def info(old=0, new_rows=0, rows=10, added=0, blocks=(), missing=False, changed=0):
    return {"stats": {"added": added, "deleted": old, "changed": changed}, "rows": rows, "new_rows": new_rows,
            "blocks": list(blocks) or [{"a": old + changed, "b": new_rows, "pairs": changed}], "missing": missing}


@pytest.mark.parametrize("case, view", [
    (info(added=5, new_rows=5), "inline"),  # only additions
    (info(changed=1, new_rows=1), "inline"),  # a small change
    (info(changed=8, new_rows=8, rows=10), "split"),  # 8 old lines, 16 of 18 rows changed
    (info(changed=7, new_rows=7, rows=10), "inline"),  # 7 old lines: below 8
    (info(old=8, rows=4), "split"),  # a deleted block: 8 of 12 rows (exactly 60 % is enough... above)
    (info(changed=8, new_rows=4, rows=12), "split"),  # 12 of 20 rows: exactly 60 %
    (info(changed=8, new_rows=3, rows=12), "inline"),  # 11 of 20 rows
    (info(old=5, new_rows=5, rows=40, blocks=[{"a": 5, "b": 5, "pairs": 2}]), "split"),  # 4 of 10 paired
    (info(old=5, new_rows=5, rows=40, blocks=[{"a": 5, "b": 5, "pairs": 3}]), "inline"),  # 6 of 10 paired
    (info(old=4, new_rows=5, rows=40, blocks=[{"a": 4, "b": 5, "pairs": 0}]), "inline"),  # 4 lines on one side
    (info(changed=20, new_rows=20, rows=20, missing=True), "inline"),  # a new file: inline only
])
def test_the_auto_view(lua, case, view):
    assert lua("_dv_auto", case) == view


def test_the_auto_view_of_real_hunks(lua):
    ctx = [f"ctx {i}" for i in range(30)]
    old = ctx[:5] + [f"old {i}" for i in range(10)] + ctx[5:]
    new = ctx[:5] + [f"new {i} {i * 7}" for i in range(10)] + ctx[5:]
    assert lua("_dv_auto", {**lua("_dv_range", old, new, 5, 16), "missing": False}) == "split"  # a rewrite
    # 10 unlike lines on both sides are a rewrite also in much context (no pairs)
    assert lua("_dv_auto", {**lua("_dv_range", old, new, 1, 40), "missing": False}) == "split"
    # 8 similar changed lines: split alone, inline in much context
    old = ctx[:5] + [f"int v{i} = {i};" for i in range(8)] + ctx[5:]
    new = ctx[:5] + [f"int v{i} = {i + 1};" for i in range(8)] + ctx[5:]
    assert lua("_dv_range", old, new, 6, 13)["stats"] == stats(changed=8)
    assert lua("_dv_auto", {**lua("_dv_range", old, new, 6, 13), "missing": False}) == "split"
    assert lua("_dv_auto", {**lua("_dv_range", old, new, 1, 38), "missing": False}) == "inline"
    assert lua("_dv_auto", {**lua("_dv_range", OLD, L("aBcdefg"), 1, 7), "missing": False}) == "inline"


# ---------------------------------------------------------------------------
# git and the Python side
# ---------------------------------------------------------------------------


def test_blob_at_missing_ok(repo):
    blob = gitutil.blob_at(str(repo.root / "new.c"), "base", missing_ok=True)
    assert (blob.rel, blob.sha, blob.text, blob.missing) == ("new.c", repo.base, "", True)
    with pytest.raises(NvtourError, match="not a file at base"):
        gitutil.blob_at(str(repo.root / "new.c"), "base")
    with pytest.raises(NvtourError, match="not a file at base"):
        gitutil.blob_at(str(repo.root / "olddir"), "base", missing_ok=True)  # a directory is not missing
    with pytest.raises(NvtourError, match="unknown git ref"):
        gitutil.blob_at(str(repo.root / "a.c"), "no-such-ref", missing_ok=True)
    assert gitutil.blob_at(str(repo.root / "a.c"), "base", missing_ok=True).text == A_OLD


def test_location_with_a_diff(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    loc = nvtour_cli.location("a.c:5-11", None, diff="base")
    assert {k: loc[k] for k in ("file", "l1", "l2", "diff_ref", "diff_sha", "diff_rel")} == {
        "file": str(repo.root / "a.c"), "l1": 5, "l2": 11, "diff_ref": "base", "diff_sha": repo.base, "diff_rel": "a.c"}
    assert loc["diff_lines"] == A_OLD.splitlines() and "diff_missing" not in loc
    assert "sha" not in loc and "lines" not in loc  # the buffer of the step stays the working tree
    loc = nvtour_cli.location("new.c:1-2", None, diff="base")
    assert loc["diff_missing"] is True and loc["diff_lines"] == []
    with pytest.raises(NvtourError, match="--diff and --diagram cannot be used together") as e:
        nvtour_cli.location("1-2", None, "d", diff="base")
    assert e.value.code == 2
    # a missing blob in the cache is not a blob for a step at that ref
    blobs: dict = {}
    nvtour_cli.location("new.c:1", None, blobs=blobs, diff="base")
    with pytest.raises(NvtourError, match="not a file at base"):
        nvtour_cli.location("new.c:1", "base", blobs=blobs)


def test_a_base_blob_is_read_and_sent_once(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    calls = []
    real = nvtour_cli.gitutil.blob_at
    monkeypatch.setattr(nvtour_cli.gitutil, "blob_at", lambda *a: calls.append(a[:2]) or real(*a))
    args = nvtour_cli.build_parser().parse_args(["apply", "-"])
    monkeypatch.setattr(nvtour_cli, "read_tour", lambda path: '''
[[step]]
at = "a.c:3"
ref = "base"
[[step]]
at = "a.c:5-11"
diff = "base"
[[step]]
at = "a.c:12-13"
diff = "base"
diff_view = "split"
[[step]]
at = "a.c:1-3"
diff = "HEAD"
[[step]]
at = "new.c:1-2"
diff = "base"
''')
    req = nvtour_cli.apply_request(args, {"workspace": str(repo.root)})
    # one read for the ref and the diffs on the same blob
    assert [(os.path.basename(p), ref) for p, ref in calls] == [("a.c", "base"), ("a.c", "HEAD"), ("new.c", "base")]
    steps = req["steps"]
    assert "lines" in steps[0] and "diff_lines" not in steps[1] and "diff_lines" not in steps[2]  # same blob
    assert steps[3]["diff_lines"] == A_NEW.splitlines() and steps[4]["diff_missing"] is True
    assert steps[2]["diff_view"] == "split" and "sha" not in steps[1]
    assert all(v is not None for s in steps for v in s.values())  # nested nils do not survive msgpack


def test_the_schema_of_diff_keys(dcli, nv):
    step = '[[step]]\nat = "a.c:3"\n'
    for text, message in [
        (step + 'diff = "base"\ndiagram = "d"\n', 'step[1]: "diff" and "diagram" cannot be used together'),
        (step + 'diff = "base"\nsuggest = "x"\n', 'step[1]: "diff" and "suggest" cannot be used together'),
        (step + 'diff_view = "split"\n', 'step[1]: "diff_view" needs "diff" or "suggest"'),
        (step + 'diff = "base"\ndiff_view = "side"\n', 'step[1]: "diff_view" must be one of: inline, split, flip'),
        (step + 'diff = ""\n', 'step[1]: "diff" must not be empty'),
        (step + 'parts = ["old:3"]\n', 'step[1]: a part old:... is in the old lines of a diff step: it needs "diff"'),
        (step + 'dif = "base"\n', 'step[1]: unknown key "dif" (did you mean "diff"?)'),
    ]:
        r = dcli("apply", "-", stdin=text)
        assert r.returncode == 2 and message in r.stderr, (text, r.stderr)
    ok(dcli("apply", "--check", "-", stdin=step + 'suggest = "x"\ndiff_view = "split"\n'))  # a suggestion may have a view


def test_the_cli_options_of_diff_steps(dcli, nv, repo):
    ok(dcli("start", "Options"))
    for args, message in [
        (["--diff", "base", "--suggest", "x"], "step: --diff and --suggest cannot be used together"),
        (["--diff-view", "split"], "step: --diff-view needs --diff or --suggest"),
        (["--diff", ""], "step: --diff needs a git ref"),
        (["--diff-view", "side", "--diff", "base"], "invalid choice: 'side'"),
        (["--part", "old:3"], "step: a part old:... is in the old lines of a diff step: it needs --diff"),
    ]:
        fail(dcli("step", "a.c:3", *args), 2, message)
    fail(dcli("step", "1-2", "--diagram", "d", "--diff", "base"), 2, "--diff and --diagram cannot be used together")
    fail(dcli("step", "a.c:3", "--diff", "no-such-ref"), 6, "unknown git ref: no-such-ref")
    fail(dcli("step", "a.c:3", "--ref", "base", "--diff", "base"), 6, "the step is at base itself")
    fail(dcli("step", "a.c:3", "--ref", "base", "--diff", repo.base), 6, f"the step is at {repo.base} itself")
    assert status(dcli)["total"] == 0


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def test_a_diff_step(dcli, nv, repo):
    ok(dcli("start", "Diff"))
    r = dcli("step", "a.c:5-11", "--diff", "base", "--label", "check")
    assert ok(r).splitlines() == ["step 1/1: a.c:5-11 [info] check  Δ base +0 −0 ~2", "  5| int check(int expired)"]
    assert warnings(r) == []
    assert nv.current.buffer.name == str(repo.root / "a.c")  # the buffer is the working tree
    assert not any(b.name.startswith("nvtour://base") for b in nv.buffers)  # no buffer for the base
    key = f"{repo.base}:{repo.root / 'a.c'}"
    assert nv.exec_lua("return #_G.nvtour.state.refs[...].lines", key) == 22
    s = status(dcli)["steps"][0]
    assert "sha" not in s and "ref" not in s
    assert s["diff"] == {"ref": "base", "sha": repo.base, "missing": False, "o1": 5, "o2": 11, "added": 0,
                         "deleted": 0, "changed": 2, "view": "inline", "view_from": "auto"}
    assert f"       Δ diff @base ({repo.base[:12]}): +0 −0 ~2, view inline (auto)" in ok(dcli("status")).splitlines()
    res = json.loads(ok(dcli("--json", "goto", "1")))
    assert res["diff"] == s["diff"]


def test_the_deleted_block_and_the_change_at_the_end(dcli, nv, repo):
    ok(dcli("start", "Diff"))
    assert warnings(dcli("step", "a.c:12-13", "--diff", "base")) == []
    ok(dcli("step", "a.c:13-17", "--diff", "base"))
    d1, d2 = (s["diff"] for s in status(dcli)["steps"])
    assert (d1["o1"], d1["o2"], d1["deleted"], d1["view"]) == (12, 19, 6, "inline")
    assert (d2["o1"], d2["o2"], d2["added"], d2["changed"]) == (19, 22, 1, 1)


def test_a_cut_hunk_and_no_change_are_warnings(dcli, nv):
    ok(dcli("start", "Warnings"))
    r = dcli("step", "m.lua:8-11", "--diff", "base")
    assert warnings(r) == ["warning: step 1: the range cuts the change at lines 5-8; use m.lua:5-11"]
    r = dcli("step", "a.c:1-2", "--diff", "base")
    assert r.returncode == 0 and warnings(r) == ["warning: step 2: no change against base in 1-2"]
    r = dcli("edit", "2", "a.c:4")
    assert warnings(r) == ["warning: step 2: no change against base in 4"]  # the new location keeps the diff
    r = dcli("--json", "step", "m.lua:6-10", "--diff", "base")
    assert json.loads(r.stdout)["warnings"] == ["step 3: the range cuts the change at lines 5-8; use m.lua:5-10"]


def test_a_new_file(dcli, nv, repo):
    ok(dcli("start", "New file"))
    out = ok(dcli("step", "new.c:1-4", "--diff", "base", "--diff-view", "split"))
    assert out.splitlines()[0] == "step 1/1: new.c:1-4 [info]  Δ base +4 −0 ~0 (new file)"
    d = status(dcli)["steps"][0]["diff"]
    assert d == {"ref": "base", "sha": repo.base, "missing": True, "o1": 1, "o2": 0, "added": 4, "deleted": 0,
                 "changed": 0, "view": "inline", "view_from": "new file"}  # split is not there for a new file
    assert f"       Δ diff @base ({repo.base[:12]}, new file): +4 −0 ~0, view inline (new file)" in ok(dcli("status"))
    ok(dcli("edit", "1", "--diff-view", ""))  # no view asked: auto gives inline anyway
    assert status(dcli)["steps"][0]["diff"]["view_from"] == "auto"
    nv.command("let g:nvtour_diff_view = 'flip'")
    try:
        assert status(dcli)["steps"][0]["diff"]["view_from"] == "new file"
    finally:
        nv.command("unlet! g:nvtour_diff_view")


def test_a_step_at_a_ref_with_a_diff(dcli, nv, repo):
    ok(dcli("start", "Ref"))
    ok(dcli("step", "a.c:3", "--ref", "base", "--label", "old"))
    ok(dcli("step", "a.c:5-11", "--ref", "HEAD", "--diff", "base"))
    assert nv.current.buffer.name == "nvtour://base/a.c"  # the first step jumped
    steps = status(dcli)["steps"]
    assert steps[1]["ref"] == "HEAD" and steps[1]["diff"]["changed"] == 2
    ok(dcli("goto", "2"))
    assert nv.current.buffer.name == "nvtour://HEAD/a.c"  # the step is on its ref, not on the base
    # the base and the step at "base" share the lines (and the buffer)
    assert nv.exec_lua("return vim.tbl_count(_G.nvtour.state.refs)") == 2


def test_the_view_and_where_it_comes_from(dcli, nv):
    ok(dcli("start", "Views"))
    ok(dcli("step", "a.c:5-11", "--diff", "base"))
    ok(dcli("step", "a.c:5-11", "--diff", "base", "--diff-view", "flip"))
    ok(dcli("step", "a.c:3", "--suggest", "static long total = 0;", "--diff-view", "split"))

    def views():
        return [(s.get("diff") or {}).get("view_from") and (s["diff"]["view"], s["diff"]["view_from"])
                for s in status(dcli)["steps"]]

    assert views() == [("inline", "auto"), ("flip", "step"), None]
    assert status(dcli)["steps"][2]["diff_view"] == "split"
    nv.command("let g:nvtour_diff_view = 'split'")
    try:
        assert views() == [("split", "option"), ("flip", "step"), None]
        nv.command("let g:nvtour_diff_view = 'auto'")
        assert views()[0] == ("inline", "auto")
        nv.exec_lua("local S = _G.nvtour.state; S.dv_override[S.tour.steps[2]] = 'inline'")
        assert views()[1] == ("inline", "key")
        ok(dcli("remove", "1"))  # the choice of the reader stays with its step
        assert views()[0] == ("inline", "key")
    finally:
        nv.command("unlet! g:nvtour_diff_view")
    assert "view inline (key)" in ok(dcli("status"))


def test_edit_adds_changes_and_removes_the_diff(dcli, nv, repo):
    ok(dcli("start", "Edit"))
    ok(dcli("step", "a.c:5-11", "--label", "plain"))
    fail(dcli("edit", "1", "--diff-view", "split"), 2, "--diff-view needs --diff or --suggest")
    out = ok(dcli("edit", "1", "--diff", "base"))  # no location: the base of the file of the step
    assert out.splitlines()[0] == "step 1/1: a.c:5-11 [info] plain  Δ base +0 −0 ~2"
    ok(dcli("edit", "1", "--diff-view", "split"))
    assert status(dcli)["steps"][0]["diff"]["view_from"] == "step"
    fail(dcli("edit", "1", "--suggest", "x"), 2, "a step cannot have both a diff and suggested code")
    fail(dcli("edit", "1", "--diff", "base", "--suggest", "x"), 2, "edit: --diff and --suggest cannot be used together")
    fail(dcli("edit", "1", "--ref", "base", "a.c:3"), 6, "the step is at base itself")
    # a new location in another file keeps the diff, with the base of the new file at the same commit
    ok(dcli("edit", "1", "m.lua:3-5"))
    d = status(dcli)["steps"][0]["diff"]
    assert (d["ref"], d["sha"], d["changed"], d["view_from"]) == ("base", repo.base, 1, "step")
    out = ok(dcli("edit", "1", "--diff", "HEAD"))
    assert "Δ HEAD +0 −0 ~0" in out
    ok(dcli("edit", "1", "--diff-view", ""))
    assert "diff_view" not in status(dcli)["steps"][0]
    out = ok(dcli("edit", "1", "--diff", ""))
    assert "Δ" not in out and "diff" not in status(dcli)["steps"][0]
    ok(dcli("edit", "1", "--suggest", "x", "--diff-view", "flip"))  # a suggestion can have a view
    fail(dcli("edit", "5", "--diff", "base"), 6, "no such step 5")
    ok(dcli("diagram", "d", "-", "--format", "text", stdin="one\ntwo\n"))
    ok(dcli("step", "1-2", "--diagram", "d"))
    fail(dcli("edit", "2", "--diff", "base"), 2, "edit: --diff: step 2 is on a diagram")


def test_old_parts(dcli, nv):
    ok(dcli("start", "Parts"))
    note = "The [helper](a) went away; [main](b) stays, [its body](c)."
    ok(dcli("step", "a.c:12-13", "--diff", "base", "--note", note, "--part", "old:/old_helper/",
            "--part-text", "old_helper", "--part", "13", "--part", "old:15-17"))
    s = status(dcli)["steps"][0]
    assert s["parts"] == ["a: old:/old_helper/ (old lines 14-14) `old_helper`", "b: 13 (lines 13-13)",
                          "c: old:15-17 (old lines 15-17)"]
    # the old lines of the step are 12-19
    fail(dcli("step", "a.c:12-13", "--diff", "base", "--part", "old:3"), 6,
         "part a (old:3): lines 3-3 are not in the old lines of the step (lines 12-19)")
    fail(dcli("step", "a.c:12-13", "--diff", "base", "--part", "old:/nowhere/"), 6,
         "part a (old:/nowhere/): text 'nowhere' not found in the old lines of the step (lines 12-19)")
    fail(dcli("step", "a.c:12-13", "--diff", "base", "--part", "old:/puts/", "--part-text", "printf"), 6,
         'part a (old:/puts/): text "printf" is not in its lines 16-16')
    # a new range keeps the parts: they are checked again against its old lines
    ok(dcli("edit", "1", "a.c:11-14"))
    fail(dcli("edit", "1", "--diff", ""), 2, "part a (old:/old_helper/): an old: part needs a diff step")
    # in a tour file
    tour = ('[[step]]\nat = "a.c:12-13"\ndiff = "base"\nnote = "[x](a) [y](b)"\n'
            'parts = ["13", { at = "old:/puts/", text = "puts" }]\n')
    ok(dcli("apply", "-", stdin=tour))
    assert status(dcli)["steps"][0]["parts"] == ["a: 13 (lines 13-13)", "b: old:/puts/ (old lines 16-16) `puts`"]


def test_expect_on_either_side(dcli, nv):
    ok(dcli("start", "Expect"))
    ok(dcli("step", "a.c:12-13", "--diff", "base", "--expect", "old_helper", "--expect", "main"))
    r = dcli("step", "a.c:12-13", "--diff", "base", "--expect", "nowhere")
    fail(r, 6, '--expect "nowhere" not found in a.c:12-13 nor in the old lines 12-19 @base; line 12 is ""')
    fail(dcli("step", "new.c:1-2", "--diff", "base", "--expect", "nope"), 6, "(the step has no old lines @base)")
    ok(dcli("step", "a.c:12-13", "--expect", "main"))
    fail(dcli("step", "a.c:12-13", "--expect", "old_helper"), 6, "not found in a.c:12-13; line 12")  # no diff
    fail(dcli("edit", "1", "--expect", "count"), 6, "nor in the old lines 12-19 @base")
    ok(dcli("edit", "1", "a.c:3", "--expect", "count"))  # the old line 3 has it


def test_apply_with_diff_steps(dcli, nv, repo):
    tour = '''
title = "Diff tour"
[[step]]
at = "a.c:3"
ref = "base"
label = "before"
[[step]]
at = "a.c:5-11"
diff = "base"
diff_view = "split"
expect = ["count += 1", "total += 1"]
[[step]]
at = "m.lua:8-11"
diff = "base"
[[step]]
at = "new.c:1-2"
diff = "base"
'''
    r = dcli("apply", "--check", "-", stdin=tour)
    lines = ok(r).splitlines()
    assert lines[2] == "ok step 2/4: a.c:5-11 [info]  Δ base +0 −0 ~2  old 5-11"
    assert lines[4] == "ok step 3/4: m.lua:8-11 [info]  Δ base +1 −0 ~0  old 5-7"
    assert lines[6] == "ok step 4/4: new.c:1-2 [info]  Δ base +2 −0 ~0 (new file)  old none"
    assert warnings(r) == ["warning: step 3: the range cuts the change at lines 5-8; use m.lua:5-11",
                           "warning: step 4: the range cuts the change at lines 1-4; use new.c:1-4"]
    assert status(dcli)["total"] == 0  # --check changes nothing
    r = dcli("apply", "-", stdin=tour)
    assert len(warnings(r)) == 2
    assert ok(r).splitlines()[2] == "step 2/4: a.c:5-11 [info]  Δ base +0 −0 ~2"
    steps = status(dcli)["steps"]
    assert steps[1]["diff"]["view"] == "split" and steps[1]["diff"]["view_from"] == "step"
    assert steps[1]["diff"]["sha"] == repo.base and steps[2]["diff"]["added"] == 1
    # the base lines came with step 1 (the step at "base") only, and step 2 has them
    assert steps[1]["diff"]["o2"] == 11
    r = dcli("apply", "-", stdin='[[step]]\nat = "a.c:3"\nref = "base"\ndiff = "base"\n')
    fail(r, 6, "step[1]: the step is at base itself")


def test_the_diff_follows_edits(dcli, nv, repo):
    ok(dcli("start", "Edits"))
    ok(dcli("step", "a.c:5-11", "--diff", "base"))
    buf = find_buf(nv, "/a.c")
    tick = nv.exec_lua("return _G.nvtour.state.tour.steps[1].dv_tick")
    assert tick == nv.api.buf_get_changedtick(buf.handle)
    # an edit inside the range that does not move it: one more changed line
    nv.api.buf_set_lines(buf.handle, 7, 8, False, ["        return -2;"])
    assert status(dcli)["steps"][0]["diff"]["changed"] == 3
    # a line above the range moves it; the old lines stay the same
    nv.api.buf_set_lines(buf.handle, 0, 0, False, ["// new first line"])
    d = status(dcli)["steps"][0]
    assert (d["l1"], d["l2"], d["diff"]["o1"], d["diff"]["o2"], d["diff"]["changed"]) == (6, 12, 5, 11, 3)
    # the sync after the edit draws the step again with the new diff
    time.sleep(0.45)
    assert nv.exec_lua("return _G.nvtour.state.tour.steps[1].dv_tick") == nv.api.buf_get_changedtick(buf.handle)
    # the file as it was: the diff as it was
    nv.api.buf_set_lines(buf.handle, 0, 1, False, [])
    nv.api.buf_set_lines(buf.handle, 7, 8, False, ["        return -1;"])
    d = status(dcli)["steps"][0]
    assert (d["l1"], d["diff"]["changed"]) == (5, 2)
    # a reload (:e!) after an edit: the diff of the file on disk
    nv.api.buf_set_lines(buf.handle, 9, 10, False, ["    return 1;"])
    assert status(dcli)["steps"][0]["diff"]["changed"] == 3
    nv.command(f"buffer {buf.handle}")
    nv.command("silent edit!")
    d = status(dcli)["steps"][0]
    assert (d["l1"], d["l2"], d.get("lost"), d["diff"]["changed"]) == (5, 11, None, 2)


def test_a_step_at_a_ref_after_a_diff_on_the_same_blob(dcli, nv):
    # the lines of the blob go with the diff step (the first on it); the step at the ref takes them from it
    tour = '[[step]]\nat = "a.c:5-11"\ndiff = "base"\n[[step]]\nat = "a.c:13-14"\nref = "base"\nexpect = "old_helper"\n'
    out = ok(dcli("apply", "-", stdin=tour)).splitlines()
    assert out[0] == "step 1/2: a.c:5-11 [info]  Δ base +0 −0 ~2"
    assert out[2:4] == ["step 2/2: a.c:13-14 @base [info]", "  13| /* old helper */"]
    assert len(nv.api.buf_get_lines(find_buf(nv, "nvtour://base/a.c").handle, 0, -1, False)) == 22


def test_the_rpc_calls_of_a_command_share_one_budget(repo, monkeypatch, capsys):
    assert nvtour_cli.budget_left(5.0, None) == 5.0  # no call yet: all of it
    assert nvtour_cli.budget_left(5.0, 100.0, now=101.5) == 3.5
    assert nvtour_cli.budget_left(5.0, 100.0, now=104.99) == nvtour_cli.RPC_MIN_TIMEOUT  # used up: a timeout, not a crash
    assert nvtour_cli.budget_left(5.0, 100.0, now=120.0) == nvtour_cli.RPC_MIN_TIMEOUT
    # edit FILE:... asks nvim about its step first; the edit itself gets only what is left
    monkeypatch.chdir(repo.root)
    calls = []

    def fake_rpc(sock, timeout, cmd, payload):
        calls.append((cmd, timeout))
        if cmd == "step_base":
            time.sleep(0.3)
            return {"ok": True, "step": {"file": str(repo.root / "a.c")}}
        return {"ok": True, "message": "edited"}

    monkeypatch.setattr(nvtour_cli, "rpc", fake_rpc)
    monkeypatch.setattr(nvtour_cli, "pick_socket", lambda *a, **k: ("/nonexistent.sock", "test"))
    args = nvtour_cli.build_parser().parse_args(["--timeout", "2", "edit", "1", "a.c:3"])
    assert nvtour_cli.run_remote(args, str(repo.root), {}) == 0
    (c1, t1), (c2, t2) = calls
    assert (c1, t1, c2) == ("step_base", 2.0, "edit") and 1.0 < t2 <= 1.7, calls
    calls.clear()
    args = nvtour_cli.build_parser().parse_args(["--timeout", "2", "edit", "1", "--label", "x"])
    nvtour_cli.run_remote(args, str(repo.root), {})
    assert calls == [("edit", 2.0)]  # no question first: the whole budget
    assert capsys.readouterr().out == "edited\nedited\n"
