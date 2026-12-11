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
from test_integration import content, find_buf, ns_marks, ok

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
# v.c, for the drawing: old lines 5-7 change (3 pairs, a renamed variable each); old lines 11-15 are
# deleted between new lines 10 and 11; new lines 13-14 are added; old lines 23-27 are rewritten as new
# lines 20-25 (no pairs: dv.auto gives split).
V_OLD = """\
#include <stdio.h>

int sum(int a, int b)
{
    int s = a + b;
    int d = a - b;
    int p = a * b;
    return 0;
}

/* gone */
static void gone(void)
{
}

int keep(void)
{
    return 1;
}

int rewrite(int n)
{
    if (n > 0)
        return n;
    while (n < 10)
        n++;
    return -n;
}
"""
V_NEW = """\
#include <stdio.h>

int sum(int a, int b)
{
    int sum = a + b;
    int diff = a - b;
    int prod = a * b;
    return 0;
}

int keep(void)
{
    puts("keep");
    puts("more");
    return 1;
}

int rewrite(int n)
{
    for (int i = 0; i < n; i++)
        printf("%d\\n", i);
    switch (n) { case 1: break; }
    do { n--; } while (n);
    assert(n == 0);
    exit(n);
}
"""
# t.c: a changed line with a tab, and a long one
T_OLD = "int f(void)\n{\n\treturn 1;\n\tlog(" + "1, " * 40 + "0);\n}\n"
T_NEW = "int f(void)\n{\n\treturn 2;\n\tlog(" + "2, " * 40 + "0);\n}\n"


@pytest.fixture(scope="session")
def repo(tmp_path_factory):
    """A git repository: tag "base" has the old a.c and m.lua, HEAD the new ones and new.c."""
    root = tmp_path_factory.mktemp("diffrepo").resolve()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(git + ["init", "-q"], check=True)
    (root / "a.c").write_text(A_OLD)
    (root / "m.lua").write_text(M_OLD)
    (root / "v.c").write_text(V_OLD)
    (root / "t.c").write_text(T_OLD)
    (root / "olddir").mkdir()
    (root / "olddir" / "x.txt").write_text("x\n")
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "base"], check=True)
    subprocess.run(git + ["tag", "base"], check=True)
    (root / "a.c").write_text(A_NEW)
    (root / "m.lua").write_text(M_NEW)
    (root / "v.c").write_text(V_NEW)
    (root / "t.c").write_text(T_NEW)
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


