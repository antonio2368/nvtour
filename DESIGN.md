# nvtour — design

`nvtour` lets an AI agent (Claude Code, Codex, houseofagents agents) give a **visual, read-only
walkthrough** of code inside the user's already-running Neovim. The agent explains a bug or a
concept in chat and, in parallel, drives the editor: jump to a range, highlight it, attach a short
comment as virtual text, fold away irrelevant code, show a read-only diff, and keep a side panel
with the step list and a longer markdown explanation. The user steps through with keys.

It is **not** a code editing or review tool. It never writes to a file buffer or to a file the user edits
(its own pin cache and `instances --prune` are the only file system writes).

## 1. Non-goals

- No edits, no accept/reject diffs, no diagnostics, no LSP.
- No spawning of nvim. If there is no suitable instance, the CLI says so and the agent asks the
  user to open one.
- No images in v1 (the user's terminal is alacritty, no kitty graphics protocol). Text diagrams are in §10; images are in §14.
- No MCP server in v1. The CLI is the product; MCP is a thin wrapper later.

## 2. Architecture

```
agent (Bash) ──► nvtour CLI (Python, stdlib) ──msgpack-RPC over unix socket──► running nvim
                     │                                                          │
                     │ loads once per nvim process                              ▼
                     └──────────────────────────────────────────────► nvtour.lua runtime (_G.nvtour)
                                                                      state, extmarks, panel, folds, diff tabs
```

- **Python CLI** (`nvtour/`): argument parsing, instance discovery and selection, path
  resolution, git access for diffs and ref steps, printing. Stateless except a small per-workspace pin cache.
- **Lua runtime** (`nvtour/lua/nvtour.lua`, shipped as package data): all editor state and all
  rendering. Every CLI command is **one** `nvim_exec_lua` round trip calling
  `_G.nvtour.dispatch(cmd, args)` so each operation is atomic from nvim's point of view.
- **Loading**: on every CLI run the client evaluates `return _G.nvtour and _G.nvtour.VERSION`.
  If it is missing or differs from the packaged version (the first 12 hex digits of the SHA-1 of the
  Lua source, passed to the chunk as its first vararg), the client sends the whole Lua source with
  `nvim_exec_lua`. Reloading must preserve existing state
  (`M.state = (_G.nvtour and _G.nvtour.state) or new_state()`). Keymaps and panel maps call
  `_G.nvtour.dispatch` at call time; after an upgrade during a tour the keys are re-installed.
- **Blocked nvim**: before the first request the client calls `nvim_get_mode()` (answered at once).
  If `blocking` is true (hit-enter or other prompt), the command is refused with exit 5 and "the
  command was not run"; otherwise nvim would queue the request and run it after the user answers.
- **Timeouts**: one budget (`--timeout`) for the whole command: connect, mode check, version check,
  runtime load and dispatch share it. A timeout error names the phase.
- **RPC client** (`nvtour/rpc.py`): a small msgpack-RPC client on the standard library (socket and
  struct), not pynvim. A command is a new process that sends 3 requests, so the start of the
  process is most of its time; the import of pynvim (asyncio, greenlet) took about 30 ms of the
  75 ms of a command. The deadline of the budget is the timeout of the socket, so no thread is
  needed. Strings are UTF-8 with `surrogateescape` both ways (as in pynvim); an ext value (Buffer,
  Window, Tabpage) is read as its handle. A request from nvim to the client (`rpcrequest`) gets an
  error response, and a notification is skipped, so nvim never waits for the client.
- **Return protocol**: `dispatch` always returns a table `{ ok = true, ... }` or
  `{ ok = false, error = "message" }`. Lua errors are caught with `pcall` and converted to the
  error form. Python maps `ok = false` to exit code 5 and prints the message to stderr.

Dependencies: Python ≥ 3.11, Neovim ≥ 0.10 (user has 0.12.4). The tests also need `pytest` and `pynvim`
(the test extra), to look at the state of the test nvim.

## 3. Instance discovery and selection

### Socket enumeration

Neovim ≥ 0.7 starts an RPC server per instance at `stdpath('run')/nvim.<pid>.0`. Scan, in order:

1. `$XDG_RUNTIME_DIR/nvim.*.0`
2. `/tmp/nvim.$USER/*/nvim.*.0`
3. `/tmp/nvim.*.0`

For each socket: parse `<pid>` from the filename. If `/proc/<pid>` does not exist, or
`/proc/<pid>/comm` is not `nvim*` (a reused pid), mark **stale** and skip (do not delete;
`nvtour instances --prune` may unlink stale sockets, nothing else does, and only Unix sockets owned
by the user). Otherwise **probe** with an RPC call, 2 s timeout, all sockets in parallel. The probe
first calls `nvim_get_mode()`: an nvim that waits for input is **blocked**. Otherwise one `exec_lua`
returns:

```lua
{ pid = vim.fn.getpid(), cwd = vim.fn.getcwd(), version = vim.version(),
  buffers = <listed, named buffers, realpath'd, max 200>, tabpages = #vim.api.nvim_list_tabpages(),
  id = <the nvtour ID, see below; "" when the claim failed> }
```

The probe runs the ID chunk (`nvtour/lua/nvtour_id.lua`) first, in a `pcall`.

A socket that fails the probe (connection refused or timeout) is reported as `unresponsive`.

### Workspace

`W` = `--workspace DIR` if given, else `git rev-parse --show-toplevel` of the CLI's cwd, else the
cwd. Always `os.path.realpath`. Git worktrees resolve naturally to their own toplevel. In a submodule,
`W` is the toplevel of the outermost superproject (`git rev-parse --show-superproject-working-tree`), so a
command run from inside a submodule keeps the workspace of the repository that holds it.

### Score (per live instance)

| condition | score |
|---|---|
| `realpath(cwd) == W` | 100 |
| `W` is an ancestor of `cwd` (nvim opened in a subdir) | 80 |
| `cwd` is an ancestor of `W` (nvim opened in `~/projects`) | 60 |
| otherwise, any listed buffer path under `W` | 40 |
| none (or empty cwd) | 0 |

Pick the unique highest score > 0. If exactly one live instance exists, pick it even with score 0
(`kind = "only instance"`, with a note on stderr). Ties, or several instances that all score 0 →
not selectable. If no instance is live but some are blocked → exit 5 (ask the user to answer the
prompt).

### nvtour ID

A short word (`otter`, from a built-in list of about 200 short nouns, the same list as the deck reader's IDs)
that names one live nvim, so the user can tell the agent which nvim to use: `<leader>wi` copies
`Use nvtour nvim otter.`, and the agent runs `nvtour attach otter`.

- The chunk `nvtour/lua/nvtour_id.lua` claims the word, keeps it in `g:nvtour_id`, installs the key and
  returns the ID. It runs in each discovery probe, before the runtime when the runtime loads, and (optional)
  from `init.lua` with `pcall(dofile, PATH)` after `mapleader` (`nvtour doctor` prints the line). It is
  idempotent: a second run keeps the ID.
- A claim is `<base>/ids/<word>` holding the pid, created with an exclusive create (`uv.fs_open(path, "wx")`).
  `<base>` is `$XDG_RUNTIME_DIR/nvtour` (fallback `~/.cache/nvtour`), as for the pins. A claim whose pid is not
  a live nvim (`kill(pid, 0)`, and `/proc/<pid>/comm` starts with `nvim` when readable) is stale and is taken
  over; an empty claim younger than 5 s is being written and is not taken. When all words are claimed, the
  words get a digit (`otter2`).
- The chunk keeps `g:nvtour_id` when its claim is still ours (or can be made again), else it claims a word
  from a random start in the list. A `VimLeavePre` autocmd (augroup `nvtour_id`) removes the claim when it
  holds our pid.
- The key is `g:nvtour_keys.id` (default `<leader>wi`; `""` for none), normal mode, set only when free (one
  warning, `g:nvtour_id_key_warned`). Its `desc` starts with `nvtour id`; a later run sees the key as ours and
  does not set it again. It puts the line in the unnamed register and, when `has('clipboard')`, in `+`.
- `instances` lists the ID first; `attach ID` selects the live instance with that ID (exit 3 with the
  live instances when none has it); `status` has `id`. An argument of `attach` that matches `[a-z]+[0-9]*`
  and is not an existing path is an ID.

### Precedence of socket choice

1. `--socket PATH`
2. `$NVTOUR_SOCKET`
3. `$NVIM` (set automatically inside an nvim terminal; if the agent runs inside that nvim, that is
   the instance, regardless of score)
4. pinned socket for `W` from the cache, if still alive
5. discovery + score

### Pin cache

`$XDG_RUNTIME_DIR/nvtour/<sha256(W)[:16]>` (fallback `~/.cache/nvtour/`) containing
`{"socket": PATH, "pid": PID or null}` (plain-text pins of 0.1 are still read). The pid is stored only
when `/proc/<pid>` exists, so a custom socket name (`--listen`) or an nvim in another pid namespace
(socket mounted into a container) is validated by existence alone. Written atomically by
`nvtour attach` and by a successful automatic selection. `nvtour attach --clear` removes it. A dead
pinned socket is ignored and removed. `attach SOCKET` probes that socket directly and only pins a
live instance.

### Exit codes

| code | meaning | stderr content |
|---|---|---|
| 0 | ok | |
| 2 | usage error | argparse message (or invalid `--timeout`/`--context`, stdin is a terminal, a bad tour file: §15) |
| 3 | no unique match, or no live nvim with the given ID | table of live instances (ID, pid, score, cwd) + hint: ask the user for the nvtour ID (`<leader>wi` copies it), then `nvtour attach <id>` |
| 4 | no live nvim at all, or `--socket` path missing | `no running nvim found; open nvim in <W> and retry` / `socket not found: P` |
| 5 | RPC failure or timeout, nvim waiting for input | message with the phase; `waiting for input ... not run` |
| 6 | bad file / range (file missing, L1 > L2, beyond EOF, `--expect` mismatch, a step at its own diff base); `marks --wait` without a mark | message (`no marks after S s`) |

The agent relays 3/4 messages to the user verbatim. With `--json` every failure (also usage errors)
prints `{"ok": false, "code": N, "error": "..."}` on stdout. Unexpected exceptions become one line
(`OSError` → 6, others → 5), never a traceback.

## 4. CLI reference

Global flags (before the subcommand): `--socket PATH`, `--workspace DIR`, `--json`,
`--timeout SECONDS` (default 5). Paths in arguments are resolved relative to the CLI's cwd, then
`realpath`'d before being sent to nvim.

```
nvtour instances [--prune]
nvtour attach [ID|PID|SOCKET] [--clear]
nvtour where
nvtour marks [--wait SECONDS] [--clear]
nvtour open FILE[:LINE[-END][:COL]] [--flash SECONDS]
nvtour start [TITLE] [--sheet SHEET]
nvtour step FILE:L1[-L2] | FILE:/TEXT/... [--ref GITREF] [--diff GITREF] [--diff-view inline|split|flip]
            [--note TEXT | --note -] [--label TEXT] [--role ROLE]
            [--expect TEXT]... [--part AT [--part-text TEXT]]... [--via TEXT] [--from N]
            [--suggest TEXT | --suggest -] [--at N]
            [--sheet SHEET#STEP] [--jump | --no-jump]
nvtour step L1[-L2] | /TEXT/... --diagram NAME [the same options]
nvtour edit N [FILE:L1[-L2] | FILE:/TEXT/... [--ref GITREF] | L1[-L2] | /TEXT/... --diagram NAME] [--note TEXT | --note -]
            [--diff GITREF|''] [--diff-view inline|split|flip|''] [--label TEXT] [--role ROLE] [--expect TEXT]... [--part AT [--part-text TEXT]]... [--via TEXT] [--from N]
            [--suggest TEXT | --suggest -] [--sheet SHEET#STEP] [--jump]
nvtour remove N
nvtour apply [FILE | -] [--append] [--check] [--no-jump]
nvtour chapter NAME [--at N] | nvtour chapter --remove N | nvtour chapter --list
nvtour goto N | nvtour next | nvtour prev | nvtour first | nvtour last
nvtour status
nvtour focus FILE:L1-L2 [L3-L4 | /TEXT/... ...] [--context N] [--dim]
nvtour focus --steps [FILE] [--context N] [--dim]
nvtour unfocus [FILE]
nvtour diff FILE (--ref GITREF | --file PATH | --stdin) [--title TEXT]
nvtour diff-close
nvtour diagram NAME [FILE|-] [--format mermaid|dot|easy|text] [--link TEXT=FILE:L1[-L2] | TEXT=FILE:/TEXT/...]... [--ascii]
               [--header N] [--split above|below|left|right|full] [--no-show]
nvtour panel [TEXT | --file PATH | -] [--toggle] [--clear]
nvtour clear [--keep-buffers]
nvtour doctor
```

Range syntax: `path:L1` (single line), `path:L1-L2` or `path:L1,L2`; `path:L:COL` is accepted and the
column is ignored (unless a file literally named `path:L` exists). `focus` takes one file and one or
more ranges; extra bare `L3-L4` arguments apply to the same file. With `--steps` the argument is a plain
FILE (or none) and a range is exit 2 (§8, "Focus from the steps").

**Ranges by text.** A range can be named by the text of its lines (plain text, not a regex):

```
FILE:/TEXT/                 the line that contains TEXT
FILE:/TEXT/+N               that line and N lines after it
FILE:/TEXT/-N               N lines before that line, and the line (stops at line 1)
FILE:/TEXT/-N+M             N lines before it to M lines after it; `-N..+M` is the same
FILE:/START/../END/         from the START line to the first END line at or after it, inclusive
FILE:/TEXT/@N               the N-th line with TEXT (from 1)
FILE:/TEXT/~L               the line with TEXT nearest to line L (a tie: the earlier line)
FILE:/TEXT/@N+2, FILE:/A/@2-1../B/+1  combined: @N or ~L after START (not both), -N next, +N last
```

Grammar after the file: `/START/ [@N | ~L] [-N] [../END/] [+N]`; `-N` goes on the `START` line and
`+N` on the last line, so it is the end of `END` too. `END` is searched from the `START` match, not
from the `-N` line. `/TEXT/-N..+M` (no `END`) is read as `/TEXT/-N+M`: agents write that form. `\/` is a slash in `TEXT`; other backslashes are literal. `TEXT` and `END` are not
empty. The parse rule (`ranges.parse_spec`): a spec is a text range when it has a `:/` and the rest
after it reads as a well formed query. The first such `:/` splits, so `TEXT` can contain `:`
(`a.cpp:/Cache::get/`) and a path can contain `:/` (the candidates are tried from the left). With no
such `:/`, the old rules apply (`FILE:L1[-L2]`, `L1,L2`, `L:COL`, last `:` splits). A bad text range
(for example a missing closing `/`) is exit 6 with the reason. A slash in `TEXT` that is not
escaped can be read as the end of the text, or as another `:/` split: write `\/`.

Errors are exit 6: several lines match and there is no `@N` or `~L` (the message lists the matching
lines, at most 10, as `  N| text`); no match (`text 'T' not found in FILE (N lines)`); `@N` beyond the
number of matches; `END` not found at or after the `START` line. The resolved lines go through the
normal range checks (`+N` beyond the end of the file is exit 6).

Python (`ranges.py`): `parse_spec(spec) -> Spec(path, l1, l2, query)` (numbers or `query`, never both),
`query = { start, end, minus, plus, nth, near }` (`end`, `nth` and `near` are None when absent);
`parse_file_range` is built on it and refuses a query; `parse_range_or_query(text)` is for the extra
`focus` arguments and for `--diagram` steps; `format_query` gives the canonical text (the field
`resolved_from`); `resolve_query(lines, query, name)` is the Python twin of the Lua function. The two
resolvers are small and run on the same table of cases in `tests/test_query.py` (same results, same
messages). `cli.location()` sends `query` (without the absent keys: nested nils do not survive
msgpack) and `resolved_from` instead of `l1` and `l2`.

### Commands

- **instances** — prints one line per socket: `id  pid  state(live|stale|unresponsive|blocked)  score
  cwd (#buffers)` (`-` for no ID). With `--prune` unlinks stale sockets (Unix sockets owned by the user only).
- **attach** — selects and pins an instance. With no argument runs selection; prints
  `attached: ID  pid P  socket S  cwd C  (exact match|subdir|parent|buffers|by ID)`. It also loads the Lua runtime
  in that nvim (§5, "Marks": the mark keys are installed when the runtime loads); when that fails it prints
  `warning: could not load the nvtour runtime: ...` on stderr and still pins.
- **where** — context for "point and ask", read from the user's file window (the current window,
  or the previous one when the current window is a terminal, the panel or another special window):
  `file:line:col` (with ` @REF` when the window shows a ref step buffer; `file` is then the real path
  and `ref`/`sha` are set), mode, buffer flags (`modified`, `buftype`, `changedtick`), visible range
  `top-bottom`, window cwd, and the selection `{live, kind = char|line|block, l1, c1, l2, c2, text,
  truncated}`: live in visual mode, else the previous `'<`/`'>` selection. Char and block selections
  give the exact text (`getregion()`); at most 200 lines and 64 KiB.
- **marks** `[--wait SECONDS] [--clear]` — the places that the user marked with `<leader>wm` (§5, "Marks"),
  in the order they were made. One entry per mark, in the form of `where`:
  `N. FILE:L1-L2 [@REF] [(lines deleted)] (AGE) ["comment"]` (`diagram NAME:L1-L2` on a diagram), then up to
  5 lines of the saved text with 5 spaces in front, then `...` when there are more lines (or the text was
  cut). AGE is `N s ago`, `N min ago` or `N h ago`. No marks: `no marks`, exit 0. `--json`: `{ok, marks =
  [{n, file, ref, sha, diagram, l1, l2, kind = char|line|block, text (all lines), truncated, comment, at,
  age, deleted}], count, now}`. `--clear` removes the marks in the same Lua call that returns them (so what
  is printed is what is removed; marks made later stay). `--wait S` first polls `marks_count` every 0.5 s,
  each time with a new short RPC (own connection, `--timeout`, the check for a nvim that waits for input),
  and goes on when the count is more than 0; after S seconds it is exit 6 with `no marks after S s`. This is
  `run_marks` in `cli.py`; the call itself is the normal `run_remote`. While a `vim.ui.input` prompt of
  `<leader>wM` is open, nvim waits for input and every call fails with exit 5 (as for any prompt).
- **open** `FILE[:LINE[-END][:COL]]` — for a link that the user clicked outside nvim (for example a terminal
  hyperlink): opens FILE at LINE and COL (1-based; clamped to the file) as a normal listed buffer in the
  user's file window (the current window when it shows FILE, else the window that `tour_win` picks),
  sets the jumplist mark first (`<C-o>` goes back), makes that window current and opens folds at the
  cursor. Lines LINE to END (only LINE without END) flash with `NvtourFlash` for `--flash SECONDS`
  (default 2, 0 = off), so the eye finds them. A FILE that exists as given wins over the `:LINE:COL` split. The workspace is the one of FILE,
  not of the cwd (`--workspace` overrides it); the pin is read but never written. Prints `opened
  FILE:LINE:COL (pid P)`; a missing file is exit 6. This is `run_open` in `cli.py` and `H.open` in the
  runtime. It is the only command that moves the user's focus on purpose: it does not follow
  `nvtour_steal_focus`.
- **start** — resets any existing tour (same as `clear` but keeps the panel if open), sets the
  title, creates a fresh quickfix list, installs keymaps. `step` without a prior `start` implicitly
  starts an untitled tour. `--sheet SHEET` sets the sheet of the tour (§6, "Sheet link"); the id is
  checked (exit 2) and the output ends with `  ↔ sheet SHEET`.
- **step** — appends a step (see §6), or inserts it with `--at N`. Only the first step of a tour
  jumps (so a finished tour is at step 1); `--jump` forces a jump, `--no-jump` suppresses it for the
  first step. Prints `step N/N: file:L1-L2 [role] label` and the first highlighted line
  (`  L1| text`). `--expect TEXT` fails with exit 6 unless `TEXT` occurs in the range; it can be
  given more than one time, then each text must occur (the error names the first one that does not,
  and tells where it is in the file: `; it is on lines 231, 400` (at most 3, the nearest first) or
  `; it is not in the file`; in `edit` the new list replaces the old one, `''` removes it).
  `--part AT` (repeated) gives the parts of the step (§6, "Parts"): `L1[-L2]` or a text range (`old:AT` is on the
  old side of a diff step, §6, "Diff steps"), which
  Python parses (`part_args`: `{l1, l2}` or `{query}`, with `spec` = AT) and Lua resolves in the lines
  of the step; `--part-text TEXT` (argparse action `PartText`) adds the expression of the `--part`
  before it (exit 2 without one, or for a second text). In `edit` the new list replaces the old one,
  `--part ''` removes it. `--note -`
  reads the note from stdin (lets agents pass multi-line text with a heredoc). A step is added only
  after it rendered (and jumped); on an error nothing of it remains. `--ref GITREF` puts the step on
  the file as it is at that git ref, not on the working tree (§6, "Steps at a git ref"); the output
  then shows the location as `file:L1-L2 @GITREF`. `--via TEXT` is the link to the step: why the
  tour goes there from the step before it, or from step N with `--from N` (§6, "Links between
  steps"). `--from N` with a step number that does not exist is exit 6. `--diff GITREF` shows the range
  against the file at that ref, the old and the new code in one step (§6, "Diff steps"); `--diff-view
  inline|split|flip` sets its view (default: chosen from the shape of the change). The output then has
  `  Δ GITREF +A −D ~C` at the end of the line of the step (`(new file)` after it when the file is not at the
  ref). `--diff` with `--diagram` or `--suggest`, `--diff-view` without `--diff` or `--suggest`, a bad view
  and a part `old:...` without `--diff` are exit 2; an unknown ref, and a `--ref` that is the same commit as
  the `--diff`, are exit 6. `--diff ''` on `step` is exit 2. `--suggest TEXT|-` is the
  code that would replace the range (§6, "Suggested code"): it is shown as a diff on the lines of the range,
  and `--diff-view` sets its view too. `--note -` and `--suggest -` together
  is exit 2 (only one can read stdin). `--sheet SHEET#STEP` links the step to a step of a `sheet`
  canvas (§6, "Sheet link"); the output then ends with `  ↔ sheet SHEET#STEP`.
- **edit / remove** — change or delete step N; all steps are renumbered and rendered again. A new
  location replaces the old one completely: `FILE:L1[-L2]` alone puts the step on the working tree,
  `FILE:L1[-L2] --ref GITREF` on that ref. `--ref` without a location is a usage error (exit 2).
  `edit --diff GITREF` adds or changes the diff of the step (no location is needed: the file of the step is
  used), `--diff ''` removes it, and `--diff-view ''` removes the view of the step. `--diff ''` and `--suggest ''`
  also remove the view of the step (unless the same call has `--diff-view`), because the view has no meaning
  without them; `--suggest ''` also drops the proposed file of the suggestion (§6, "Suggested code"). A new location keeps the
  diff: the CLI reads the base again for the new file, at the commit of the diff. To know the file and the
  diff of the step, `edit` first asks nvim (`step_base`, one more RPC call; §12 rule 5).
  `edit --sheet SHEET#STEP` changes the sheet link, `--sheet ''` removes it. Links stay with their
  steps when the steps are renumbered; `edit` without `--sheet` keeps the link.
- **apply** — a whole tour from a TOML or JSON file (§15): by default a new tour (as `start`), then the
  diagrams, the focus, the steps and the panel text of the file, then one jump to step 1 (`--no-jump`: none).
  `--append` adds the steps to the current tour instead (a `title` or `sheet` in the file is exit 2; `from`
  numbers are the ones of the final tour; it jumps to the first new step). `--check` does all the checks and
  prints the resolved steps with the prefix `ok ` and `check: N steps ok`, and changes nothing. Everything is
  checked before anything changes: a failure is exit 6 (exit 2 for the form of the file) with the entry in
  front of the message (`step[4]: ...`) and the old tour stays. Reads stdin for `-` (the default) and refuses
  a terminal (exit 2).
- **chapter** — a heading in front of a step (§5, "Chapters"; §7; §11). `chapter NAME` is pending: it
  takes the next step that is added, at any place (also with `step --at`). `--at N` puts it in front of
  step N; N equal to steps + 1 is pending and a larger N is exit 6 (like `step --at`). Another chapter at
  that step gets the new name (at most one chapter starts at a step, and one is pending). `--remove N`
  removes the chapter that starts at step N (N = steps + 1: the pending chapter) and is exit 6 when there is
  none. `--list` prints the chapters in tour order. Each action prints one line: `chapter "Name" at step 3`,
  `chapter "Name" pending (next step)` (with `, replacing "Old"` when a name was replaced), `removed chapter
  at step 3`, `removed pending chapter`; `--list` prints one `chapter ...` line per chapter, or `no chapters`.
  `--json` has `name`, `step` (a number, `null` when pending), `pending`, `replaced`, `removed` and the
  list `chapters = [{ name, step }]`. The name is cut to one line (white space becomes one space). Exactly
  one of NAME, `--remove` and `--list` is needed (exit 2), and `--at` goes with NAME only.
- **goto / next / prev / first / last** — move the current step (wraps at ends is **not** desired;
  clamp and say `already at last step`). `prev` before any jump goes to step 1. Prints the same
  lines as `step`. A lost step (§6, "Steps follow edits") makes `goto` fail with exit 6;
  `next`, `prev`, `first` and `last` skip it.
- **status** — the tour (title, steps, current), focus (with `from_steps`), panel, diff tabs and installed keys. Read only.
  A diff step has the line `Δ diff @REF (sha12[, new file]): +A −D ~C, view VIEW (FROM)` below it (no stats when
  the step is lost); `--json` has `diff` (`ref`, `sha`, `missing`, `o1`, `o2`, `added`, `deleted`, `changed`,
  `view`, `view_from`) and `diff_view` (the key of the step) per step. The `diff` object is in the result of `step`,
  `edit`, `goto` and the other step commands too. A step with a suggestion has the line
  `+ suggested: N lines, +A −D ~C, view VIEW (FROM)` (no stats when the step has no lines, for example when it is
  lost), and `--json` has `suggest` (the lines) and `suggested` (`added`, `deleted`, `changed`, `view`, `view_from`;
  the three counts are absent then) per step and in the result of `step`, `edit`, `goto`. `split` (`{ win, step }`; the line `split: open (win W)`) is there
  while the extra window of a split view is open, and `flipped` (the line `flip: old code @REF`, or
  `flip: suggested code`) while the current step is flipped (§6, "Diff steps: the split view" and "Diff steps: flip").
  Steps follow the edits of the user (§6, "Steps follow edits"): the lines are the current ones, a
  step that moved shows `(was L1-L2)`, a step whose lines were deleted shows `(lost: reason)`, and
  `modified: a.cpp, b.cpp` lists the files whose buffer differs from disk (`modified_files` and
  per step `modified`, `orig_l1`, `orig_l2`, `lost`, `lost_reason` in `--json`).
  A step with a sheet link has `sheet` (`SHEET#STEP`) in `--json` and `↔ sheet SHEET#STEP` in the text;
  `tour_sheet` and the line `sheet: SHEET` show the sheet of the tour. `chapters = [{ name, step }]` is
  in `--json` (`step` is `null` when pending); the text has a line `## Name` before the step that starts the
  chapter, and `## Name (pending: the next step added)` at the end for a pending chapter.
  `follow` (`--json`, true or false) tells if the follow mode is on (§6, "Follow the cursor"); the text has
  the line `follow: on` only then. `marks` (`--json`, a number) is the number of marks of the user (§5, "Marks");
  the text has the line `marks: N` only when N is more than 0. `mark_keys` (`--json`) has the installed keys of
  the marks; `keys` has only the keys of the tour.
- **focus / unfocus** — §8.
- **diff / diff-close** — §9.
- **diagram** — renders a diagram into a read-only buffer that steps can point to (`step --diagram`);
  §10.
- **panel** — §7. `TEXT`, `--file`, or `-` replaces the free markdown section. `--toggle`
  shows/hides the window. `--clear` empties the free section.
- **clear** — removes everything nvtour created: extmarks, signs, folds (restoring fold options),
  dim, diff tabs, panel window and buffer, keymaps, the nvtour quickfix items. Buffers that were
  loaded stay loaded; the ones nvtour added to the buffer list are unlisted again unless shown,
  modified, or `--keep-buffers`. Prints `cleared`.
- **doctor** — checks: nvim on PATH (optional), runtime dirs scanned,
  live/stale sockets, selected instance, version of that nvim ≥ 0.10, Lua runtime version loaded in
  it. The exit code is the code of the first failed required check (selected instance,
  nvim version, connection). The check `sheet command` is informational (never fails the command):
  it says whether `vim.g.nvtour_sheet_cmd` (default `sheet`) is executable in the selected nvim.

`--json` makes every command print a single JSON object instead of text (the `dispatch` return
table plus `socket`, `pid`, and `warnings` when there are any). Without `--json`, warnings are
printed on stderr as `warning: ...`.

## 5. Lua runtime: state

```lua
M.VERSION = (...) or "dev" -- source hash passed by the client
M.state = {
  tour = { title = "", steps = {}, current = 0, qf_id = nil, chapters = {} },
  ns_steps = nvim_create_namespace("nvtour_steps"),
  ns_focus = nvim_create_namespace("nvtour_focus"),
  ns_panel = nvim_create_namespace("nvtour_panel"),
  panel = { buf = nil, win = nil, text = {}, user_closed = false, line_map = {} },  -- line_map: panel line -> step
  focus = { [bufnr] = { ranges = {...}, dim = bool, file = path,
                        saved = { [winid] = { foldmethod=, foldenable=, foldlevel=, foldminlines= } },
                        anchors = { { id, tail } ... },  -- nil for a focus from the steps
                        from_steps = { context = n, dim = bool },  -- nil for a plain focus
                        ref = "v1" } },  -- file at a git ref (a focus from the steps only)
  pending_folds = { [winid] = { [bufnr] = saved fold options } }, -- restored on BufWinEnter
  diff_tabs = { tabpage handles },
  keymaps = { [lhs] = true },  -- the lhs of every key that we mapped (tour keys and mark keys)
  keys = { [action] = lhs },  -- the keys of the tour that were installed (KEYS.tour)
  keymaps_installed = false,  -- the tour keys are installed
  workspace = nil,  -- W, passed from Python (paths in the panel are relative to it)
  warned = {},  -- keys that gave a warning already (one warning per key)
  mark_keys = { [action] = lhs },  -- the keys of the marks that were installed (KEYS.always)
  mark_keymaps_installed = false,  -- the mark keys are installed
  marks = { { id, buf, file, ref, sha, diagram, l1, l2, kind, text, truncated, comment, at, extmark, tail } },
  ns_marks = nvim_create_namespace("nvtour_marks"),  -- the extmark and sign of each mark (§5, "Marks")
  mark_seq = n,  -- the id of the next mark
  tour_win = winid,           -- last window used for the tour
  added_bufs = { [bufnr] = true }, -- buffers nvtour added to the buffer list
  ns_flash = nvim_create_namespace("nvtour_flash"),
  flash = { buf = bufnr, seq = n },  -- the last flash; a newer one cancels its timer
  winbars = { [winid] = the window's own local 'winbar' },  -- restored by clear
  refs = { [sha .. ":" .. file] = { buf, file, rel, ref, sha, lines } },  -- ref step buffers, and the base lines of diff steps
  dv_cache = { [bufnr] = { tick, by = { [base key] = hunks }, lines } },  -- the diffs of a buffer (§6, "Diff steps")
  dv_override = {},  -- weak keys: [step] = the diff view that the user chose with the key; cleared with the tour
  dv_sg = {},  -- weak keys: [step] = { tick, l1, l2, suggest, old, lines, hunks, buf, syntax }: the proposed file of a suggestion (§6, "Suggested code")
  ns_dv = nvim_create_namespace("nvtour_dv"),  -- the marks and fillers of the split view (§6, "Diff steps: the split view")
  dv_split = nil,  -- { win, tour_win, step, buf, new_buf, side, real, group, expect, anchors, cursor }: the extra window of the split view
  dv_flip = nil,  -- { step, win, shadow }: the tour window shows the old code of the step (§6, "Diff steps: flip")
  ns_diagram = nvim_create_namespace("nvtour_diagram"),  -- the colours of diagram lines and links
  diagrams = { [name] = { name, file, buf, lines, header, links = { { text, file, l1, l2 } } } },  -- §10
  diagram_split = nil,  -- the last `diagram --split` (§10)
  sheet_pending = {},  -- { timer, step }: the debounced `sheet goto` (§6, "Sheet link")
  ns_anchor = nvim_create_namespace("nvtour_anchor"),  -- one extmark per step (§6, "Steps follow edits")
  attached = { [bufnr] = true },  -- buffers with our nvim_buf_attach
  sync_timers = { [bufnr] = uv timer },  -- the debounced sync after an edit
  reloaded = { [bufnr] = true },  -- the content was replaced; the steps are anchored again
  follow_timers = { [winid] = uv timer },  -- the debounced check of the follow mode (§6, "Follow the cursor")
  follow_jump = { win, buf, line },  -- where the last jump put the cursor; the follow check ignores it
  peek = { win, buf, step, group, maps },  -- the open peek float (§6, "Peek a step"); {} when there is none
  anims = { [winid] = { finish } },  -- the animation that runs in the window (§6, "Animation")
  animate = nil,  -- true or false from the animate key or :NvtourAnimate; nil: vim.g.nvtour_animate
}
```

Each step: `{ n, file, buf, l1, l2, role, label, note, expect, parts, via, from, suggest, sheet, ref, sha, diagram, diff, diff_view,
extmark_ids = {}, anchor, anchor_buf, lost, lost_reason, orig_l1, orig_l2, query, resolved_from, dv_tick }`.
`anchor` is the id of the anchor extmark (in `ns_anchor`, in buffer `anchor_buf`); a step on a diagram has none.
`l1` and `l2` are the lines that the anchor had at the last sync. `lost` is true when the lines of
the step are gone, and `lost_reason` says why. `orig_l1` and `orig_l2` are the lines that the agent
gave. `query` is the text range that gave the lines (nil when the agent gave numbers) and
`resolved_from` its text (`/TEXT/...`, the field of the same name in the step result); both are kept
but not used after the step was made. A step made by an older runtime has none of these fields; every
use of them accepts `nil`.
`diagram` is the name of the diagram of a step on a diagram (§10), else nil.

### Chapters

`tour.chapters = { { name, step = <step table> | nil } }`. A chapter is a heading in front of a step; it
holds that step and the steps after it up to the next chapter. The steps before the first chapter are in
no chapter. Like `from`, a chapter points at the step table, so an insert or a remove needs no
renumbering. The list is in tour order, pending chapter (no `step`) last; `sort_chapters()` restores the
order when a pending chapter takes a step. At most one chapter starts at a step and one is pending
(`set_chapter(name, step)` replaces the name). When a step is removed, its chapter moves to the step now at
that index; with no such step, or when that step starts a chapter already, it is dropped. `start`
and `clear` set a new list. `set_chapter(name, step)` is also `M.set_chapter` for other code (the
batch `apply`). A tour made by an older runtime has no `chapters` field: `chapters()` creates it on
first use, so a reload during a tour is safe.

**Heading above the step.** `arrival_lines(step, width, chapter_only)` puts the line `## Name` first
(`NvtourPanelChapter` for the `## ` and the name, which are two chunks) when `chapter_at(step)` is a
chapter and the step is not lost. This is for every chapter start, not only when the chapter changes,
because a chapter start is structure, not a transition. The current step gets it before the `◇` and
`↔ sheet` lines, in the same frame or band. A step that is not current gets only this line
(`chapter_only`), above its collapsed note (or alone, when it has no note); the `◇` and sheet lines stay
for the current step. The name is cut with `clip_chunks` to the note width (`…`), so the heading is one
line. `peek.lines` keeps the heading first and adds its `◇` line after it. The line depends on the
chapters, so `H.chapter` calls `rerender_all()` after `set_chapter` and `drop_chapter`; `step`, `remove` and
`apply` do it already (a pending chapter takes its step before that call).

`]c` and `[c` (`next_chapter`, `prev_chapter`) use the first step of each chapter that is not lost
(a chapter of lost steps only is skipped). `]c` goes to the first start after the current step. `[c`
goes to the last start before the current step: inside a chapter, not at its first step, that is the
start of the chapter (as `[[` goes to the start of the section); at the first step of a chapter it is the
chapter before. At the end they answer `already in the last chapter` / `already at the first chapter`;
with no chapter, `no chapters` (exit 6 in the result, a warning for a key).
`suggest` is a list of lines (nil when there is no suggestion). The proposed file of a suggestion is not in the
step: it is in `S.dv_sg[step]` (§6, "Suggested code").
`diff` is `{ ref, sha, key, missing }` for a diff step (§6, "Diff steps"), else nil: the base of its old side,
which is not `ref` and `sha` (those are the buffer of the step). `diff_view` is the view that the author gave
(`inline`, `split` or `flip`), else nil. `dv_tick` is the `changedtick` of the buffer when the step was drawn.
The highlight cache of the old lines is `dv.hl_cache` (not in `state`, as the functions of `dv`; `reset` clears it).
`ref` and `sha` are nil for a step on the working tree. `from` is the step table of a `--from N`
link (not a number, so it stays correct when steps are inserted or removed); a link to a removed
step falls back to the step before. `below` is the number of link lines below the range, and
`drawn_win` the window that the band was computed for.

### Marks

The user marks places for the agent (`<leader>wm`, `<leader>wM`; `mark` and `mark_note` in `nvtour_keys`).
The marks belong to the user, not to the tour: `start` and `clear` keep them (`reset` does not touch
`S.marks` or `ns_marks`), and only `H.marks({ clear = true })` (`nvtour marks --clear`) and
`:NvtourMarksClear` remove them. They are in `S.marks` only, so they are gone with the nvim process; a
reload of the runtime keeps them (the fill loop after `new_state()`).

`H.mark` (the key calls it through `dispatch`, like the other keys) works on the current window: a file
window, a ref step buffer or a diagram window (else `mark: this window shows no file`). In visual mode
(`SEL.kind[mode]`) it takes the selection from `selection_of(win, buf, mode)`; that function was
factored out of `H.where`, so `where` and the marks have the same limits `SEL.lines` = 200 and `SEL.bytes`
= 64 KiB, and the same text (`getregion`). In normal mode the mark is the cursor line, kind `line`. A mark
has `file` (the real path for a ref buffer, with `ref` and `sha`), `diagram` for a diagram buffer, the
saved `text`, `at = os.time()` and, for `<leader>wM`, a `comment`. The key action then asks with
`vim.ui.input({ prompt = "Note for the agent: " })`; an empty or cancelled input keeps the mark without a
comment (`H.mark_comment` finds the mark by `id`; the number `n` changes when marks are cleared). A visual
selection ends after the key.

The range is an anchor made with `set_anchor` and read with `read_anchor`, both with the namespace `ns_marks`
(§6, "Steps follow edits": gravity, `invalidate`, `undo_restore`). The extmark has `sign_text = "◆"` in
`NvtourUserMark` (links to `DiagnosticHint`), priority 200 (above the bar of a step). The sign is on the
first line of the range only (one extmark). `H.marks` calls `marks.sync` for each mark, which reads the lines
back from the extmark; when all lines were deleted (`invalid`) the mark keeps its last range and has
`deleted = true` (`(lines deleted)` in the output), and an undo clears the flag. The `text` is the text at
the time of the mark.

Keys: `KEYS.tour` (next, prev, first, last, panel, clear, peek, next_chapter, prev_chapter) and
`KEYS.always` (mark, mark_note). `install_keymaps(set)` and `remove_keymaps(set)` take one of them (in one
table `KEYS` because the main chunk is at the limit of 200 local variables). `reset` removes only
`KEYS.tour`. `install_keymaps(KEYS.always)` runs at the end of the runtime chunk, so the mark keys exist after
any command, also `attach`, without a tour. The keys of the marks are set in normal and visual mode, with
the same rule as the others (free in both modes; one warning per key in `S.warned`). A runtime upgrade removes
the keys that we installed and installs them again, so a key is never mapped twice and a key of the user that
we skipped is not warned about again. `status` has `mark_keys` for them.

### Tour window

The window where files are shown. A window is usable when it is a normal (non-floating) window
that is not the panel, shows a buffer with `buftype == ""` or an nvtour ref step buffer (never a
terminal, quickfix, help or plugin window), and is not in an nvtour diff tab. Order: (1) a usable window of the current tab that
already shows the step's buffer, (2) the current window, (3) the previous window (`wincmd p`
target), (4) the last tour window, (5) the first usable window of the current tab, then of the other
tabs, (6) a new split next to the first normal window of the current tab. The old window of a split view (it has
`w:nvtour_diff_old`, §6, "Diff steps: the split view") is never usable, and never the window that a new split is
made next to.

Entering the tour window: when the current window is a terminal, it keeps the focus; the file
window still moves (`vim.g.nvtour_steal_focus = "unless_terminal"` default, `"always"`, `"never"`).

### Showing a buffer, safely

`local buf = vim.fn.bufadd(path); vim.fn.bufload(buf); vim.bo[buf].buflisted = true;
nvim_win_set_buf(tourwin, buf)`. Never `:edit`, never `:edit!`. Switching the buffer of a window
with `hidden` set keeps the previous buffer's modifications; the runtime sets `vim.o.hidden = true`
on load because of this. A modified buffer that cannot be hidden (`'bufhidden'` is
`unload`/`delete`/`wipe`, or `'hidden'` is off) and is shown in only this window is never replaced:
`nvim_win_set_buf` would run `'autowrite'` (a write to disk) or fail with E37. A split is opened
next to it instead, with a warning.

`bufload()` shows no swap-file dialog. Inside `pcall`, its ATTENTION message (E325) becomes an error
instead of a hit-enter prompt; the buffer is loaded anyway and nvtour continues with a warning.

## 6. Step rendering

Roles and highlight groups (all defined with `default = true` so the user can override in
`init.lua`):

| role | accent from |
|---|---|
| `fault` | `DiagnosticError` |
| `flow` | `DiagnosticInfo` |
| `fix` | `DiagnosticOk` |
| `context` | `DiagnosticWarn` |
| `info` (default) | `DiagnosticHint` |

The range never gets a background colour, so syntax highlighting stays as it is (a background over
many lines is heavy, and `Diff*` groups are defined with `reverse` in many colorschemes). The one
exception is the changed lines of the current diff step (a light tint, §6, "Diff steps"); `vim.g.nvtour_diff_bg =
false` turns it off.
`NvtourNumber<Role>`, `NvtourSign<Role>` and `NvtourLabel<Role>` use the accent as foreground and `NvtourMark<Role>` (bold, underlined in the accent; no `fg`, so the syntax colour
stays) marks the `--expect` text. Also `NvtourNote`, `NvtourNoteCode` (fg of `@markup.raw` or
`String` blended half way to `Normal`; with a palette its full orange, as in the deck reader; no background: many code spans do not outshine the prose, and a
background would go to the window edge where `linebreak` wraps a span; the `@nvtour.code` capture of
`part.INLINE_QUERY` links to it, so the card, the panel and the answers have the same colour), `NvtourNoteBold`, `NvtourNoteCollapsed`, `NvtourNoteBorder`, `NvtourDim` (focus `--dim`),
`NvtourFlash`, `NvtourPanelCurrent`, `NvtourVia` and `NvtourViaLoc` (blended from `Directory`), all
blended from `Normal`, `NvtourVersion` (fg of `Special`, bold), `NvtourNoteBg` (the band), `NvtourFrame<Role>` (the frame), and `NvtourPanelFile` (→
`Directory`), `NvtourPanelProgress` (→ `Comment`). The groups of diff steps are in "Diff steps". A `User
NvtourHighlights` autocmd runs after they are defined.

Palette (`pal` in the runtime): for a colorscheme in `pal.PALETTES` (by `vim.g.colors_name`, dark
background only; `vim.g.nvtour_palette` = a name or `false`), the accents, the text colour that the
blends start from, `Directory`, `Special`, the code colour and the diff colours come from the palette and
not from the colorscheme. The only palette is `gruvbox`: the gruvbox-material "mix" colours, as in the
deck reader. Reason: gruvbox defines no `Diagnostic*`/`Added`/`Removed`/`Changed` groups, so the role
accents were the pastel defaults of nvim, and its bright accents are stark in prose. The card and the
right pane (panel, answers) set `winhighlight = pal.WINHL`, which remaps `Normal`, the markdown headings,
`@markup.list`, `@markup.quote`, `@markup.link.label` and `@punctuation.special` to `NvtourPane*`
groups. Without a palette these groups (and `NvtourPanelFile`, `NvtourPanelChapter`,
`NvtourPanelProgress`, `NvtourLost`, `NvtourUserMark`) link to the colorscheme groups, so the look does
not change.

Only the **current** step (`n == tour.current`) is drawn in full. The other steps keep the
line-number highlight, the end-of-line marker and a one-line note; the bar, the full note and the
`--expect` marks move with the current step. Every change of `tour.current` re-renders the old and the new
current step.

For a step at `l1..l2` in buffer `buf` (0-based rows internally):

1. **Range** — one extmark per line with `number_hl_group = NvtourNumber<Role>`; for the current
   step also `sign_text = " ▎"`, `sign_hl_group = NvtourSign<Role>`, `priority = 100`: a bar in the
   second cell of the sign column, next to the line numbers. The step number is not a sign: a
   2-digit number would touch the line number (`10` + `348` reads `10348`).
2. **Note** — virtual lines **above** `l1` (`virt_lines_above = true`). Current step: one virtual
   line per wrapped line, `{ {prefix, "NvtourNoteBorder"}, text chunks }`. Prefix `╭ ` for the first
   line, `│ ` for middle lines, `╰ ` for the last line; a single-line note uses `▸ `.
   Text chunks: `` `code` `` → `NvtourNoteCode`, `**bold**` → `NvtourNoteBold` (markers removed; a
   marker without a closing partner stays as text), the rest `NvtourNote`. Wrap width = tour window
   width − `textoff` (from `vim.fn.getwininfo`) − 4, minimum 30; words wider than that are split.
   Blank lines in the note are kept as `│`. Other steps: one virtual line `╶ <first line>`, in
   `NvtourNoteCollapsed`, with ` …` when the note is longer. Notes are wrapped again on
   `WinResized`. For the current step, the link lines ("Links between steps" below) come before
   the note in the same block, and the "next" line is a virtual line **below** `l2`.
3. **Expect marks** (current step only) — every occurrence of each text of `expect` (a list; a
   single string from an older runtime is read as a list of one) in `l1..l2`:
   `hl_group = NvtourMark<Role>`, `priority = 150`.
4. **Marker** — on `l1`, for every step: `virt_text = { {"  ← ", NvtourLabel<Role>}, {n,
   NvtourSign<Role>}, {" " .. label, NvtourLabel<Role>} }` (no label: `← n`), `virt_text_pos = "eol"`.
   The part tag of `l1` (below) follows in the same extmark.
5. **Jump** (first step of a tour, or `--jump`; never with `--no-jump`) — show the buffer in the
   tour window, then `make_current(step, win, { scroll = true })`: set `tour.current = n`,
   re-render the old and the new current step, set the winbar, and scroll (in that window via
   `nvim_win_call`): cursor on `l1`, `normal! zv`, and
   `winrestview({ topline, topfill })`. The block (the note, `l1..l2` and the "next" line, measured
   with `nvim_win_text_height`, so virtual lines and wrapped lines count; it counts the lines below
   `l2` with the next row, so they are added) is centred when it fits in the
   window, else the note starts at the top line. `topfill` shows the virtual lines above the top
   line, so a note on line 1 is visible (`zz` hides it). The view never goes past the end of the
   file. Closed folds count as one row. Then the range flashes: one extmark in `nvtour_flash`
   (`hl_group = NvtourFlash`, `hl_eol`, `priority = 250`) removed after `vim.g.nvtour_flash` ms
   (default 300; `0` = off), after the animation of the jump when there is one (see "Animation").
   Before the buffer is shown, `normal! m'` in the tour window adds the position before the jump to
   its jumplist, so `<C-o>` goes back to the previous step.
6. **Winbar** — the tour window gets `setlocal winbar=%{%v:lua.nvtour.winbar()%}`, unless the window
   already has a winbar (the user's or a plugin's) or `vim.g.nvtour_winbar == false`. Text:
   ` nvtour 2/5 fault · <label>` and on the right `next ]w: <file>:<line> <label>` (only the line when
   the next step is in the same file) or `last step · [W first`. The right side takes the longest form
   that fits the window width (without the label, with the file name only, or nothing). `'winbar'`
   is reset when the window shows another buffer, so it is set again on every jump. `clear`
   restores the saved value; a `BufWinEnter` autocmd removes a tour winbar that a buffer brings back
   into an untracked window.
7. **Quickfix** — `vim.fn.setqflist({}, "r", { id = tour.qf_id, title = "nvtour: " .. title,
   items = <one item per step: filename, lnum, end_lnum, text = "[role] " .. (label or first note
   line)> })`. The index moves only when the step jumped. The list is created with
   `setqflist({}, " ", {...})` and its `id` read back with `getqflist({ id = 0 }).id`, so the
   user's other quickfix lists are untouched. The next tour reuses the list while it is the current
   one.
8. **Panel** — re-render (§7); on the first step the panel is opened automatically (before the
   note is rendered, so the note is wrapped to the final width) unless
   `vim.g.nvtour_auto_panel == false` or `panel.user_closed`.
9. `vim.notify(("nvtour %d/%d: %s"):format(n, total, label or file:l1), vim.log.levels.INFO)`.

`goto/next/prev` perform (5), (6), (8), (9) for an existing step and move the quickfix index with
`setqflist({}, "r", { id = qf_id, idx = n })`.

Validation (exit 6 from Python after the Lua check): file must exist and be readable (for `--ref`:
must exist at that ref); `1 ≤ l1 ≤ l2 ≤ line count`.

Text ranges (§4, "Ranges by text"): `checked_range(a, l1, l2, expect)` loads the buffer of the location
(the file, the blob of `--ref`, or the diagram) and, when `a.query` is set, first calls the pure
function `resolve_query(lines, q, name)` on all the lines of that buffer (also exposed as
`M._resolve_query`, so tests can call it through `exec_lua`). It returns `l1, l2`, which replace
the numbers before the range checks and the `--expect` check; `checked_range` returns them with the
buffer. `H.step` and `H.edit` store `query` and `resolved_from` in the step; `step_result` returns
`resolved_from`. The text is searched in the buffer, so unsaved edits count, and once: after that the
step has an anchor like any other.

### Parts

`step.parts` is a list of `{ o1, o2, text, spec, src }`: the lines of part `i` (letter
`part.letter(i)`, `a` to `z`) as offsets from `l1`, so a part moves with its step; an optional
expression `text`; `spec` (the range as the agent gave it, for `status`); `src` (the CLI spec, so
`edit` can check the part again on new lines). `part.lines(step, p)` gives the lines, clipped to the
range. The functions are in one table `part` (with `part.expect_list`): the main chunk has at most
200 local variables.

- **Check** (`part.resolve`, in `step`, `edit` and phase 1 of `apply`, after `checked_range`): a
  `{query}` is resolved with `resolve_query` in the lines of the step only; `{l1, l2}` must be inside
  the range; `text` must be in the lines of the part; at most 26 parts; every link of the note must
  name a part. All failures are exit 6 and name the part (`part b (/nope/): ...`).
- **Links** in notes: `parse_inline(s, links)` reads `[words](a)` and `[words](a,c)` (`part.find_link`:
  the target is single letters joined by commas; anything else stays as typed). The words can go over
  a line break but not over a blank line, so `note_lines` parses the whole note at once and then
  wraps each line of it; `` `code` `` and `**bold**` still end on their line. In the card,
  `part.card_links` searches the note rows joined, so a link can have `end_row > row`. Without `links` (collapsed notes,
  peek, titles, `--via`) a link is its words. With `links` (the note of the current step) the words
  get the kind `{ base, refs }` and a segment `"\u00a0(a,\u00a0c)"` with kind `{ ref }` follows (no-break
  spaces: it stays on the line of the last word). `part.link_hl` maps them: the words
  `{ <base group>, NvtourPartLink }` (+ `NvtourPartFocus` when they link to the focused part), the
  marker `NvtourPartRef` (or `NvtourPartRefOn`).
- **Code** (current step, both views): on the first line of each part an eol tag `"  (a)"` in
  `NvtourPartRef`, one per line for the parts that start there (`"  (a, b)"`); the focused letter in
  `NvtourPartRefOn`. On `l1` (inline view) the tag follows the marker. Each occurrence of `text` in the
  lines of its part: `NvtourPartText` (underdotted), `priority = 140`.
- **Focus** (`S.part_focus = { step, ks, card }`: the sorted numbers of the focused parts, set by
  `part.set_focus`; `part.focused(step)` gives them as a set): `]r` / `[r` (`H.part`, with `dir` or `k`;
  `k = 0` ends it) focus one part, the next after the last focused one / the one before the first;
  past the ends the focus ends. A link in the card focuses all its parts. The lines of the range that
  no focused part has get `NvtourDim` (`priority = 200`); on a line whose focused parts all have a
  `text`, so does everything but their occurrences (a focused part without one keeps its lines). A render of the step when it is not current ends
  the focus. `part.redraw(step)` draws the step and the links of the card again (not the whole card,
  so its cursor stays).
- **Card:** the note rows (`S.card.note_rows`) stay raw markdown, whose conceal shows the words of a
  link. `part.card_marks` (namespace `nvtour_parts`) puts `NvtourPartLink` on each link and an inline
  `" (a)"` after it. A buffer-local `CursorMoved` (`part.card_cursor`) focuses the first part of the
  link under the cursor, and ends a focus that it started when the cursor leaves the links. `<CR>` and
  `<LeftRelease>` in the card run `card_go` (`H.card_go`): on a link, `part.jump(step, ks)` focuses
  its parts, makes the code window current and puts the cursor on the expression of the first (or on
  the first non-blank of its first line), or, when those parts are focused already and not only by
  the cursor (`S.part_focus.card`, `part.focus_is`), ends the focus; on the Next or Previous block it is `goto`.

### Steps at a git ref

`step FILE:L1[-L2] --ref GITREF` shows code as it is at a git ref: code that a change removed or
moved, or the old version of a range next to a step on the new version. The step behaves like any
other step (notes, roles, `--expect`, panel, quickfix, keys); only its buffer is different.

**Python.** `FILE` does not have to exist in the working tree (a deleted file is fine).
1. The git toplevel is found from the nearest existing directory of `FILE`; `FILE` must be inside it
   (else exit 6). `rel` = `FILE` relative to the toplevel.
2. `git rev-parse --verify --quiet --end-of-options GITREF^{commit}` gives the commit `sha` (else
   exit 6, `unknown git ref`). The step is bound to this commit: a ref that moves later (`HEAD`
   after a commit, a fetched branch) does not change a step that exists.
3. `git cat-file blob <sha>:<rel>` gives the content (else exit 6 with git's message; a directory
   is not a blob). Decoded as UTF-8 with replacement, split into lines (a final newline does not
   add a line).
4. Sent to Lua: `file` (realpath'd), `rel`, `ref` (as typed, for display), `sha`, `lines`.

**Lua: the ref buffer.** One scratch buffer per (`sha`, `file`), kept in `state.refs` and reused by
all steps on it:
- created with `nvim_create_buf(true, true)` (listed, so buffer lists show it), named
  `nvtour://<ref>/<rel>` (`#2`, `#3`, ... appended if the name exists, for example `HEAD` at two
  commits);
- `buftype = nofile`, `bufhidden = hide` (the extmarks of its steps must survive when it is not
  shown; `wipe` as in the diff tab would remove them), `swapfile = false`, lines set once, then
  `modifiable = false`, `readonly = true`, `modified = false`;
- `filetype` from `vim.filetype.match({ filename = file, contents = lines })`, so syntax and
  treesitter highlighting work as in the real file;
- `vim.b.nvtour_ref = { ref, sha, file }` marks it.

The lines stay in `state.refs`. If the user wipes or unloads the buffer (a `nofile` buffer loses its
lines when unloaded), the next use (jump, quickfix) creates it again from these lines and points
all steps of that key to the new buffer.

**Display.** The range, the note, the marker and the `--expect` marks are drawn exactly as on a
real file.
- Winbar: ` nvtour 2/5 fault @origin/master · <label>`; the right side names the next step as
  `file:line @ref` when it is in another document (the same file at another ref counts as another
  document).
- Panel: a ref step starts a file name line `path @ref`; steps on the same file and commit share it.
- Quickfix: the item uses `bufnr` of the ref buffer, not `filename`.
- `step`, `goto`, ... and `status` print the location as `path:L1-L2 @ref`; `--json` adds `ref` and
  `sha`. The `vim.notify` message uses `path:l1 @ref` when the step has no label.

**Lifetime.** `clear` and `start` delete the ref buffers (they delete every `nvtour://` buffer) and
empty `state.refs`. A ref buffer that no step uses after `edit`/`remove` stays until then.

**Not supported for refs:** `focus FILE:...` (it takes a working tree file; `focus --steps` does focus
the ref buffers of steps) and `diff` (it compares the working tree buffer). Language servers: most configurations do not attach to `nofile` buffers; one
that does can show diagnostics for the old code.

### Diff steps

`step FILE:L1[-L2] --diff GITREF` shows a range with its old code. One step holds both sides: the new
code is the buffer of the step, and the old code is the same file at `GITREF`. The step behaves like any
other step (notes, roles, `--expect`, parts, panel, quickfix, keys). Use it for a chunk that changes
existing code. Use separate `--ref` steps (above) for code that moved to another file, a deleted file, or an old
block that needs a note of its own.

The `split` view shows the old code in a window on the left of the tour window (see "Diff steps: the split
view"). The flip key swaps the tour window to the old code (see "Diff steps: flip").

**One engine for two kinds of step.** A suggestion (`--suggest`, "Suggested code") is a diff too, with the
sides swapped: the real side is the old side. `dv.sides(step)` gives the two sides of a step as `{ hunks, old,
new, real, l1, l2, wide }` (lists of lines; `real` is `"new"` for a diff step and `"old"` for a suggestion;
`l1..l2` is the range on the new side), or nil when the step has neither a diff nor a suggestion, or no lines (lost,
or its buffer is not loaded). `dv.has(step)` is true
for a step with a diff or a suggestion. The ranges, the items, the stats, the layout, the views, the split
window, the alignment, the flip, the peek and the card are the same code for both. This section is about a
diff step; "Suggested code" says where a suggestion is different. `real` is the switch in the drawing
code (`L.real`).

**Model.**
- **New side:** the buffer of the step: the working tree, or the blob of `ref` when the step has `ref` too.
- **Old side:** the file of the step at the base commit. The base is `step.diff = { ref, sha, key, missing }`,
  and `key` is `sha .. ":" .. file`. These fields are separate from `step.sha` (the commit of the buffer),
  so `loc_buf` and `checked_range` never take the base as the buffer of the step. The Python request keys
  are `diff_ref`, `diff_sha`, `diff_rel`, `diff_lines` and `diff_missing` (the same split).
- **Data path.** Python reads the base as it does for `--ref`: `gitutil.blob_at(path, ref, missing_ok=True)`,
  bound to the commit that `ref` points to now (`cli.diff_base`). A bad ref is exit 6. A file that is not at
  the commit gives an empty base with `missing`: the step is a new file, all its lines are added, and only the
  `inline` view is possible. The runtime never runs git. `dv.base` keeps the lines in `S.refs[key]`, the entry
  of a `--ref` step on the same commit and file, so the two share the lines (the lines go with the first
  step on a `(commit, file)` only, also in `apply`); no buffer is made for a base. A step whose `ref` is the
  same commit as its `diff` is exit 6: `the step is at REF itself`.
- **Not together:** `diff` with `diagram` or with `suggest` (exit 2: `--diff and --diagram cannot be used
  together`; in a tour file `"diff" and "diagram" cannot be used together`), and `diff_view` without `diff`
  or `suggest`. A part `old:...` needs `diff` (exit 2).

**Hunks.** `dv.hunks(old, new, at)` is `vim.text.diff` (`vim.diff` in nvim 0.10) with `result_type = "indices"`,
`linematch = 60` and `algorithm = "histogram"`, over the whole file. With `at`, the two lists are lines of the
whole files that start after line `at` (the same lines come before and after them), and the hunks are numbered
as in the whole files: a suggestion diffs the range only. A hunk is `{ sa, ca, sb, cb }`: its old
lines `sa..sa+ca-1` and its new lines `sb..sb+cb-1`. When a count is 0, vim gives the line before the
change; `h.a` and `h.b` are the first old and new line, which is the line after it then. `dv.map(hunks, l, back)`
maps a line from the new side to the old side (with `back`, the other way): the same line when it is not in a
change, else the first line of the change on the other side. `anim.map_line` uses it, so there is one
mapping function. The functions are in one table `dv` (the main chunk has at most 200 local variables), and
`M._dv_range`, `M._dv_map`, `M._dv_words` and `M._dv_auto` are for the tests.

**The range of a step** (`dv.range(hunks, l1, l2, old, new, wide)`):
- A hunk is in the step when it has a new line in `l1..l2`, or when it is a pure deletion (`cb = 0`) after
  new line `sb` with `l1 <= sb < l2`: it is between two lines of the range.
- **Edge rule.** A deletion directly above `l1` (`sb = l1 - 1`) or directly below `l2` (`sb = l2`) is not in the
  step. To show a deleted block, the range goes from the line above it to the line below it. With `wide` (a
  suggestion) every hunk is in the step and there is no edge rule: the range of its diff is the proposed lines.
- **Runs.** Hunks with no unchanged line between them (`h.a` and `h.b` of a hunk follow the old and the new
  lines of the hunk before it) are one run: one change of the diff that linematch split into pairs,
  deletions and additions (git shows `int res; do; res = f(` -> `size_t s; res = f(s` as one hunk, linematch
  as a deletion of two lines and a pair). A run is in the step with all its hunks when one of them is, so the
  edge rule applies only to a deletion with an unchanged line between it and the range. A step that starts at
  the first new line of such a change shows all its old lines; a hunk of the run with new lines outside the
  range is cut (the warning below).
- The old range `o1..o2` is the old line of `l1` to the old line of `l2`, made longer to hold every old
  line of each hunk in the step (`o2 = o1 - 1`: no old lines).
- A hunk with new lines in and out of the range is **cut**. The step shows all its old lines, and
  `step`, `edit` and `apply` print the warning `step 3: the range cuts the change at lines 40-52; use
  a.cpp:40-52` (not an error). When no hunk is in the range, the warning is `step 3: no change against REF in
  10-20`. The range after `use` holds the range and the cut hunks.

Example: the old file has the lines `a b c d e f g`, and the new file has `a b d e f g` (`c` is deleted after new
line 2):

| range `l1-l2` | the deletion is in the step? | old range |
|---|---|---|
| 2-3 | yes: between line 2 and line 3 | 2-4 (`b c d`) |
| 3-4 | no: directly above `l1` | 4-5 |
| 1-2 | no: directly below `l2` | 1-2 |

With `b c d` changed to `X Y Z` (one hunk, new lines 2-4), the range 3-6 cuts it. The step draws the old lines
2-4 (`b` counts as deleted, `c` and `d` as changed), and the warning names the lines 2-4.

**Items, blocks and stats.** `dv.range` returns `items` in file order, each `{ kind = add|delete|change, new
= {b1, b2}, old = {a1, a2}, pairs }`. A run of items with no unchanged line between them is a **block**. The
stats count what the step shows: `added` is the new lines of the range that are in no pair, `changed` the pairs
with their new line in the range, and `deleted` the other old lines of its hunks. So `deleted + changed` is the
number of old lines that the inline view draws. `rows` is the number of lines of the range and `new_rows` the
number of them that are in a hunk.

**Pairs and word spans.**
- A hunk with `ca == cb` puts its lines side by side, but `linematch` also does this with lines that have
  nothing in common. A pair is kept only when `dv.words` finds the two lines alike. Other lines count as
  deleted and added, so a rewrite is not reported as changed lines, and the auto view can see it.
- `dv.words(a, b)` splits each line into tokens: a run of `[%w_]`, a run of white space, or one other UTF-8
  character. It runs `vim.diff` on the tokens and gives the changed spans as 0-based byte columns on both
  lines (`{ a = { {s, e} }, b = ... }`, `e` not included). When more than 60 % (`dv.WORDS`) of the non-blank
  bytes of the two lines changed, it gives `nil`: the line tint is enough.
- A hunk with `ca ~= cb` has no pairs and no spans.

**The auto view** (`dv.auto(info)`; the numbers are in `dv.AUTO = { old = 8, ratio = 0.6, side = 5, paired =
0.5 }` and tested). With `old = deleted + changed`, the view is `split` when:
1. `old >= 8`, and `(new_rows + old) / (rows + old) >= 0.6` (a block of the range is rewritten), or
2. a block has 5 or more lines on each side, and less than half of its lines (`2 * pairs / (a + b)`) are paired.

Else it is `inline`: only additions, or small changes. A step with no old lines, and a new file, are `inline`.
Auto never gives `flip`.

**The view of a step** (`dv.view(step, info)` gives the view and where it comes from, `view_from`), the first that
is set:
1. `key`: the choice of the user (`S.dv_override[step]`; the key is the step table, so a renumber keeps it, and
   it lasts until `start` or `clear`);
2. `step`: `diff_view` of the step;
3. `option`: `vim.g.nvtour_diff_view` when it is `inline`, `split` or `flip` (`auto` and any other value are ignored);
4. `auto`: `dv.auto`.

A new file shows `inline` only: another view gives `inline` with `view_from = "new file"`. `status` shows
both (`view split (auto)`).

**The key and the command.** `diff_view` (`<leader>wd`, in `DEFAULT_KEYS` and `KEYS.tour`) and `:NvtourDiffView
[inline|split|flip|auto]` run `H.diff_view`. Without a mode it goes to the next view after the one the step has
now (`inline` → `split` → `flip` → `inline`). `auto` removes the choice of the user. It redraws the steps
(`side.refresh`, which scrolls the current step into view) and returns `{ ok, view, view_from, message = "nvtour:
diff view VIEW" }`. The current step must be a diff step or have a suggestion (else exit 6, `nvtour: not a diff step`), and a new
file takes only `inline` or `auto` (exit 6, `nvtour: a new file has only the inline view`). A bad mode is exit
2. The CLI has no command for it: the author sets `diff_view` on the step.

**Cache and edits.** The diff of a whole file is cached in `S.dv_cache[buf] = { tick, by = { [base key] = hunks },
lines }`, so the steps on a buffer share it, and an edit (a new `changedtick`) gives a new one. `dv.forget(buf)`
drops the entry when the content is replaced: in `reanchor_step` (a reload) and in `ensure_ref_buf` (a buffer
that is made again). `render_step` stores `step.dv_tick`, and `sync_buf` draws a diff step again when it differs
from the `changedtick` of its buffer. So an edit inside the range, which does not move `l1` or `l2`, also gets a
new diff (in the 150 ms debounce of "Steps follow edits"). `status` and the step results read the current diff.

**Parts and expect on the old side.**
- A part `old:L1[-L2]` or `old:/TEXT/...` (in a tour file `parts = ["old:/if (expired)/"]`, and `--part
  old:/TEXT/`) is resolved in the old lines `o1..o2` of the step only. `part.resolve` stores it as
  `{ old = true, a1, a2, text, spec, src }`, with **absolute** old line numbers: the base does not change. A part
  letter counts across both sides, in the order of the list. A line outside the old lines, or a text that is not
  there, is exit 6 (`lines 3-3 are not in the old lines of the step (lines 12-19)`). Without a diff step it is exit 2.
- An `--expect` text must be in the new range or in the old range. It is exit 6 when it is in neither
  (`... not found in a.c:12-13 nor in the old lines 12-19 @base`; `(the step has no old lines @base)` for a new file). An old
  text is marked where it is found.
- `part.lines` maps an old part to new lines (`dv.map` with `back`, clipped to the range), for the status,
  the card links and the tags of old lines that are not drawn.

**Drawing** (current step only: `render_step` → `dv.layout` → `dv.draw`; a step without a diff is drawn as before).
- **Layout.** `dv.layout(step)` makes blocks `{ a1, a2, b1, b2, n1, n2, anchor, pa, pb }`: the old lines of the
  block, its new lines, those of them in the range, its pairs by old and by new line, and its **anchor row**: the
  first new line of the block in the range. A pure deletion has no new line, so its anchor is the line after it
  (`sb + 1`, which is in the range by the range rule). A block that `l1` cuts has the anchor `l1`.
- **Old lines** (the inline view): all the old lines of a block are virtual lines above the anchor row. They go in
  one extmark per block, with `virt_lines_above` and, with a window, `virt_lines_leftcol`. The anchor row is in
  `l1..l2`, so `nvim_win_text_height` counts the old lines, `step.below` does not change, and `scroll_to` needs no
  new rule. Each virtual line has:
  - the **gutter** (`textoff` cells, `dv.gutter`): the old line number right-aligned in the number column
    (`NvtourDiffOldNr`, when the window has `number` or `relativenumber`), `-` in the first cell of the sign
    (`NvtourDiffSignDelete`) and, in the inline view, the bar `▎` in the role colour in the column of the range
    bar. In the side view there is no bar: `-` and a blank. With a `'statuscolumn'`, `signcolumn=no` or
    `signcolumn=number` there is no bar column: `-` in the first cell and the number after it when it fits;
  - the **code**: tabs expanded with the `'tabstop'` of the buffer, no indent shift (it is in the code column,
    like the real code), cut with `…` at the window width (code does not wrap);
  - then blank cells to the window width.
- **Colours of the old lines.** The syntax groups come from `code_chunks` run once on the whole old file and cached in
  `dv.hl_cache[key]`, so a line in a comment or a string has its colours. Each chunk has the list
  `{ "NvtourDiffDelete", syntax group }`; a changed word has `{ "NvtourDiffDeleteText", syntax group }`; the padding is
  `NvtourDiffDelete`. A chunk with a list of groups gets all of them (the first group is the lowest). Without a
  window the lines are plain chunks, and the step is drawn again on `BufWinEnter`.
- **New lines.** For each new line of a block in the range:
  - a tint: an extmark from the start of the line to the start of the next, `hl_group = NvtourDiffAdd`, `hl_eol = true`,
    `priority = 110`. It is not `line_hl_group`: that group is put over the highlights of the characters and hides
    the changed words. An empty line gets the tint too;
  - the changed words of a pair: `hl_group = NvtourDiffAddText`, `priority = 130` (below `NvtourStrike` and
    `NvtourPartText` 140, `NvtourMark` 150 and `NvtourDim` 200);
  - a sign: the first of the two cells of the sign text is the mark, `~` for a line of a pair and `+` for an
    added line (`NvtourDiffSignChange`, `NvtourDiffSignAdd`), and the second cell keeps the bar or the bracket
    (`~▎`, side view `~ `, `~┌`). A sign has one highlight group, so on these lines the bar takes the colour of the mark.
  - `vim.g.nvtour_diff_bg = false` leaves out the tints and the padding and the `NvtourDiffDelete` background of the old lines. The
    words and the signs stay.
- **Placement.** The old lines of a block whose anchor is `l1` go into the extmark of the note block (inline) or
  of the top rule (side view), after it, so the note always comes first, and the frame ends before the old lines
  (the band does not cover them). Without a note block or a rule above `l1` (a step with no note, or the `bracket` and
  `spotlight` styles) they are an extmark of their own. The other blocks have one extmark each on their anchor row.
- **Views.** `dv.draw_mode(view)` is the one place that maps a view to a drawing: `flip` and `split` have the marks on
  the new lines and no old lines in the tour window (the `split` view has its old lines in a window of its own), and
  `inline` has both. (A suggestion has the marks on its real lines and no new lines in `flip` and `split`.)
- **Parts and expect on old lines.** The tag `  (a)` of a part that starts on a virtual line is at the end of the
  line, after the code and before the padding. Each occurrence of the `text` of an old part has `NvtourPartText`,
  each `--expect` text `NvtourMark<Role>`, and the focus dims the old text that no focused part has with
  `NvtourDim` (the same rule as for real lines). An old part on an old line that is unchanged is drawn on the new
  row that it maps to. `part.jump` to an old part on a virtual line puts the cursor on the anchor row of its block.
- **Other steps.** The inline view has one collapsed line below `l2`, `╶─ diff @REF: +3 −2 ~1`
  (`NvtourNoteCollapsed`, in the frame or the band). The side view has the line numbers only.
  No tint, sign or old line.
- **Peek.** After the note, a box (`peek.box`) with the title ` diff @REF +3 −2 ~1 `: for each block the old lines
  as `- ` and then the new lines as `+ `, with their syntax colours, tints and word spans, and `⋯` between blocks.
  There are no context lines. The common indentation is taken away. `peek.open` also
  takes a list of groups for a chunk: one extmark per group, the later groups with a higher priority (150, 151, ...), so the
  syntax colour and the tint both show.
- **Card, winbar, panel.** The card (`dv.card`), after the version lines: `diff against REF · sha12 · +3 −2 ~1`
  (`· new file` instead of the stats), then `view VIEW (FROM)` and the installed keys (`<leader>wd view`, `<leader>wf flip`); while it is flipped, a third
  line `old code @REF · <leader>wf new code`. The winbar has ` Δ REF` after the role (and after the `@ref` of a step at a ref), and ` (old)` after it in a flipped window. The panel has a muted ` Δ` (`NvtourVia`) after the range. A suggestion has the line
  `suggested change · +3 −2 ~1` instead of the diff line, and the same `view` line; flipped, the third line is `suggested code ·
  <leader>wf real code`. Its winbar has ` (suggested)` in a flipped window, no ` Δ`, and the panel has no ` Δ`.
- **Highlight groups** (`default = true`; the accents are the foreground of `Added`, `Removed` and `Changed`, else of
  `DiagnosticOk`, `DiagnosticError` and `DiagnosticWarn`, mixed over the `Normal` background): `NvtourDiffAdd` and
  `NvtourDiffDelete` (background, 12 %), `NvtourDiffAddText` and `NvtourDiffDeleteText` (background, 30 %),
  `NvtourDiffSignAdd`, `NvtourDiffSignDelete` and `NvtourDiffSignChange` (foreground, bold), `NvtourDiffOldNr` (the
  removed accent mixed 50 % into the foreground) and `NvtourDiffFiller` (the `╱` fillers of the split view, a muted foreground).

**Output.** A step result has `diff` and `diff_view` (see §4, "status"). The text of `step`, `edit`, `goto` ends with `  Δ REF +A −D
~C` (`(new file)`). `apply --check` adds `  old O1-O2` (`old none` when there are no old lines). The warnings of the cut
change and of no change are in the `warnings` list, and on stderr as `warning: ...`.

### Diff steps: the split view

A diff step whose view is `split` (`dv.view`) and whose file is at the base (not `missing`) shows its old
code in a window of its own, on the left of the tour window. The old window shows the ref buffer of the base
(`ensure_ref_buf`; it is the buffer of a `--ref` step on the same commit and file, when there is one). Each old
line is next to the new line that goes with it. The tour window keeps the new code with the marks of the flip
view (tints, changed words, `+`/`~` signs) and has no old virtual lines: `dv.draw_mode("split")` is `split`, and
only `inline` puts the old lines above the new ones.

A suggestion in the `split` view uses the same code with the sides swapped ("Suggested code"): the tour window
keeps the real buffer (its old side), and the extra window is on the **right** of it and shows the proposed
file (its new side). In this section "the old window" is the extra window of a diff step; for a suggestion it
is the window of the proposed file, and the points that differ are named.

**One function decides.** `dv.split_sync(opts)` compares what the current step needs (`dv.split_want`: `{ step,
tour_win, ref, side }`, with `side = "left"`; a suggestion has no `ref` and `side = "right"`) with what there is (`S.dv_split`). It opens the window, uses it again,
moves it or closes it, then draws it, aligns it and syncs its view. No other place opens or closes the window.
It runs at the end of `make_current` (twice: first with `early`, which only makes the window, so the tour window has
its final width when the step is drawn; then in full), at the end of `jump`, in `side.refresh` (so after `view`,
`range_style` and `diff_view`), after an edit that made the steps stale (the diff changed), on `WinResized` and in
`balance_side_diagram`. `reset` (`clear`, `start`) calls `dv.split_close`. Which buffer goes in the extra window and
which side gets the window are arguments of `dv.split_open(buf, tw, side, title)` and of `dv.split_want`, so a suggestion uses the same code
(its buffer is `dv.sg_buf(step)`, see "Suggested code").

`S.dv_split = { win, tour_win, step, buf, new_buf, side, real, group, expect, anchors, cursor }`. `buf` is the buffer of
the extra window (the old side of a diff step, the proposed file of a suggestion), `new_buf` the buffer of the tour
window, `real` is `"new"` when the tour window has the new side (a diff step, `side = "left"`) and `"old"` when it
has the old side (a suggestion, `side = "right"`), `group` the autocmd group. `dv.ends(st)` gives the window and the
buffer of the new side and then of the old side, from `real`; the alignment, the sync, the cursor line and the folds
use it, so they do not care which side is real.

**The window.** `nvim_open_win(buf, false, { split = "left", win = tour_win, width = floor(tour width / 2),
noautocmd = true })`: the focus stays in the tour window, and `BufWinEnter` does not draw the steps of the buffer
for it. It has `w:nvtour_diff_old = true`. `dv.split_options` sets its options after each change of its buffer
(a window has other local values for another buffer) and on each draw:
- `number`, `relativenumber`, `signcolumn`, `foldcolumn`, `wrap`, `linebreak` and `list` are the values of the
  tour window;
- `cursorline`, `scrollbind` and `cursorbind` are off: nvtour marks the cursor line and syncs the views itself;
- `smoothscroll` is on, **only in this window**. The view of the old window can start inside a wrapped line
  (`skipcol`), so `dv.place` can put any line on any row. The tour window keeps the options of the user;
- `winbar` is ` old @REF` (`NvtourVia`; ` suggested` for a suggestion, `dv.split_title`) when the tour window has a
  winbar, else empty: both windows have one or neither, so their rows line up.

Another step with the split view uses the same window (`buffer N` with `noautocmd keepalt keepjumps` when its
base is another buffer). When the tour window is another window, or in another tab, the old window closes and
opens again next to it. A panel that opens or closes changes the widths, and `balance_side_diagram` gives the two
windows the same width and draws them again.

**Exclusions.** A window with `w:nvtour_diff_old` is never a tour window (`usable_tour_win`, and the anchor of
`tour_win(..., create)`), a follow window (`follow.win`), or the diagram window of `balance_side_diagram`. `BufWinEnter` and `WinResized` do not draw the steps for it. `peek.step_at_cursor` gives the current
step there. A key such as `]w` pressed in it jumps in the tour window.

**Marks.** They are in `S.ns_dv`, scoped to the two windows with `pcall(nvim__ns_set, S.ns_dv, { wins = { old,
tour } })` (set again on each draw). Without that function the marks are on all windows of the two buffers, as
the notes are. `dv.split_draw` clears `ns_dv` in both buffers before each draw. The tour window also has its
usual marks in `ns_steps`, and the fillers in `ns_dv`. On the old window (`dv.split_marks`):
- each old line of a block: a tint `NvtourDiffDelete` (`hl_group` over the whole line with `hl_eol`, priority 110,
  below the word spans, as the new lines: not `line_hl_group`; not with `vim.g.nvtour_diff_bg = false`), the
  changed words `NvtourDiffDeleteText` (priority 130) and the sign `-` (`NvtourDiffSignDelete`). `dv.old_marks`
  makes the tint and the words for the split view and for the flip;
- two rules, always, also when the tour window has no rules (`dv.split_rules`, in the role colour
  `NvtourFrame<Role>`): `── old @REF · O1-O2 ───` above `o1` (`O1` for one line, `no lines` for none) and a
  plain line below `o2`. The width is the text width of the window, at most the note width limit plus 4;
- the `old:` parts: the text `NvtourPartText`, the tag `(a)` at the end of the line, and the dim of a focus (the
  tour window does not draw an old part in this view). The `--expect` texts in `o1..o2` get
  `NvtourMark<Role>`;
- the cursor line: a `CursorLine` mark (`hl_eol`, priority 90, below the tint) on the old line that the cursor
  line of the tour window maps to (`dv.split_cursor`, on `CursorMoved` in the tour window). The cursor of the old
  window does not move: that would scroll it.

For a suggestion the marks of the extra window are the ones of the new side (`dv.new_marks` with `sign`): on each
new line of a block the add tint, the changed words of a pair (`NvtourDiffAddText`) and `+` or `~` as a sign of
its own (`NvtourDiffSignAdd`, `NvtourDiffSignChange`). The top rule is `── suggested · L1-L2 ───` (the range in
the proposed file). The tour window has the marks of its real lines (the delete tint, the words, `-`),
and no virtual lines of new code.

**Anchors and fillers.** `dv.split_anchors` gives pairs `{ new line, old line }` that must be on one screen row:
`l1` and `o1`; each unchanged line of the range with its old line (`dv.map`); for each block its start on both sides
(an empty side has the line where its lines would go), each pair of a block and the two lines after it, and the
two lines after the block; and `l2 + 1` with `o2 + 1`. The pairs are in order on both sides.

The anchor after a pair is tagged `early` when only one side leaves the block there: the other side has more lines
in the block (for example a changed line, then deleted lines at the end of the block). The line after the pair of
that side is the first line after the block, and the rule of the range is above it. That rule comes after the rest of the block, so
`dv.align` measures that side at the start of the virtual lines above its line (`row` minus its `fill`), not at
the line. So the deleted lines after the pair get their fillers on the other side only. Without the tag they got
fillers on both sides (seen: two fillers on each side for one wrapped pair and one deleted line). The tag changes
nothing when the line has no virtual lines above it.

`dv.align` puts the fillers. It measures the rows of each anchor in both windows once, before it puts any filler
(`dv.row_at`: `nvim_win_text_height` counts wrapped lines and virtual lines, such as the note, the rules and the
old top rule). For the first anchor it compares the virtual lines above `l1` and above `o1`. For the others it
compares the rows from the first anchor, with the fillers already put. The shorter side gets the difference as
filler lines above the anchor row. A filler line is `╱` to the window width after a blank gutter
(`NvtourDiffFiller`, `virt_lines_leftcol`). A row past the last line cannot have a line above it: the filler goes
below the last line then. The virtual lines of a row are one extmark, so their order is ours: fillers go before
the other virtual lines of their line (the rule of the range), so both bottom rules of the range are on one row. Alignment runs again on
each draw: after a step is drawn, an edit, and `WinResized` (wrapping changes the heights).

**Scroll sync.** There is no `scrollbind`: closed folds and virtual lines break it. The autocmds of the split
(group `nvtour_dv`, made on open, deleted on close; they call `_G.nvtour._dv_event`, so they survive a runtime
upgrade) are `WinScrolled`, `CursorMoved` and `WinClosed` of the two windows. `dv.sync(src)` runs for each of the
two windows that scrolled, and also once after `scroll_to` of a jump and after the animation of a jump (the
animation moves the view in frames). It does nothing when one of the windows shows another buffer (the fade of
a jump does that for a moment). For the view `v` of `src` (`winsaveview`):
1. The first anchor of `st.anchors` at or below the top line of `src`, when it is in the view of `src`, gets the
   same row in the other window: `dv.place(other, line, row, cut)` finds the `topline`, `topfill` and, in the old window (`cut`), the `skipcol`
   that put the line on that row. It counts closed folds, virtual lines and wrapped rows.
2. Without such an anchor (outside the range, or out of the view), the `topline` of `src` is mapped through the hunks (`dv.map`,
   with `back` from the old window), clipped to the line count. The other window shows as many virtual lines
   above it as `src` shows (`fill - (fill_src - topfill)`, not below 0). It is near, not exact.
3. The other window gets `topline`, `topfill`, `skipcol` and `leftcol` with `winrestview`. Its cursor line stays when
   it is in the view, else it goes `scrolloff` lines below the top (`dv.in_view`): else nvim scrolls back to the
   cursor.
4. The view is stored in `S.dv_split.expect`. `WinScrolled` comes after a redraw, so it comes for the other
   window too. A `WinScrolled` of that window with exactly that view is ignored (the guard against a loop).

When the old window scrolls, the tour window cannot start inside a wrapped line (its options are the user's:
no `smoothscroll`), so the anchor can be a row off there. The old window then moves to the row that the anchor has
in the tour window. Its next `WinScrolled` finds the tour window where it must be, and the loop stops.
`M._dv_sync(win)` runs the sync for the tests (there is no UI in them, so `WinScrolled` does not fire).

**Folds.** `dv.split_folds` makes the closed folds of the tour window (`dv.closed_folds`: `foldclosed` and
`foldclosedend`) in the old window, each one mapped through the hunks to old lines (`dv.make_folds`): manual folds
(`foldmethod=manual`, `foldenable` when there is a closed fold, `foldminlines=0`, `foldlevel=0`, `zE`, then `N,Mfold`
and `N,Mfoldclose`). nvtour made the window, so it does not save its options. It runs on each draw, and when
the folds of the tour window change (`apply_folds`: `focus`, `focus --steps`, a refold; `unfocus_buf`).

**Lifetime.** The window closes (`dv.split_close`: the state and the autocmds go first, then the marks in both
buffers, then the window) when the current step does not need it any more: another step, another view, `edit` took
the diff away, the step was removed, or `clear`. It closes the window only while it still has `w:nvtour_diff_old`;
a window that was the last of its tab stays as a normal window. When the tour window closes, the old window
closes too. When the user closes the old window (`:q`), `WinClosed` sets `S.dv_override[step] = "inline"` and
clears the state. The step is drawn again inline, with the tour window at its full width, and the split does not
open again for that step; `<leader>wd` can choose it again. `reset` clears the state before the window goes, so
its `WinClosed` sets no view.

`status` has `split = { win, step }` (nil when there is none) and prints `split: open (win W)`.

### Diff steps: flip

The flip key swaps the tour window of the current diff step between its new code and its old code, in place.
The old code is the ref buffer of the base, with the step drawn on its old range `o1..o2`. The note, the card and
the step do not change. The key again goes back to the new code. It is for the `inline` and `flip` views: the
`split` view shows both sides already. (The `flip` view of a step is the one with the marks on the new lines and
no old lines; this key is how the reader sees the old lines of it.)

A suggestion has the same key. Its other side is the proposed buffer (`dv.sg_buf`, "Suggested code"): the key
shows the proposed file, with the step drawn on its new range and the add marks, and the key again shows the real
buffer. In this section "the old code" is the other side of the step, so for a suggestion it is the proposed file.

**The key.** `flip` (`<leader>wf`) is in `DEFAULT_KEYS`, in `KEYS.tour` after `diff_view`, and in `key_actions`
(so it is in `keys_line`, the key line of the card). `:NvtourFlip` runs the same handler, `H.flip`. It returns `{ ok, flipped, message }`. A refusal
is `ok = true` with `flipped = false`, because it is not an error: `nvtour: not a diff step`, `nvtour: a new file has
no old code`, `nvtour: the split view shows both sides` (also `nvtour: the step has no lines`, `nvtour: the step is
not in a window`). A flip gives `nvtour: old code @REF` (a suggestion: `nvtour: suggested code`), and the way back `nvtour: new code`. When the window
cannot show the other side, the handler fails with exit 5 and the flip ends.

`S.dv_flip = { step, win, shadow }` while it is flipped.

**The shadow step.** The old side is drawn with a shadow of the step (`dv.shadow`): `setmetatable({ buf = old_buf,
l1 = o1, l2 = o2, parts = ..., diff = false, suggest = false, shadow_of = step }, { __index = step })`. The range is the old range
(for a step with no old lines, the one line where the new lines go). It takes all other fields from the step, also
`n`, so `render_step` draws it as the current step: the note, the rules, the marker, the "next" line and the range
style are as on the step. Its own fields (`extmark_ids`, `drawn_win`, `below`, ...) are on the shadow table, not on
the step. The marks are in `ns_steps` of the old buffer, and they are deleted with `dv.flip_unmark`. The marks of the
step stay in the new buffer. On the old lines of the blocks (`dv.old_marks`, the same function as the old window of
the split view):
- the tint `NvtourDiffDelete` (not with `vim.g.nvtour_diff_bg = false`) and the changed words
  `NvtourDiffDeleteText`;
- `-` in the first cell of the sign of the line (`dv.line_opts`; the second cell keeps the bar or the bracket);
- the `--expect` texts.

The parts keep their letters. An `old:` part is a normal part of its old lines. A new part on unchanged lines is
on the old lines that it maps to (`dv.map`). A new part on changed lines is left out (`gone`: it has no tag).
`part.focused` and `chapter_at` read the real step of a shadow, so a focus and a chapter are the same.

**The shadow of a suggestion** is on the proposed buffer, on its new range (`dv.extra_range`: `l1..l1 + #suggest - 1`).
Its marks are the ones of the new side (`dv.new_marks`): the add tint and the changed words, and `+` or `~` in the
sign of each line (`dv.line_opts`); there is no `-`, no `NvtourStrike` and no delete tint. A part on real lines
that the suggestion keeps is on the proposed lines that it maps to (`dv.map` from the real side to the proposed
file). A part on a real line that the suggestion deletes or changes is left out (`gone`).

**To the old code.**
1. `from = anim.capture(win)`: `win` is the tour window of the step, and it must show the buffer of the step.
2. `S.dv_flip` is set (the winbar and the card read it), and `dv.flip_swap(win, step, shadow, true)` runs. It shows
   the old buffer with `anim.show` (`noautocmd`: no `BufWinEnter` draw, no `apply_folds`, no follow).
3. **The view is mapped.** When `l1` of the step is in the view, its row stays (the top of its block, with the
   note, is where it was). Else the top line is mapped through the hunks, with the same `topfill` rule as
   `dv.sync`. The cursor and `leftcol` are mapped too. The tour window is the user's, so there is no
   `smoothscroll`: the view is as near as it can be. When the range is not in the window then, `scroll_to`.
4. **Folds.** The closed folds of the new buffer are made in the window for the old buffer (`dv.make_folds`, mapped
   through the hunks). The fold options of the window are not saved or restored again: `focus` saved them, and Vim
   keeps the manual folds and the options of each buffer in the window, and gives them back when the buffer comes
   back. After the flip back, the folds of the new buffer are the ones of before.
5. `render_step(shadow, win)` draws the old side.
6. There is no animation: a swap in place needs none (a jump to another step still fades).

The winbar has ` Δ REF (old)` in the flipped window (a suggestion: ` (suggested)`, no ` Δ`). The card has a third diff line `old code @REF · <leader>wf
new code` (a suggestion: `suggested code · <leader>wf real code`; the key part only when the key is installed), and its second line has `<leader>wf flip`.

**The winbar after a swap.** A buffer keeps the window options of the window that showed it last. The old buffer
(or the proposed buffer) was in the extra window of a split before, which has its own winbar (` old @REF` or
` suggested`), so the tour window got that winbar when the flip showed the buffer. `dv.flip_swap` sets the winbar
of nvtour again after it shows the other buffer, in both directions, when the window had the winbar of nvtour
before. It sets that value itself and does not call `set_winbar`, which keeps a winbar that is not ours.

**Back to the new code.** The same in reverse: `dv.flip_swap(win, step, shadow, false)` maps the view back (`dv.map`
with `back`), shows the new buffer, deletes the marks of the shadow and draws the step again, at once. When `unfocus` ran while it was flipped, the fold options that the new buffer needs are restored then
(`BufWinEnter` does not fire).

**The flip ends before anything else changes the step.** `dv.flip_end(keep_win)` clears `S.dv_flip`, deletes the
marks of the shadow and shows the new buffer again without an extra animation, in these cases:
- the current step changes: `make_current` for another step (follow mode in another window), `jump` (`next`,
  `prev`, `goto`, a click). A jump gives `keep_win` the window that it shows a buffer in itself, so the fade starts
  from the old view. `goto` of the same step shows the new code again;
- `edit` or `remove` of the step, and an edit of the buffer that makes the step stale;
- `view`, `range_style` and `diff_view` (`side.refresh` would draw the step again), `clear` and `start`.

When the window shows another buffer (the user ran `:b other` in it), the next action only clears the state. nvtour
never switches a buffer that the user chose. A `flip` key then makes a new flip.

**While it is flipped.** Follow mode ignores the flipped window (`follow.win`): the old buffer can have steps at a
ref, and they must not take the current step. Peek in it gives the current step. Part focus (`]r`, `[r`, the card
links) works on the shadow: `S.part_focus.step` is the real step, and `part.redraw` draws the shadow. `part.jump`
puts the cursor on the old line of the part (the first line for a part that was left out). `rerender_all`,
`rerender_buf` of the old buffer and `WinResized` draw the shadow again (`dv.flip_redraw`), not the marks of the
step in the old buffer.

`status` prints `flip: old code @REF` (a suggestion: `flip: suggested code`) and has `flipped = true` in `--json` while the current step is flipped.

### Links between steps

A jump to another file, or to another version of the same file, loses the "why" and the "where".
The current step shows the "where" above its note, and the "why" of the next jump below its range:

```
     ╭──────────────────────────────────────────────╮
   ▎ │ ◇ b.cpp @origin/master (1a2b3c4d5e6f)         │  ← the file and version, when they changed
   ▎ │ The cleanup thread erases the entry ...       │  ← the note
     ╰──────────────────────────────────────────────╯
88 ▎   cache.erase(key);
   ▎ ╶─ → next 4 · c.cpp:10: the reader uses `it` again  ← below l2: where ]w goes, and why (--via)
```

- **Source.** The source of a step is the step given with `--from N`, else the step before it.
- **Where.** The `◇` line is shown when the buffer is different from the step before it in the tour
  (the code the user saw last, also when `--from` names another step): the file
  name (`NvtourViaLoc`) and the version (`NvtourVersion`): ` @ref` for a step at a git ref, with the
  first 12 characters of the commit in `()` when the ref is not itself that commit, or
  ` · working tree` when the step before was at a git ref. The first step has no `◇` line.
- **Next.** The "next" line is shown when the next step is in another buffer or has a `--via` link.
  The location is `line N` in the same buffer, else `path:N` (with ` @ref`, or ` · working tree` when
  this step is the same file at a ref), then ` (from N)` when the link of the next step comes from
  another step, then the `--via` text (`NvtourVia`, with `` `code` `` and `**bold**` as in notes), else
  the label of the next step. `next N` has the colour `NvtourSign<Role>` of the next step. The
  `--via` text is not shown again on the arrival at the step: the same text twice is noise.
- Each link line is wrapped to the note width; continuation lines are indented by 2 cells.
- Only the current step shows link lines. Adding, editing or removing a step renders all steps
  again, so the steps next to it show the new links.

### Sheet link

A step can go with a step of a canvas of the `sheet` tool (a live visual canvas that an agent
drives from a CLI). `--sheet SHEET#STEP` on `step` and `edit` stores `{ sheet, step }` in the step.
SHEET is a sheet id (`[A-Za-z0-9_][A-Za-z0-9_-]*`). STEP is a number (0 is the overview) or a step
id (`[A-Za-z_][A-Za-z0-9_.-]*`). The Python CLI checks both (exit 2). A value without `#` is exit 2,
so a step id is never read as a sheet id. `start --sheet SHEET` sets the sheet of the tour; then
`--sheet '#STEP'` uses it, and `#STEP` without a sheet of the tour is exit 6. `--sheet ''` on
`edit` removes the link.

- **When.** Each time a step with a link becomes the current step: `goto`, `next`, `prev`, `first`,
  `last`, the keymaps, `<CR>` in the panel, and the jump to the first step by `step`. The call is
  in `make_current()`, the one place where the current step changes (every navigation goes through
  `jump()`, which calls it; the follow mode calls it too, see "Follow the cursor").
  `edit` and a render do not call it, unless the link of the current step changed. `remove` does
  not call it. `edit` and `remove` keep the links of the other steps. `clear` and `start` drop all
  links and cancel a call that waits.
- **How.** The Lua runtime runs `vim.system({ CMD, "goto", "-q", "--no-autostart", SHEET, STEP },
  { detach = true })`, never waits for it, discards the output and ignores failures. CMD is
  `vim.g.nvtour_sheet_cmd` or `sheet`. When CMD is not executable, nothing happens (no error).
- **Debounce.** The call starts 150 ms after the step became current; a later step replaces it
  (the last step wins). A step without a link also cancels the call of the step before it. Holding
  `]w` starts one process, not one per step.
- **Output.** The step line ends with `  ↔ sheet SHEET#STEP`; `status` and `--json` have `sheet`;
  the panel shows `  ↔ SHEET#STEP` after the step title (`NvtourVia`, muted).
- **Sheet change.** When the current step is the first step of the tour with a link, or links to
  another sheet than the last step before it in the tour that has a link (the sheet the user saw
  last), the block above its note has the line `↔ sheet SHEET` (`NvtourVia`, the id in
  `NvtourViaLoc`), after the `◇` line. Steps without a link between them do not count.
- **Remote and environment.** The nvim process starts `sheet`, so by default its environment
  decides which viewer is used. The CLI of `step`, `edit --sheet` and `start --sheet` also records
  `SHEET_SOCKET` and `SHEET_HOME` from its own environment (only these two, only when set and not
  empty) with the link. The runtime passes them in the `env` of `vim.system`, merged over the
  environment of nvim; without them the call uses the environment of nvim. So a
  `SHEET_SOCKET=tcp://127.0.0.1:PORT` forward works when nvim was started before the variable was
  set. A `#STEP` link without variables in its own call uses the ones of `start --sheet`. When nvim
  runs on a remote host, set the variable in the environment of the agent (or of nvim).

### Steps follow edits

The user can edit a buffer during a tour. The extmarks of a step move with the edit, but the numbers
`l1` and `l2` do not. So each step on a file (or on a git ref) has one **anchor**: an extmark in
`ns_anchor` over its lines. `sync_step` reads the anchor back into `l1` and `l2`.

- **Anchor.** `nvim_buf_set_extmark(buf, ns_anchor, l1 - 1, 0, { end_row, end_col = #line(l2),
  right_gravity = true, end_right_gravity = false, invalidate = true, undo_restore = true })`. A line
  inserted above the first line (`O`) moves the range down. A line inserted after the last line
  (`o`) does not make the range longer. A line inserted inside the range makes it longer. When a
  range ends on an empty line, its end is the start of the next line, so that the end is not read as
  an end that moved there. When the last line of the range is deleted, nvim moves the end to column 0 of
  the next line; that row is then the first line after the range. A step on a diagram has no anchor,
  because `diagram NAME` replaces all its lines.
- **Sync.** `sync_step` sets `l1` and `l2` from the anchor. It is called first in `jump`,
  `step_goto`, `H.edit` (when no new location is given), `H.remove`, `rerender_all`, `update_qf`,
  `render_panel`, `H.status` and `step_result`. This costs one `nvim_buf_get_extmark_by_id` per
  step. A step that changed is `stale` until it is drawn again.
- **Change detection.** Every buffer that gets a step is watched with `nvim_buf_attach(buf, false,
  { on_lines, on_reload, on_detach })`. The `on_lines` callback runs with the text locked, so it only
  starts a timer: 150 ms after the last edit (one timer per buffer, as in "Sheet link") the sync runs
  for that buffer. When a step of it is stale, `rerender_buf` draws the steps of this buffer again
  (not `rerender_all`: an edit in one file of a tour across 10 files does not draw the other 9), then
  the quickfix list and the panel are updated. The current step in another buffer is drawn again when
  the step after it is in this buffer (its "next" line shows the line). The focus ranges of the buffer
  have anchors too (a focus from the steps does not: §8); when they changed, the folds are made again (after `InsertLeave` while the user
  types). The callbacks call through `_G.nvtour`, so they survive a runtime upgrade.
  `on_lines` returns `true` (detach) when the buffer has no more steps and no focus: this is how
  `clear` detaches.
- **Reload.** `:e!`, or a reload after a change on disk (`autoread`), replaces the content, and the
  extmarks collapse. `on_reload` and `BufReadPost` (a fallback, also for a buffer that was wiped and
  loaded again) set `reloaded[buf]`; the next sync anchors each step of the buffer again from its
  last `l1` and `l2`, then checks the range and each `--expect` text. A range beyond the end of the
  file, or a missing text, makes the step lost (`lost_reason`). The file on disk is the source after a
  reload, so the agent runs `status` after files changed.
- **Lost steps.** Deleting all lines of the range makes the anchor invalid (an undo makes it valid
  again, and the step is back). A lost step has no marks in its buffer; the panel shows `✗ lost`
  after the range (`NvtourLost`, linked to `DiagnosticError`); the quickfix text ends with
  `(lost)`. `goto N` fails with exit 6 and `step N: its lines were deleted; re-point it with: nvtour
  edit N FILE:L1-L2`. `next`, `prev`, `first` and `last` skip a lost step with a notification (and a
  warning in the CLI output). `edit N --note ...` without a location changes the other fields and
  keeps the step lost; `edit N FILE:L1-L2` gives it new lines and a new anchor.
- **Report.** `status` has per step `orig_l1`, `orig_l2` (the lines that the agent gave), `lost`,
  `lost_reason` and `modified` (the buffer differs from disk), and the top-level list
  `modified_files`. The text shows `(was 88-90)` after a step that moved, `(lost: reason)` after a lost
  step, and the line `modified: a.cpp, b.cpp` after the steps. `step`/`goto` output ends with
  `(lost)` for a lost step. A line number from `rg` on disk can differ from the buffer when the file is
  in `modified`.
- **Diagram steps.** `diagram NAME` for a name that exists checks the steps on it again: a step beyond
  the new last line is still an error (nothing changes); a step whose `--expect` text is not in its
  lines any more is lost, until a later version of the diagram has the text again.
- **Upgrade.** `rerender_all` makes the anchor of a step that has none (a step of an older runtime, or
  a step whose buffer was loaded again), from its `l1` and `l2`. `reset` clears `ns_anchor` in all
  buffers and cancels the timers. `clear_step_marks` clears `ns_anchor` too. Reading or writing an
  anchor never changes a buffer: anchors are extmarks (§12 rule 1 is the same).

### Follow the cursor

`jump(step)` shows the buffer, enters the window and calls `make_current(step, win, opts)`. That
function is the one place where the current step changes: it sets `tour.current`, draws the old and
the new step, sets the winbar of `win` and starts the sheet link (`sheet_schedule`). With
`opts.scroll` (a jump) it also scrolls, notes the cursor position in `state.follow_jump` and flashes
the range. With `opts.lists` it also runs `update_qf(n)` and `render_panel()`. `jump` does not set
`lists`: its callers do that, because `add_step` jumps before the step is in the tour.

`vim.g.nvtour_follow_cursor` (`true` or `1`; default off) turns the follow mode on. The one
`CursorMoved` autocmd (group `nvtour`, not `CursorMovedI`) always exists and returns at once when the
mode is off or the tour has no step; `:NvtourFollow` only flips the option. A move in a window that
shows a buffer with a step starts a 100 ms timer of that window (`state.follow_timers[win]`, like the
sheet link and the sync after an edit; `reset` and `:NvtourFollow` (off) cancel them). The window is
a file window or a diagram window; the panel, the windows of a diff tab, the old window of a split view
(`w:nvtour_diff_old`) and a tour window that is flipped (it shows the old code, and the steps at a ref in that buffer
must not take the current step) never count.

When the timer fires, the window must still show the same buffer. `sync_buf(buf)` reads the anchors.
The step with the cursor line in `l1..l2` is chosen: the greatest `l1`, then the smallest `l2` (the
innermost; the current step wins a tie); lost steps are skipped. When it is not the current step,
`make_current(step, win, { lists = true })` runs, with `win` the window of the cursor (not
`state.tour_win`: the buffer can be in several windows). Nothing else changes: no scroll, no flash, no
`notify`, no cursor or focus change. `state.tour_win` is not set. No step under the cursor: the
current step stays. A jump moves the cursor to `l1` of its step; the check ignores that one position
(`state.follow_jump`), else a smaller step that starts on the same line would take the current step
from the step of the jump. `status` has `follow`.

### Animation

`anim.on()` is `state.animate` (the animate key or `:NvtourAnimate [on|off|toggle]`, through the
handler `animate`), else `vim.g.nvtour_animate` (`true`/`1` or `false`), else true when `nvim_list_uis()` is not
empty: a headless nvim (the tests) does not animate. `status` has `animate`.

`jump` first ends every animation (`anim.finish_all`: the end of one sets a view), then, before
`show_buf`, records `from = { win, buf, view, step }` (the window, its buffer and `winsaveview()`, and
the current step). `make_current` sets the final state as before: the current step, both steps drawn,
the winbar, the card, the cursor and the view (`scroll_to`). Then `anim.start(step, win, from, done)`
animates the view from `from` to that state, and `done` flashes the range. Nothing is animated when
`show_buf` gave another window, or when the old buffer is not loaded.

- `anim.run(win, ms, frame, done)`: one uv timer per window (`state.anims[win]`, every 16 ms) calls
  `frame(t)` with `t` = the elapsed time / `ms` until it is 1, then `done()`. A new animation in the
  window, `dispatch` (each command, before its handler), a key (`vim.on_key`, scheduled: only the
  animations that ran when the key was typed) and `reset` end it: `finish` stops the timer and runs
  `done` at once. The follow check skips a window with an animation (the scroll moves its cursor).
- **Scroll** (the same buffer; `vim.g.nvtour_scroll_ms`, default 500): `n` = the lines between the old
  and the new top line, as `<C-e>` counts them (a closed fold is one), at most the window height. From
  the final view, `n` times `<C-y>` (or `<C-e>`, upwards) goes back towards the old view; each frame
  then scrolls `round(n * (1 - (1 - t)^3)) - moved` lines forward (eased out). The last frame is
  `winrestview` of the final view.
- **Fade** (another buffer; `vim.g.nvtour_fade_ms`, default 500; needs `termguicolors`; not when either
  buffer has a `'bufhidden'` other than `""` or `hide`). A float that blends (`winblend`) shows the
  windows under it, never another float, and its blank cells show the text under them. So the old text
  cannot be a float: for the first half the window shows the old buffer again (`noautocmd keepalt
  keepjumps buffer N`, then `winrestview`), with `'modifiable'` off, and with the step before drawn as
  the current step, as it was before the jump. Over the text area lies the curtain: a float (zindex 1,
  `minimal`, `winblend` 100) on a scratch buffer `nvtour://fade` of blank rows. `NvtourFade` (in the
  namespace `nvtour_fade`, `bg` = the `Normal` bg) covers the gutter of every row and the whole row
  where the old and the new row differ; its `blend` is `100 - 100 * sin(pi * t)`, and
  `nvim_win_set_hl_ns` is called again after each change (a change of the group alone redraws
  nothing). At `t >= 0.5` the curtain is opaque: the new buffer comes back at the final view, the old
  step is drawn again as a step that is not current, and `'modifiable'` is restored. `done` closes the
  curtain.
- **Rows that stay.** `anim.row_keys(win)` gives each text row a key: the line, the part of a wrapped
  line, and the extmarks on it (column, hl group, line hl group, virtual text; not the flash). The rows
  are counted from the view with `nvim_win_text_height` (the window was not drawn since its view
  changed, so `screenpos` is out of date). Rows of virtual lines and closed folds have no key. For the
  same file at another version (`b:nvtour_ref.file` or the buffer name), the old view starts at the
  old line of the new top line (`vim.diff` indices: a changed line maps to the first line of its
  change), when that is less than a window height from the old view. Then the old text is shifted by
  the rows (at most half the window) that give the most equal keys: the notes of the two steps differ
  in height.
- **Title card.** `anim.card(step, from.step)` gives the lines: the chapter name (no `## `, in `NvtourPanelChapter`) when `chapter_of` differs
  (`card.chapter`), and `◇ ` + `version_segs` when the step before is not `same_doc` (or there is none).
  `card.hold` adds `vim.g.nvtour_title_ms` for the chapter line and `vim.g.nvtour_file_ms` for the file
  line (each default 1500; 0 leaves that line out).
  **Where the change shows.** The card only shows what is not on the screen yet. `anim.start` drops it
  in the inline view (the step has the chapter heading and the change of file or version), and in the
  side view with the card shown, where `side.flash(card)` lights up the changed parts of the card
  instead: `side.render` keeps `S.card.spots` (the chapter name on the first line; the file line and
  the version lines), `S.card.lit` is the lit parts, and `side.light` puts them in `side.FLASH_NS`
  after each redraw of the card (the panel redraws it after a jump). Each part has its own group
  (`NvtourCardFlashChapter`, `NvtourCardFlashFile`) with the `bg` of `NvtourFlash`: it blinks, on and
  off every `side.BLINK_MS` (200), for its time (`title_ms`, `file_ms`), in an `anim.run` on the card
  window. A highlight is set only when it changes, as each `nvim_set_hl` redraws the screen.
  A new chapter also lights up in the winbar: while `S.winbar_lit` is set, `M.winbar` draws the
  chapter with `NvtourWinbarFlash` (the colours of `NvtourPanelChapter`, on the light when it is on,
  else on the `WinBar` background) instead of `NvtourPanelChapter`.
  There is no curtain hold then, so the jump does not wait. Only the side view with a hidden card
  keeps the title card on the curtain, as below.
  `anim.start` fades instead of scrolls when the chapter changes in the same buffer (with a card); the old view then
  draws the old step as current and the new one as not current, as before the jump. The fade runs
  `fade + card.hold` ms (no chapter line: a new chapter in the same buffer scrolls): in for `fade / 2`,
  opaque for `hold`, out for `fade / 2`. `anim.card_layout`
  places a box (`╭─╮ │ │ ╰─╯`) with the lines in the middle rows; `anim.card_put` writes it into the
  blank rows of the curtain (`nvim_buf_set_text`) only while the curtain is opaque, and blanks them
  again before it clears: a blended float fades its characters only half way, and its blank cells show
  the text under them. Each chunk gets `NvtourFade<Group>` in `nvtour_fade` with `blend = 0` and the
  `fg` of its group mixed with the background, so the card fades in and out over `min(150, hold / 3)`
  ms of the hold. The rows of the card are always covered (`line_hl_group`). With the animation off,
  there is no fade and so no card. Floats of plugins on the window (treesitter-context) stay above the
  curtain.

### Peek a step

A step that is not current has a one-line note. `peek` shows all of a step in a float at the cursor,
without a change of the current step (`make_current` is not called: no redraw of the steps, no winbar,
panel, quickfix or sheet change). The key (`peek` in `DEFAULT_KEYS`), `K` in the panel and
`:NvtourPeek [N]` all call `H.peek({ n })`. The step is `n`, else the step of the panel line (when the
current window is the panel), else the one under the cursor (`peek.step_at_cursor`: `sync_buf`, then the
same choice as follow mode: greatest `l1`, then smallest `l2`; lost steps do not count). In the old window of a
split view and in a flipped window, the step is the current step. No step:
`nvtour: no step here`. `n` out of range: `fail` (exit code 6; a warning in the user command). When a float
is open, `H.peek` closes it first; the same step again (or no step) only closes: that is the toggle.

`peek.lines(step, width)` builds the lines with the functions of `render_step`, which return chunk lists:
`arrival_lines` (the `◇` line is added, after the chapter heading, when the arrival lines have none,
because the peek is about one step), `note_chunks(note, width, true)` (plain, no prefix), `dv.peek` in the frame `peek.box` (the box of a diff step or
a suggestion, see "Diff steps" and "Suggested code"), and `next_lines`. A lost step gets a `✗ lost` line first. The chunks become the lines of a scratch buffer
`nvtour://peek` (`bufhidden = wipe`) with one extmark per chunk (`ns` `nvtour_peek`). The window is
`nvim_open_win(buf, false, { relative = "cursor", row = 1, col = 0, border = "rounded", style = "minimal",
focusable = false, zindex = 60, title = "N/T label" })`, `winhighlight = FloatBorder:NvtourFrame<Role>`. The
text width is `vim.g.nvtour_note_width`, else the window width minus the gutter and the border, at most
100 (the panel is narrow: the editor width). The height is the number of lines, at most half the window.

`S.peek = { win, buf, step, group, maps }` exists while it is open. One augroup `nvtour_peek` (created on
open, deleted on close) has `CursorMoved`, `CursorMovedI`, `BufLeave`, `WinLeave` and `WinClosed` of the
source window. They close the float with `vim.schedule` (not all windows can be closed inside an autocmd).
A cursor event closes only when the cursor is not where it was at the open: a `CursorMoved` that was queued
before the key must not close the float that the key opened. `<Esc>` and `q` are buffer-local maps in the
source buffer while it is open; the entry of `maparg` with `buffer = 1` (a map of the user) is not
replaced, and the maps are removed on close. `peek.close` is the one place that undoes all of it; `reset`
(`clear` and `start`) calls it. It reads only `S.peek`, so it also closes a float of an older runtime.

### Frame and band

All virtual lines of a step (link lines, the note, the collapsed note) must not look like code. Both
styles start the lines in the gutter (`virt_lines_leftcol`) with blank cells up to the code column
(`textoff`), so the text is in the column of the code, and in the current step the gutter has `▎` in
`NvtourSign<Role>` in the column of the range bar, so one bar goes from the note through the range.
The column is `textoff - number width - 1` (the second cell of a 2-cell sign column before the
numbers; the number width as in nvim: `max('numberwidth', digits + 1)`); there is no bar with a
`'statuscolumn'`, `signcolumn=no` or `signcolumn=number`. Both need a window: a step drawn without
one gets plain lines, and is drawn again on `BufWinEnter` in the window that shows its buffer.

**Frame** (the default). No background. The block above `l1` of the current step (the chapter heading, the `◇` line and the
note) is in a frame `╭─╮ │ │ ╰─╯` in `NvtourFrame<Role>` (the role accent blended 75 % over `Normal`
bg), from the code column to the right edge of the window, or to `vim.g.nvtour_note_width` + 4 cells when that is set (notes then wrap at that width); the note has no `╭ │ ╰ ▸` prefixes in it.
The "next" line gets a lead `╶─ ` in `NvtourFrame<Role>`, a collapsed note a lead `╶─ ` in
`NvtourNoteBorder` (instead of `╶ `); continuation lines are indented by 3 cells. The `## Name` line of
a chapter start is the first line of that block, also for a step that is not current (the lead is then
before the heading and the collapsed note is indented below it). The frame costs 2
screen lines per block; `scroll_to` counts them.

**Band** (`vim.g.nvtour_note_style = "band"`). Each line has `NvtourNoteBg` (a light tint, blended from `Normal`) over the full window
width: the chunks get `{ "NvtourNoteBg", group }` (so the band shows under a group without a background, such as `NvtourNoteCode`), and
blank padding goes to the window width. The lines start in the gutter (`virt_lines_leftcol`) with
blank cells up to the code column (`textoff`), so the text is in the column of the code. In the
current step the gutter has `▎` in `NvtourSign<Role>` in the column of the range bar, so one bar goes
from the note through the range.

### Suggested code

`--suggest` gives the lines that would replace `l1..l2`. The buffer and the file never change. A suggestion is a
diff whose real side is the old side (see "Diff steps"): the lines of the range are the old side, and the
**proposed file** is the new side. The step uses the same engine as a diff step (`dv.sides`, `dv.range`,
`dv.layout`, `dv.draw`, the views, the split window, the alignment and the flip); the differences are below.

**The proposed file** (`dv.proposed(step)`). The lines of the buffer of the step with `l1..l2` replaced by
`step.suggest`. It is nil for a step with no suggestion, a lost step, or a buffer that is not loaded. It is
`S.dv_sg[step] = { tick, l1, l2, suggest, old, lines, hunks, buf, syntax }` (weak keys), cached for the
`changedtick` of the buffer, `l1`, `l2` and the suggestion. An edit of the buffer, a move of the step or a new
suggestion gives a new one, so the diff follows the edit. The hunks are `dv.hunks(lines l1..l2 of the buffer,
suggestion, l1 - 1)`: only the range is diffed, and the hunks are numbered as in the whole files. The range on the
new side is `l1 .. l1 + #suggest - 1` and `dv.range` has `wide`, so every hunk is in the step (no edge rule): a
suggestion that only deletes lines is a deletion. The stats are the ones of a diff: a pair is two alike lines
(`dv.words`), `deleted` counts the real lines that go, `added` the new lines in no pair. A line that the suggestion
keeps is in no hunk. `--suggest` always replaces the whole range, so the lines that stay must be in it.

**The scratch buffer** (`dv.sg_buf(step)`) is made when a view needs it (the split window and the flip; the inline
view does not). It is named `nvtour://suggest/N/REL` (`N` is the step number when it was made, `REL` the path of
the file), `buftype = nofile`, `bufhidden = hide` (the marks stay when no window shows it), `swapfile` off, not
modifiable, with the `filetype` of the buffer of the step, so it has the syntax of the file. It has `b:nvtour_ref =
{ ref = "suggested", file }`, set before the filetype, so a `FileType` autocmd can see it. nvtour writes it (the
only write, to an `nvtour://` buffer, §12) and writes it again when the proposed file changed (`written` is the
tick of the lines in it). `dv.sg_drop(step)` deletes it and the cache entry: `edit --suggest ''` (after the steps
are drawn again, so the split is closed first) and `remove` do it; `clear` and `start` delete all `nvtour://`
buffers.

**Inline drawing** (the current step: `render_step` → `dv.layout` → `dv.draw`). A block of the layout has `at`: the
line of the buffer above which its new lines go, the first real line after the block when it is in `l1..l2`, else
nil (the block ends at `l2`: below `l2`).
- **Real lines that the suggestion deletes or changes** (`L.osign`): the delete tint (`NvtourDiffDelete` as
  `hl_group` with `hl_eol`, `priority = 110`; never `line_hl_group`, which hides the words), the changed words of a
  pair in `NvtourDiffDeleteText` (`priority = 130`), and `-` in the first cell of the sign (`dv.line_opts` with
  `old`; the second cell keeps the bar or the bracket). There is no strike on the tint: it makes the code hard to
  read. `vim.g.nvtour_diff_bg = false` leaves out the tint; then these lines get `NvtourStrike` from the first
  non-blank character to the end of the line (`priority = 140`; strikethrough only, so the syntax colour stays), so
  they still have a mark of their own. A real line that stays has nothing more than the other lines of the range.
- **New lines** are virtual lines (`dv.vline`, the function of the old lines of a diff step, with the add colours):
  the gutter has `+` (`~` for the new line of a pair) in the first sign cell (`NvtourDiffSignAdd`,
  `NvtourDiffSignChange`), the bar in the inline view and blank number cells (the line is not in the file);
  the code has its syntax colours on `NvtourDiffAdd`, the changed words of a pair in `NvtourDiffAddText`, and
  the padding to the window width is `NvtourDiffAdd`. Tabs are expanded with the `'tabstop'` of the buffer. There
  is no shift of the indentation: the code is in the code column. A line wider than the window is cut with `…`.
  The syntax colours come from `code_chunks` on the whole proposed file, cached in `S.dv_sg[step].syntax`, so a line
  out of its context (in a comment, a string) is right; a byte without a group is `NvtourSuggest`. There are no
  parts or `--expect` marks on these lines (they are on the real lines).
- **Placement.** The new lines of a block go right after its real lines: as `virt_lines_above` on the real line
  `at`. A block that ends at `l2` (also a block of new lines only at the end) puts them below `l2`, in the extmark
  below `l2` before the "next" line (the side view: before the bottom rule); `step.below` counts them, so
  `scroll_to` sees them. A pure addition before `l1` (`at = l1`) goes above `l1` in the extmark of the note, after
  it (the side view: after the top rule), as the old lines of a diff step. A pure deletion has no virtual line: the
  real lines have the delete tint.
- The frame titled ` suggested ` is gone. The card says it (below).
- **Other steps.** The inline view has one collapsed line below `l2`, `╶─ suggested: +3 −2 ~1`
  (`NvtourNoteCollapsed`, in the frame or the band; instead of `suggested: N lines`). The side view has nothing.
- **Peek.** The box of a diff step (`dv.peek`, for each block `- ` and `+ ` lines, with syntax colours, tints and
  word spans, `⋯` between blocks), titled ` suggested +3 −2 ~1 `. The `-` lines are the real lines of the blocks.
- **Card.** `suggested change · +3 −2 ~1` instead of the diff line, then `view VIEW (FROM)` and the keys (`dv.card`).

**Views.** `dv.view` works as for a diff step: `diff_view` of the step (the CLI and the schema accept it with
`suggest`), the key `<leader>wd` (`H.diff_view`: the current step must be a diff step or have a suggestion),
`vim.g.nvtour_diff_view`, else `dv.auto` of the diff of the suggestion (a rewrite of a block is `split`). The
flip key works too. In the views `split` and `flip` the tour window has the marks of the real lines only (tint,
words, `-`) and no virtual lines of new code.
- **Split** (`dv.split_want` with `side = "right"`). The tour window keeps the real buffer. The extra window is on
  its right and shows the proposed buffer (`dv.sg_buf`); nothing is copied. The marks of the new side (the add tint,
  the words and `+` or `~` as a sign of its own) are on the proposed buffer, and its rules are `── suggested ·
  L1-L2 ───` and a plain line. The winbar of the extra window is ` suggested`. The alignment, the scroll sync, the
  cursor line and the folds are the ones of the diff step ("Diff steps: the split view"). The window closes with
  `edit --suggest ''`.
- **Flip.** The tour window shows the proposed buffer, with the shadow step on `l1 .. l1 + #suggest - 1` and the
  add marks; the key again shows the real buffer. The winbar has ` (suggested)` (see "Diff steps: flip").
  `edit --suggest ''` ends it.

`status` has `suggested = { added, deleted, changed, view, view_from }` per step (`dv.suggested`) next to `suggest`
(the lines), and the text line `+ suggested: N lines, +A −D ~C, view VIEW (FROM)`; the results of the step commands
have `suggested` too. `edit` of the buffer, `--suggest TEXT|-` and `--suggest ''` redraw the step with the new diff.

### Side view

`side.view()` is `S.view` (set by `view`), else `"inline"` when `vim.g.nvtour_view == "inline"`, else `"side"` (the default). All of the
above is the inline view. In the side view (`render_step` → `side.draw`):

- **Every step:** the line numbers (`number_hl_group`) only. No note, link line, chapter line, eol marker
  or collapsed line of a suggestion or a diff.
- **Current step:** the range style and the `--expect` marks (as inline). A suggestion is drawn as in "Suggested
  code", without the gutter bar: the tint and `-` on the real lines that go, and its new lines as
  virtual lines between the real lines. The new lines that go below `l2` come before the bottom rule, and a pure
  addition above `l1` comes after the top rule. `step.below` counts the lines below `l2` (the new lines and the
  rule) for `scroll_to`. A diff step has its tints, signs and old lines (§6, "Diff steps"): the old lines come
  after the top rule, and the sign of the range style keeps its second cell (`~┌`).

The **range style** is `S.range_style` (from the cycle key or `range_style STYLE`), else
`vim.g.nvtour_range_style`, else `rules`; an invalid name falls through, and `vim.g.nvtour_range_style` works
alone, when the key was never used (`side.style_name` keeps the `nil` of `S.range_style` from ending the loop).
It is parts joined by `+`:

- `rules`: a virtual line above `l1`, `── N <mark> <title> ───`, and one below `l2`, `─────`, in
  `NvtourFrame<Role>`, from the code column to the right edge (or `nvtour_note_width` + 4).
- `bracket`: `sign_text` ` ┌`, ` │`, ` └` (one line: ` ▸`) in `NvtourSign<Role>`.
- `spotlight`: `NvtourDim` (`hl_eol`, priority 200) from line 1 to `l1 − 1` and from `l2 + 1` to the end.

`side.STYLES` is the cycle: `rules`, `bracket`, `spotlight`, `rules+spotlight`.

The **step card** is a scratch buffer `nvtour://step` (`nofile`, `hide`, markdown, treesitter started)
in a `split = "left", win = -1` window of the tab of the tour window, width `clamp(columns * 0.28, 36, 64)`,
`winfixwidth`, `wrap`, `linebreak`, `conceallevel = 2`, `statuscolumn = "  "`. `side.render()` (called by `make_current` before
`render_step`, so the rules get the final width, and by `render_panel`) opens it in the side view when there is
a current step and closes it otherwise. Lines, highlighted with extmarks in `nvtour_card`:

```
1/3 ✗ fault · <chapter>                 NvtourSign<Role>, NvtourPanelChapter
<label>                                 NvtourCardTitle
<path>:<range>                          NvtourPanelFile
working tree · <branch> @ <sha12>       the version, see below
repo <name> | worktree <name>           the repository
diff against <ref> · <sha12> · +3 −2 ~1  a diff step: the base and the stats (`· new file`: no stats)
suggested change · +3 −2 ~1             a suggestion: the stats of its diff, instead of the line above
view inline (auto) · <leader>wd view     the view, where it comes from, the installed keys
↔ SHEET#STEP                            NvtourVia
↑ from N: <via>                         --via or --from of this step
────                                    overlay virt_text, the window width (drawn again on WinResized)
<note lines, raw markdown>
Watch                                   NvtourCardTitle
• <expect>                              one line each: NvtourSign<Role>, NvtourNoteCode
────
Next  <next key>                        NvtourCardTitle, the key in NvtourPanelProgress
N <mark> <title>                        NvtourSign<Role>, NvtourLabel<Role> ("last step" at the end)
<link_loc>                              NvtourViaLoc
↓ <via of the next step>

Previous  <prev key>                    the same block without the via ("first step")
```

The version lines come from one `git -C DIR rev-parse --show-toplevel --absolute-git-dir
--git-common-dir HEAD --symbolic-full-name HEAD` (cached per directory for 2 s, 1 s timeout). A step on a
file: `working tree · <branch> @ <sha12>` (the branch from `refs/heads/...`, else `detached`). A step at a git
ref: `git ref <ref> · <sha12>`, or `commit <sha12>` when the ref is a prefix of the commit. Then `repo <name>`
(the toplevel's name), or `worktree <name>` when the common dir is not the git dir (a linked worktree). A
diagram: none. The window has `statuscolumn = "  "` (`side.MARGIN`): a left margin, also on wrapped lines;
the rules end the same 2 cells before the right edge.
`fillchars = "eob: "`, `breakindentopt = "list:-1"` with a `formatlistpat` for `•`, `-`, `*`, `+` and `1.`
(a wrapped item goes on under its text). Card keys: `<CR>` and `<LeftRelease>` (a click) run `card_go`: on a line of the Next or Previous block (`card.line_map`) it goes to that step, on a link of the note to its part (§6, "Parts"); `q` runs `card`.

`card` hides the card when the side view shows it (`card.user_closed = true`: `side.render` keeps it closed,
also on jumps), else shows it and sets the side view. `view side` resets `user_closed`, so the side view comes
back with its card; so does `clear`. `<leader>ws` and `:NvtourCard` run it.

`view [inline|side|toggle]` and `range_style [STYLE]` (it also sets the side view) render all steps again
(`rerender_all`), draw the card, scroll the current step into view (`scroll_to`) and render the panel. A bad
name is exit 2. Both return a `message` that the keys show. `status` returns `view`, `range_style` and
`card` (open). `clear` closes the card; the view stays for the next tour.

## 7. Panel

A scratch buffer `nvtour://panel` (`buftype = nofile`, `bufhidden = hide`, `swapfile = false`,
`filetype = markdown`, `modifiable = false` outside rendering) shown in a `botright vertical`
split. Window options: width `clamp(floor(columns * 0.3), 40, 70)`, `winfixwidth`, `wrap`,
`linebreak`, `nonumber`, `norelativenumber`, `signcolumn = no`, `foldcolumn = 0`,
`cursorline`, `breakindent`, `conceallevel = 2`, `concealcursor = nc` (hides the markdown markers),
`winhighlight = "Normal:NormalFloat"` optional.

Rendered content:

```
# <title or "Walkthrough">                    2/3      ← progress: virt_text, NvtourPanelProgress

## Why does it fail?                                    ← chapter: NvtourPanelChapter (link: Title)
src/a.cpp                                               ← NvtourPanelFile
▶ 1. ✗ 412-415  dangling iterator  ↔ arch#cache      ← sheet link (--sheet): NvtourVia
    ↓ the cleanup thread erases the entry               ← --via of step 2: NvtourVia
src/b.cpp
  2. → 88       erase on cleanup thread
src/a.cpp
  3. ✓ 430      the fix

`]w` next · `[w` prev · `[W` first · `]W` last · `<leader>wp` panel · `<leader>wc` clear · `<leader>wk` peek · `<CR>` jump · `q` close

---
<free markdown text set via `nvtour panel`>
```

Steps keep the tour order; a file name line starts each run of steps in the same file (for a ref
step: in the same file at the same commit, shown as `path @ref`). A chapter is a line `## Name`
before its first step (and after an empty line, unless it is the first line); the file name line
starts again after it. The link line (`↓ [from N: ]via`) of the first step of a chapter stays: it
comes after the heading and before the file name line (a heading ends the run of a file, but not the
link from the step before). `<CR>` on the chapter line goes to the first step of the chapter. The winbar
shows `Name · 3/12 ...` for a step in a chapter; the name is shown only when the left part fits with it
(the label is cut after the name is left out). `N. <mark>`
is highlighted with `NvtourSign<Role>`; marks: `✗` fault, `→` flow, `✓` fix, `○` context, `•` info.
A step without a label shows the first line of its note (markers removed, cut to 60 cells); the
quickfix item text uses the same. Before the first jump the progress is `N step(s)`. The footer line
lists only the keys that were installed (the chapter keys: only when there are chapters); the keys are inline code so markdown does not read
`[W first · ]W` as a link. A step with a `--via` or `--from` link gets a line `↓ [from N: ]<via>`
before it, and before its file name line, so a link to another file shows before the file changes.
A diff step has a muted ` Δ` (`NvtourVia`) after its range. `<CR>` or `<LeftRelease>` (a click: the press has moved the cursor) on a step line goes to that step; on a chapter line, a file name line or a link line it jumps to the step after it. The panel opens in the tab of the tour
window; a panel window left in another tab is closed first.

Paths shown relative to `W` (passed from Python as `workspace`). The current step line gets an
extmark `line_hl_group = NvtourPanelCurrent`. Buffer-local normal-mode maps in the panel: `<CR>`
jumps to the step under the cursor (in the tour window, not the panel), `K` peeks at that step (§6,
"Peek a step"; the float is anchored at the panel cursor), `q` closes the panel and
sets `panel.user_closed = true`. `panel --toggle` or `panel TEXT` reopen it and reset
`user_closed`.

If the user closes the panel window by other means, `panel.win` becomes invalid; treat it as
closed (do not reopen automatically for steps if `user_closed`).

## 8. Focus

`focus FILE:L1-L2 [L3-L4 ...] [--context N] [--dim]` — show only the given ranges of one file. Each
range (the first one and each extra one) can be a text range (§4, "Ranges by text"); the CLI sends
`{ query = ... }` instead of `{ l1, l2 }` and `H.focus` resolves it on the lines of the buffer, once.

- Ranges are extended by `N` context lines (default 2), merged if overlapping, clamped to the
  buffer.
- Before the first step of a tour, `focus` shows the buffer in the tour window and moves the cursor
  to the first range. During a tour it does not move the view: folds are applied now if the tour
  window shows the buffer, else when the buffer is shown (by a step or by the user).
- Default (fold mode): save the window's local `foldmethod`, `foldenable`, `foldlevel`,
  `foldminlines` into `state.focus[buf].saved[win]` (one entry per window); set them with
  `:setlocal` semantics (`foldmethod = manual`, `foldenable = true`, `foldminlines = 0`);
  `normal! zE` (pre-existing manual folds in that window are lost); then for every gap between
  kept ranges `vim.cmd(("%d,%dfold"):format(a, b))`; close them (`zM` would also close kept
  regions, so instead create folds already closed: after creating, `normal! zM` then `zv` at the
  cursor is wrong; use `vim.cmd(("%d,%dfoldclose"):format(a, b))` per gap).
- `--dim` mode: no folds; one extmark per line outside the ranges with `line_hl_group =
  NvtourDim` in `ns_focus`. Buffer-local, works regardless of window.
- The ranges follow the edits of the user like the steps do: each range has an anchor in `ns_anchor`
  (§6, "Steps follow edits"). After an edit the ranges are read back and the folds are made again;
  a range whose lines were all deleted is dropped.
- Focus state is per buffer. When `step` later shows that buffer in the tour window, fold-mode
  focus is re-applied (folds are window-local and may be gone). Fold the step's own range open
  (`zv` after the jump already does this).
- `unfocus [FILE]` — for each saved window: if it still shows the buffer, `normal! zE` and restore
  the options; if it shows another buffer now, keep the saved options in `pending_folds` and restore
  them on the next `BufWinEnter` of that buffer in that window (another buffer's options are never
  touched). Clear `ns_focus` extmarks, drop the state. FILE is compared with the stored path (no
  `bufnr()` pattern). With no FILE, unfocus all.

**Focus from the steps.** `focus --steps [FILE] [--context N] [--dim]` (`H.focus_steps`) focuses every
toured file, or only FILE, on the ranges of its steps. It groups `state.tour.steps` by buffer (diagram
steps and lost steps are skipped; ref buffers are included, as they are normal buffers with folds) and
calls `focus_buf(buf, file, ranges, ctx, dim, move, from_steps)` once per buffer. `H.focus` calls the same
function once, so there is one implementation of the folds and the dim. `move` is `false`: the view stays.
The result is `{ ok, focus = { per file: file, ref, ranges, mode, deferred } }`; the CLI prints one
`focus: file ranges (mode)` line per entry (`file @REF` for a ref buffer). No step in the tour or in FILE
is exit 6; a range together with `--steps` is exit 2 (in the CLI).
- **Sticky.** `focus_buf` sets `state.focus[buf].from_steps = { context, dim }`. `refocus_steps(buf)`
  reads the ranges of the steps again (`step_ranges`, `merge_ranges`) and, when they changed, makes the
  folds (`refold`) or the dim marks (`draw_dim`) again. It runs from `rerender_all` for every buffer that
  has such a focus (so `step`, `edit`, `remove` and `apply` work with it, and an `edit` that
  moves a step to another file changes both files) and from `sync_fire` when the steps of a buffer
  moved or were lost (a user edit, §6). When no step is left in the buffer, `refocus_steps` calls
  `unfocus_buf`. When the ranges are the same, nothing is done, so the folds that the user opened stay.
- **No anchors of its own.** A plain focus has anchors for its ranges. A focus from the steps has none
  (`anchors = nil`; `sync_focus` and `reanchor_buf` skip it): its ranges come from `step.l1` and `step.l2`,
  which `sync_step` reads from the anchors of the steps. Two sets of anchors would fight about the same
  lines: after an edit the two sets could give different ranges, and the folds would follow the one that
  was read last.
- **Scope.** Only the buffers that were focused stay in sync. A file that gets its first step after
  `focus --steps` is not focused; run the command again (it is safe to repeat: it restores the fold
  options and takes them again). `focus FILE:...` on the buffer replaces the focus (it is no longer
  from the steps); `unfocus`, `start`, `clear` and `reset` end it. `status` shows `from_steps = true`
  and the text `(fold, from steps)` or `(dim, from steps)`. `apply` has no `focus --steps` key.

## 9. Read-only diff

`diff FILE (--ref GITREF | --file PATH | --stdin) [--title TEXT]`

Python obtains the "other" content: `--ref` → `git -C <toplevel> show <GITREF>:<path relative to
toplevel>` (error 6 if git fails, with git's stderr); `--file` → file contents; `--stdin` → stdin.
Sent to Lua as a list of lines plus `title` (default `GITREF` or basename).

Lua: `tabnew`; in the new tab's window create a scratch buffer named
`nvtour://diff/<title>/<basename>` (`buftype = nofile`, `bufhidden = wipe`, `swapfile = false`),
set lines, set `filetype` from `vim.filetype.match({ filename = path })`, `modifiable = false`,
`diffthis`. Then `vsplit`, show the real buffer (bufadd/bufload) in the right window,
`diffthis`, cursor in the right window, `pcall(vim.cmd, "normal! ]c")`. Push the tabpage handle to
`state.diff_tabs`. Notify `nvtour diff: <title> ↔ <basename>`.

`diff-close` — for each recorded tabpage still valid: `diffoff!` in it, then `tabclose`. Also
done by `clear`. The real buffer is never written; `diffthis` is window-local and disappears with
the tab.

## 10. Diagrams

`diagram NAME [FILE|-] [--format mermaid|dot|easy|text] [--link TEXT=FILE:L1[-L2]]... [--ascii] [--header N] [--split above|below|left|right|full] [--no-show]`

A concept is often easier to see as a picture: a sequence of messages, a graph of components. The
terminal cannot show images (§1), so a diagram is text: Unicode box drawing in a read-only buffer.
A diagram is a document like a file, so tour steps can point to its lines, and `]w` goes from the
diagram to the code and back.

**Python: rendering** (`nvtour/diagram.py`).
- `NAME`: letters, digits, `.`, `_`, `-` (else exit 2). The source is `FILE` or stdin (default `-`).
- Format: `--format`, else from the extension (`.mmd`/`.mermaid` mermaid, `.dot`/`.gv` dot, `.txt`
  text), else mermaid.
- Renderers, found on `PATH` or given as a command (with arguments, `shlex` split) in an environment
  variable: mermaid → `mermaid-ascii -f -` (`$NVTOUR_MERMAID_ASCII`; flowcharts and sequence
  diagrams); dot → `graph-easy --from=dot --as=boxart`, easy (Graph::Easy syntax) →
  `graph-easy --from=txt --as=boxart` (`$NVTOUR_GRAPH_EASY`); text → the source as it is (a diagram
  drawn by hand). `--ascii` asks the renderer for `+-|` lines (`--ascii`, `--as=ascii`). The source
  goes to the renderer on stdin; timeout 30 s.
- Errors: no renderer, or it cannot run → exit 2 with an install hint; a renderer that fails, prints
  nothing, or times out → exit 6 with its stderr.
- The output is cleaned: colour escape codes removed (they would show as raw text in a buffer), tabs
  expanded, trailing blanks and blank first and last lines removed. An empty diagram is exit 6.
- `--link TEXT=FILE:L1[-L2]` (split at the last `=` that leaves a readable range, so TEXT can contain
  `=`): TEXT must occur in the rendered lines and the range must exist in FILE, else exit 6 (the same
  idea as `--expect`). The range can be a text range, `--link 'TEXT=FILE:/text/'`: the CLI resolves it
  with `ranges.resolve_query` on the lines of FILE (read as nvim shows them), and the message of an
  error starts with `--link 'TEXT':`.
- `--header N`: line N is the header line (§10, header line); 0 is none. Without it, a Mermaid
  `sequenceDiagram` (after `%%` comments and `---` front matter) whose first rendered line starts
  with `┌` or `+` and the second with `│` or `|` has header line 2, the participant names; other
  diagrams have none. N outside 0..lines is exit 6.
- Sent to Lua: `name`, `lines`, `links` (`{ text, file, l1, l2 }`), `header`, `split` (nil when not
  given), `show`. The output is
  `diagram NAME: N lines, W columns, K link(s), [header line H, ]shown|not shown`, then every line numbered (`  7| ...`),
  so the agent can pick the lines of a step. `--json` adds `lines`.
- `doctor` reports both renderers (optional checks).

**Lua: the diagram buffer.** One buffer per name, in `state.diagrams[name] = { name, file, buf,
lines, header, links }`, named `nvtour://diagram/NAME`, created like a ref buffer (§6): listed scratch,
`buftype = nofile`, `bufhidden = hide`, no swap file, then `modifiable = false`, `readonly = true`;
`filetype = nvtourdiagram`; `vim.b.nvtour_diagram = NAME` marks it. Colours in `ns_diagram`: runs
of box drawing, block, shape and arrow characters (U+2190–21FF, U+2500–25FF, `∧`, `∨`) get
`NvtourDiagramLine` (blended from `Normal`), so the labels stand out; each occurrence of a link text
gets `NvtourDiagramLink` (fg of `Directory`, underlined). Like a ref buffer, a wiped or unloaded
diagram buffer is made again from `lines` on the next use, and its steps move to the new buffer.

**`diagram` again with the same name** replaces the lines in the same buffer. A step on the diagram
that is beyond the new last line makes it exit 6, and nothing changes. The steps on it are drawn
again.

**The diagram window.** A split **above** the tour window by default (the code stays below it, the
panel on the right), `height = min(lines + 1, 60 % of that window)` (the `+ 1` is the winbar), at
least 3 rows, `winfixheight` on. `--split above|below|left|right` gives the side of the tour window;
left or right, half of the width of that window and no `winfixwidth`: `panel_open` and `panel_close`
call `balance_side_diagram()`, which gives the tour window and the diagram window the same width
again (the panel has `winfixwidth`, so otherwise the code window alone would give or take the columns,
and a fixed-width diagram could leave it 1 column wide). `wrap` is off (a wrapped diagram falls
apart); the options are window-local. `w:nvtour_diagram_split` marks the side; `diagram --split` closes
a diagram window of the current tab on another side and opens a new one. `--split full` puts the diagram in a tab page of its own, after the current tab (`:tab sbuffer` with `switchbuf` empty for the call), so it fills the screen; the focus goes there through `enter_win` (a tab that is not current is not seen), so the user's terminal keeps the focus by default. Its window is found in any tab; a `--split` to a side closes it (and so its tab). Code steps and links still use the tour window, in its own tab, and `enter_win` switches to it. `state.diagram_split`
keeps the last `--split`, so a window that is made later (a jump to a diagram step after the user
closed it) is on the same side; `start` and `clear` forget it. Without `--split`, an existing diagram
window is used where it is. `diagram`
shows it unless `--no-show`; the focus does not move. A window of the current tab that shows a
diagram is reused (it then shows the new one). `tour_win(buf)` gives a diagram buffer this window;
for a file it never chooses a window that shows a diagram (such a window is not a file window), so a
code step goes below the diagram, never into it. `S.tour_win` is set only by code steps.

**Header line.** A buffer cannot keep lines at the top while it scrolls, so the participant names of
a sequence diagram leave the view, and the lifelines below have no names. `diagram` sets the tour
winbar (§6, Winbar) in the diagram window when it shows it, and `M.winbar()` first checks for a header:
when the window shows a diagram with `header > 0` and `topline > header`, the winbar is that line
instead of the tour position. It starts with `textoff` blanks (sign, number and fold columns) and is
cut at `leftcol` and at the text width by display cells (a wide character cut in two becomes
blanks), so each name stays above its lifeline also when the window scrolls sideways. Line
characters are in `NvtourDiagramLine`, as in the buffer. The code window keeps the tour position.
A diagram with a header gets the winbar also when `vim.g.nvtour_winbar` is false; the winbar is then
empty until the header line scrolls out. Scrolling a window that is not current (the mouse) does
not redraw its winbar, so `WinScrolled` redraws the winbar of each scrolled diagram window that has
a header (`nvim__redraw`, else `redrawstatus!`). One line only: a float with the full box would
cover diagram lines, and needs its own lifetime.

**Steps on a diagram.** `step --diagram NAME L1[-L2]` or `/TEXT/...` (the text is searched in the
rendered lines; `--ref` with it is exit 2; an unknown name is
exit 6). The CLI sends `diagram = NAME` and `file = nvtour://diagram/NAME`. Everything else is as
on a file: range, note, roles, `--expect` (exit 6 names `diagram NAME:L`), `--via`, links, panel,
quickfix (`bufnr`), winbar, jump and scroll. Where a step shows its file, a diagram step shows
`diagram NAME` (`doc_path`): the panel file name line, the `◇` line, the "next" line and the winbar
(` nvtour 2/5 flow · diagram NAME · <label>`). `edit N L1[-L2] --diagram NAME` moves a step onto a
diagram; `edit N FILE:L1[-L2]` moves it back. `step`, `status` print `diagram NAME:L1-L2`; `--json`
adds `diagram`. `status` also lists the diagrams (`diagram: NAME (N lines, K link(s))`).

**Links.** `<CR>` in a diagram buffer (buffer-local map, through `_G.nvtour.dispatch("diagram_link")`
so it survives an upgrade): on a link text, show FILE in the tour window (after `normal! m'`, so
`<C-o>` goes back), make it the current window, cursor on `L1`, `zvzz`, and flash `L1..L2`. Not on a
link: the usual `<CR>` (`normal! +`). A link whose file is now shorter is a warning.

**Lifetime.** `clear` and `start` delete the diagram buffers (every `nvtour://` buffer), which also
closes their windows, and empty `state.diagrams`. So `diagram` comes after `start`.

## 11. Keymaps and user commands

The keys of the tour (`KEYS.tour`) are installed by `start`/first `step` and removed by `clear`. The keys of
the marks (`KEYS.always`) are installed when the runtime loads and stay (§5, "Marks"); they are also set in
visual mode, and are free only when `maparg` is empty in both modes. Global normal-mode maps, each set
**only if `vim.fn.maparg(lhs, "n") == ""`**; otherwise `vim.notify` a warning once, return it in `warnings`,
and skip that key. `vim.g.nvtour_keys` is read (missing entries use the defaults), never written.

The actions are in two sets. `KEYS.tour` is `next`, `prev`, `first`, `last`, `panel`, `clear`, `next_chapter`,
`prev_chapter`, `peek`, `view`, `card`, `range_style`, `diff_view`, `flip`, `animate`, `part_next` and `part_prev`. `KEYS.always` is
`mark` and `mark_note`.

```lua
DEFAULT_KEYS = {
  next = "]w", prev = "[w", first = "[W", last = "]W", panel = "<leader>wp", clear = "<leader>wc",
  next_chapter = "]c", prev_chapter = "[c", peek = "<leader>wk",
  view = "<leader>wv", card = "<leader>ws", range_style = "<leader>wr", diff_view = "<leader>wd",
  flip = "<leader>wf", animate = "<leader>wa", part_next = "]r", part_prev = "[r", mark = "<leader>wm", mark_note = "<leader>wM",
}
```

`mark` adds a mark on the cursor line or the selection; `mark_note` does the same and asks for a comment.
`diff_view` goes to the next view of the current diff step (§6, "Diff steps"); on a step without a diff it says
`nvtour: not a diff step`. `flip` swaps the tour window between the new code and the old code of the current diff
step (§6, "Diff steps: flip"). It says `nvtour: old code @REF` or `nvtour: new code`, and for a step it cannot flip
(`nvtour: not a diff step`, `nvtour: a new file has no old code`, `nvtour: the split view shows both sides`) it says
that, as a message and not as an error. The CLI shows the keys in the order of `KEYS.tour`
(`format_keys`: `diff_view`, `flip`, `animate`).

The ID key (`id`, default `<leader>wi`) is not in `KEYS`: the ID chunk installs it, also without the runtime
(§3, "nvtour ID"), and `clear` or a runtime upgrade does not remove it.
The same holds for the keys of the questions to pi, `ask` (`<leader>wq`) and `answers` (`<leader>wQ`), §16.

`peek` shows the full content of the step under the cursor in a float (§6, "Peek a step"). While the float
is open, `<Esc>` and `q` are mapped (buffer-local) to close it; they are removed on close.

`]c` and `[c` are keys of Vim too (next and previous change). They are free when `maparg` is empty, which a
built-in key is, so nvtour takes them; in a window in diff mode they run the built-in key
(`normal! ]c`), so `nvtour diff` tabs keep working.

User commands (defined on load, always available): `:NvtourNext`, `:NvtourPrev`, `:NvtourFirst`,
`:NvtourLast`, `:NvtourNextChapter`, `:NvtourPrevChapter`, `:NvtourGoto N`, `:NvtourPanel`, `:NvtourClear`,
`:NvtourPeek [N]` (peeks step N, default the step under the cursor; see "Peek a step"), `:NvtourFollow`
(flips `vim.g.nvtour_follow_cursor` and says the new state; see "Follow the cursor"), `:NvtourMarksClear`
(removes all marks and says how many; see §5, "Marks"), `:NvtourView [inline|side|toggle]`, `:NvtourCard`,
`:NvtourRangeStyle [STYLE]` (see §6, "Side view"), `:NvtourDiffView [inline|split|flip|auto]` (see §6, "Diff steps"), `:NvtourFlip` (see §6, "Diff steps: flip"), `:NvtourAnimate [on|off|toggle]` (see §6, "Animation"),
`:NvtourAsk [QUESTION]` and `:NvtourAnswers [show|hide|toggle|clear]` (see §16).

The quickfix list also works (`:cnext`, `:cprev`, `:copen`); it moves the cursor only, not the
current step.

## 12. Safety rules (enforce in code and tests)

1. Never call `nvim_buf_set_lines`/`nvim_buf_set_text` on a buffer that is not an `nvtour://`
   scratch buffer. Never `:w`, `:edit!`, `:bd!`, `:qa`.
2. Never change global options except `hidden = true`. Window-local fold options and the tour
   `winbar` are set locally, saved and restored per window (the panel's own window options are not
   restored: nvtour closes that window; nor are those of the old window of the split view, which gets its options
   only on that window, and 'smoothscroll' only there). A flip makes folds in the tour window for the old buffer
   (Vim keeps the options of each buffer in the window; the focus saved those of the new one). Highlight groups use `default = true`.
3a. Never replace a modified buffer that cannot be hidden (that would run `'autowrite'`).
3. Never close windows/tabs we did not create (panel window, diff tabs, the peek float, the fade
   curtain and the old window of the split view only). The old window is one that nvtour makes, and it is closed
   only while it still has `w:nvtour_diff_old` (`dv.split_close`; the extra window of a suggestion is the same). The fade shows the old buffer again for a moment with `'modifiable'` off, and
   always restores it.
4. Never touch an nvim instance the user did not select (no broadcasting). The one exception is the probe's
   ID chunk (§3, "nvtour ID"): it sets `g:nvtour_id`, the `<leader>wi` key (only when free) and one
   `VimLeavePre` autocmd, so the user can name the nvim to use.
5. Every command has one timeout budget for all its RPC calls; a hang never blocks the agent for
   more than `--timeout` seconds (plus the 2 s discovery probes, which run in parallel). A command
   is not sent to an nvim that waits for input. `edit` can ask nvim about its step first (`step_base`,
   to read the base of a diff from git); the second call gets only what is left of the budget
   (`budget_left`, at least `RPC_MIN_TIMEOUT` = 0.1 s, so a used-up budget is a timeout, not a crash).
6. Tests never connect to sockets under the real `$XDG_RUNTIME_DIR`; they set `XDG_RUNTIME_DIR` to
   a temp dir and start their own `nvim --headless --clean` there (nvim then creates its socket in
   that dir, so discovery is exercised end to end).
7. The only other program that nvtour runs is `sheet goto -q --no-autostart SHEET STEP`, and only
   for a step with a sheet link (§6, "Sheet link"): detached, without waiting, with `--no-autostart`
   so nvtour never starts a viewer. No other `sheet` command, no shell. Tests use a fake `sheet`
   script (`vim.g.nvtour_sheet_cmd`) that records its arguments.

## 13. Packaging, install, skill

```
~/projects/nvtour/
  pyproject.toml          # name nvtour, console_scripts nvtour = nvtour.cli:main, no dependencies
  README.md               # usage, keys, example session, init.lua options
  DESIGN.md
  nvtour/__init__.py      # __version__
  nvtour/cli.py           # argparse, subcommands, output
  nvtour/discover.py      # socket scan, probe, score, pin cache
  nvtour/client.py        # connect with timeout, ensure_lua_loaded, call(cmd, args)
  nvtour/rpc.py           # msgpack codec and msgpack-RPC connection (stdlib)
  nvtour/ranges.py        # FILE:L1-L2 and FILE:/TEXT/ parsing, resolve_query, path resolution
  nvtour/gitutil.py       # toplevel, git show, blob_at (the file at a commit, also for the base of a diff step)
  nvtour/diagram.py       # diagram renderers, output cleaning, --link targets
  nvtour/lua/nvtour.lua   # the runtime (package data)
  skill/SKILL.md          # symlinked to ~/.claude/skills/nvtour and ~/.codex/skills/nvtour
  tests/                  # pytest: unit + headless integration
  .gitignore
```

Install: `pip install --user --break-system-packages -e ~/projects/nvtour` → `~/.local/bin/nvtour`
(on PATH). Skill: `ln -s ~/projects/nvtour/skill ~/.claude/skills/nvtour` and the same into
`~/.codex/skills/nvtour`. No nvim plugin install is required; the runtime is injected over RPC.

### SKILL.md (same frontmatter format for Claude Code and Codex)

```
---
name: nvtour
description: Give a visual, read-only walkthrough of code inside the user's running Neovim while explaining a bug or a concept in chat — jump, highlight, annotate with virtual-text notes, fold to the relevant parts, show read-only diffs and text diagrams (Mermaid/Graphviz) linked to the code, apply a whole tour from a TOML file, keep a step panel, read the places the user marked. Use when the user explicitly asks to explain, walk through, show, or visualize something "in nvim" / "in the editor". Also use it, without asking first, when the user asks about code ("this chunk", "this function", "here", "what does this do"), gives no file, line or pasted code, and "this" does not point to something earlier in the chat: read their nvim cursor or selection to find the location and answer in chat. Never edits files.
---
```

Body (concise, imperative): see `skill/SKILL.md`. It covers point and ask (`attach` and `where`
when no location is given, the previous-selection caveat, the `@REF`, `modified` and no-file
flags, an answer in chat and a tour only on an explicit request in nvim), the workflow (attach,
start, one step per point or, for 3 steps or more, the whole tour in one `apply` call with a TOML example, panel
summary; only the first step moves the view), how to get line numbers right (`FILE:/text/` first, the echoed
line, `--expect`), fixing a tour (`edit`, `remove`, `--at`, `status`, steps that moved or were lost after edits,
the questions that the user asks during a tour), chapters, marks (`marks --wait --clear`), note style and roles,
links, sheets, focus (`focus --steps`) and its manual-fold caveat, changes (`--diff` steps) and old code, suggestions, diagrams, diffs, and what to
do on each exit code.

## 14. Future

- Images: render a PNG (graphviz/mermaid) and show it with `snacks.image` when the terminal
  supports the kitty graphics protocol. Not for alacritty.
- MCP stdio wrapper exposing the same commands as tools.
- tmux: focus the pane running the selected nvim.
- `nvtour save`: write the tour as a tour file (§15) from `status --json`.

## 15. Tour file format (`apply`)

`nvtour apply [FILE|-] [--append] [--check] [--no-jump]` makes a whole tour from one file, in one RPC
(`apply`). nvtour only reads the format; it never writes it (a later `save` command could write the
same keys from `status --json`).

```toml
title = "Dangling iterator in cleanup"
sheet = "arch"                       # optional, like start --sheet
panel = """
**Cause**: use after erase. **Fix**: copy the value before `erase()`.
"""

[[focus]]                            # optional, like nvtour focus
file = "src/a.cpp"
ranges = ["400-440", "/evict/../}/"]
dim = false
context = 2

[[diagram]]                          # optional, like nvtour diagram
name = "read"
format = "mermaid"                   # or file = "docs/read.mmd"
source = """
sequenceDiagram
  C->>K: get
"""
links = ["get=src/cache.cpp:/Cache::get/+8"]
split = "above"

[[step]]
at = "src/a.cpp:/it->second/"        # FILE:L1[-L2] or any text range
role = "fault"
label = "dangling iterator"
note = "[The iterator](a) is used after `erase()` invalidated it."
expect = ["it->second"]              # list or one string
parts = [{ at = "/it->second/", text = "it" }]  # list of L1[-L2], /TEXT/... or { at, text }; "old:..." is in the old lines of a diff step
suggest = """
        it->second.expires_at += ttl;
"""                                  # string with new lines, or a list of lines: all the new lines of the range
sheet = "#evict"                     # SHEET#STEP or #STEP
chapter = "The bug"                  # starts a chapter at this step

[[step]]
at = "src/a.cpp:/it->second/"
ref = "origin/master"                # optional: the file at a git ref (not with diagram)
role = "context"
label = "the old code"

[[step]]
at = "2"                             # with diagram: L1[-L2] or a text range of the diagram
diagram = "read"                     # optional: a step on a diagram (not with ref)
label = "the read"
via = "the cleanup thread runs `evict()`"
from = 1                             # optional: the link comes from step 1 (an earlier step)

[[step]]
at = "src/a.cpp:/it->second/-1+2"
diff = "origin/master"               # optional: the range against the file at a git ref (not with diagram or suggest)
diff_view = "inline"                 # optional: inline, split or flip (needs diff or suggest; default: chosen from the change)
role = "fix"
label = "changed: copy first"
note = "[The old code](a) used the iterator after `erase()`."
parts = ["old:/it->second/"]        # the old lines of the step, as a part
```

### Schema

| table | keys (type) | required |
|---|---|---|
| top level | `title`, `sheet`, `panel` (strings); the tables `focus`, `diagram`, `step` | none |
| `[[focus]]` | `file` (string), `ranges` (list of `L1[-L2]` or text ranges `/TEXT/...`), `dim` (bool), `context` (int ≥ 0, default 2) | `file`, `ranges` |
| `[[diagram]]` | `name`, `format` (`mermaid`, `dot`, `easy`, `text`), `source` (string) or `file` (path), `links` (list of `TEXT=FILE:L1[-L2]` or `TEXT=FILE:/TEXT/`), `split` (`above`, `below`, `left`, `right`, `full`), `ascii` (bool), `header` (int ≥ 0), `show` (bool, default true) | `name`, and exactly one of `source` and `file` |
| `[[step]]` | `at`, `ref`, `diff`, `diff_view` (`inline`, `split`, `flip`), `diagram`, `role`, `label`, `note`, `expect` (string or list), `parts` (list of strings and `{ at, text }` tables; `old:AT` is on the old side of a diff step), `via`, `from` (int ≥ 1), `suggest` (string or list of lines), `sheet`, `chapter` | `at` |

The keys have the meaning of the options of the commands of the same names (`step`, `focus`,
`diagram`, `start`): `at` is the location argument of `step` (`FILE:L1[-L2]` or `FILE:/TEXT/...`; with
`diagram`, `L1[-L2]` or `/TEXT/...`, as `step --diagram NAME`), `show = false` is `--no-show`. A chapter
is a key of the step: there is no `[[chapter]]` table. `diff` is `--diff` (a non-empty git ref) and `diff_view` is
`--diff-view`, and it sets the view of a step with `diff` or with `suggest` (the views of a suggestion are in §6,
"Suggested code"). These combinations are exit 2 with the entry in front (`step[2]: "diff" and "diagram" cannot be used
together`): `diff` with `diagram`, `diff` with `suggest`, `diff_view` without `diff` or `suggest`, and a part
`old:...` without `diff`; `parse_tour` and `build_request` share the check (`diff_conflict`). The steps are added in file order (`at` is a
location, never an insert position). A diagram `file` is read from the cwd of the CLI, with the format
guessed from its extension as for `nvtour diagram`; with `source` the default format is mermaid.
A JSON `null` value is the same as no key. The format is JSON when the first
character that is not white space is `{` (the same keys, arrays for the tables), else TOML (`tomllib`).
`sheet` of the top level is checked as `start --sheet` is; a step `sheet` is `SHEET#STEP` or `#STEP`.
An empty file is a tour with no step.

### Python phase (`cli.py`)

- `parse_tour(text) -> dict` is pure (no file, no git, no nvim). It checks the tables and the types and
  returns the values to use (`expect` is a list, `suggest` one string, a key that is absent stays
  absent). An unknown key, a wrong type, a missing required key or `source` and `file` together is exit 2.
  The message names the entry with a number from 1 in file order: `step[3]: unknown key "lable" (did you
  mean "label"?)` (`difflib.get_close_matches`), `step[1]: "from" must be 1 or more`, `focus[1]: missing
  the key "ranges"`; the top level is `tour:`. A bad TOML or JSON text is `tour file: bad TOML: ...`.
  All entries are checked, and the errors are reported together (one per entry, see "All errors at
  once" below); the phases after it do not run then.
- `apply_request(args, base)` then builds the Lua args with the helpers of the commands. Each entry runs
  in `scoped("step[3]", ...)`, so any error of the helpers (a bad range, an unknown git ref, a
  renderer that fails, a bad sheet link) carries the prefix and keeps its exit code. `collect` keeps
  the error in `errors` (`{ kind, i, msg, code }`) and sends the entry as `{ skip = true }`; a diagram
  that fails keeps its `name`. A bad top-level `sheet` still fails at once: every `#STEP` link depends
  on it. `location(spec,
  ref, diagram, blobs, diff)` is used per step; with `ref` or `diff`, git is read once per `(file, ref)` (the `blobs`
  cache), and the lines of a blob go with the first step on a given `(commit, file)` only (the Lua side
  keeps them for the other steps). The base of a diff step is a blob too (`diff_sha`, `diff_lines`): a `ref` step
  and a `diff` on the same commit share the lines, and the one that comes first has them. `diagram_args` is the code of the `diagram` command. `--append` with
  `title` or `sheet` in the file is exit 2. The args are `{ title, sheet, sheet_env, panel, focus,
  diagrams, steps, errors, append, check, no_jump }`; a nested table never has an absent key (nested nils do not
  survive msgpack), so the entries only have the keys that the file had.

### Lua phase (`H.apply`)

1. **Check** (no change to the tour). For each diagram: not empty, the split, and (with `append`) no step
   on a diagram of the same name beyond the new lines. For each focus: the ranges (`focus_ranges`, the same
   code as `focus`). For each step: the role, `dv.check` (the diff fields; a step at its own base is exit 6), then
   `checked_range` (the same code as `step`: it loads the
   file, resolves a text range, checks the range and each `expect`, which can be in the old lines of a diff step), then `dv.range` against the base lines
   (the warnings of "Diff steps") and `part.resolve` (with the old lines, for `old:` parts). A step on a git blob is checked on
   the lines that came with it, and a step on a diagram on the lines of the diagram of the file (or, with
   `append`, of a diagram of the tour); neither makes a buffer. A diagram step with no such diagram is exit
   6. `from` must be a step before this one: `1 .. i-1` for entry `i`; with `append` the numbers are the
   ones of the final tour (the `E` steps that are there are `1 .. E`, entry `i` is step `E + i`). The sheet
   link is made by `resolve_sheet` against the tour that will exist (the sheet of the file, not the one
   of the old tour; with `append`, the tour that is there). A chapter name is cut to one line like
   `chapter NAME`, and an empty one is exit 2. A failure is `scoped("step[i]: ", ...)`: the exit code of
   the failure with the entry in front. Buffers that were loaded stay loaded, as after a failed `step`.

   **All errors at once.** The check goes on after an error: each entry is checked, and the errors of
   Python (`errors`) and of Lua are reported in one failure, in the order of the file (top level,
   diagrams, focus, steps; ENTRY_RANK in `cli.py` and RANK in `apply_tour` are the same). One error is
   its message alone, as before; more are `N errors, nothing was changed:` and one message per entry. The
   exit code is the one of the first. So an agent fixes the whole tour file in one edit, not one error
   per call. An entry with `skip` is not checked, and also not a step on a diagram that failed: its error
   is enough. The lines of a git blob are taken from each step before its check, so a failed first step
   on a blob does not leave the next steps without lines. One entry gives at most one error (its checks
   depend on each other).
2. **Check mode.** With `check` the call ends here and returns the resolved steps (`n`, `total`, `file`,
   `l1`, `l2`, `role`, `label`, `via`, `from`, `ref`, `sha`, `diagram`, `sheet`, `chapter`, `resolved_from`,
   `diff`, `diff_view` and the first line `text`). With `append`, `n` and `total` count the steps that are there.
3. **Build.** Unless `append`: `reset(true)` (as `start`), the title, the sheet and its variables. Then
   `ensure_started`, the diagrams (`H.diagram`), the focus (`do_focus(f, false)`: the view stays and the
   folds are applied when the file is shown), the panel text and, on the first step of a tour, the panel
   window (before the notes are drawn, as `step` does). Each step goes through `make_step` and
   `add_step`, the code that `H.step` uses after its checks, with `render = false`; a chapter of the
   entry is set with `set_chapter` (a pending chapter takes the first new step, and the chapter of the
   file replaces its name). Then once: `rerender_all`, and `step_goto(first new step)` (which updates the
   quickfix list and the panel) unless `no_jump`, else `update_qf` and `render_panel`. A file with no step
   does not jump.
4. **Result.** `{ ok, steps = [step results, without keys], total, panel_lines, chapters, jumped_to,
   current, keys }`; with `check`, `{ ok, check = true, steps, total }`.

`--append` jumps to the first new step (unless `--no-jump`), so that the user sees what was added; `step`
alone jumps only for the first step of a tour.

### Output

One block per step as `step` prints it (`step N/T: file:L1-L2 [role] label` and the first line,
`  L1| text`), then `panel: N lines`, `chapters: N` and `jumped to step N` (`N` is 1 for a new tour; the
line is left out with `--no-jump`). A diff step line ends with `  Δ REF +A −D ~C`; with `--check` each step line starts with `ok ` (and a diff step also ends with `  old O1-O2`) and the output ends
with `check: N steps ok`. `--json` has the same data as fields (above).

## 16. Questions to pi

The user asks a pi session a question about the cursor line or the selection, and reads the answer in nvim.
The deck reader (`~/projects/deck`, its DESIGN §9) does the same for a page; the rules of the capture are the
same.

```
<leader>wq ─► nvtour.lua: place, step, the box ──unix socket──► pi/nvtour-bridge.ts ──► pi.sendUserMessage
                  ▲                                     (kept open)        │ ask-capture.ts: the text of the
                  └───── {"event": "partial" | "answer" | "lost"} ◄────────┘ assistant messages after the marker
```

### Bridge (`pi/nvtour-bridge.ts`)

- Linked into `~/.pi/agent/extensions/`. Only `ctx.mode == "tui"` is a bridge: a print, JSON or RPC run
  registers nothing, so a question never goes to a background agent.
- `session_start`: listen on `<base>/pi/<pid>.sock` (mode 600) and write `<base>/pi/<pid>.json` = `{pid,
  name, session_id, cwd, socket, started}` atomically. `<base>` is `$XDG_RUNTIME_DIR/nvtour`, else
  `~/.cache/nvtour` (the base of the pins and IDs). `session_shutdown` (also before a switch, a reload or a
  fork): every open question gets `lost` "the pi session ended", then the files are removed.
- **Name** (`claimName`): a star (`vega`; `NAMES`, not the animals and plants of the nvim and reader IDs),
  claimed with an exclusive create of `<base>/pi/names/<star>` that holds the pid. A star is free when its file
  is missing or its pid is not alive (a file without a pid is free after 5 s); after all stars, `vega2`, ...
  The star that holds our pid is ours already: a new session, a resume, a fork and a reload (a new extension
  instance in the same process) keep the name. `session_shutdown` with `reason: "quit"` releases it. The footer
  shows it all the time: `🧭 vega`, `🧭 vega · otter asks` while nvim waits.
- **Driver:** `session_start` sets `process.env.NVTOUR_PI = <pid>`. The bash tool passes `process.env` to its
  commands, so each `nvtour` command of the agent has it. `Client.call` (`driver_pid`) sends `{pi = <pid>}` as
  the third argument of `dispatch` when `<base>/pi/<pid>.json` exists. A subagent inherits the variable of its
  parent session, and that is the session that the user talks to.
- One request per connection, one JSON line: `ping` → `{ok, session_id, cwd, name}`, then close. `ask` `{id, text,
  nvim}`: `id` is `a` and 6 hex digits, `text` starts with `[nvtour ask <id>]` and has a question, the ID is
  not open; else `{ok: false, code: 2, error}`. The answer is `{ok: true, id, queued}` and the connection
  stays open. `pi.sendUserMessage(text)`, with `deliverAs: "followUp"` while the agent works (`queued`).
  The user message is sent `END_GRACE_MS` (30 ms) after the `ok` line, and only when the client has not ended
  its stream: a client that gave up (no line within its 3 s, because pi was busy) shows the question as lost,
  so pi must not get it.
- Events on that connection, one JSON line each: `{event: "started", id}` when the user message with the
  marker ends (the agent has it), `{event: "partial", id, text}` (the answer so far, at most every 300 ms),
  then `{event: "answer", id, text}` or `{event: "lost", id, reason}`, and the bridge closes the connection.
  A connection that nvim closes is forgotten; the capture goes on and its answer goes nowhere.
- **Second client: tuicr** (the review TUI, `~/projects/tuicr`, `docs/AGENT_ASK.md`). Its `ask` args add
  `client = "tuicr"` and `from = <tuicr ID>`; its marker is `[tuicr ask <id>]` (`CLIENTS` maps a client to the
  first word of its marker; no `client` is `nvim`). An unknown client is `{ok: false, code: 2}`. The events are
  the same. The footer names it `tuicr <ID>` (`🧭 vega · tuicr dunlin asks`). tuicr reads the same
  `<base>/pi/*.json` files to find the bridges, so a pi session has one name in nvim and in tuicr.
- The capture (`pi/ask-capture.ts`, no pi import at runtime): `message_end` of a user message whose text
  starts with the marker opens it (and ends an earlier one). The answer is the text parts of the assistant
  messages after it, joined by a blank line (no thinking, no tool calls). It ends at the next user
  `message_start` or at `agent_end`. No text (an aborted run, tool calls only) is `lost` "the agent wrote no
  text" at once: nvim waits on a connection, and nothing could answer it later.
- `/nvtour` shows the name, the socket and the open questions. `node --test pi/*.test.ts` tests the capture and the bridge with a fake pi.

### Runtime (`ask` in `nvtour.lua`)

- `S.asks = { list, buf, pinned, line_map, driver, pinned_seq, driver_seq, seq }`. A question: `{ id,
  question, place, step, at, state, answer, reason, pid, name, cwd, close }`. `state`: `sending`, `queued` or `sent` (the `ok` line), `reading` (`started`),
  `answering` (`partial`), `done`, `lost`. Like the marks, the questions belong to the user: `start`,
  `clear` and a reload keep them; `answers clear` removes them (and closes their connections).
- **Place** (`ask.place`, taken at the key, before the box opens): in a file window or a diagram, the selection
  (`selection_of`, the limits of `SEL`; with `previous`, the last one) or the cursor line, with `file`, `ref`,
  `ft`, `kind` (`cursor`, `line`, `char`, `block`); `:'<,'>NvtourAsk Q` gives the range. In the answers buffer:
  the selection, else the paragraph under the cursor of one answer, `kind = "answer"`, `of` = its question. In
  another window (the panel, the card, a terminal): no place.
- **Step** (`ask.step`): the current step (`n`, `total`, tour title, role, label, file or diagram, lines, ref,
  note), or none.
- **Message** (`ask.message`): `[nvtour ask <id>] <question>`, a line that says that the answer shows in nvim,
  `Place: <path>:<lines> (<kind>)[ at git ref R]:` and the text in a fence (longer than any backtick run in
  it; info string = filetype), or `The user quotes your answer to <id>:`; then `The tour "<title>" is at step
  n/N (<role>) "<label>": <path>:<lines>.` and the note as `> ` lines. Paths are relative to the cwd of the pi
  session when they are inside it.
- **Bridge choice** (`ask.bridges`, `ask.choose`): the files `<base>/pi/*.json` whose pid is alive
  (`kill(pid, 0)`) and whose socket exists. Then, in order: the session of the quoted answer; `S.asks.pinned`
  (the user chose it in the menu, `ask.pin`) and `S.asks.driver` (`dispatch` got `meta.pi`, `ask.drive`), the
  later one first (`pinned_seq`, `driver_seq` from the counter `seq`); the only bridge; the bridge whose cwd holds the file of the place (else the cwd of nvim) with the longest
  cwd. A tie or no match: the key uses `vim.ui.select` (`<name> <cwd>`, in pid order) and pins the choice;
  `H.ask` without `bridge` fails with exit 3. No bridge: exit 6. `ask.label`: `vega (nvtour)` (the name and
  the last part of the cwd; an old bridge without a name: the cwd part only), in the prompt, the notification
  and the heading of the pane.
- **Send** (`ask.send`): `uv.new_pipe`, connect, write the `ask` line, `read_start`. Each line and the end
  of the connection go through `vim.schedule` to `_G.nvtour.ask_event` (looked up at call time, so an
  upgraded runtime gets them). No line within 3 s (`ask.TIMEOUT_MS`) or an end before `answer` is `lost`
  with the reason. After `done` or `lost` later events are ignored. When the pane is not shown, `done` and
  `lost` notify `nvtour: pi answered <question> (<leader>wQ shows it)`.
- **Pane** (`nvtour://answers`, `nofile`, markdown, `part.start_markdown`): `# Questions to pi` (virt text:
  `pi <cwd name> · N waiting`), a keys line, then per question `## HH:MM · <place> · step N`, the question as
  `> ` lines, a blank line, and the answer (or the state in italics; the text so far with `…` after it).
  `S.asks.line_map` maps lines to questions (`head` on the heading and the question). `clear` (`reset`) keeps
  this buffer when it deletes the other `nvtour://` buffers.
- **Look** (`ask.decorate`, extmarks only: the text stays as written, because `<CR>`, a question on an answer
  and the tests read it): a `─` rule (overlay, `NvtourAskRule`) on the blank line above each question; the
  heading without `## ` (concealed) on a tinted line (`NvtourAskHead`), the time dim (`NvtourAskTime`) and the
  place bright (`NvtourAskPlace`); the question with `▎ ` over its `> ` (`NvtourAskBar`) in bold
  (`NvtourAskQuestion`); in an answer, `•` over a `-`, `*` or `+` bullet and the accent on `1.` (`NvtourAskBullet`),
  not inside a code fence; the last paragraph of a done answer dim and italic (`NvtourAskScope`) when it says
  what pi read or did not check (`ask.SCOPE`: italic, `I read `, `I checked `, `I did not `, ...) and is not the
  only paragraph. `formatlistpat` (`-*+•>` and `1.`) with `breakindentopt=list:-1` (`ask.win_opts`) wraps a list
  item and a question line under its text; `fillchars=eob: ` hides the `~` lines; `statuscolumn` of 2 blanks is
  a left margin, also on wrapped lines (the card has the same; the panel, in the same window, gets it too).
  `ask.render` sets `formatlistpat` and, when the answers are shown, `ask.win_opts` each time, and a runtime
  upgrade renders the answers again: an open pane gets the look of the new runtime at once.
- **Window:** the answers use the right window `S.panel.win` (the panel's window options, `ask.win_opts`):
  `ask.show` puts the buffer in it when it shows the panel or the answers, else opens a `split = "right",
  win = -1` window with the width of the panel. `ask.shown()` is true when that window shows the answers;
  `panel_shown()` stays true only for the panel buffer. `panel_open(force)`: when the answers are shown, only
  `force` (the panel toggle of the user, `<Tab>`, `<leader>wQ` over the panel) switches to the panel; `nvtour panel` and the
  first step keep the answers (the `panel` status says so). `panel_close` keeps `S.panel.win` while it shows the
  answers. `ask.hide` closes the window unless it is the last one.
- **Scroll** (`ask.scroll`, after each render, only when the pane is not the current window): the heading of
  the newest question at the top; when its block is higher than the window, the end of the block at the bottom.
- **Keys:** in the answers, `<CR>` and `<LeftRelease>` (`H.answers_open`): on the heading, the place of the
  question; else the `path:L[-E]` under the cursor, else the first one of the line, whose file exists from
  the cwd of the pi session, the workspace or the cwd of nvim; it runs `H.open` with a 2 s flash. `<Tab>`:
  `answers switch`. `q`: hide. In the panel, `<Tab>`: `answers show`.
- `H.answers { mode }`: `show`, `hide`, `toggle` (`<leader>wQ`; the answers shown: give the window back to
  what it showed before, the panel when `S.asks.over_panel` and there is a tour, else hide; else show),
  `switch` (`<Tab>` in the answers; the answers shown: the panel when there is a tour, else hide; else show),
  `clear`. `ask.show` sets `S.asks.over_panel`: true when it puts the answers in the window of the panel,
  false when it opens a new window (a panel that the user closed does not come back when the answers hide). `H.ask { question, place, bridge, pin }`: `bridge` is a pid or a name; `place` nil is the cursor line of the current
  window, `false` is none. `status` has `asks = { count, waiting, shown, bridges, pinned, driver }`.
- **Keys of the ID chunk:** `ask` (`<leader>wq`, normal and visual) and `answers` (`<leader>wQ`) in
  `g:nvtour_keys`, with the rules of the `id` key (free only, one warning, `desc` marks ours). They are in
  the ID chunk, not in `KEYS`, so that they work from `init.lua` before the runtime: a press without
  `_G.nvtour` ends a visual selection (the `'<` `'>` marks keep it), runs `nvtour --socket v:servername status`
  (`g:nvtour_cmd`) with `vim.system`, then calls `M.ask_key({ previous = true })`.
- **Box** (`ask.box_*`, `M.ask_box`): the question is written in `nvtour://ask` (`nofile`, `bufhidden=hide`,
  markdown, editable), in a split above the right window (`split = "above", win = S.panel.win`, 30% of its
  height, 4 to 12 lines, `winfixheight`); `ask.box_open` shows the answers first when they are not shown. The
  winbar (`ask.box_title`, `%` doubled): `Ask pi <label> about <place> · <C-s> send · q close`. The cursor goes
  to the end of the text in insert mode (`startinsert!`). `S.asks.draft = { buf, win, anchor, from, place,
  bridge = { pid, name, cwd }, pin }`: the text is the draft, and it lives while the box is closed.
  `M.ask_key` with a draft: a new place (not none, and not from the box itself) replaces the place of the
  draft; the bridge is chosen again (`ask.choose`), else the bridge of the draft when it still runs, else the
  menu. Keys of the buffer (they call `_G.nvtour.ask_box` at call time, for an upgraded runtime): `<C-s>`
  (normal and insert) and `<CR>` (normal) send: `H.ask` with the place and the bridge of the draft; an empty
  text is not sent (a warning); a failed send keeps the draft and the box. A sent question empties the buffer,
  closes the box and forgets the place and the bridge. `q` (normal) closes the box (`ask.box_close`; the
  focus goes back to the window of the key, `from`). A `WinClosed` of the right window under the box
  (`anchor`: `ask.hide`, `<leader>wQ`, `q` in the answers) closes the box (scheduled). `reset` keeps the buffer.
- User commands: `:NvtourAsk [QUESTION]` (with a range: those lines; without a question: the box),
  `:NvtourAnswers [show|hide|toggle|clear]`.
- Locals: the main chunk is at the limit of 200 local variables; everything of this section is in the table
  `ask` (declared before the panel code).