def test_a_deletion_in_a_run_of_hunks_is_in_the_step(lua):
    # b-d -> D: linematch gives a deletion of b, c after new line 1 and the pair d-D ({ 2, 2, 1, 0 },
    # { 4, 1, 2, 1 }), one run. A range that starts at D shows b and c too.
    new = L("aDefg")
    assert brief(lua("_dv_range", OLD, new, 2, 3)) == (
        2, 5, [("delete", [2, 1], [2, 3], []), ("change", [2, 2], [4, 4], [[4, 2]])], [], stats(deleted=2, changed=1))
    assert lua("_dv_range", OLD, new, 2, 3)["blocks"] == [{"a": 3, "b": 1, "pairs": 1}]
    # b-d -> bb: the pair b-bb, then c, d deleted after new line 2 ({ 2, 1, 2, 1 }, { 3, 2, 2, 0 }).
    # A range that ends at bb shows c and d too.
    new = ["line a", "line bb", *L("efg")]
    assert brief(lua("_dv_range", OLD, new, 1, 2)) == (
        1, 4, [("change", [2, 2], [2, 2], [[2, 2]]), ("delete", [3, 2], [3, 4], [])], [], stats(deleted=2, changed=1))
    # a range that does not touch the run has no hunk of it
    assert brief(lua("_dv_range", OLD, new, 3, 4)) == (5, 6, [], [], stats())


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
    # the pair of line 4 and the addition 5-8 are one run (one change): the range cuts both
    assert warnings(r) == ["warning: step 1: the range cuts the change at lines 4 and 5-8; use m.lua:4-11"]
    r = dcli("step", "a.c:1-2", "--diff", "base")
    assert r.returncode == 0 and warnings(r) == ["warning: step 2: no change against base in 1-2"]
    r = dcli("edit", "2", "a.c:4")
    assert warnings(r) == ["warning: step 2: no change against base in 4"]  # the new location keeps the diff
    r = dcli("--json", "step", "m.lua:6-10", "--diff", "base")
    assert json.loads(r.stdout)["warnings"] == ["step 3: the range cuts the change at lines 4 and 5-8; use m.lua:4-10"]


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
    ok(dcli("edit", "1", "--suggest", ""))  # the view goes with the suggestion that it removes
    assert "diff_view" not in status(dcli)["steps"][0]
    ok(dcli("edit", "1", "--diff", "base", "--diff-view", "split"))
    ok(dcli("edit", "1", "--diff", ""))  # the same for a diff
    assert "diff_view" not in status(dcli)["steps"][0]
    fail(dcli("edit", "1", "--diff", "", "--diff-view", "split"), 2, "--diff-view needs --diff or --suggest")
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
    assert lines[4] == "ok step 3/4: m.lua:8-11 [info]  Δ base +1 −1 ~0  old 4-7"  # the run of 4-8 is cut
    assert lines[6] == "ok step 4/4: new.c:1-2 [info]  Δ base +2 −0 ~0 (new file)  old none"
    assert warnings(r) == ["warning: step 3: the range cuts the change at lines 4 and 5-8; use m.lua:4-11",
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


# ---------------------------------------------------------------------------
# Drawing (v.c: a changed block of 3 pairs, a deletion, an addition, a rewrite)
# ---------------------------------------------------------------------------


@pytest.fixture()
def gutter(nv):
    """Line numbers and a sign column of 2 cells (the gutter of the old lines has both)."""
    nv.command("set number signcolumn=yes")
    yield
    nv.command("set nonumber signcolumn=auto statuscolumn=")
    nv.exec_lua("vim.g.nvtour_diff_bg = nil; vim.g.nvtour_note_style = nil")


@pytest.fixture()
def wide(nv):
    """The side view (the card needs room); the inline view and 80 columns again at the end."""
    nv.command("set columns=200")
    nv.command("let g:nvtour_view = 'side'")
    nv.exec_lua("if _G.nvtour then _G.nvtour.state.view = nil end")  # the runtime is not loaded before the first test
    yield
    nv.command("let g:nvtour_view = 'inline'")
    nv.exec_lua("_G.nvtour.state.view = nil; _G.nvtour.dispatch('clear', {})")
    nv.command("set columns=80")


def dmarks(nv, suffix="/v.c"):
    return [m[3] | {"row": m[1], "col": m[2]} for m in ns_marks(nv, "nvtour_steps", find_buf(nv, suffix).handle)]


def vtext(line):
    return "".join(c[0] for c in line)


def above(nv, suffix="/v.c"):
    """Row -> the virtual lines above it (one extmark per row)."""
    out = {}
    for d in dmarks(nv, suffix):
        if d.get("virt_lines_above"):
            assert d["row"] not in out
            out[d["row"]] = d["virt_lines"]
    return out


def old_rows(lines):
    """The virtual lines of old code (a "-" in the gutter), as text without the blanks at the end."""
    return [vtext(line).rstrip() for line in lines if ["-", "NvtourDiffSignDelete"] in line]


def signs(nv):
    """Row -> (sign, group) of the rows with a sign."""
    return {d["row"]: (d["sign_text"], d["sign_hl_group"]) for d in dmarks(nv) if d.get("sign_text")}


def tints(nv):
    """The rows with the tint of a new line: a highlight of the whole line, below the words."""
    out = []
    for d in dmarks(nv):
        assert d.get("line_hl_group") != "NvtourDiffAdd"  # it would hide the words
        if d.get("hl_group") == "NvtourDiffAdd":
            assert (d["col"], d["end_row"], d["end_col"], d["hl_eol"]) == (0, d["row"] + 1, 0, True)
            assert d["priority"] < 130  # below NvtourDiffAddText
            out.append(d["row"])
    return sorted(out)


def spans(nv, group):
    return sorted((d["row"], d["col"], d["end_col"]) for d in dmarks(nv) if d.get("hl_group") == group)


def width_of(nv, line):
    return sum(nv.call("strdisplaywidth", c[0]) for c in line)


SUM_OLD = ["-▎  5     int s = a + b;", "-▎  6     int d = a - b;", "-▎  7     int p = a * b;"]
CHANGE = {r: ("~▎", "NvtourDiffSignChange") for r in (4, 5, 6)}


def test_the_inline_view_of_a_change(dcli, nv, gutter):
    ok(dcli("start", "Inline"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))
    vl = above(nv)
    # the note above l1; the old lines of the block above its first new line
    assert sorted(vl) == [2, 4] and old_rows(vl[2]) == [] and old_rows(vl[4]) == SUM_OLD
    win = nv.call("getwininfo", nv.current.window.handle)[0]
    assert all(width_of(nv, line) == win["width"] for line in vl[4])  # the tint goes to the right edge
    line = vl[4][0]
    assert line[:5] == [["-", "NvtourDiffSignDelete"], ["▎", "NvtourSignInfo"], ["  ", "NvtourNoteBorder"],
                        ["5", "NvtourDiffOldNr"], [" ", "NvtourNoteBorder"]]
    code = line[5:-1]
    assert all(isinstance(g, list) and len(g) == 2 for _, g in code)  # a tint and a syntax group
    groups = {t: g for t, g in code}
    assert groups["s"][0] == "NvtourDiffDeleteText" and groups["int"][0] == "NvtourDiffDelete"
    if nv.exec_lua("return vim.treesitter.query.get('c', 'highlights') ~= nil"):
        assert groups["int"][1].startswith("@type") and groups["s"][1].startswith("@variable")
    assert line[-1][1] == "NvtourDiffDelete" and line[-1][0].strip() == ""  # the padding
    # the new lines: the tint, the changed words, "~" before the bar
    assert signs(nv) == {2: (" ▎", "NvtourSignInfo"), 3: (" ▎", "NvtourSignInfo"), **CHANGE,
                         7: (" ▎", "NvtourSignInfo"), 8: (" ▎", "NvtourSignInfo")}
    assert tints(nv) == [4, 5, 6]
    assert spans(nv, "NvtourDiffAddText") == [(4, 8, 11), (5, 8, 12), (6, 8, 12)]
    assert all(d["priority"] == 130 for d in dmarks(nv) if d.get("hl_group") == "NvtourDiffAddText")


def test_a_block_at_l1_comes_after_the_note(dcli, nv, gutter):
    ok(dcli("start", "At l1"))
    for style in ("frame", "band"):
        nv.command(f"let g:nvtour_note_style = '{style}'")
        ok(dcli("step", "v.c:5-9", "--diff", "base", "--note", "Sum."))
        vl = above(nv)
        assert sorted(vl) == [4]  # one extmark: the note, then the old lines
        texts = [vtext(line) for line in vl[4]]
        note = next(i for i, t in enumerate(texts) if "Sum." in t)
        assert old_rows(vl[4]) == SUM_OLD and all("-▎" not in t for t in texts[: note + 1])
        assert [t.rstrip() for t in texts[-3:]] == SUM_OLD
        if style == "frame":
            assert "╰" in texts[-4]  # the frame ends before the old lines
        else:
            assert all("NvtourNoteBg" not in str(line) for line in vl[4][-3:])  # old lines are not in the band
        ok(dcli("remove", "1"))


def test_a_block_at_l1_comes_after_the_rule_in_the_side_view(dcli, nv, gutter, wide):
    ok(dcli("start", "Side"))
    ok(dcli("step", "v.c:5-9", "--diff", "base", "--note", "Sum."))
    vl = above(nv)
    texts = [vtext(line).rstrip() for line in vl[4]]
    assert "── 1 • Sum. ──" in texts[0]
    # no bar in the side view: "-" and a blank
    assert texts[1:] == [t.replace("-▎", "- ") for t in SUM_OLD]
    assert signs(nv) == {4: ("~ ", "NvtourDiffSignChange"), 5: ("~ ", "NvtourDiffSignChange"),
                         6: ("~ ", "NvtourDiffSignChange")}
    ok(dcli("remove", "1"))
    ok(dcli("step", "v.c:5-9", "--diff", "base"))
    nv.exec_lua("_G.nvtour.dispatch('range_style', { style = 'bracket' })")
    try:
        vl = above(nv)  # no rule: the old lines alone
        assert [vtext(line).rstrip() for line in vl[4]] == [t.replace("-▎", "- ") for t in SUM_OLD]
        assert signs(nv)[4] == ("~┌", "NvtourDiffSignChange") and signs(nv)[7] == (" │", "NvtourSignInfo")
    finally:
        nv.exec_lua("_G.nvtour.state.range_style = nil")


def test_a_deletion_a_cut_block_and_an_addition(dcli, nv, gutter):
    ok(dcli("start", "Shapes"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--note", "Gone."))
    vl = above(nv)
    assert sorted(vl) == [9, 10]  # the note above l1, the deleted lines above the line after them
    assert old_rows(vl[10]) == ["-▎ 11 /* gone */", "-▎ 12 static void gone(void)", "-▎ 13 {", "-▎ 14 }", "-▎ 15"]
    assert signs(nv) == {9: (" ▎", "NvtourSignInfo"), 10: (" ▎", "NvtourSignInfo")} and tints(nv) == []
    # a block that l1 cuts: all its old lines, after the note
    r = dcli("step", "v.c:6-9", "--diff", "base", "--note", "Cut.", "--jump")
    assert warnings(r) == ["warning: step 2: the range cuts the change at lines 5-7; use v.c:5-9"]
    vl = above(nv)
    assert sorted(vl) == [5, 9] and old_rows(vl[5]) == SUM_OLD  # step 1 keeps its one-line note at 9
    assert {r: s for r, s in signs(nv).items() if s[0] != " ▎"} == {5: CHANGE[5], 6: CHANGE[6]}
    # an addition: no old lines; "+" and the tint, no words
    ok(dcli("step", "v.c:11-16", "--diff", "base", "--jump"))
    assert all(old_rows(lines) == [] for lines in above(nv).values())
    assert {r: s for r, s in signs(nv).items() if s[0] != " ▎"} == {12: ("+▎", "NvtourDiffSignAdd"), 13: ("+▎", "NvtourDiffSignAdd")}
    assert tints(nv) == [12, 13] and spans(nv, "NvtourDiffAddText") == []


def test_an_empty_new_line_gets_the_tint(dcli, nv, gutter):
    ok(dcli("start", "Empty"))
    ok(dcli("step", "m.lua:5-8", "--diff", "base"))  # the added lines have an empty line: 6
    assert nv.api.buf_get_lines(find_buf(nv, "/m.lua").handle, 5, 6, False) == [""]
    marks = dmarks(nv, "/m.lua")
    assert sorted(d["row"] for d in marks if d.get("hl_group") == "NvtourDiffAdd" and d["hl_eol"]) == [4, 5, 6, 7]


def test_without_the_tint(dcli, nv, gutter):
    nv.command("let g:nvtour_diff_bg = v:false")
    ok(dcli("start", "No tint"))
    ok(dcli("step", "v.c:3-9", "--diff", "base"))
    vl = above(nv)
    assert old_rows(vl[4]) == SUM_OLD and tints(nv) == []
    line = vl[4][0]
    assert width_of(nv, line) == 6 + len("    int s = a + b;")  # no padding
    assert not any("NvtourDiffDelete" in (g if isinstance(g, list) else [g]) for _, g in line)
    assert {t: g for t, g in line}["s"][0] == "NvtourDiffDeleteText"  # the words keep their tint
    assert signs(nv)[4] == CHANGE[4] and spans(nv, "NvtourDiffAddText")[0] == (4, 8, 11)


def drawn(nv):
    """The marks of the steps of v.c without their ids, to compare two drawings."""
    return sorted(json.dumps(d, sort_keys=True) for d in dmarks(nv))


def test_the_flip_and_the_split_view(dcli, nv, gutter):
    ok(dcli("start", "Views"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))
    for view in ("split", "flip"):  # the tour window of the split view has the marks of flip
        ok(dcli("edit", "1", "--diff-view", view))
        vl = above(nv)
        assert sorted(vl) == [2] and old_rows(vl[2]) == []  # only the note: no old lines
        assert {r: s for r, s in signs(nv).items() if s[0] != " ▎"} == CHANGE
        assert tints(nv) == [4, 5, 6] and spans(nv, "NvtourDiffAddText") == [(4, 8, 11), (5, 8, 12), (6, 8, 12)]


def test_scroll_shows_the_old_lines(dcli, nv, gutter):
    ok(dcli("start", "Scroll"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--note", "Gone."))
    win = nv.current.window.handle
    height = nv.call("getwininfo", win)[0]["height"]
    block = nv.api.win_text_height(win, {"start_row": 9, "end_row": 10})["all"]
    assert block == 3 + 2 + 5  # the frame of the note, the range, the 5 old lines
    view = nv.call("winsaveview")
    assert (view["topline"], view["topfill"]) == (10 - (height - block) // 2, 0)  # centred


def test_an_edit_in_the_range_draws_the_new_diff(dcli, nv, gutter):
    ok(dcli("start", "Edit"))
    ok(dcli("step", "v.c:3-9", "--diff", "base"))
    buf = find_buf(nv, "/v.c")
    nv.api.buf_set_lines(buf.handle, 5, 6, False, ["    int d = a - b;"])  # line 6 as it was
    time.sleep(0.45)
    vl = above(nv)
    assert {r: old_rows(lines) for r, lines in vl.items()} == {4: [SUM_OLD[0]], 6: [SUM_OLD[2]]}
    assert {r: s for r, s in signs(nv).items() if s[0] != " ▎"} == {4: CHANGE[4], 6: CHANGE[6]}


def groups_of(chunk):
    return chunk[1] if isinstance(chunk[1], list) else [chunk[1]]


def test_old_parts_and_expect_on_old_lines(dcli, nv, gutter):
    ok(dcli("start", "Old parts"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--note", "[gone](a) and [keep](b)", "--part", "old:12",
            "--part-text", "gone", "--part", "old:16", "--expect", "void"))
    vl = above(nv)[10]
    rows = old_rows(vl)
    assert rows[1] == "-▎ 12 static void gone(void)  (a)"  # the tag at the end of the old line
    assert width_of(nv, vl[1]) == nv.call("getwininfo", nv.current.window.handle)[0]["width"]  # padding after it
    line = vl[1]
    gone = [c for c in line if c[0] == "gone"]
    assert len(gone) == 1 and "NvtourPartText" in groups_of(gone[0])
    assert not any("NvtourPartText" in groups_of(c) for c in vl[0])  # "/* gone */" is not in the part
    assert any(c[0] == "void" and "NvtourMarkInfo" in groups_of(c) for c in line)  # --expect on the old side
    assert any(c[0] == "a" and groups_of(c)[-1] == "NvtourPartRef" for c in line)
    # the part on an unchanged old line (16) is on its new line (11)
    eol = {d["row"]: vtext(d["virt_text"]) for d in dmarks(nv) if d.get("virt_text_pos") == "eol"}
    assert eol == {9: "  ← 1", 10: "  (b)"}
    # a focus on part a: the rest of the old lines and the real lines are dim; on line 12 all but "gone"
    nv.exec_lua("_G.nvtour.dispatch('part', { k = 1 })")
    vl = above(nv)[10]
    dim = [[c[0] for c in line if "NvtourDim" in groups_of(c)] for line in vl]
    assert dim[0] == ["/* gone */"] and dim[2:4] == [["{"], ["}"]]
    assert "".join(dim[1]) == "static void (void)"
    assert spans(nv, "NvtourDim") == [(10, 0, 14)]  # line 10 is empty
    nv.exec_lua("_G.nvtour.dispatch('part', { k = 2 })")
    dim = [[c[0] for c in line if "NvtourDim" in groups_of(c)] for line in above(nv)[10]]
    assert "".join(dim[1]) == "static void gone(void)" and spans(nv, "NvtourDim") == []


def test_a_click_on_an_old_part_goes_to_its_block(dcli, nv, gutter, wide):
    ok(dcli("start", "Jump"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Lead.\n[the old d](a).", "--part", "old:6",
            "--part-text", "d"))
    win, lines = nv.exec_lua("local c = _G.nvtour.state.card; return { c.win, vim.api.nvim_buf_get_lines(c.buf, 0, -1, false) }")
    nv.api.set_current_win(win)
    nv.api.win_set_cursor(win, [lines.index("[the old d](a).") + 1, 1])
    nv.feedkeys(nv.replace_termcodes("<LeftRelease>", True, False, True), "x", False)
    # the anchor row of its block (line 5), below the old lines; the first character of the line
    assert nv.current.buffer.name.endswith("/v.c") and nv.current.window.cursor == (5, 4)


def test_the_other_steps(dcli, nv, gutter):
    ok(dcli("start", "Others"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--jump"))
    below = next(d for d in dmarks(nv) if d["row"] == 8 and d.get("virt_lines") and not d.get("virt_lines_above"))
    assert [vtext(content(line)) for line in below["virt_lines"]] == ["diff @base: +0 −0 ~3"]
    assert not any(d.get("hl_group") in ("NvtourDiffAdd", "NvtourDiffAddText") for d in dmarks(nv) if d["row"] < 9)
    assert all(old_rows(lines) == [] for r, lines in above(nv).items() if r < 9)
    # the rewrite: auto gives split; its old lines are in the old window
    s = status(dcli)["steps"][1]["diff"]
    assert (s["view"], s["view_from"], s["deleted"], s["added"]) == ("split", "auto", 5, 6)
    assert old_rows(above(nv).get(19, [])) == [] and status(dcli)["split"]["step"] == 2
    # the side view: the other step has its line numbers only
    nv.exec_lua("_G.nvtour.dispatch('view', { mode = 'side' })")
    try:
        assert not any(d["row"] < 9 and (d.get("virt_lines") or d.get("sign_text")) for d in dmarks(nv))
    finally:
        nv.exec_lua("_G.nvtour.dispatch('view', { mode = 'inline' }); _G.nvtour.state.view = nil")


def test_peek_of_a_diff_step(dcli, nv, gutter):
    ok(dcli("start", "Peek"))
    ok(dcli("step", "v.c:3-11", "--diff", "base", "--note", "Two blocks."))
    ok(dcli("step", "v.c:18", "--jump"))
    nv.exec_lua("_G.nvtour.dispatch('peek', { n = 1 })")
    buf = nv.exec_lua("return _G.nvtour.state.peek.buf")
    lines = nv.api.buf_get_lines(buf, 0, -1, False)
    at = next(i for i, t in enumerate(lines) if " diff @base +0 −5 ~3 " in t)
    body = [t.strip("│ ").rstrip() for t in lines[at + 1 :]]
    # no common indentation to take away here: the deleted lines start in column 1
    assert body[:10] == ["-     int s = a + b;", "-     int d = a - b;", "-     int p = a * b;", "+     int sum = a + b;",
                         "+     int diff = a - b;", "+     int prod = a * b;", "⋯", "- /* gone */", "- static void gone(void)", "- {"]
    # one extmark per group of a list: the tint and the syntax colour of each chunk
    ns = nv.api.create_namespace("nvtour_peek")
    row = at + 4  # "+ int sum = a + b;"
    marks = [m[3] | {"col": m[2]} for m in nv.api.buf_get_extmarks(buf, ns, [row, 0], [row, -1], {"details": True})]
    col = len(lines[row][: lines[row].index("sum")].encode())  # a byte column
    on = sorted((m["priority"], m["hl_group"]) for m in marks if m["col"] == col)
    assert on[0] == (150, "NvtourDiffAddText") and len(on) == 2 and on[1][0] == 151
    assert any(m["hl_group"] == "NvtourDiffSignAdd" for m in marks)
    nv.exec_lua("_G.nvtour.dispatch('peek', { n = 1 })")  # closes it


def test_card_winbar_and_panel(dcli, nv, repo, wide):
    ok(dcli("start", "Card"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))
    ok(dcli("step", "v.c:18"))
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    at = lines.index(f"diff against base · {repo.base[:12]} · +0 −0 ~3")
    assert lines[at + 1] == "view inline (auto) · <leader>wd view · <leader>wf flip"
    assert lines[at - 1] == f"repo {repo.root.name}"  # after the version lines
    assert " Δ base" in nv.exec_lua("return _G.nvtour.winbar()")
    panel = nv.api.buf_get_lines(find_buf(nv, "nvtour://panel").handle, 0, -1, False)
    assert "▶ 1. • 3-9 Δ  Sum." in panel and "  2. • 18" in panel
    ns = nv.api.create_namespace("nvtour_panel")
    row = panel.index("▶ 1. • 3-9 Δ  Sum.")
    hls = [(m[2], m[3]["end_col"], m[3]["hl_group"]) for m in nv.api.buf_get_extmarks(
        find_buf(nv, "nvtour://panel").handle, ns, [row, 0], [row, -1], {"details": True}) if m[3].get("hl_group")]
    assert (len("▶ 1. • 3-9".encode()), len("▶ 1. • 3-9 Δ".encode()), "NvtourVia") in hls
    ok(dcli("step", "new.c:1-4", "--diff", "base", "--jump"))
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert f"diff against base · {repo.base[:12]} · new file" in lines and "view inline (auto) · <leader>wd view · <leader>wf flip" in lines
    ok(dcli("goto", "2"))
    assert "Δ" not in nv.exec_lua("return _G.nvtour.winbar()")


# ---------------------------------------------------------------------------
# The view key and :NvtourDiffView
# ---------------------------------------------------------------------------


@pytest.fixture()
def notes(nv):
    nv.exec_lua("_G.msgs = {}; _G.old_notify = vim.notify; vim.notify = function(m) table.insert(_G.msgs, m) end")
    yield lambda: nv.exec_lua("return _G.msgs")
    nv.exec_lua("vim.notify = _G.old_notify")


def test_the_view_key(dcli, nv, gutter, notes):
    ok(dcli("start", "Key"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))

    def view():
        d = status(dcli)["steps"][0]["diff"]
        return d["view"], d["view_from"]

    assert view() == ("inline", "auto")
    for want in ("split", "flip", "inline"):
        nv.input("\\wd")
        time.sleep(0.1)
        assert view() == (want, "key") and notes()[-1] == f"nvtour: diff view {want}"
        assert (len(old_rows(above(nv).get(4, []))) == 3) == (want == "inline")  # split, flip: no old lines
    assert "view inline (key)" in ok(dcli("status"))
    nv.command("NvtourDiffView flip")
    assert view() == ("flip", "key")
    nv.command("NvtourDiffView auto")  # the choice of the reader goes
    assert view() == ("inline", "auto") and notes()[-1] == "nvtour: diff view inline"
    assert nv.call("getcompletion", "NvtourDiffView ", "cmdline") == ["inline", "split", "flip", "auto"]
    res = nv.exec_lua("return _G.nvtour.dispatch('diff_view', { mode = 'side' })")
    assert not res["ok"] and res["code"] == 2 and "unknown diff view 'side'" in res["error"]
    assert nv.exec_lua("return _G.nvtour.state.keys.diff_view") == "<leader>wd"
    assert "<leader>wd diff_view" in ok(dcli("status"))
    # a step without a diff, and a new file
    ok(dcli("step", "v.c:18", "--jump"))
    nv.input("\\wd")
    time.sleep(0.1)
    assert notes()[-1] == "nvtour: not a diff step"
    ok(dcli("step", "new.c:1-4", "--diff", "base", "--jump"))
    res = nv.exec_lua("return _G.nvtour.dispatch('diff_view', {})")
    assert not res["ok"] and res["error"] == "nvtour: a new file has only the inline view"
    assert nv.exec_lua("return _G.nvtour.dispatch('diff_view', { mode = 'inline' })")["view_from"] == "key"
    ok(dcli("clear"))
    assert nv.exec_lua("return _G.nvtour.dispatch('diff_view', {})")["error"] == "nvtour: not a diff step"


def test_the_gutter_tabs_and_long_old_lines(dcli, nv, gutter):
    ok(dcli("start", "Gutter"))
    ok(dcli("step", "t.c:3-4", "--diff", "base"))

    def rows():
        lines = above(nv, "/t.c")[2]
        return [vtext(line) for line in lines], lines

    texts, lines = rows()
    assert texts[0].rstrip() == "-▎  3         return 1;"  # the tab is 8 cells, as in the buffer
    width = nv.call("getwininfo", nv.current.window.handle)[0]["width"]
    assert texts[1].endswith("…") and width_of(nv, lines[1]) == width  # cut at the edge of the window
    nv.command("set signcolumn=no")
    ok(dcli("goto", "1"))
    assert rows()[0][0].rstrip() == "- 3         return 1;"  # no bar: "-" in the first cell
    nv.command("set signcolumn=yes statuscolumn=%l")
    ok(dcli("goto", "1"))
    texts, lines = rows()
    assert texts[0].startswith("-") and "return 1;" in texts[0]
    nv.command("set signcolumn=number statuscolumn=")
    ok(dcli("goto", "1"))
    assert rows()[0][0].startswith("-") and status(dcli)["current"] == 1


def test_the_highlight_groups(nv, lua):
    def hl(name):
        return nv.api.get_hl(0, {"name": name, "link": False})

    for name in ("NvtourDiffAdd", "NvtourDiffAddText", "NvtourDiffDelete", "NvtourDiffDeleteText"):
        assert "bg" in hl(name) and "fg" not in hl(name), name
    for name in ("NvtourDiffOldNr", "NvtourDiffFiller"):
        assert "fg" in hl(name)
    for name, accent in (("NvtourDiffSignAdd", "Added"), ("NvtourDiffSignDelete", "Removed"),
                         ("NvtourDiffSignChange", "Changed")):
        if "fg" in hl(accent):
            assert hl(name)["fg"] == hl(accent)["fg"]


# ---------------------------------------------------------------------------
# The split view: the old side in a window of its own, on the left of the tour window
# ---------------------------------------------------------------------------


@pytest.fixture()
def split(nv, gutter):
    """Room for two code windows (and the card in the side view)."""
    nv.command("set columns=200")
    yield
    nv.exec_lua("_G.nvtour.dispatch('clear', {}); _G.nvtour.state.view = nil; vim.g.nvtour_follow_cursor = nil")
    nv.command("only | set columns=80")


def old_win(dcli):
    return (status(dcli).get("split") or {}).get("win")


def wvar(nv, win, name):
    return nv.exec_lua("return vim.w[...][select(2, ...)]", win, name)


def dv_marks(nv, buf):
    return [m[3] | {"row": m[1], "col": m[2]} for m in ns_marks(nv, "nvtour_dv", buf)]


def win_buf(nv, win):
    return nv.api.win_get_buf(win).handle


def old_buf(nv):
    return find_buf(nv, "nvtour://base/v.c").handle


def fills(marks):
    """Row -> the number of filler lines above it ("end": below the last line)."""
    out = {}
    for d in marks:
        n = sum(1 for line in d.get("virt_lines") or [] if "╱" in vtext(line))
        if n:
            out[d["row"] if d.get("virt_lines_above") else "end"] = n
    return out


def view_of(nv, win):
    return nv.exec_lua("return vim.api.nvim_win_call(..., vim.fn.winsaveview)", win)


def screen_row(nv, win, line):
    """The screen row of the text of `line` in `win`: its window row, its winbar and the rows from its
    view (the same count as a redraw: nvim_win_text_height from the top line, less the virtual lines
    above the top line that the view does not show)."""
    v = view_of(nv, win)
    top = v["topline"]
    upto = nv.api.win_text_height(win, {"start_row": top - 1, "end_row": line - 1})["all"]
    one = nv.api.win_text_height(win, {"start_row": line - 1, "end_row": line - 1})
    hidden = nv.api.win_text_height(win, {"start_row": top - 1, "end_row": top - 1})["fill"] - v["topfill"]
    if v.get("skipcol"):  # 'smoothscroll': the first rows of the top line are not shown either
        info = nv.call("getwininfo", win)[0]
        hidden += v["skipcol"] // (info["width"] - info["textoff"])
    bar = 1 if nv.api.get_option_value("winbar", {"win": win}) else 0
    return nv.api.win_get_position(win)[0] + bar + upto - (one["all"] - one["fill"]) - hidden


# (range, the pairs of a new line and its old line that must be on one row)
CASES = {
    "change": ("v.c:3-9", [(b, b) for b in range(3, 11)]),
    "deletion": ("v.c:10-11", [(10, 10), (11, 16), (12, 17)]),
    "addition": ("v.c:11-16", [(11, 16), (12, 17), (15, 18), (16, 19), (17, 20)]),
    "rewrite": ("v.c:18-25", [(18, 21), (19, 22), (20, 23), (26, 28)]),
    "to the end": ("v.c:18-26", [(18, 21), (19, 22), (20, 23), (26, 28)]),  # l2 + 1 and o2 + 1 past the end
}


def test_the_split_window(dcli, nv, split):
    ok(dcli("start", "Split"))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--note", "The rewrite."))
    tour = nv.current.window.handle
    st = status(dcli)
    win = st["split"]["win"]
    assert st["split"]["step"] == 1 and st["steps"][0]["diff"]["view"] == "split"
    assert f"split: open (win {win})" in ok(dcli("status"))
    # on the left of the tour window, the base in it; the focus stays in the tour window
    assert win_buf(nv, win) == old_buf(nv) and nv.current.window.handle == tour
    assert nv.api.win_get_position(win)[1] < nv.api.win_get_position(tour)[1]
    assert nv.api.win_get_position(win)[0] == nv.api.win_get_position(tour)[0]
    assert wvar(nv, win, "nvtour_diff_old") is True and wvar(nv, tour, "nvtour_diff_old") is None
    for name in ("number", "signcolumn", "wrap"):
        assert nv.api.get_option_value(name, {"win": win}) == nv.api.get_option_value(name, {"win": tour})
    assert not nv.api.get_option_value("scrollbind", {"win": win}) and not nv.api.get_option_value("cursorline", {"win": win})
    # the tour window: no old lines, the marks of the new lines, "+" (the rewrite has no pairs)
    assert all(old_rows(lines) == [] for lines in above(nv).values())
    assert tints(nv) == list(range(19, 25))
    assert {r: s[0][0] for r, s in signs(nv).items() if s[0][0] != " "} == {r: "+" for r in range(19, 25)}
    # the old window: the tint and "-" on old lines 23-27, the rules around o1-o2 (21-28)
    marks = dv_marks(nv, old_buf(nv))
    tinted = sorted(d["row"] for d in marks if d.get("hl_group") == "NvtourDiffDelete")
    assert tinted == list(range(22, 27))
    assert all(d["hl_eol"] and d["end_row"] == d["row"] + 1 and d["priority"] < 130 for d in marks if d.get("hl_group") == "NvtourDiffDelete")
    assert not any(d.get("line_hl_group") for d in marks)
    assert sorted(d["row"] for d in marks if d.get("sign_text") == "- ") == list(range(22, 27))
    rules = {(d["row"], bool(d.get("virt_lines_above"))): [vtext(line).strip() for line in d["virt_lines"]] for d in marks if d.get("virt_lines")}
    top = rules[(20, True)]
    assert top[-1].startswith("── old @base · 21-28 ─") and top[-1].endswith("─")
    assert rules[(27, False)][0] == "─" * len(rules[(27, False)][0])  # below the last line (28)
    # the cursor line of the tour window (19) on its old line (22), below the tint
    cur = [d for d in marks if d.get("hl_group") == "CursorLine"]
    assert [d["row"] for d in cur] == [nv.api.win_get_cursor(tour)[0] + 2] and cur[0]["priority"] < 110
    nv.api.win_set_cursor(tour, [20, 0])
    nv.exec_lua("vim.api.nvim_exec_autocmds('CursorMoved', {})")
    assert [d["row"] for d in dv_marks(nv, old_buf(nv)) if d.get("hl_group") == "CursorLine"] == [22]
    # the namespace shows only in the two windows
    assert sorted(nv.exec_lua("return vim.api.nvim__ns_get(...).wins", nv.api.create_namespace("nvtour_dv"))) == sorted([win, tour])


def test_the_fillers_of_a_deletion(dcli, nv, split):
    ok(dcli("start", "Fillers"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--diff-view", "split"))
    new = find_buf(nv, "/v.c").handle
    # old lines 11-15 are deleted above new line 11: five filler lines there, in the tour window; one
    # above l1 and one below l2 for the rules of the old side (the inline view has no note here)
    assert fills(dv_marks(nv, new)) == {9: 1, 10: 5, 11: 1}
    line = next(d for d in dv_marks(nv, new) if d["row"] == 10)["virt_lines"][0]
    assert line[0][0].strip() == "" and set(line[1][0]) == {"╱"} and line[1][1] == "NvtourDiffFiller"
    assert width_of(nv, line) == nv.call("getwininfo", nv.current.window.handle)[0]["width"]
    assert all(old_rows(lines) == [] for lines in above(nv).values())  # no old lines in the tour window
    assert fills(dv_marks(nv, old_buf(nv))) == {}
    # with a note (3 rows in its frame) above l1, the old side gets 2 fillers above its rule
    ok(dcli("edit", "1", "--note", "Gone."))
    assert fills(dv_marks(nv, new)) == {10: 5, 11: 1}
    assert fills(dv_marks(nv, old_buf(nv))) == {9: 2}
    top = next(d for d in dv_marks(nv, old_buf(nv)) if d["row"] == 9)["virt_lines"]
    assert [vtext(line).strip()[:2] for line in top] == ["╱╱", "╱╱", "──"]  # the fillers, then the rule


@pytest.mark.parametrize("view", ["side", "inline"])
@pytest.mark.parametrize("case", list(CASES))
def test_the_rows_line_up(dcli, nv, split, view, case):
    nv.command(f"let g:nvtour_view = '{view}'")
    at, pairs = CASES[case]
    ok(dcli("start", "Rows"))
    ok(dcli("step", at, "--diff", "base", "--diff-view", "split", "--note", "A note of the step."))
    tour, win = nv.current.window.handle, old_win(dcli)
    assert win
    if view == "inline":
        assert above(nv)[int(at.split(":")[1].split("-")[0]) - 1]  # the note above l1
    new_count = len(nv.api.buf_get_lines(nv.api.win_get_buf(tour), 0, -1, False))
    old_count = len(nv.api.buf_get_lines(old_buf(nv), 0, -1, False))

    def check():
        top = view_of(nv, tour)["topline"]
        for b, a in pairs:
            if top <= b <= new_count and a <= old_count:
                assert screen_row(nv, tour, b) == screen_row(nv, win, a), (b, a)

    check()  # the view of the jump
    l1 = int(at.split(":")[1].split("-")[0])
    for top in (1, max(1, l1 - 1), l1, l1 + 2):  # above the range, at l1, in the range (in a block)
        nv.exec_lua("local w, t = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = t, topfill = 0, lnum = t }) end)", tour, top)
        assert view_of(nv, tour)["topline"] == top
        nv.exec_lua("_G.nvtour._dv_sync(...)", tour)
        check()


def test_the_rows_line_up_when_lines_wrap(dcli, nv, split):
    """The old window is narrow, so its lines above the range wrap and the tour window's do not. A view
    that starts at a line boundary then cannot put the anchor on its row: the old window starts inside
    a wrapped line ('smoothscroll', skipcol). When the user scrolls the old window, the tour window
    (whose options are the user's) cannot do that, so the old window moves to where the tour window
    is."""
    at, pairs = CASES["deletion"]
    ok(dcli("start", "Wrap"))
    ok(dcli("step", at, "--diff", "base", "--diff-view", "split"))
    tour, win = nv.current.window.handle, old_win(dcli)
    nv.command("set wrap")
    nv.api.win_set_width(win, 19)  # 12 text cells: most old lines above the range wrap
    nv.exec_lua("_G.nvtour._dv_sync(...)", tour)
    assert nv.api.get_option_value("smoothscroll", {"win": win}) is True
    assert nv.api.get_option_value("smoothscroll", {"win": tour}) is False  # the user's window

    def check():
        for b, a in pairs:
            if view_of(nv, tour)["topline"] <= b and view_of(nv, win)["topline"] <= a:
                assert screen_row(nv, tour, b) == screen_row(nv, win, a), (b, a, short(view_of(nv, tour)), short(view_of(nv, win)))

    def short(v):
        return {k: v[k] for k in ("topline", "topfill", "skipcol", "lnum")}

    cut = 0
    for top in range(1, 11):
        nv.exec_lua("local w, t = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = t, topfill = 0, lnum = t }) end)", tour, top)
        nv.exec_lua("_G.nvtour._dv_sync(...)", tour)
        check()
        cut += view_of(nv, win)["skipcol"] > 0
    assert cut  # at least one view starts inside a wrapped line
    for top in range(1, 12):  # the user scrolls the old window
        nv.exec_lua("local w, t = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = t, topfill = 0, skipcol = 0, lnum = t }) end)", win, top)
        nv.exec_lua("_G.nvtour._dv_sync(...)", win)
        check()


def test_the_views_follow_each_other(dcli, nv, split):
    ok(dcli("start", "Sync"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--diff-view", "split", "--note", "Gone."))
    tour, win = nv.current.window.handle, old_win(dcli)
    # One request scrolls a window and calls dv.sync (or not: `src` nil). nvim fires WinScrolled only
    # when it is back in its main loop after a request (also without a UI), so within one request the
    # sync is the one of the call. The cursor is set too: nvim keeps it in the view of the current window.
    scroll = """
        local w, v, src, echo = ...
        vim.api.nvim_win_call(w, function() vim.fn.winrestview(v) end)
        local out = src ~= vim.NIL and _G.nvtour._dv_sync(src) or vim.NIL
        if echo ~= vim.NIL then
          return { out, _G.nvtour._dv_sync(echo) }
        end
        return out
    """

    def restview(w, src=None, echo=None, **view):
        return nv.exec_lua(scroll, w, view | {"lnum": view["topline"]}, src, echo)

    assert view_of(nv, win)["lnum"] < 14
    expect = restview(tour, tour, topline=11, topfill=2)  # three of the five fillers above line 11 are hidden
    # new line 11 on row 2 goes with old line 16: the last two deleted lines (14, 15) are next to the
    # two fillers; the cursor of the old window goes into its view
    assert expect == {"win": win, "topline": 14, "topfill": 0, "leftcol": 0}
    assert (view_of(nv, win)["topline"], view_of(nv, win)["topfill"], view_of(nv, win)["lnum"]) == (14, 0, 14)
    # the echo: the WinScrolled of the old window with that view is ignored, the tour window stays
    out = restview(tour, tour, win, topline=11, topfill=1)
    assert out[0]["win"] == win and out[1] is None and view_of(nv, tour)["topfill"] == 1
    # the old window scrolled by the user: the tour window follows
    restview(win, win, topline=17, topfill=0)
    assert view_of(nv, tour)["topline"] == 12
    # the autocmd (one, for both windows) with the windows that scrolled in v:event
    assert nv.exec_lua("return #vim.api.nvim_get_autocmds({ group = 'nvtour_dv', event = 'WinScrolled' })") == 1
    nv.exec_lua("vim.api.nvim_exec_autocmds('WinScrolled', { group = 'nvtour_dv' })")  # an empty v:event: nothing
    assert view_of(nv, win)["topline"] == 17
    restview(tour, topline=3, topfill=0)  # no sync in the request: the autocmd after it
    nv.exec_lua("return 1")
    assert view_of(nv, win)["topline"] == 3 and screen_row(nv, tour, 10) == screen_row(nv, win, 10)


def test_the_folds_are_mirrored(dcli, nv, split):
    ok(dcli("start", "Folds"))
    ok(dcli("step", "v.c:18-26", "--diff", "base"))
    tour, win = nv.current.window.handle, old_win(dcli)
    ok(dcli("focus", "--steps"))

    def closed(w):
        return nv.exec_lua("""
            return vim.api.nvim_win_call(..., function()
              local out, l = {}, 1
              while l <= vim.fn.line('$') do
                local e = vim.fn.foldclosedend(l)
                if e ~= -1 then table.insert(out, { l, e }); l = e + 1 else l = l + 1 end
              end
              return out
            end)""", w)

    assert closed(tour) == [[1, 15]]
    assert closed(win) == [[1, 18]]  # new 16 is old 19
    ok(dcli("unfocus"))
    assert closed(tour) == [] and closed(win) == []


def test_jumps_follow_and_peek_skip_the_old_window(dcli, nv, split):
    ok(dcli("start", "Skip"))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--label", "rewrite"))
    ok(dcli("step", "v.c:21-28", "--ref", "base", "--label", "the old one"))  # on the buffer of the old side
    ok(dcli("step", "a.c:1-3", "--label", "other file"))
    tour, win = nv.current.window.handle, old_win(dcli)
    # follow: the cursor in the old window, on the lines of step 2, does not make it current
    nv.exec_lua("vim.g.nvtour_follow_cursor = true")
    nv.api.set_current_win(win)
    nv.api.win_set_cursor(win, [22, 0])
    nv.input("")
    time.sleep(0.4)
    assert status(dcli)["current"] == 1
    # peek there gives the current step
    assert nv.exec_lua("return _G.nvtour.dispatch('peek', {})")["n"] == 1
    nv.exec_lua("_G.nvtour.dispatch('peek', {})")  # closes it
    # ]w with the cursor in the old window: step 2 shows in the tour window, which gets the focus
    nv.api.set_current_win(win)
    nv.input("]w")
    time.sleep(0.2)
    assert status(dcli)["current"] == 2 and nv.current.window.handle == tour
    assert win_buf(nv, tour) == old_buf(nv) and old_win(dcli) is None  # step 2 has no diff
    assert not nv.api.win_is_valid(win)
    ok(dcli("goto", "1"))
    win = old_win(dcli)
    nv.api.set_current_win(win)
    nv.input("]W")  # the last step, in another file
    time.sleep(0.2)
    assert status(dcli)["current"] == 3 and nv.current.window.handle == tour
    assert nv.current.buffer.name.endswith("/a.c") and not nv.api.win_is_valid(win)


def test_the_split_closes_and_is_reused(dcli, nv, split):
    ok(dcli("start", "Lifetime"))
    ok(dcli("step", "v.c:18-26", "--diff", "base"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--diff-view", "split"))
    ok(dcli("step", "a.c:7-9", "--diff", "base", "--diff-view", "split"))
    ok(dcli("step", "v.c:3-9", "--diff", "base"))  # inline (auto)
    tour, win = nv.current.window.handle, old_win(dcli)
    assert win and win_buf(nv, win) == old_buf(nv)
    # two split steps in a row: one window; a split step in another file changes its buffer
    ok(dcli("goto", "2"))
    assert old_win(dcli) == win and fills(dv_marks(nv, find_buf(nv, "/v.c").handle)) == {10: 5}
    ok(dcli("goto", "3"))
    assert old_win(dcli) == win and win_buf(nv, win) == find_buf(nv, "nvtour://base/a.c").handle
    assert dv_marks(nv, old_buf(nv)) == [] and dv_marks(nv, find_buf(nv, "/v.c").handle) == []  # the marks of step 2 went
    # the next step is inline: it closes
    ok(dcli("goto", "4"))
    assert old_win(dcli) is None and not nv.api.win_is_valid(win)
    assert dv_marks(nv, find_buf(nv, "nvtour://base/a.c").handle) == []
    # :NvtourDiffView inline closes it, split opens it again
    ok(dcli("goto", "1"))
    win = old_win(dcli)
    nv.command("NvtourDiffView inline")
    assert old_win(dcli) is None and not nv.api.win_is_valid(win)
    assert len(old_rows(above(nv)[19])) == 5  # the old lines are in the tour window again
    nv.command("NvtourDiffView split")
    win = old_win(dcli)
    assert win and nv.api.win_is_valid(win)
    # edit removes the diff: it closes
    ok(dcli("edit", "1", "--diff", ""))
    assert old_win(dcli) is None and not nv.api.win_is_valid(win)
    ok(dcli("edit", "1", "--diff", "base"))
    win = old_win(dcli)
    assert win
    # the step is removed: it closes
    ok(dcli("remove", "1"))
    assert old_win(dcli) is None and not nv.api.win_is_valid(win)
    # clear closes it and keeps no view
    ok(dcli("goto", "1"))
    win = old_win(dcli)
    ok(dcli("clear"))
    assert not nv.api.win_is_valid(win) and status(dcli).get("split") is None


def test_the_user_closes_the_old_window(dcli, nv, split):
    ok(dcli("start", "Close"))
    ok(dcli("step", "v.c:18-26", "--diff", "base"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--diff-view", "split"))
    ok(dcli("goto", "1"))
    tour, win = nv.current.window.handle, old_win(dcli)
    nv.api.set_current_win(win)
    nv.command("quit")
    nv.exec_lua("return 1")  # the redraw is scheduled
    time.sleep(0.1)
    st = status(dcli)
    assert st.get("split") is None and (st["steps"][0]["diff"]["view"], st["steps"][0]["diff"]["view_from"]) == ("inline", "key")
    assert len(old_rows(above(nv)[19])) == 5  # drawn again, inline
    assert dv_marks(nv, find_buf(nv, "/v.c").handle) == []
    # it does not open again for that step; another split step opens it
    ok(dcli("goto", "2"))
    assert old_win(dcli)
    ok(dcli("goto", "1"))
    assert old_win(dcli) is None
    # the tour window closes: the old window closes too
    ok(dcli("goto", "2"))
    win = old_win(dcli)
    nv.command("vsplit")  # another window, so the tour window can close
    nv.api.win_close(tour, True)
    nv.exec_lua("return 1")
    time.sleep(0.1)
    assert not nv.api.win_is_valid(win) and status(dcli).get("split") is None


def test_the_split_without_the_tint(dcli, nv, split):
    nv.command("let g:nvtour_diff_bg = v:false")
    ok(dcli("start", "No tint"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--diff-view", "split"))
    marks = dv_marks(nv, old_buf(nv))
    assert not any(d.get("hl_group") == "NvtourDiffDelete" for d in marks) and tints(nv) == []
    assert sorted((d["row"], d["col"], d["end_col"]) for d in marks if d.get("hl_group") == "NvtourDiffDeleteText") == \
        [(4, 8, 9), (5, 8, 9), (6, 8, 9)]  # the words stay: s, d, p
    assert sorted(d["row"] for d in marks if d.get("sign_text") == "- ") == [4, 5, 6]


def test_old_parts_and_expect_in_the_old_window(dcli, nv, split):
    ok(dcli("start", "Old parts"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--diff-view", "split", "--note", "[old](a) and [new](b)",
            "--part", "old:/int s =/", "--part-text", "s", "--part", "/int sum =/", "--expect", "int"))
    marks = dv_marks(nv, old_buf(nv))
    tags = [vtext(d["virt_text"]) for d in marks if d.get("virt_text")]
    assert tags == ["  (a)"] and next(d for d in marks if d.get("virt_text"))["row"] == 4
    assert any(d.get("hl_group") == "NvtourPartText" and d["row"] == 4 for d in marks)
    assert sorted({d["row"] for d in marks if d.get("hl_group") == "NvtourMarkInfo"}) == [2, 4, 5, 6]  # in o1-o2
    # the new side has the tag of its own part only
    assert [vtext(d["virt_text"]) for d in dmarks(nv) if d.get("virt_text") and "(" in vtext(d["virt_text"])] == ["  (b)"]
    # a focus on the old part dims the rest of the old range
    nv.exec_lua("_G.nvtour.dispatch('part', { k = 1 })")
    dims = [d for d in dv_marks(nv, old_buf(nv)) if d.get("hl_group") == "NvtourDim"]
    assert dims and 4 not in [d["row"] for d in dims if d["col"] == 0 and d["end_col"] > 8]


# ---------------------------------------------------------------------------
# Flip: the tour window swaps between the new code and the old code, in place
# ---------------------------------------------------------------------------


@pytest.fixture()
def loaded(dcli):
    """The runtime is loaded (the fixture `wide` after it needs it)."""
    ok(dcli("start", "Load"))


def omarks(nv):
    """The marks of the steps (and of the shadow of a flip) in the old buffer of v.c."""
    return [m[3] | {"row": m[1], "col": m[2]} for m in ns_marks(nv, "nvtour_steps", old_buf(nv))]


def flip(nv):
    return nv.exec_lua("return _G.nvtour.dispatch('flip', {})")


def flipped(dcli):
    return status(dcli).get("flipped") is True


def text_row(nv, win, line):
    """The screen row of the top of the virtual lines above `line` (the note of a step on it)."""
    return screen_row(nv, win, line) - nv.api.win_text_height(win, {"start_row": line - 1, "end_row": line - 1})["fill"]


def test_flip_and_flip_back(dcli, nv, gutter):
    ok(dcli("start", "Flip"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum.", "--expect", "int"))
    tour, new = nv.current.window.handle, find_buf(nv, "/v.c").handle
    before, view, top = drawn(nv), view_of(nv, tour), text_row(nv, tour, 3)
    res = flip(nv)
    assert res["ok"] and res["flipped"] and res["message"] == "nvtour: old code @base"
    assert win_buf(nv, tour) == old_buf(nv) and flipped(dcli)
    assert "flip: old code @base" in ok(dcli("status"))
    m = omarks(nv)
    # the range o1-o2 (3-9): its numbers, and "-" before the bar on the old lines of the block
    assert sorted(d["row"] for d in m if d.get("number_hl_group") == "NvtourNumberInfo") == list(range(2, 9))
    sg = {d["row"]: (d["sign_text"], d["sign_hl_group"]) for d in m if d.get("sign_text")}
    assert sg == {r: ("-▎", "NvtourDiffSignDelete") if r in (4, 5, 6) else (" ▎", "NvtourSignInfo") for r in range(2, 9)}
    # the delete tint (a highlight of the whole line, below the words) and the changed words s, d, p
    tinted = [d for d in m if d.get("hl_group") == "NvtourDiffDelete"]
    assert sorted(d["row"] for d in tinted) == [4, 5, 6] and not any(d.get("line_hl_group") for d in m)
    assert all(d["hl_eol"] and d["end_row"] == d["row"] + 1 and d["priority"] < 130 for d in tinted)
    assert sorted((d["row"], d["col"], d["end_col"]) for d in m if d.get("hl_group") == "NvtourDiffDeleteText") == \
        [(4, 8, 9), (5, 8, 9), (6, 8, 9)]
    # the note above o1 and the marker, as on the step; --expect on the old lines
    vl = {d["row"]: d["virt_lines"] for d in m if d.get("virt_lines_above")}
    assert list(vl) == [2] and any("Sum." in vtext(line) for line in vl[2]) and old_rows(vl[2]) == []
    assert [vtext(d["virt_text"]) for d in m if d.get("virt_text_pos") == "eol"] == ["  ← 1"]
    assert sorted({d["row"] for d in m if d.get("hl_group") == "NvtourMarkInfo"}) == [2, 4, 5, 6]
    # the note stays on its row; the marks of the step stay in the new buffer
    assert text_row(nv, tour, 3) == top and drawn(nv) == before
    # the winbar of the window, and the old code is the old buffer: nothing in it changed
    assert nv.exec_lua("return _G.nvtour.winbar()").count(" Δ base (old)") == 1
    assert nv.api.buf_get_lines(old_buf(nv), 4, 5, False) == ["    int s = a + b;"]
    # back: the new buffer, the view of before, the shadow is gone
    res = flip(nv)
    assert res["ok"] and not res["flipped"] and res["message"] == "nvtour: new code"
    assert win_buf(nv, tour) == new and omarks(nv) == [] and drawn(nv) == before and not flipped(dcli)
    assert {k: view_of(nv, tour)[k] for k in ("topline", "topfill")} == {k: view[k] for k in ("topline", "topfill")}
    assert "(old)" not in nv.exec_lua("return _G.nvtour.winbar()")


def test_flip_in_the_side_view(dcli, nv, gutter, loaded, wide):
    ok(dcli("start", "Flip side"))
    ok(dcli("step", "v.c:10-11", "--diff", "base", "--note", "Gone."))
    ok(dcli("step", "v.c:18"))
    ok(dcli("goto", "1"))
    tour = nv.current.window.handle
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert "view inline (auto) · <leader>wd view · <leader>wf flip" in lines
    assert flip(nv)["flipped"]
    m = omarks(nv)
    # the rules of the range style around the old range 10-16 (the deleted lines 11-15 in it)
    vl = {(d["row"], bool(d.get("virt_lines_above"))): [vtext(line).strip() for line in d["virt_lines"]] for d in m if d.get("virt_lines")}
    assert "── 1 • Gone. ─" in vl[(9, True)][0] and set(vl[(15, False)][0]) == {"─"}
    assert sorted(d["row"] for d in m if d.get("hl_group") == "NvtourDiffDelete") == list(range(10, 15))
    assert {d["row"]: d["sign_text"] for d in m if d.get("sign_text")} == {r: "- " for r in range(10, 15)}
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert "old code @base · <leader>wf new code" in lines
    assert flip(nv)["message"] == "nvtour: new code" and win_buf(nv, tour) == find_buf(nv, "/v.c").handle
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert not any(line.startswith("old code") for line in lines)


def test_the_flip_has_no_animation(dcli, nv, gutter):
    """A swap in place: no fade, also when the animations are on (a jump still fades)."""
    ok(dcli("start", "No fade"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--diff-view", "inline"))
    nv.command("set termguicolors")
    nv.exec_lua("_G.nvtour.state.animate = true")
    try:
        for want in (True, False):
            assert flip(nv)["flipped"] is want
            assert nv.exec_lua("return next(_G.nvtour.state.anims) == nil")  # no animation runs
    finally:
        nv.exec_lua("_G.nvtour.state.animate = nil")
        nv.command("set notermguicolors")


def test_flip_of_a_suggestion_in_the_side_view(dcli, nv, gutter, loaded, wide):
    """The card line of a flipped suggestion (it has no base: the line read `d.ref` of nil)."""
    ok(dcli("start", "Flip side"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    res = flip(nv)
    assert res["ok"] and res["flipped"], res
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert "suggested code · <leader>wf real code" in lines
    assert flip(nv)["message"] == "nvtour: new code"
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert not any(line.startswith("suggested code") for line in lines)


def test_the_flip_ends_before_the_step_changes(dcli, nv, gutter):
    ok(dcli("start", "Flip ends"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Sum."))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--diff-view", "flip"))
    ok(dcli("goto", "1"))
    tour, new = nv.current.window.handle, find_buf(nv, "/v.c").handle

    def ended(buf=new):
        assert not flipped(dcli) and win_buf(nv, tour) == buf
        assert not any(d.get("hl_group") == "NvtourDiffDelete" or d.get("virt_lines") for d in omarks(nv))

    # ]w: the next step, in the new buffer
    assert flip(nv)["flipped"]
    nv.input("]w")
    time.sleep(0.2)
    assert status(dcli)["current"] == 2
    ended()
    # the next step is in the flip view, and flips too: the key goes back to the new code
    nv.command("NvtourFlip")
    assert flipped(dcli) and win_buf(nv, tour) == old_buf(nv)
    tags = [vtext(d["virt_text"]) for d in omarks(nv) if d.get("virt_text_pos") == "eol"]
    assert tags == ["  ← 2"]
    # goto of the same step shows the new code again
    ok(dcli("goto", "2"))
    ended()
    # a step added while flipped: the shadow is drawn again
    ok(dcli("goto", "1"))
    flip(nv)
    ok(dcli("step", "a.c:1-3"))
    assert flipped(dcli) and any(d.get("hl_group") == "NvtourDiffDelete" for d in omarks(nv))
    # edit, :NvtourView, :NvtourDiffView, :NvtourRangeStyle, remove, clear
    ok(dcli("edit", "1", "--note", "The sum."))
    ended()
    for cmd in ("NvtourView side", "NvtourView inline", "NvtourDiffView flip", "NvtourRangeStyle rules"):
        flip(nv)
        assert flipped(dcli)
        nv.command(cmd)
        ended()
    nv.exec_lua("_G.nvtour.state.view = nil; _G.nvtour.state.range_style = nil")
    ok(dcli("goto", "1"))
    flip(nv)
    ok(dcli("edit", "2", "--note", "Another step."))  # not the flipped step: it stays
    assert flipped(dcli)
    ok(dcli("remove", "1"))
    ended()
    ok(dcli("goto", "1"))
    flip(nv)
    ok(dcli("clear"))
    assert win_buf(nv, tour) == new and nv.exec_lua("return _G.nvtour.state.dv_flip") is None


def test_an_edit_of_the_step_ends_the_flip(dcli, nv, gutter):
    ok(dcli("start", "Flip edit"))
    ok(dcli("step", "v.c:3-9", "--diff", "base"))
    tour, new = nv.current.window.handle, find_buf(nv, "/v.c").handle
    flip(nv)
    nv.api.buf_set_lines(new, 0, 1, False, ["#include <stdlib.h>"])  # not in the range: the diff changes
    time.sleep(0.45)
    assert not flipped(dcli) and win_buf(nv, tour) == new and omarks(nv) == []
    # the user puts another buffer in the window: the next action only clears the state
    flip(nv)
    nv.command("enew")
    other = nv.current.buffer.handle
    assert not flipped(dcli)
    ok(dcli("goto", "1"))
    assert nv.exec_lua("return _G.nvtour.state.dv_flip") is None and omarks(nv) == []
    nv.command(f"bwipeout! {other}")


def test_the_folds_on_both_sides_of_a_flip(dcli, nv, gutter):
    ok(dcli("start", "Flip folds"))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--diff-view", "inline"))
    tour = nv.current.window.handle
    ok(dcli("focus", "--steps"))

    def closed():
        return nv.exec_lua("""
            return vim.api.nvim_win_call(..., function()
              local out, l = {}, 1
              while l <= vim.fn.line('$') do
                local e = vim.fn.foldclosedend(l)
                if e ~= -1 then table.insert(out, { l, e }); l = e + 1 else l = l + 1 end
              end
              return out
            end)""", tour)

    def opts():
        return {o: nv.api.get_option_value(o, {"win": tour}) for o in ("foldmethod", "foldenable", "foldlevel", "foldminlines")}

    assert closed() == [[1, 15]]
    saved = opts()
    flip(nv)
    assert win_buf(nv, tour) == old_buf(nv) and closed() == [[1, 18]]  # new 16 is old 19
    flip(nv)
    assert closed() == [[1, 15]] and opts() == saved  # Vim gives the window the folds of the buffer back
    flip(nv)
    ok(dcli("unfocus"))  # while flipped: the folds of the new buffer go when it is shown again
    flip(nv)
    assert closed() == []


def test_follow_and_peek_in_a_flipped_window(dcli, nv, gutter):
    ok(dcli("start", "Flip follow"))
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--diff-view", "inline", "--label", "rewrite"))
    ok(dcli("step", "v.c:21-28", "--ref", "base", "--label", "the old one"))  # on the old buffer
    ok(dcli("goto", "1"))
    tour = nv.current.window.handle
    flip(nv)
    assert win_buf(nv, tour) == old_buf(nv)
    nv.exec_lua("vim.g.nvtour_follow_cursor = true")
    try:
        nv.api.win_set_cursor(tour, [22, 0])  # in the range of step 2
        nv.input("")
        time.sleep(0.4)
        assert status(dcli)["current"] == 1 and flipped(dcli)
        assert nv.exec_lua("return _G.nvtour.dispatch('peek', {})")["n"] == 1
        nv.exec_lua("_G.nvtour.dispatch('peek', {})")  # closes it
        # follow in the new code in another window: the flip ends there, the window shows the new code
        nv.command("split")
        nv.command("buffer " + str(find_buf(nv, "/v.c").handle))
        other = nv.current.window.handle
        nv.api.win_set_cursor(other, [3, 0])
        ok(dcli("step", "v.c:3-5"))
        nv.api.win_set_cursor(other, [4, 0])
        nv.input("")
        time.sleep(0.4)
        assert status(dcli)["current"] == 3 and not flipped(dcli) and win_buf(nv, tour) == find_buf(nv, "/v.c").handle
    finally:
        nv.exec_lua("vim.g.nvtour_follow_cursor = nil")
        nv.command("only")


def test_parts_on_the_old_side_of_a_flip(dcli, nv, gutter, loaded, wide):
    ok(dcli("start", "Flip parts"))
    ok(dcli("step", "v.c:3-9", "--diff", "base", "--note", "Lead.\n[old](a), [same](b) and [new](c).",
            "--part", "old:/int s =/", "--part-text", "int s", "--part", "/return 0;/", "--part", "/int sum =/",
            "--part-text", "sum"))
    tour = nv.current.window.handle
    flip(nv)

    def eol():
        return {d["row"]: vtext(d["virt_text"]) for d in omarks(nv) if d.get("virt_text_pos") == "eol"}

    # the old part on its old line 5, the new part on an unchanged line on its old line (8); the part
    # on a changed line (5) is left out: no tag, no text
    assert eol() == {4: "  (a)", 7: "  (b)"}
    texts = sorted((d["row"], d["col"], d["end_col"]) for d in omarks(nv) if d.get("hl_group") == "NvtourPartText")
    assert texts == [(4, 4, 9)]
    # ]r: the focus of part a on the shadow (S.part_focus is of the step); the rest of the old range is dim
    nv.exec_lua("_G.nvtour.dispatch('part', { dir = 1 })")
    assert nv.exec_lua("local f = _G.nvtour.state.part_focus; return f.step == _G.nvtour.state.tour.steps[1]")
    dims = sorted((d["row"], d["col"]) for d in omarks(nv) if d.get("hl_group") == "NvtourDim")
    assert (4, 0) in dims and (4, 9) in dims and (5, 0) in dims  # line 5 is bright on "int s" only
    on = [c for d in omarks(nv) if d.get("virt_text_pos") == "eol" and d["row"] == 4 for c in d["virt_text"]]
    assert ["a", "NvtourPartRefOn"] in on
    # a focus of the left-out part c: nothing on the old side is dim
    nv.exec_lua("_G.nvtour.dispatch('part', { k = 3 })")
    assert not any(d.get("hl_group") == "NvtourDim" for d in omarks(nv))
    # a link of the card goes to the old line of its part, in the flipped window
    card, lines = nv.exec_lua("local c = _G.nvtour.state.card; return { c.win, vim.api.nvim_buf_get_lines(c.buf, 0, -1, false) }")
    link = lines.index("[old](a), [same](b) and [new](c).") + 1
    for col, cursor in ((1, (5, 4)), (13, (8, 4)), (26, (3, 0))):  # c: the first line of the range
        nv.api.set_current_win(card)
        nv.api.win_set_cursor(card, [link, col])
        nv.feedkeys(nv.replace_termcodes("<LeftRelease>", True, False, True), "x", False)
        assert nv.current.window.handle == tour and nv.current.window.cursor == cursor, col
        assert win_buf(nv, tour) == old_buf(nv)


def test_the_messages_of_the_flip(dcli, nv, gutter, notes):
    ok(dcli("start", "Flip messages"))
    assert flip(nv) == flip(nv) | {"ok": True, "flipped": False, "message": "nvtour: not a diff step"}  # no step
    ok(dcli("step", "v.c:18"))
    nv.input("\\wf")
    time.sleep(0.1)
    assert notes()[-1] == "nvtour: not a diff step"
    ok(dcli("step", "new.c:1-4", "--diff", "base", "--jump"))
    assert flip(nv)["message"] == "nvtour: a new file has no old code"
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--diff-view", "split", "--jump"))
    try:
        res = flip(nv)
        assert res["ok"] and not res["flipped"] and res["message"] == "nvtour: the split view shows both sides"
    finally:
        ok(dcli("clear"))
        nv.command("only")
    ok(dcli("start", "Flip key"))
    ok(dcli("step", "v.c:3-9", "--diff", "base"))
    nv.input("\\wf")
    time.sleep(0.1)
    assert notes()[-1] == "nvtour: old code @base" and flipped(dcli)
    assert nv.exec_lua("return _G.nvtour.state.keys.flip") == "<leader>wf" and "<leader>wf flip" in ok(dcli("status"))
    nv.input("\\wf")
    time.sleep(0.1)
    assert notes()[-1] == "nvtour: new code" and not flipped(dcli)
    assert nv.call("exists", ":NvtourFlip") == 2


# ---------------------------------------------------------------------------
# Suggested code on the diff engine: the real lines are the old side, the suggestion the new side
# ---------------------------------------------------------------------------

# For v.c:5-7 (sum, diff, prod): line 5 changes (`+` to `*`: a pair), line 6 is deleted, line 7 stays,
# and two lines are added at the end.
SUG = ["    int sum = a * b;", "    int prod = a * b;", "    int extra = 0;", "    int more = 1;"]
V_LINES = V_NEW.splitlines()


def sg_step(dcli, at="v.c:5-7", suggest=SUG, *args):
    return ok(dcli("step", at, "--suggest", "-", *args, stdin="\n".join(suggest) + "\n"))


def proposed_of(l1, l2, suggest):
    return V_LINES[: l1 - 1] + suggest + V_LINES[l2:]


def sg_buf(nv):
    return find_buf(nv, "nvtour://suggest/1/v.c").handle


def below(nv, suffix="/v.c"):
    """Row -> the virtual lines below it."""
    return {d["row"]: d["virt_lines"] for d in dmarks(nv, suffix) if d.get("virt_lines") and not d.get("virt_lines_above")}


def new_rows(lines):
    """The virtual lines of new code (a "+" or "~" in the gutter), as text without the blanks at the end."""
    return [vtext(line).rstrip() for line in lines if line[0][0] in "+~" and line[0][1].startswith("NvtourDiffSign")]


def real_tints(nv):
    """The rows with the delete tint, a highlight of the whole line below the words."""
    out = []
    for d in dmarks(nv):
        assert d.get("line_hl_group") != "NvtourDiffDelete"
        if d.get("hl_group") == "NvtourDiffDelete":
            assert (d["col"], d["end_row"], d["end_col"], d["hl_eol"], d["priority"]) == (0, d["row"] + 1, 0, True, 110)
            out.append(d["row"])
    return sorted(out)


def strikes(nv):
    return sorted((d["row"], d["col"], d["end_col"]) for d in dmarks(nv) if d.get("hl_group") == "NvtourStrike")


def test_a_suggestion_is_drawn_between_the_real_lines(dcli, nv, gutter):
    ok(dcli("start", "Suggest"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    # the real lines that change or go: the delete tint, "-" before the bar, the changed word of the
    # pair (no strike: on the tint it makes the code hard to read); line 7 stays as any line of the range
    assert strikes(nv) == []
    # without the tint the strike marks them (from the first non-blank character)
    nv.command("let g:nvtour_diff_bg = v:false")
    try:
        nv.exec_lua("_G.nvtour.dispatch('view', { mode = 'inline' })")
        assert strikes(nv) == [(4, 4, 20), (5, 4, 21)] and all(d["priority"] == 140 for d in dmarks(nv) if d.get("hl_group") == "NvtourStrike")
        assert real_tints(nv) == []
    finally:
        nv.command("unlet g:nvtour_diff_bg")
        nv.exec_lua("_G.nvtour.dispatch('view', { mode = 'inline' })")
    assert real_tints(nv) == [4, 5] and tints(nv) == []  # no add tint on the real lines
    assert signs(nv) == {4: ("-▎", "NvtourDiffSignDelete"), 5: ("-▎", "NvtourDiffSignDelete"), 6: (" ▎", "NvtourSignInfo")}
    assert spans(nv, "NvtourDiffDeleteText") == [(4, 16, 17)] and spans(nv, "NvtourDiffAddText") == []  # the "+"
    assert all(d["priority"] == 130 for d in dmarks(nv) if d.get("hl_group") == "NvtourDiffDeleteText")
    vl = above(nv)
    # the note above l1; the new line of the pair above the line after the old lines of its block (7)
    assert sorted(vl) == [4, 6] and new_rows(vl[4]) == []
    win = nv.call("getwininfo", nv.current.window.handle)[0]
    assert [vtext(line).rstrip() for line in vl[6]] == ["~▎        int sum = a * b;"]
    line = vl[6][0]
    # the gutter: "~" in the first sign cell, the bar, blank number cells; the code with the add tint and the word
    assert line[:3] == [["~", "NvtourDiffSignChange"], ["▎", "NvtourSignInfo"], ["    ", "NvtourNoteBorder"]]
    assert width_of(nv, line) == win["width"] and line[-1][1] == "NvtourDiffAdd"
    groups = {t: g for t, g in line[3:-1]}
    assert groups["*"][0] == "NvtourDiffAddText" and groups["int"][0] == "NvtourDiffAdd"
    if nv.exec_lua("return vim.treesitter.query.get('c', 'highlights') ~= nil"):
        assert groups["int"][1].startswith("@type") and groups["sum"][1].startswith("@variable")
    # the lines after the last real line go below l2, and `step.below` counts them
    bl = below(nv)
    assert list(bl) == [6] and new_rows(bl[6]) == ["+▎        int extra = 0;", "+▎        int more = 1;"]
    assert all(line[0] == ["+", "NvtourDiffSignAdd"] and width_of(nv, line) == win["width"] for line in bl[6])
    assert nv.exec_lua("return _G.nvtour.state.tour.steps[1].below") == 2
    # the numbers of the new lines are blank (the lines are not in the file)
    assert not any(c[1] == "NvtourDiffOldNr" for line in bl[6] + vl[6] for c in line)
    # no frame, no title
    assert not any("suggested" in vtext(line) for lines in list(vl.values()) + list(bl.values()) for line in lines)


def test_a_suggestion_at_the_top_in_the_middle_and_a_deletion(dcli, nv, gutter):
    ok(dcli("start", "Placement"))
    # a pure addition before l1: above l1, after the note, in the same extmark
    sg_step(dcli, "v.c:5-6", ["    int first = 0;", V_LINES[4], V_LINES[5]], "--note", "Top.")
    vl = above(nv)
    assert sorted(vl) == [4] and new_rows(vl[4]) == ["+▎        int first = 0;"] and "Top." in vtext(vl[4][1])
    assert vtext(vl[4][-1]).startswith("+▎") and below(nv) == {}
    assert strikes(nv) == [] and real_tints(nv) == [] and all(s[0][0] != "-" for s in signs(nv).values())
    # a pure addition between two real lines: above the real line after it
    ok(dcli("remove", "1"))
    sg_step(dcli, "v.c:5-7", [V_LINES[4], V_LINES[5], "    int mid = 0;", V_LINES[6]])
    vl = above(nv)
    assert sorted(vl) == [6] and new_rows(vl[6]) == ["+▎        int mid = 0;"] and below(nv) == {}
    assert nv.exec_lua("return _G.nvtour.state.tour.steps[1].below") == 0
    # a deletion at the end of the range: the old lines have the delete tint, there are no virtual lines
    ok(dcli("remove", "1"))
    sg_step(dcli, "v.c:5-7", [V_LINES[4]])
    assert strikes(nv) == [] and real_tints(nv) == [5, 6] and above(nv) == {} and below(nv) == {}
    assert signs(nv)[5] == ("-▎", "NvtourDiffSignDelete") and signs(nv)[4] == (" ▎", "NvtourSignInfo")
    assert status(dcli)["steps"][0]["suggested"] == {"added": 0, "deleted": 2, "changed": 0, "view": "inline", "view_from": "auto"}
    # the same code: nothing but the bar
    ok(dcli("remove", "1"))
    sg_step(dcli, "v.c:5-7", V_LINES[4:7])
    assert strikes(nv) == [] and real_tints(nv) == [] and above(nv) == {} and below(nv) == {}
    assert status(dcli)["steps"][0]["suggested"]["added"] == 0


def test_the_note_the_card_and_the_other_steps_of_a_suggestion(dcli, nv, repo, wide):
    ok(dcli("start", "Card"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    ok(dcli("step", "v.c:18"))
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    # step 1 is the current step in the card of the side view, then step 2: no suggestion line
    ok(dcli("goto", "1"))
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    at = lines.index("suggested change · +2 −1 ~1")
    assert lines[at + 1] == "view inline (auto) · <leader>wd view · <leader>wf flip" and lines[at - 1] == f"repo {repo.root.name}"
    ok(dcli("goto", "2"))
    lines = nv.exec_lua("return vim.api.nvim_buf_get_lines(_G.nvtour.state.card.buf, 0, -1, false)")
    assert not any(line.startswith("suggested change") for line in lines)
    # side view: the new lines are in the range, before the bottom rule; nothing on other steps
    ok(dcli("goto", "1"))
    bl = below(nv)
    assert [vtext(line).strip() for line in bl[6][:2]] == ["int extra = 0;", "int more = 1;"]  # no bar
    assert set(vtext(bl[6][2]).strip()) == {"─"}
    assert nv.exec_lua("return _G.nvtour.state.tour.steps[1].below") == 3
    ok(dcli("goto", "2"))
    assert not any(d["row"] < 9 and (d.get("virt_lines") or d.get("sign_text")) for d in dmarks(nv))


def test_the_collapsed_line_and_the_peek_of_a_suggestion(dcli, nv, gutter):
    ok(dcli("start", "Others"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    ok(dcli("step", "v.c:18", "--jump"))
    # another step is current: one line below l2 with the stats; nothing else (no strike, tint or sign)
    bl = below(nv)
    assert [vtext(content(line)) for line in bl[6]] == ["suggested: +2 −1 ~1"]
    assert strikes(nv) == [] and real_tints(nv) == [] and not any(d["row"] < 8 and d.get("sign_text", " ")[0] in "-+~" for d in dmarks(nv))
    assert nv.exec_lua("return _G.nvtour.state.tour.steps[1].below") == 0
    ns = nv.exec_lua("_G.nvtour.dispatch('peek', { n = 1 }); return vim.api.nvim_create_namespace('nvtour_peek')")
    buf = nv.exec_lua("return _G.nvtour.state.peek.buf")
    lines = nv.api.buf_get_lines(buf, 0, -1, False)
    at = next(i for i, t in enumerate(lines) if "╭ suggested +2 −1 ~1 " in t)
    body = [t.strip("│ ").rstrip() for t in lines[at + 1 :]]
    # the common indentation (4 cells) goes: each block has its old lines
    # (the real ones) and then its new lines; no context lines, "⋯" between blocks
    assert body[:6] == ["- int sum = a + b;", "- int diff = a - b;", "+ int sum = a * b;", "⋯",
                        "+ int extra = 0;", "+ int more = 1;"]
    marks = [m[3] | {"col": m[2]} for m in nv.api.buf_get_extmarks(buf, ns, [at + 1, 0], [at + 1, -1], {"details": True})]
    assert any(m["hl_group"] == "NvtourDiffDeleteText" for m in marks) and any(m["hl_group"] == "NvtourDiffSignDelete" for m in marks)
    marks = [m[3] for m in nv.api.buf_get_extmarks(buf, ns, [at + 3, 0], [at + 3, -1], {"details": True})]
    assert any(m["hl_group"] == "NvtourDiffAddText" for m in marks) and any(m["hl_group"] == "NvtourDiffSignAdd" for m in marks)
    nv.exec_lua("_G.nvtour.dispatch('peek', { n = 1 })")  # closes it


def test_the_view_of_a_suggestion(dcli, nv, split):
    ok(dcli("start", "Views"))
    r = json.loads(ok(dcli("--json", "step", "v.c:5-7", "--suggest", "-", stdin="\n".join(SUG) + "\n")))
    assert r["suggested"] == {"added": 2, "deleted": 1, "changed": 1, "view": "inline", "view_from": "auto"} and "diff" not in r
    assert status(dcli)["steps"][0]["suggested"] == r["suggested"]
    # auto: a rewrite of nine lines is a split (the same rule as for a diff)
    ok(dcli("step", "v.c:18-26", "--suggest", "-", stdin="\n".join(f"// line {i}" for i in range(9)) + "\n"))
    assert status(dcli)["steps"][1]["suggested"] == {"added": 9, "deleted": 9, "changed": 0, "view": "split", "view_from": "auto"}
    # the view of the step, the option and the key of the reader, in this order
    r = json.loads(ok(dcli("--json", "edit", "1", "--diff-view", "flip")))
    assert (r["suggested"]["view"], r["suggested"]["view_from"], r["diff_view"]) == ("flip", "step", "flip")
    r = json.loads(ok(dcli("--json", "edit", "1", "--diff-view", "")))
    assert (r["suggested"]["view"], r["suggested"]["view_from"]) == ("inline", "auto")
    ok(dcli("goto", "1"))
    nv.command("let g:nvtour_diff_view = 'split'")
    try:
        assert status(dcli)["steps"][0]["suggested"]["view_from"] == "option" and old_win(dcli) is None  # not drawn yet
        ok(dcli("goto", "2"))
        ok(dcli("goto", "1"))
        assert old_win(dcli)
        res = nv.exec_lua("return _G.nvtour.dispatch('diff_view', { mode = 'flip' })")
        assert res["ok"] and (res["view"], res["view_from"]) == ("flip", "key") and old_win(dcli) is None
    finally:
        nv.command("unlet g:nvtour_diff_view")
    # the key cycles inline -> split -> flip -> inline, auto drops the choice
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'inline' })")
    seen = [nv.exec_lua("return _G.nvtour.dispatch('diff_view', {})")["view"] for _ in range(3)]
    assert seen == ["split", "flip", "inline"]
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'auto' })")
    assert status(dcli)["steps"][0]["suggested"]["view_from"] == "auto"
    ok(dcli("step", "v.c:3", "--jump"))  # a step with no diff and no suggestion
    res = nv.exec_lua("return _G.nvtour.dispatch('diff_view', {})")
    assert not res["ok"] and "not a diff step" in res["error"]


@pytest.mark.parametrize("view", ["side", "inline"])
def test_a_block_that_ends_with_deleted_lines_gets_one_filler_per_line(dcli, nv, split, view):
    """A changed line, then two deleted lines, at the end of the range: the side that leaves the block
    after the pair has the rule of the range above its next line. That rule comes after the deleted
    lines, so they get fillers on the other side only, before its rule (in the side view both sides
    have a rule there, so the rules are on one row). It gave fillers on both sides when the rule
    counted as a line before the deleted lines."""
    nv.command(f"let g:nvtour_view = '{view}'")
    ok(dcli("start", "End"))
    sg_step(dcli, "v.c:5-7", ["    int sum = a + c;"])
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'split' })")
    tour, win = nv.current.window.handle, status(dcli)["split"]["win"]
    real = find_buf(nv, "/v.c").handle
    marks = dv_marks(nv, sg_buf(nv))
    if view == "side":  # a rule above line 5 and below line 7 of the real side too: 2 fillers for 6 and 7
        assert fills(dv_marks(nv, real)) == {} and fills(marks) == {5: 2}
    else:  # no rules on the real side: one filler next to the top rule, the bottom rule next to line 7
        assert fills(dv_marks(nv, real)) == {4: 1} and fills(marks) == {5: 1}
    (at6,) = [d for d in marks if d["row"] == 5 and d.get("virt_lines_above")]
    texts = [vtext(line) for line in at6["virt_lines"]]
    assert all("╱" in x for x in texts[:-1]) and "─" in texts[-1]  # the fillers, then the rule
    for b, a in ((5, 5), (6, 8), (7, 9)):
        assert screen_row(nv, win, b) == screen_row(nv, tour, a), (b, a)


def test_the_split_view_of_a_suggestion(dcli, nv, split):
    ok(dcli("start", "Split"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'split' })")
    tour, real = nv.current.window.handle, find_buf(nv, "/v.c").handle
    lines, tick = nv.api.buf_get_lines(real, 0, -1, False), nv.api.buf_get_var(real, "changedtick")
    win = status(dcli)["split"]["win"]
    assert f"split: open (win {win})" in ok(dcli("status"))
    # the tour window keeps the real buffer (the old side); the extra window is on its RIGHT, with the proposed file
    assert win_buf(nv, tour) == real and win_buf(nv, win) == sg_buf(nv) and nv.current.window.handle == tour
    assert nv.api.win_get_position(win)[1] > nv.api.win_get_position(tour)[1]
    assert nv.api.win_get_position(win)[0] == nv.api.win_get_position(tour)[0]
    assert wvar(nv, win, "nvtour_diff_old") is True and wvar(nv, tour, "nvtour_diff_old") is None
    assert nv.api.buf_get_name(sg_buf(nv)).endswith("nvtour://suggest/1/v.c")
    assert nv.api.buf_get_lines(sg_buf(nv), 0, -1, False) == proposed_of(5, 7, SUG)
    opts = {o: nv.api.get_option_value(o, {"buf": sg_buf(nv)}) for o in ("buftype", "bufhidden", "filetype", "modifiable", "swapfile")}
    assert opts == {"buftype": "nofile", "bufhidden": "hide", "filetype": "c", "modifiable": False, "swapfile": False}
    assert nv.api.get_option_value("smoothscroll", {"win": win}) and not nv.api.get_option_value("smoothscroll", {"win": tour})
    assert nv.api.get_option_value("winbar", {"win": win}) == "%#NvtourVia# suggested"  # the title of the window
    # the real buffer is never written
    assert nv.api.buf_get_lines(real, 0, -1, False) == lines and nv.api.buf_get_var(real, "changedtick") == tick
    assert not nv.api.get_option_value("modified", {"buf": real}) and lines == V_LINES
    # the tour window: the marks of the old side and the note, no virtual lines of new code
    assert all(new_rows(vl) == [] for vl in above(nv).values()) and below(nv) == {}
    assert real_tints(nv) == [4, 5] and strikes(nv) == []
    assert {r: s for r, s in signs(nv).items() if s[0] != " ▎"} == {4: ("-▎", "NvtourDiffSignDelete"), 5: ("-▎", "NvtourDiffSignDelete")}
    # the proposed window: the add tint, the words and "~" or "+" (as a sign of their own) on the new lines 5, 7, 8
    marks = dv_marks(nv, sg_buf(nv))
    assert sorted(d["row"] for d in marks if d.get("hl_group") == "NvtourDiffAdd") == [4, 6, 7]
    assert all(d["hl_eol"] and d["end_row"] == d["row"] + 1 and d["priority"] == 110 for d in marks if d.get("hl_group") == "NvtourDiffAdd")
    assert {d["row"]: d["sign_text"] for d in marks if d.get("sign_text")} == {4: "~ ", 6: "+ ", 7: "+ "}
    assert [(d["row"], d["col"], d["end_col"]) for d in marks if d.get("hl_group") == "NvtourDiffAddText"] == [(4, 16, 17)]
    rules = {(d["row"], bool(d.get("virt_lines_above"))): [vtext(line).strip() for line in d["virt_lines"]] for d in marks if d.get("virt_lines")}
    assert rules[(4, True)][-1].startswith("── suggested · 5-8 ─") and set(rules[(8, True)][0]) == {"─"}  # the rules of the range
    # the rows of the pairs (new line, real line) line up: l1, the unchanged line, and l2 + 1
    for b, a in [(5, 5), (6, 7), (9, 8)]:
        assert screen_row(nv, win, b) == screen_row(nv, tour, a), (b, a)
    # one view follows the other (the new side is the extra window now)
    nv.exec_lua("local w = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = 3, topfill = 0, lnum = 3 }) end)", tour)
    nv.exec_lua("_G.nvtour._dv_sync(...)", tour)
    assert view_of(nv, win)["topline"] == 3
    nv.exec_lua("local w = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = 6, topfill = 0, lnum = 6 }) end)", win)
    nv.exec_lua("_G.nvtour._dv_sync(...)", win)
    assert view_of(nv, tour)["topline"] == 7  # new line 6 (prod) is old line 7
    assert view_of(nv, tour)["topfill"] == 0 and screen_row(nv, win, 6) == screen_row(nv, tour, 7)
    # the cursor line of the tour window on its line in the proposed buffer: real line 7 is new line 6
    nv.api.win_set_cursor(tour, [7, 0])
    nv.exec_lua("vim.api.nvim_exec_autocmds('CursorMoved', {})")
    assert [d["row"] for d in dv_marks(nv, sg_buf(nv)) if d.get("hl_group") == "CursorLine"] == [5]
    # the folds of the tour window are mirrored (a closed fold of real lines 1-3 is the lines 1-3 here)
    nv.api.win_set_cursor(tour, [1, 0])
    nv.exec_lua("vim.api.nvim_win_call(..., function() vim.cmd('1,3fold') end)", tour)
    nv.exec_lua("_G.nvtour.dispatch('goto', { n = 1 })")
    assert nv.exec_lua("return vim.api.nvim_win_call(..., function() return vim.fn.foldclosed(2) end)", win) == 1
    # a jump to another step: the window closes and the proposed buffer stays (the step is the same)
    ok(dcli("step", "v.c:3", "--jump"))
    assert old_win(dcli) is None and not nv.api.win_is_valid(win) and dv_marks(nv, sg_buf(nv)) == []
    ok(dcli("goto", "1"))
    win = old_win(dcli)
    assert win and win_buf(nv, win) == sg_buf(nv)
    assert nv.api.buf_get_lines(real, 0, -1, False) == lines and nv.api.buf_get_var(real, "changedtick") == tick
    # --suggest '' closes the split and drops the proposed buffer
    ok(dcli("edit", "1", "--suggest", ""))
    assert old_win(dcli) is None and not nv.api.win_is_valid(win) and find_buf(nv, "nvtour://suggest/1/v.c") is None
    assert real_tints(nv) == [] and strikes(nv) == []


def test_the_flip_of_a_suggestion(dcli, nv, gutter):
    ok(dcli("start", "Flip"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    tour, real = nv.current.window.handle, find_buf(nv, "/v.c").handle
    tick, before = nv.api.buf_get_var(real, "changedtick"), drawn(nv)
    res = flip(nv)
    assert res["ok"] and res["flipped"] and res["message"] == "nvtour: suggested code" and flipped(dcli)
    assert "flip: suggested code" in ok(dcli("status"))
    # the tour window shows the proposed buffer, with the step on its range 5-8 (new lines)
    assert win_buf(nv, tour) == sg_buf(nv) and nv.api.buf_get_lines(sg_buf(nv), 0, -1, False) == proposed_of(5, 7, SUG)
    m = [d["m"] | {"row": d["row"], "col": d["col"]} for d in [{"m": x[3], "row": x[1], "col": x[2]} for x in ns_marks(nv, "nvtour_steps", sg_buf(nv))]]
    assert sorted(d["row"] for d in m if d.get("number_hl_group") == "NvtourNumberInfo") == [4, 5, 6, 7]
    assert {d["row"]: (d["sign_text"], d["sign_hl_group"]) for d in m if d.get("sign_text")} == {
        4: ("~▎", "NvtourDiffSignChange"), 5: (" ▎", "NvtourSignInfo"), 6: ("+▎", "NvtourDiffSignAdd"), 7: ("+▎", "NvtourDiffSignAdd")}
    assert sorted(d["row"] for d in m if d.get("hl_group") == "NvtourDiffAdd") == [4, 6, 7]
    assert [(d["row"], d["col"], d["end_col"]) for d in m if d.get("hl_group") == "NvtourDiffAddText"] == [(4, 16, 17)]
    assert not any(d.get("hl_group") in ("NvtourStrike", "NvtourDiffDelete") for d in m)  # nothing of the real side
    vl = {d["row"]: d["virt_lines"] for d in m if d.get("virt_lines_above")}
    assert list(vl) == [4] and any("Sum." in vtext(line) for line in vl[4])  # the note above the new l1
    assert [vtext(d["virt_text"]) for d in m if d.get("virt_text_pos") == "eol"] == ["  ← 1"]
    assert "(suggested)" in nv.exec_lua("return _G.nvtour.winbar()")
    # the real buffer has no marks of the step while it is not shown... (they stay: the step is drawn on it)
    assert drawn(nv) == before and nv.api.buf_get_var(real, "changedtick") == tick
    res = flip(nv)
    assert res["ok"] and not res["flipped"] and res["message"] == "nvtour: new code"
    assert win_buf(nv, tour) == real and not flipped(dcli) and drawn(nv) == before
    assert [d for d in ns_marks(nv, "nvtour_steps", sg_buf(nv))] == [] and "(suggested)" not in nv.exec_lua("return _G.nvtour.winbar()")
    assert nv.api.buf_get_lines(real, 0, -1, False) == V_LINES and nv.api.buf_get_var(real, "changedtick") == tick
    # a flip ends before the step changes, and with `--suggest ''`
    flip(nv)
    ok(dcli("edit", "1", "--suggest", ""))
    assert not flipped(dcli) and win_buf(nv, tour) == real and find_buf(nv, "nvtour://suggest/1/v.c") is None
    assert real_tints(nv) == [] and strikes(nv) == []


def test_an_edit_of_the_buffer_of_a_suggestion(dcli, nv, split):
    ok(dcli("start", "Edit"))
    sg_step(dcli, "v.c:5-7", SUG)
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'split' })")
    tour, real = nv.current.window.handle, find_buf(nv, "/v.c").handle
    win = old_win(dcli)

    def added():
        return sorted(d["row"] for d in dv_marks(nv, sg_buf(nv)) if d.get("hl_group") == "NvtourDiffAdd")

    assert added() == [4, 6, 7]
    # line 5 becomes what the suggestion has: the pair is gone, in both windows
    nv.api.buf_set_text(real, 4, 16, 4, 17, ["*"])
    time.sleep(0.45)
    assert status(dcli)["steps"][0]["suggested"] == {"added": 2, "deleted": 1, "changed": 0, "view": "split", "view_from": "key"}
    assert real_tints(nv) == [5] and added() == [6, 7] and strikes(nv) == []
    # a line out of the range: the proposed file follows it, and so does the step when it moves
    nv.api.buf_set_lines(real, 0, 0, False, ["/* top */"])
    time.sleep(0.45)
    new = nv.api.buf_get_lines(real, 0, -1, False)
    assert nv.api.buf_get_lines(sg_buf(nv), 0, -1, False) == new[:5] + SUG + new[8:]
    st = status(dcli)["steps"][0]
    assert (st["l1"], st["l2"]) == (6, 8) and old_win(dcli) == win and real_tints(nv) == [6] and added() == [7, 8]
    # a range that is not what the suggestion replaces any more: the diff shows it
    for r in (5, 6, 7):
        nv.api.buf_set_text(real, r, 4, r, 7, ["foo"])
    time.sleep(0.45)
    sg = status(dcli)["steps"][0]["suggested"]
    assert sg["deleted"] + sg["changed"] == 3 and real_tints(nv) == [5, 6, 7]
    assert nv.api.buf_get_lines(sg_buf(nv), 0, -1, False) == new[:5] + SUG + new[8:]
    # inline: the new lines follow the edit
    nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'inline' })")
    assert old_win(dcli) is None and any(new_rows(lines) for lines in list(above(nv).values()) + list(below(nv).values()))
    nv.api.buf_set_text(real, 5, 4, 5, 7, ["int"])
    nv.api.buf_set_text(real, 6, 4, 6, 7, ["int"])
    nv.api.buf_set_text(real, 7, 4, 7, 7, ["int"])
    time.sleep(0.45)
    assert real_tints(nv) == [6]  # only the line that is not in the suggestion (the changed pair is gone, line 5 was edited before)


def test_a_suggestion_never_changes_its_buffer(dcli, nv, split):
    ok(dcli("start", "Read-only"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    real = find_buf(nv, "/v.c").handle
    tick = nv.api.buf_get_var(real, "changedtick")
    for mode in ("split", "flip", "inline", "split"):
        nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = ... })", mode)
        if mode == "flip":
            assert flip(nv)["flipped"]
        assert nv.api.buf_get_lines(real, 0, -1, False) == V_LINES and nv.api.buf_get_var(real, "changedtick") == tick
        assert not nv.api.get_option_value("modified", {"buf": real})
    ok(dcli("edit", "1", "--suggest", "-", stdin="    int other = 0;\n"))
    ok(dcli("goto", "1"))
    assert nv.api.buf_get_lines(real, 0, -1, False) == V_LINES and nv.api.buf_get_var(real, "changedtick") == tick
    assert not nv.api.get_option_value("modified", {"buf": real})
    # the proposed buffer cannot be changed either
    assert not nv.api.get_option_value("modifiable", {"buf": sg_buf(nv)})


# (range, the suggestion, the pairs of a new line and a real line that must be on one row)
SG_CASES = {
    "change": ("v.c:5-7", SUG, [(5, 5), (6, 7), (9, 8)]),
    "top": ("v.c:5-6", ["    int first = 0;", V_LINES[4], V_LINES[5]], [(6, 5), (7, 6), (8, 7)]),
    "middle": ("v.c:5-7", [V_LINES[4], V_LINES[5], "    int mid = 0;", V_LINES[6]], [(5, 5), (6, 6), (8, 7), (9, 8)]),
    "deletion": ("v.c:5-7", [V_LINES[4]], [(5, 5), (6, 8)]),
}


@pytest.mark.parametrize("view", ["side", "inline"])
@pytest.mark.parametrize("case", list(SG_CASES))
def test_the_rows_of_a_suggestion_line_up(dcli, nv, split, view, case):
    nv.command(f"let g:nvtour_view = '{view}'")
    try:
        at, suggest, pairs = SG_CASES[case]
        ok(dcli("start", "Rows"))
        sg_step(dcli, at, suggest, "--note", "A note of the step.")
        nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'split' })")
        tour, win = nv.current.window.handle, old_win(dcli)
        assert win and win_buf(nv, win) == sg_buf(nv)  # the proposed file: the new side, on the right
        count = len(nv.api.buf_get_lines(sg_buf(nv), 0, -1, False))
        real_count = len(V_LINES)
        l1 = int(at.split(":")[1].split("-")[0])

        checked = []

        def check():
            top = view_of(nv, tour)["topline"]
            for b, a in pairs:
                if top <= a <= real_count and b <= count:
                    assert screen_row(nv, win, b) == screen_row(nv, tour, a), (b, a)
                    checked.append((b, a))

        check()
        for top in (1, max(1, l1 - 1), l1, l1 + 1):
            nv.exec_lua("local w, t = ...; vim.api.nvim_win_call(w, function() vim.fn.winrestview({ topline = t, topfill = 0, lnum = t }) end)", tour, top)
            nv.exec_lua("_G.nvtour._dv_sync(...)", tour)
            check()
        assert len(checked) >= 3 * len(pairs)
    finally:
        nv.command("let g:nvtour_view = 'inline'")


def test_the_marks_of_a_suggestion_in_the_flip_view(dcli, nv, gutter):
    ok(dcli("start", "Flip view"))
    sg_step(dcli, "v.c:5-7", SUG, "--note", "Sum.")
    inline = (strikes(nv), real_tints(nv), signs(nv))
    ok(dcli("edit", "1", "--diff-view", "flip"))
    # the view "flip" draws the marks of the real lines only (the proposed file is the other side of the key)
    assert (strikes(nv), real_tints(nv), signs(nv)) == inline and above(nv).keys() == {4}
    assert all(new_rows(lines) == [] for lines in above(nv).values()) and below(nv) == {}
    assert status(dcli)["steps"][0]["suggested"]["view"] == "flip"


def test_a_flip_after_a_split_keeps_the_winbar(dcli, nv, split):
    """The buffer of the extra window remembers the winbar of that window: the tour window must not get it."""
    bar = "%{%v:lua.nvtour.winbar()%}"
    ok(dcli("start", "Winbar"))
    sg_step(dcli, "v.c:5-7", SUG)
    ok(dcli("step", "v.c:18-26", "--diff", "base", "--diff-view", "split"))
    for n in (1, 2):
        ok(dcli("goto", str(n)))
        tour = nv.current.window.handle
        if n == 1:
            nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'split' })")  # the diff step is a split already
        assert old_win(dcli) and nv.api.get_option_value("winbar", {"win": tour}) == bar
        nv.exec_lua("_G.nvtour.dispatch('diff_view', { mode = 'flip' })")
        assert old_win(dcli) is None and flip(nv)["flipped"]
        assert nv.api.get_option_value("winbar", {"win": tour}) == bar
        assert not flip(nv)["flipped"] and nv.api.get_option_value("winbar", {"win": tour}) == bar
