<div align="center">

# 🧭 nvtour

**Guided, read-only code walkthroughs in your running Neovim, driven by an AI agent.**

The agent explains a bug in chat. Your editor shows you where it is.

![Python](https://img.shields.io/badge/python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)
![Neovim](https://img.shields.io/badge/neovim-%E2%89%A50.10-57A143?logo=neovim&logoColor=white)
![Read-only](https://img.shields.io/badge/files-never%20modified-brightgreen)
![No plugin](https://img.shields.io/badge/nvim%20plugin-not%20needed-blue)


https://github.com/user-attachments/assets/5f05ea34-a360-4b4b-a2ca-6a5e6af5be51


</div>

---

## ✨ What it does

An agent (Claude Code, Codex, ...) explains a bug or a concept in chat and drives your **already-running**
Neovim in parallel. You step through the tour with `]w` / `[w`.

| | |
|---|---|
| 🎯 **Jump and highlight** | Moves to a range and marks it, without changing the colours of the code. |
| 📝 **Inline notes** | Attaches a note as virtual text, with `` `code` `` and `**bold**`. |
| 🧷 **Parts** | `[words](a)` in a note links a word, a sentence or a paragraph to a part of the range. `]r` / `[r` focus one part at a time. |
| 🔗 **Links between steps** | `--via` tells why the tour goes to a step. Each step shows where you came from, a change of file or version, and where `]w` goes next. |
| 🚦 **Roles** | Each step is a `fault`, `flow`, `fix`, `context` or `info`, each in its own colour. |
| 📋 **Step panel** | A side panel lists the steps by file, with a markdown summary. |
| 🔍 **Focus** | Folds or dims all code that is not related to the tour. |
| 🔁 **Changes as a step** | `--diff GITREF` shows a range with its old code in the same step: the old lines above the new ones, a light tint, and the changed words marked. |
| 🕰️ **Old code as a step** | `--ref GITREF` puts a step on a file as it is at a git ref, also a deleted file. |
| ✏️ **Suggested fix** | `--suggest` shows the code that would replace a range as a diff on the range: the lines that go have a red tint, and the new lines are between them, with syntax colours. It has the `inline`, `split` and `flip` views of a diff step. The file does not change. |
| 🔀 **Read-only diffs** | Shows a file against a git ref, another file or stdin. |
| 🗺️ **Diagrams as steps** | Renders Mermaid or Graphviz to Unicode text above the code. Steps can point to its lines, and `<CR>` on a label opens the code. |
| ✅ **Self-checking ranges** | `--expect TEXT` stops a wrong line number before it shows the wrong code. |
| 🔎 **Ranges by text** | `FILE:/TEXT/` finds the lines by their text, so the agent does not count lines. |
| 📑 **Chapters** | `chapter "Name"` groups the steps of a long tour under headings. `]c` / `[c` move between chapters. |
| 📦 **A tour in one call** | `nvtour apply` reads a whole tour (steps, chapters, focus, diagrams, panel) from a TOML file on stdin. |
| 🔭 **Focus on the steps** | `focus --steps` folds every toured file to the lines of its steps. The folds follow the steps when they change. |
| 👀 **Follow and peek** | `<leader>wk` shows the full note and suggested code of the step under the cursor in a float, without leaving the current step. With `vim.g.nvtour_follow_cursor`, the step under the cursor becomes the current step. |
| 📌 **Marks from you** | `<leader>wm` marks the line or selection under the cursor. The agent reads your marks with `nvtour marks`. |
| ⚓ **Steps follow your edits** | When you edit a file during a tour, the steps move with the lines. `status` reports a step that moved or was lost. |

> [!IMPORTANT]
> **nvtour never writes to a file buffer or to a file you edit.** It writes only its own pin cache and
> the claims of the [nvtour IDs](#which-nvim-the-nvtour-id) (`$XDG_RUNTIME_DIR/nvtour/`), and
> `instances --prune` removes stale nvim sockets. Plugins that react to window or buffer switches (auto-save,
> session savers) are outside this promise.

---

## 🚀 Quick start

```sh
pip install --user --break-system-packages -e ~/projects/nvtour

# Give the skill to your agent
ln -s ~/projects/nvtour/skill ~/.claude/skills/nvtour
ln -s ~/projects/nvtour/skill ~/.codex/skills/nvtour

# Check the setup
nvtour doctor
```

**Requirements:** Python ≥ 3.11 and Neovim ≥ 0.10. There are no Python dependencies.
Optional, for `nvtour diagram`: [`mermaid-ascii`](https://github.com/AlexanderGrooff/mermaid-ascii/releases)
(Mermaid) and `graph-easy` (`sudo apt install libgraph-easy-perl`, for Graphviz DOT).

**No nvim plugin is needed.** The Lua runtime is sent over RPC the first time a command runs, and again when
its version changes. One optional line in `init.lua` gives each nvim its [nvtour ID](#which-nvim-the-nvtour-id)
at start.

Then ask your agent to *"walk me through this bug in nvim"*.

---

## 🖼️ Anatomy of a tour

![The tour window with the step panel on the right](docs/screenshot.png)

- **Current step:** a bar in the sign column along the range, the full note above it, and the `--expect`
  text underlined.
- **Every step:** coloured line numbers and an end-of-line marker `← N label`. The other steps also keep a
  one-line note.
- **The code itself never gets a background colour,** so syntax highlighting stays intact (only the changed
  lines of a [diff step](#changes-as-a-step---diff) get a light tint). The note of the
  current step is in a frame in the role colour, the lines start in the gutter, and the role bar goes from
  the note through the range, so they do not look like code.
- **Links:** `◇ b.cpp @origin/master (1a2b3c4d5e6f)` in the frame when the file or version changed, and
  below the range `╶─ → next 4 · c.cpp:10: <why>`. See [Links between steps](#links-between-steps).
- **Winbar:** the position in the tour (with the chapter name) and where `]w` goes next.
- **Panel:** the steps by file and chapter, the keys, and the summary.

### Roles

| role | marker | accent from | use it for |
|---|:---:|---|---|
| `fault`   | `✗` | `DiagnosticError` | the wrong line(s) |
| `flow`    | `→` | `DiagnosticInfo`  | how data or control gets there |
| `fix`     | `✓` | `DiagnosticOk`    | where or how it should change |
| `context` | `○` | `DiagnosticWarn`  | background |
| `info`    | `•` | `DiagnosticHint`  | neutral explanation (default) |

All roles at 1, 3 and 12 lines: **[dark](docs/roles-dark.png)** · **[light](docs/roles-light.png)**

---

## 🤖 Example: a 3-step bug walkthrough

This is what an agent runs:

```sh
nvtour attach
nvtour start "Dangling iterator in cleanup"

nvtour step src/a.cpp:412-415 --role fault --label "dangling iterator" --expect "it->second" \
    --note "The iterator is used after erase() invalidated it."

nvtour step src/b.cpp:88 --role flow --label "erase on cleanup thread" \
    --via 'the cleanup thread runs `evict()`' --note - <<'EOF'
The cleanup thread erases the entry while the reader still holds `it`.
EOF

nvtour step src/a.cpp:430 --role fix --label "copy before erase" --from 1 --via "back to the read"

nvtour panel - <<'EOF'
**Cause**: use after erase. **Fix**: copy the value before `erase()`.
EOF
```

An agent makes the same tour in one call with [`nvtour apply`](#tour-files-apply). How the steps behave:

- **Only the first step jumps.** The others are added without moving the view, so the finished tour is at
  step 1. `step --jump` forces a jump; `--no-jump` suppresses it for the first step too.
- **Each step prints the first highlighted line** so the agent can check it.
- **`--expect TEXT`** fails with exit 6 when `TEXT` is not in the range. In the current step, each occurrence
  of `TEXT` in the range is underlined in the role colour. Give it more than one time to mark several parts
  (`--expect 'refresh(key)' --expect 'it->second'`); each text must be in the range.
- **Notes are wrapped** to the window width. Two inline markdown forms are shown: `` `code` `` and
  `**bold**` (the markers are hidden).
- **`--part SPEC`** names a part of the range (`a`, then `b`, ...) that the note links to with `[words](a)`.
  See [Parts](#parts).
- **A jump scrolls** so that the note and the range are in view: centred when they fit, else the note at the
  top, and never past the end of the file. The range flashes briefly after a jump.

### Tour files (`apply`)

For a tour of 3 steps or more, write the whole tour as a file and run it in one call. One call is faster
than many calls, and nothing is done when one step is wrong: the old tour stays as it was.

```sh
nvtour apply - <<'EOF'
title = "Dangling iterator in cleanup"
sheet = "arch"                        # optional, like start --sheet
panel = """
**Cause**: use after erase. **Fix**: copy the value before `erase()`.
"""

[[focus]]                             # optional, like nvtour focus
file = "src/a.cpp"
ranges = ["400-440", "/evict/../}/"]
dim = false
context = 2

[[diagram]]                           # optional, like nvtour diagram
name = "read"
format = "mermaid"                    # or: file = "docs/read.mmd"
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
"""                                  # string with new lines, or a list of lines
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
EOF
```

- **The file** is TOML (`tomllib`), or JSON when the first character that is not white space is `{`. The
  JSON object has the same keys. nvtour never writes a tour file. `apply FILE` reads a file, and `apply -`
  (the default) reads stdin. Stdin from a terminal is exit 2.
- **The keys** of `[[focus]]`, `[[diagram]]` and `[[step]]` are the options of `focus`, `diagram` and `step`.
  `[[diagram]]` also takes `ascii`, `header` and `show` (`show = false` is `--no-show`), and needs one of
  `source` and `file`. A step must have `at`; a focus must have `file` and `ranges`. `ref` and `diagram` do
  not go together on one step, and neither do `diff` and `diagram`, or `diff` and `suggest`. `diff_view` needs `diff` or `suggest`. `suggest` and `expect` take a string or a list. `parts` is a list of
  ranges, each `L1[-L2]`, a text range or `{ at = "...", text = "..." }` (`--part AT --part-text TEXT`). A chapter is a key of the
  step (`chapter = "Name"`): there is no `[[chapter]]` table. The steps are added in the order of the file, so `at` is a location, not a number.
- **Unknown keys** and wrong types are exit 2, and the message names the entry. The entries are numbered
  from 1 in the order of the file: `step[3]: unknown key "lable" (did you mean "label"?)`.
- **All errors at once:** every entry is checked, also after an error, and one failure lists them all in
  file order (`3 errors, nothing was changed:` and one line per entry), so a tour file needs one fix, not
  one call per error. A step on a diagram that failed is not checked again.
- **Everything is checked first,** in nvim: files, ranges, text ranges, `expect`, `from`, sheet links,
  chapter names and the lines of diagram steps. A failure is exit 6 (or 2) with the entry in front, for
  example `step[4]: --expect "it->second" not found in src/a.cpp:402; line 402 is "..."; it is on line 405`. Nothing is
  changed: the old tour, its diagrams and its focus stay. (Buffers that were loaded stay loaded, as after a
  failed `step`.)
- **A new tour is the default.** `apply` does what `start` does, adds the diagrams, the focus, the steps and
  the panel text, and jumps to step 1. `--no-jump` leaves the view where it is.
- **`--append`** adds the steps to the current tour. The file has no `title` and no `sheet` then (exit 2).
  `from` is a step number of the final tour: the steps that are there come first, so the first new step is
  `steps + 1`. A new step can be on a diagram of the tour. `apply --append` jumps to the first new step,
  unless you give `--no-jump`.
- **`--check`** does all the checks and prints the resolved steps. It draws nothing and changes nothing.
- **Output:** the two lines of `step` for each step, then `panel: N lines`, `chapters: N` and
  `jumped to step 1`. With `--check` each step line starts with `ok ` and the last line is
  `check: N steps ok`. `--json` has `steps`, `total`, `panel_lines`, `chapters`, `jumped_to` and `current`.

### Ranges by text

Line numbers go wrong when the file changes. Name the code instead: `FILE:/TEXT/` is the line that
contains `TEXT` (plain text, not a regex).

```bash
nvtour step src/a.cpp:/Cache::get/ --label "the lookup"
nvtour step src/a.cpp:'/it->second = value/+2'     # that line and 2 lines after it
nvtour step src/a.cpp:'/void Cache::get/-3+8'      # 3 lines before it (a comment) to 8 lines after it
nvtour step src/a.cpp:/try/../catch/               # from the try line to the first catch line after it
nvtour step src/a.cpp:/erase/@2                    # the 2nd line that has "erase"
nvtour step src/a.cpp:/erase/~120                  # the line with "erase" that is nearest to line 120
```

| Form | Lines |
|---|---|
| `FILE:/TEXT/` | the line with `TEXT` |
| `FILE:/TEXT/+N` | that line and `N` lines after it |
| `FILE:/TEXT/-N` | `N` lines before that line, and the line (it stops at line 1) |
| `FILE:/TEXT/-N+M` | from `N` lines before it to `M` lines after it (`-N..+M` is the same) |
| `FILE:/START/../END/` | from the `START` line to the first `END` line at or after it |
| `FILE:/TEXT/@N` | the `N`-th line with `TEXT` (from 1) |
| `FILE:/TEXT/~L` | the line with `TEXT` that is nearest to line `L` (a tie: the earlier line) |
| `FILE:/TEXT/@N+2`, `FILE:/A/@2-1../B/+1` | the parts can be combined: `@N` or `~L` after `START`, then `-N`, `+N` at the end |

- **A slash in `TEXT`:** write `\/`. Other backslashes stay as they are.
- **A colon in `TEXT`** is fine (`a.cpp:/Cache::get/`). The text range starts at the first `:/` that is
  followed by a well formed `/TEXT/...`. Else the last `:` splits as before (`FILE:L1-L2`, `FILE:L:COL`).
- **Quotes:** a `TEXT` with spaces or shell characters needs quotes: `'a.cpp:/it->second = 1/'`.
- **Several lines have `TEXT`** and there is no `@N` or `~L`: exit 6. The message lists the lines
  (at most 10, with number and text), so you can choose with `@N` or `~L`.
- **No line has `TEXT`:** exit 6, `text 'TEXT' not found in FILE (N lines)`. `@N` with `N` more than the
  number of matches, or an `END` that is not found after `START`, is exit 6 too.
- **Where it works:** `step`, `edit` (the new location), `focus` (the first range and each extra range:
  `focus a.cpp:/try/../catch/ /cleanup/+3`), `diagram --link 'TEXT=FILE:/text/'`, and `step --diagram NAME
  /label/` (the text is searched in the rendered lines). Also with `--ref`: the text is searched in the
  file at that ref.
- **The result:** the CLI prints the lines it found, as for any step: `step 2/3: a.cpp:412-415 ...` and the
  first line. With `--json` the field `resolved_from` has the text range (`/Cache::get/`).
- The text is searched once, when the command runs. After that the step follows your edits like any step
  (see [Steps follow your edits](#steps-follow-your-edits)). `--expect` still checks the exact expression in the found lines.

### Parts

A note often explains several places of its range: a lookup, a call, a read. Parts let the note say which
words are about which place, without quoting the code. Give the places with `--part`, in order: the first
one is part `a`, then `b`, `c`, ... (at most 26). Then link any words of the note to them with
`[words](a)`. The words can be one word, a sentence or a whole line of the note, and they can go over a
line break of the note (not over a blank line).

```sh
nvtour step src/cache.cpp:/std::string get(/+8 --role fault \
    --part /entries.find/ --part-text 'entries.find(key)' \
    --part /entries.find/ --part-text it \
    --part '/refresh(key)/' \
    --note - <<'EOF'
[It finds the entry](a) and keeps [the iterator](b).
[Then `refresh(key)` moves the node out and back in](c), so the read is invalid.
EOF
```

```
╭ It finds the entry (a) and keeps the iterator (b).          the words are dotted, "(a)" is dim
╰ Then refresh(key) moves the node out and back in (c), so the read is invalid.
16      auto it = entries.find(key);        (a, b)
19      refresh(key);                       (c)
```

- **A part** is lines of the range: `L1[-L2]` (lines of the file) or a text range (`/TEXT/`, `/A/../B/`,
  `/TEXT/+2`, ...), which is searched in the lines of the step only. `--part-text TEXT` (in a tour file
  `{ at = "...", text = "..." }`) narrows it to an expression in those lines: it gets a dotted underline.
- **In the code,** the first line of each part ends with its letter: `(a)`. The parts that start on the
  same line share one tag: `(a, b)`. Nothing goes between the characters of the code.
- **In the note,** the linked words get a dotted underline and a dim `(a)` after them. `[words](a,c)` links
  to two parts: `(a, c)`. Put the punctuation after the link (`[It finds the entry](a).`).
- **Focus:** `]r` focuses part `a`, then `b`, ...; after the last part the focus ends (`[r` goes back). The
  rest of the range is dimmed: the other lines, and on the lines of the part all but its expression (a part
  without one keeps its whole lines). Its letter in the code is bright, and the words linked to it get a
  light background. The focus ends when the step is not the current step any more.
- **In the step card** (side view), the links look the same. The cursor on a link focuses its parts (all
  of them for `[words](a,c)`: their lines and expressions stay bright, and their letters light up); moving
  off the links ends that focus. `<CR>` or a click on a link goes to its parts: they are focused, and the
  cursor goes into the code, on the expression or the first line of the first of them. A click on a link
  whose parts are focused already ends the focus. From such a focus, `]r` goes on after the last of them and
  `[r` before the first.
- **Checks** (exit 6): a part that is not in the range, a text range that is not found in the lines of the
  step, a `--part-text` that is not in the lines of its part, and a link to a part that the step does not
  have (`the note links to part c, but the step has parts a-b`). A link whose target is not single letters
  (`[see](note)`) stays as typed.
- `edit N --part ...` replaces the parts (`--part ''` removes them). An `edit` without `--part` checks the
  old parts again on the new lines and the new note. `status --json` lists the parts of each step
  (`a: /entries.find/ (lines 16-16) ...`).

### Chapters

A tour of more than 8 steps is easier to follow in groups. A chapter is a heading in front of a step. It
holds that step and the steps after it, up to the next chapter.

```bash
nvtour chapter "Why does it fail?"            # pending: the next step added starts the chapter
nvtour step src/cache.cpp:88 --label erase
nvtour step src/cache.cpp:120 --label race
nvtour chapter "How do we fix it?"
nvtour step src/cache.cpp:140 --label lock
nvtour chapter "Fixes" --at 2                 # a heading in front of step 2 (it exists already)
nvtour chapter --list
nvtour chapter --remove 2
```

- **`chapter "Name"`** is pending: the next step that is added starts the chapter, wherever that step is
  inserted (also with `step --at`). Only one chapter can be pending; a second name replaces the first.
- **`chapter "Name" --at N`** puts the heading in front of step N. `--at` equal to the number of steps + 1 is
  pending. A larger number is exit 6. If a chapter starts at step N already, the new name replaces the old
  name.
- **`chapter --remove N`** removes the chapter that starts at step N (the steps stay). With N equal to the
  number of steps + 1 it removes the pending chapter. `chapter --list` shows the chapters in tour order, and
  `status` shows them too (`--json`: `chapters = [{ name, step }]`, `step` is `null` when pending).
- **A chapter follows its step.** An insert or a `remove` of another step does not move the heading. When the
  step of a chapter is removed, the heading moves to the step that is now at that place. When there is no such
  step, or that step starts a chapter already, the chapter is dropped.
- **In the code** the first step of each chapter shows its name: a line `## Name` (group `NvtourPanelChapter`)
  is the first line above the note, before the `◇` and `↔ sheet` lines. A step that is not current shows the
  same line above its one-line note, so you see each chapter start while you scroll. A long name is cut with `…`,
  and the peek float shows the line too.
- **In the panel** a chapter is a line `## Name` (group `NvtourPanelChapter`) before its first step. The file
  name line starts again after it. The `↓ via` line of that step stays: it is after the heading and before the
  file name. `<CR>` on the line goes to the first step of the chapter. The progress
  text stays `3/12`.
- **In the winbar** the name is shown before the position: `Name · 3/12`. When the window is narrow, the
  name is the first part that is left out.
- **Keys:** `]c` goes to the first step of the next chapter. `[c` goes to the first step of the chapter that
  you are in. When you are at that step already, it goes to the chapter before. A chapter whose steps are
  all lost is skipped. In a window in diff mode, `]c` and `[c` keep the meaning of Vim (next or previous
  change). Without chapters they show `no chapters`.
- `step`, `goto` and the other commands print the same one line as before. `--json` has `chapter` (the name)
  for the step that is shown.
- `start` and `clear` remove all chapters.

### Steps follow your edits

You can edit a file while the tour is open. Each step on a file has an anchor (an extmark) over its lines,
so the step moves with the code. The range, the quickfix list, the panel and `]w` use the new lines.

- A line inserted above the range moves the step down. A line inserted inside it makes the range longer.
  A line added after its last line does not.
- If you delete all the lines of a step, the step is **lost**: it has no marks, the panel shows `✗ lost`,
  `goto N` fails with exit 6, and `]w` / `[w` skip it. Undo brings it back. To give it new lines:
  `nvtour edit N FILE:L1-L2`.
- `nvtour status` shows the current lines. A step that moved shows `(was 88-90)`, a lost step shows
  `(lost: reason)`, and a line `modified: a.cpp, b.cpp` names the files whose buffer differs from the disk.
  Line numbers from `rg` on disk can differ from the buffer in these files.
- After `:e!` (or a reload after a change on disk), the file on disk is the source. Each step is anchored
  again at its last lines. It is lost when those lines are beyond the end of the file or an `--expect` text
  is gone. Run `nvtour status` after files changed.
- A diagram step whose `--expect` text is gone after `diagram NAME` is lost too.
- The marks of a [diff step](#changes-as-a-step---diff) follow your edits too: its diff is made again after the edit.
- Only anchors (extmarks) are used. The files and buffers are never changed.

### Follow and peek

Two user-side features help you read a tour at your own pace. Follow mode changes the current step when the
cursor moves. Peek shows one step in a float without a change of the current step.

**Follow the cursor.** Set `vim.g.nvtour_follow_cursor = true` (default off), or run `:NvtourFollow` to turn
it on and off. Then the step that holds your cursor becomes the current step. Its full note, the winbar, the panel, the quickfix
index and the linked sheet step follow. Nothing scrolls, nothing flashes, and no message is shown.

- Only normal-mode moves count (`CursorMoved`), after a pause of 100 ms. Moves in the panel do not count.
- When ranges are nested, the innermost one (the greatest first line) wins. A lost step is skipped.
- The cursor outside every step keeps the last current step.
- `]w` goes on from the step that you followed.
- A jump (`goto`, `]w`) puts the cursor on the first line of its step. That step stays current, also when
  a smaller step starts on the same line.
- `nvtour status` shows the line `follow: on` (`"follow": true` in `--json`), so an agent knows that the
  current step can change without a key.
- Default off, because the sheet viewer would jump each time the cursor crosses a step, and the note
  under the cursor would change while you edit.

**Peek at a step.** The note of a step that is not current is cut to one line. Press `<leader>wk` on a line
of such a step to read all of it. A float opens at the cursor with the full content of the step: the `◇` line (file and version),
the note with its `` `code` `` and `**bold**`, the suggested change (a box titled `suggested +2 −1 ~1`, with the
removed lines as `-` and the new lines as `+`, in syntax colours), and the `→ next` line. The border has the colour of the role, and the title shows `N/T label`.

- The float closes when the cursor moves, when you leave the window or the buffer, with `<Esc>` or `q`,
  or when you press the key again. Only one float is open at a time.
- The step does not become the current step. The note under the code, the winbar, the panel and the sheet
  do not change. With the follow mode (above) on, the cursor still has to move to change the
  current step.
- When ranges are nested, the innermost step wins. A line without a step shows `nvtour: no step here`.
- `<Esc>` and `q` are mapped in the buffer only while the float is open. A buffer-local `<Esc>` or `q` of
  yours stays as it is, and the other key closes the float.
- In the panel, `K` on a step line peeks that step, at the panel cursor.
- `:NvtourPeek [N]` peeks step N (default: the step under the cursor). A number out of range gives a
  warning. A step that is lost has no lines in the code, so only the panel and `:NvtourPeek N` can peek it:
  the float then shows `✗ lost`.
- Diagram steps and steps at a git ref work in the same way.
- The float is as wide as the window text area (at most 100 cells), or `vim.g.nvtour_note_width`, and at
  most half as high as the window. In the panel it uses the width of the editor.
- The float shows a scratch buffer `nvtour://peek`. No file buffer is written.

### Animation

A jump to a step (`]w`, `goto`, the panel) is animated, so you see where the tour goes:

- **In the same file**, the view scrolls to the step (500 ms). A long way starts one window height before
  the step, so the scroll is never slow.
- **To another file**, the old text fades to the background, then the new text fades in (500 ms). The
  text of the two never mixes.
- **To the same file at another commit** (a step with `--ref`), the old version is lined up with the new
  one. The lines that are the same in both versions stay, and only the code that changed fades.
- **What changed** (a new chapter, a new file or commit) is shown where you read it, not over the code:
  - In the **inline view** the step shows it already (the chapter heading above the note, the change of
    file or version), so nothing more is drawn.
  - In the **side view** the lines of the card that changed light up: the chapter name, and the lines of
    the file and its version. A new chapter also lights up in the winbar. The light blinks (200 ms on,
    200 ms off) for 1500 ms each, and the code is there at once.
  - Only with the **card hidden** (`<leader>ws`) does the fade show a title card in the middle: the chapter
    name and `◇ file @ref (sha)`. The fade stays dark while it shows (1500 ms for each line), and a new
    chapter in the same file fades too (with only its name), instead of the scroll.
- The flash of the range comes after the animation.

`<leader>wa` or `:NvtourAnimate [on|off|toggle]` turns it on and off. `vim.g.nvtour_animate = false` turns it
off in `init.lua`. When it is not set, it is on when Neovim has a UI, and off in a headless Neovim.

- The step, the panel, the quickfix index and the card change at once; only the view moves. Any key, the
  next jump, or a command from the agent ends the animation at once at the final view.
- The fade needs `termguicolors`. Without it, a jump to another file is not animated.
- During the first half of a fade the old buffer is shown again, read-only, under a blank float
  (`nvtour://fade`). A key that you type then cannot change it.
- Set `vim.g.nvtour_scroll_ms`, `vim.g.nvtour_fade_ms`, `vim.g.nvtour_title_ms` (the chapter: its light in
  the card, or its line on the title card) and `vim.g.nvtour_file_ms` (the file and version) to change the
  durations. `0` turns that one off; without the chapter line, a new chapter in the same file scrolls.

### Side view

The notes, links and markers between the lines of code can feel cluttered. The side view moves all of it into
a step card on the left. Press `<leader>wv` (or `:NvtourView`) to switch between the two views. The side view is
the default; start in the inline view with `vim.g.nvtour_view = "inline"`.

The card shows the current step:

```
1/3 ✗ fault · Why does it fail?            position, role, chapter
dangling iterator                          label
docs/demo/cache.cpp:20                     file and lines
working tree · master @ 0c1af94a27e3       the version: the working tree on a branch and its commit
repo nvtour                                the repository ("worktree NAME" in a linked worktree)
↔ arch#3                                   sheet link
↑ from 2: get() calls refresh() …          how the tour came here (--via, --from)
────────────────────────────
<the note, as markdown>
Watch                                      the --expect texts, one per line
• it->second
────────────────────────────
Next  ]w                                   where ]w goes:
2 → extract + insert                       the number, role mark and label of the next step
line 52                                    where it is
↓ get() calls refresh() while it holds it  why the tour goes there (its --via)

Previous  [w
first step
```

A step at a git ref shows `git ref v1 · <commit>` (or `commit <sha>` when the ref is a hash) instead of the
working tree. `<CR>` or a click on the Next or Previous block goes to that
step, and on a link of the note to its [part](#parts). `<leader>ws` (or `:NvtourCard`) hides and shows the card, as `<leader>wp` does for the panel; `q` in
the card hides it too. A hidden card keeps the side view, so the code stays clean; `<leader>wv` goes back to
the inline view.

In the code, every step keeps its coloured line numbers. The current step also keeps its suggested code (the
tinted lines that go and the new lines between them) and the underlined `--expect` texts (the Watch list of the
card), and gets a **range style**:

| style | what it draws |
|---|---|
| `rules` (default) | a line above the range with the step number, role mark and label, and a line below it |
| `bracket` | `┌ │ └` beside the line numbers. Takes no extra lines |
| `spotlight` | dims every line outside the range |

Join styles with `+`, for example `rules+spotlight`. `<leader>wr` goes to the next style and turns the side
view on. It goes through `rules`, `bracket`, `spotlight` and `rules+spotlight`, so you can compare them on
a live tour. `:NvtourRangeStyle bracket` picks one, and `vim.g.nvtour_range_style` sets
the default. `nvtour status` shows `view: side (STYLE)`.

The winbar, the panel, the quickfix list and peek work as in the inline view. A [diff step](#changes-as-a-step---diff) keeps
its tints and signs, and its old lines come after the rule. `vim.g.nvtour_range_style` works alone: it needs no earlier press of `<leader>wr`.

### Marks

You can point at code for the agent. Put the cursor on a line (or select lines or text) and press `<leader>wm`.
A `◆` sign shows the mark, and nvim says `nvtour: mark 2 added (a.cpp:88-90)`. Press `<leader>wM` to add a
comment too: nvim asks `Note for the agent:`. An empty or cancelled input keeps the mark without a comment.

The agent reads the marks with `nvtour marks`. The output looks like `where`:

```
1. src/a.cpp:88-90  (2 min ago)  "why is this not under the lock?"
     cache.erase(key);
     ...
2. src/b.cpp:12  @origin/master  (1 min ago)
```

- A mark has the file, the range, the text, the time, and the comment if there is one. In a step at a git
  ref, it has the ref and the commit (`@REF` in the output). In a diagram, the output shows `diagram NAME`.
- **Text:** the saved text is at most 200 lines and 64 KiB, like `where`. The text output shows the first 5
  lines of a mark, then `...`. `--json` has all the text. The text is the text at the time of the mark.
- **Selection:** in visual mode (character, line or block), the mark covers the selected lines, and the text
  is the selected text. In normal mode it is the cursor line.
- **Sign:** the `◆` is on the first line of the range (`NvtourUserMark`, links to `DiagnosticHint`).
- **Edits:** the mark follows your edits, like a step. If you delete all its lines, the output shows
  `(lines deleted)` with the last range and the saved text. An undo brings the lines back.
- `nvtour marks --clear` prints the marks and removes them, signs too. It removes exactly what it prints.
  `:NvtourMarksClear` removes them too.
- `nvtour marks --wait SECONDS` waits until there is at least one mark (it checks every 0.5 s). After
  `SECONDS` without a mark it is exit 6: `no marks after S s`. With `--clear`, it clears only what it printed.
  Without `--wait`, no marks gives `no marks` (exit 0). Each check is a short call inside `--timeout`, so a
  nvim that waits at a prompt is still found (exit 5).
- **The marks are yours.** `start` and `clear` keep them, and so do the mark keys. Only `marks --clear` and
  `:NvtourMarksClear` remove them. They live in the nvim process only: they are gone when nvim exits.
- The mark keys are installed when nvtour loads in nvim (any `nvtour` command, also `attach`), not when a tour
  starts. The key rules are the same as for the other keys (free keys only, one warning). They work in normal
  and visual mode. Change them with `mark` and `mark_note` in `vim.g.nvtour_keys`.
- While the `Note for the agent:` prompt is open, nvim waits for you and agent commands fail with exit 5.
  The agent can retry after you answer.
- `nvtour status` shows `marks: N` (`"marks": N` in `--json`; the text line only when N is more than 0).
- A mark never writes a file buffer.

### Questions to pi

You can ask a pi session a question from nvim, and read the answer in
nvim. Put the cursor on a line (or select lines or text) and press `<leader>wq`. A box opens below the answers
pane, in insert mode, with the title `Ask pi vega (<project>) about a.cpp:88-90`. Write the question there and
send it with `<C-s>` (or `<CR>` in normal mode). The question goes to pi as a user message, with the place, its
text and the current step of the tour. pi answers in its chat as usual, and nvim shows the answer in the **answers pane** on the right, while
the agent writes it.

Install the bridge, a pi extension, once:

```sh
ln -s ~/projects/nvtour/pi/nvtour-bridge.ts ~/.pi/agent/extensions/nvtour-bridge.ts
```

- **The box:** a normal buffer (`nvtour://ask`), so all of vim works in it, and a question can have many lines.
  It is a window below the answers: you can go to another window (`<C-w>`) and come back, and the box stays
  open with its text. `q` (normal mode) closes it and keeps the text: the next `<leader>wq` opens it again
  with the text. When you press `<leader>wq` on other code while you write, the question is about the new
  place (the title shows it). A sent question empties the box and closes it; to discard a question, delete
  its text. Hiding the answers closes the box too. `clear` and `start` keep the text.
- **The pane:** the answers use the window of the [panel](#-keys), on the right. `<Tab>` in the answers or in
  the panel switches between the two. `<leader>wQ` (from any window) shows or hides the answers: hiding them
  gives the window back to what it showed before (the panel, or no window when the panel was closed). A question opens the answers; the focus stays where it was. The agent's commands
  (`panel`, the first step of a tour) do not take the window from the answers.
- **What the pane shows:** each question with its time, its place and the step, then the answer (or
  `waiting in the queue`, `the agent works on the question`, the text so far, `No answer: <reason>`). The
  newest question stays at the top while you are not in the pane; when its answer is longer than the pane,
  its end stays in view.
- **Locations:** `<CR>` (or a click) on a `file:line` or `file:line-end` of an answer opens it in your file
  window and flashes the lines. On the heading of a question, it opens the place of the question. A relative
  path is found from the cwd of the pi session.
- **Ask about an answer:** `<leader>wq` in the answers pane quotes the paragraph under the cursor (or the
  selection) as a part of that answer, and goes to the same pi session.
- **Which pi session:** the bridge registers each interactive pi session (`$XDG_RUNTIME_DIR/nvtour/pi/`)
  and gives it the name of a star. The footer of pi shows it all the time: `🧭 vega`. The question goes to:
  1. the session of the answer that you quote;
  2. the session that drives this nvim (it ran the last `nvtour` command here, a tour or a jump), or the
     session that you chose in the menu, whichever came later;
  3. the only session, else the one whose cwd holds the file.

  Else nvim shows a menu with the names (`vega  ~/projects/nvtour`) and keeps your choice. A print or RPC run
  of pi (a subagent, `pi -p`) is never a target.
- **While pi works:** the question waits in pi's queue (a follow-up) and the pane says so. In pi, `/nvtour`
  shows the bridge and the questions that wait, and the footer shows `🧭 vega · otter asks` while nvim waits.
- **The answers are yours:** `clear` and `start` keep them, like the marks. `:NvtourAnswers clear` removes
  them. They live in the nvim process only. If the pi session ends (or the agent writes no text), the
  question shows `No answer`.
- **Commands:** `:NvtourAsk [QUESTION]` asks (with a range, about those lines; without a question, it opens
  the box), `:NvtourAnswers [show|hide|toggle|clear]`.
- The keys are installed by the ID chunk (the `init.lua` line of [the nvtour ID](#which-nvim-the-nvtour-id)),
  so they work before any `nvtour` command: the first press loads the runtime with `nvtour status`
  (`vim.g.nvtour_cmd`, default `nvtour`). Change them with `ask` and `answers` in `vim.g.nvtour_keys`.
- `nvtour status` shows `questions to pi: N (M waiting)`.

### Focus on the steps

After a long tour in long files, run one command: `nvtour focus --steps [FILE] [--context N] [--dim]`.
It folds (or, with `--dim`, dims) every toured file to the lines of its steps, plus `N` lines of context
(default 2). With `FILE` it does only that file. The view does not move.

- The focus **follows the steps**. When you add, edit, remove or move a step (also with an edit of the
  file by you), the folds are made again. When the last step of a file is gone or lost, the focus of that
  file ends.
- A file that gets its first step later is not focused. Run `focus --steps` again to include it.
- Diagram steps and lost steps do not count. A step at a git ref focuses its read-only buffer.
- `nvtour focus FILE:L1-L2` on a file replaces its focus from the steps. `unfocus [FILE]`, `start` and
  `clear` end it.
- The output has one line per file: `focus: a.cpp 9-13 29-31 (fold)`. `status` adds `from steps`:
  `(fold, from steps)`. In JSON, `focus --steps` returns `{"ok": true, "focus": [...]}`: one entry per file.
- Exit 6 when no step is in the tour or in `FILE`. Exit 2 when you give a range with `--steps`.
- Fold mode removes manual folds in the window of the file. Use `--dim` if you have manual folds.

### Links between steps

A jump to another file, or to another version of the same file, loses the context: why the tour goes
there, and where you are. The current step shows both:

```
     ╭──────────────────────────────────────────────╮
   ▎ │ ◇ b.cpp @origin/master (1a2b3c4d5e6f)         │  ← the file and version (when they changed)
   ▎ │ The cleanup thread erases the entry ...       │  ← the note
     ╰──────────────────────────────────────────────╯
88 ▎   cache.erase(key);
   ▎ ╶─ → next 4 · c.cpp:10: the reader uses `it` again  ← where ]w goes, and why
```

- **`--via TEXT`** is the link to a step: why the tour goes there from the step before it. `--from N` makes
  the link come from step N (for example back to step 1); the "next" line then shows `(from N)`. A link to a
  removed step falls back to the step before it.
- **The `◇` line** is shown when the file or the version changed: the file, and `@ref (commit)` for a step at
  a git ref, or `working tree` when the step before was at a git ref.
- **The "next" line** below the range is shown when the next step is in another file or version, or has a
  `--via` link. You know where `]w` goes, and why, before you press it.
- **In the panel,** each link is a line `↓ [from N: ]text` before the step, so the panel reads as a chain.
- **Jumplist:** each jump adds the previous position to the jumplist, so `<C-o>` goes back.

### Sheets

When the agent also draws a canvas with [`sheet`](https://github.com/ClickHouse/agentsheet), a tour step can
show a step of that sheet. The sheet moves when the step becomes the current step:

```
nvtour start "Cache bug" --sheet arch
nvtour step cache.cpp:88 --note 'The entry is erased here.' --sheet '#evict'   # sheet "arch", step id "evict"
nvtour step reader.cpp:10 --sheet other#3                                      # another sheet, step 3
nvtour edit 2 --sheet ''                                                        # remove the link
```

- **`--sheet SHEET#STEP`** (on `step` and `edit`): STEP is a number (0 is the overview) or a step id. Prefer step
  ids: numbers change when the sheet changes. `#STEP` uses the sheet of `start --sheet`. A value without `#` is
  exit 2.
- nvtour only runs `sheet goto -q --no-autostart SHEET STEP`, detached and 150 ms after the step became
  current (the last step wins, so holding `]w` runs one process). It never starts a viewer. When `sheet` is
  not on `PATH` (or `vim.g.nvtour_sheet_cmd` is not executable), nothing happens; `nvtour doctor` tells you.
- The step line, `status` (`sheet` in `--json`) and the panel show `↔ sheet SHEET#STEP`.
- The first linked step, and a step that goes to another sheet than the linked step before it, start their note
  with `↔ sheet SHEET`, as the `◇` line does for another file.
- `SHEET_SOCKET` and `SHEET_HOME` from the environment of the `nvtour` command are stored with the link and
  used for the `sheet` call, so a forward (`SHEET_SOCKET=tcp://127.0.0.1:PORT`) works even when Neovim was
  started without it. Without them, Neovim's own environment is used.

### Suggested fix

`--suggest TEXT|-` shows the code that would replace the range of a step. Use it on a `fix` step:

```sh
nvtour step src/cache.cpp:19-20 --role fix --label "update in place" --suggest - <<'EOF'
        it->second.expires_at += ttl;
        return it->second.value;
EOF
```

The suggestion is drawn as a diff on the range, in the code itself. There is no frame:

```
-▎ 19         refresh(key);                       ← a line that the suggestion removes: a red tint and a `-`
+▎            it->second.expires_at += ttl;          ← a new line: between the real lines, no line number
 ▎ 20         return it->second.value;               ← a line that stays: as it is
```

- **Only virtual lines.** The file and the buffer do not change. The new lines are not in the file, so they
  have no line number.
- **Which lines.** `--suggest` replaces the whole range, so give all the new lines, also the ones that do not
  change. nvtour compares them with the real lines. A line that is the same shows as it is. A line that goes
  has the delete tint and a `-` sign (with `vim.g.nvtour_diff_bg = false` it is struck through instead). A new line is a virtual
  line with the add tint and a `+` sign, right after the real lines that it replaces (new lines at the end of
  the range are below it). When a new line is much like a real line, it has a `~` sign, and the changed words
  are marked on both lines. Syntax colours come from treesitter, in the language of the file. Without a parser
  the code is plain. A line wider than the window is cut with `…`.
- **The other steps** show only one line: `╶─ suggested: +2 −1 ~1` (the added, deleted and changed lines).
  The card has `suggested change · +2 −1 ~1`, and `nvtour status` shows `+ suggested: 2 lines, +2 −1 ~1, view
  inline (auto)` (`suggested` in `--json`).
- **Views.** A suggestion has the views of a [diff step](#changes-as-a-step---diff). `inline` is the picture
  above. In `split` (the choice for a block that is rewritten) the tour window keeps the real code, and a window
  on its **right** shows the proposed file, with its new lines tinted and aligned with the real lines. In `flip`
  the tour window has only the marks on the real lines, and `<leader>wf` swaps it to the proposed file and
  back (the winbar shows `(suggested)`). Set the view with `--diff-view inline|split|flip` (`diff_view` in a
  tour file), `vim.g.nvtour_diff_view` or the key `<leader>wd`. The file does not change in any view: the
  proposed file is a scratch buffer `nvtour://suggest/N/src/cache.cpp`.
- **Edits.** The diff is made again when you edit the file, so it follows your changes.
- `edit N --suggest TEXT|-` changes it, `--suggest ''` removes it (with its view). Only one of `--note` and
  `--suggest` can read stdin.
- For a change that is larger than one range, use `nvtour diff`.

### Changes as a step (`--diff`)

`--diff GITREF` shows the range of a step with its old code. The step is on the new code (the working tree),
and the old lines are virtual lines above the new lines, so one step shows what changed. Use it for a chunk
that changes existing code:

```sh
nvtour step src/cache.cpp:/if (it == entries.end())/ --diff origin/master --role fix \
    --label "changed: check the expiry" --part 'old:/entries.end()/' --part '/expired/' --note - <<'EOF'
[The old check](a) did not look at the expiry. [The new one](b) does.
EOF
```

In a tour file the keys are `diff` and `diff_view`:

```toml
[[step]]
at = "src/cache.cpp:/if (it == entries.end())/"
diff = "origin/master"
role = "fix"
label = "changed: check the expiry"
parts = ["old:/entries.end()/", "/expired/"]
note = "[The old check](a) did not look at the expiry. [The new one](b) does."
```

```
   ▎ ╭────────────────────────────────────────────────────╮
   ▎ │ The old check did not look at the expiry. The new   │
   ▎ │ one does.                                           │
   ▎ ╰────────────────────────────────────────────────────╯
-▎ 17     if (it == entries.end())                          ← the old line: virtual, with its old number
~▎ 17     if (it == entries.end() || it->second.expired())  ← the new line: the changed words are marked
 ▎ 18         return {};
```

- **Two sides.** The new side is the buffer of the step. The old side is the same file at `GITREF`, read when
  the step is added and bound to the commit that the ref points to then. The file does not have to be at the
  ref: a new file shows all its lines as added. An unknown ref is exit 6, and a `--ref` on the same commit as
  `--diff` is exit 6 too.
- **What is drawn** (the current step only). The new lines that changed get a light tint and a sign in the
  first cell of the sign column: `+` for an added line and `~` for a changed line. The old lines are above
  them, with their old line numbers, a `-` sign, a light tint and the syntax colours of the old file. Inside a
  changed line, the changed words are marked on both sides. The other steps show one line in the inline view,
  `╶─ diff @GITREF: +3 −2 ~1`: the added, deleted and changed lines. `nvtour step` prints the same numbers:
  `Δ GITREF +3 −2 ~1`.
- **Changed lines are pairs only when they are alike.** When an old line and a new line have little in common,
  the old one counts as deleted and the new one as added, so a rewrite is not shown as many changed lines.
- **The range.** The step shows the changes inside its range. A change that the range cuts is shown whole
  (all its old lines), and `step` warns: `step 3: the range cuts the change at lines 40-52; use a.cpp:40-52`.
  A range with no change warns too: `step 3: no change against GITREF in 10-20`. **A deleted block** is between
  two lines of the new code. A range that ends on the line above it, or starts on the line below it, does not
  show it. Take both lines: the line above and the line below the deleted block.
- **Views.** The shape of the change picks the view, and the width of the window does not.

  | view | what it shows |
  |---|---|
  | `inline` | the old lines as virtual lines above the new lines (the default for small changes) |
  | `split` | for a block that is rewritten, a window on the left with the old code, aligned with the new code |
  | `flip` | only the marks on the new lines, no old lines (`<leader>wf` shows the old code, see below) |

  The choice is `inline`, unless the step shows 8 or more old lines and most of its lines changed, or a block
  of 5 lines or more on each side has less than half of its lines paired: then it is `split`. The author can
  set the view of a step (`--diff-view inline|split|flip`, `diff_view` in a tour file), and you can set
  the default with `vim.g.nvtour_diff_view`. `<leader>wd` (or `:NvtourDiffView [inline|split|flip|auto]`) changes
  the view of the current step: `inline`, `split`, `flip` and again, and `auto` goes back to the first choice.
  A new file has the `inline` view only. `nvtour status` shows the view and where it comes from:
  `view split (auto)`, `(step)`, `(option)` or `(key)`.
- **The split window.** In the `split` view the old code is in a window on the left of the tour window, with the
  focus in the tour window. The old lines have a tint, `-` signs and marked words, between two rules
  (`── old @GITREF · 12-19 ───`). Filler lines (`╱`) make each old line stand on the same row as its new line,
  also with wrapped lines. The two windows scroll together, and their folds are the same (`focus`). Close the
  old window with `:q` to get the `inline` view of that step. A new file has no split window.
- **Flip.** `<leader>wf` (or `:NvtourFlip`) swaps the tour window of the current diff step to the old code, in
  place, and back. The old code has the same note, rules and marks, on the old lines. The view stays where it
  was, and it fades if the [animation](#animation) is on. The winbar shows `Δ GITREF (old)`. Any other action
  (next step, `edit`, a view key) goes back to the new code first. The `split` view and a new file have no flip:
  the key says why.
- **Parts and `--expect`.** A part with the prefix `old:` is in the old lines of the step
  (`--part 'old:/entries.end()/'`, `parts = ["old:/x/"]`). The letters count over both sides, in the order of
  the list. `--expect TEXT` can be in the new range or in the old lines, and it is marked where it is found.
  `old:` needs `diff` (exit 2).
- **Edits.** The diff is made again when you edit the file, so the marks follow your changes.
- **Change a step:** `edit N --diff GITREF`, `edit N --diff ''` (no diff) and `edit N --diff-view ''`. A new
  location keeps the diff, against the same commit.
- `--diff` does not go with `--diagram` or `--suggest` (exit 2). `--diff-view` needs `--diff` or `--suggest`.
- **Tint off:** `vim.g.nvtour_diff_bg = false` leaves out the tints. The signs and the changed words stay.
- **When to use `--ref` steps instead:** for code that moved to another file, for a deleted file, or for a
  long old block whose behaviour needs a note of its own (see [Old code as a step](#old-code-as-a-step)).

### Old code as a step

`--ref GITREF` puts a step on the file as it is at a git ref, not on the working tree. Use it for code that a
change removed or moved, or to show the old version of a range and then the new one. For a chunk that changes
code in place, one [`--diff` step](#changes-as-a-step---diff) shows both versions together:

```sh
nvtour step src/cache.cpp:16-20 --ref origin/master --role fault --label "refresh before the check"
nvtour step src/cache.cpp:16-21 --role fix --label "check end() first"
```

- The old version opens in a read-only scratch buffer `nvtour://origin/master/src/cache.cpp`, with the
  syntax highlighting of the file. Notes, roles, `--expect`, the panel and the keys work as on any step.
- The step is bound to the commit that the ref points to when the step is added, so a ref that moves later
  does not change it. The file does not have to exist in the working tree.
- The winbar shows `@origin/master`, and the panel groups the step under `src/cache.cpp @origin/master`.
- The buffer has `b:nvtour_ref` (`{ ref, sha, file }`). `clear` deletes it.

### Diagrams

A concept is often easier to see as a picture. The terminal cannot show images, so `nvtour diagram` renders
the diagram to Unicode text in a read-only buffer, in a split above the code. Steps can point to its lines:

```sh
nvtour diagram read --link 'get=src/cache.cpp:12-20' --link 'load=src/cache.cpp:31-38' <<'EOF'
sequenceDiagram
    participant C as Client
    participant K as Cache
    participant S as Store
    C->>K: get
    K->>S: load
    S-->>K: value
    K-->>C: value
EOF
nvtour step --diagram read 8-9 --role flow --label "load on a miss" --expect load
nvtour step src/cache.cpp:31-38 --label "load from the store" --via 'a miss calls `load()`'
```

```
┌────────┐     ┌───────┐     ┌───────┐
│ Client │     │ Cache │     │ Store │
└────┬───┘     └───┬───┘     └───┬───┘
     │             │             │
     │ get         │             │
     ├────────────►│             │
     │             │             │
     │             │ load        │
     │             ├────────────►│
     │             │             │
     │             │ value       │
     │             │◄┈┈┈┈┈┈┈┈┈┈┈┈┤
```

- **Formats:** `mermaid` (flowcharts and sequence diagrams, through `mermaid-ascii`), `dot` and `easy`
  (Graphviz DOT and Graph::Easy syntax, through `graph-easy`), and `text` (a diagram drawn by hand). The
  default comes from the file extension (`.mmd`, `.dot`, `.gv`, `.txt`), else mermaid. `--ascii` draws
  `+-|` lines. `$NVTOUR_MERMAID_ASCII` and `$NVTOUR_GRAPH_EASY` can give the renderer command.
- **The output** names the size and prints every line with its number, so the agent can pick the lines of
  a step.
- **Steps on a diagram** (`step --diagram NAME L1[-L2]`) work as on a file: notes, roles, `--expect`,
  `--via`, the panel and the keys. `]w` goes from the diagram to the code and back. Code steps never use
  the diagram window, so the diagram stays in view above the code.
- **Links:** `--link TEXT=FILE:L1[-L2]` (or `TEXT=FILE:/text/`) underlines TEXT. `<CR>` on it opens the range in the code window;
  `<C-o>` goes back. TEXT must be in the diagram and the range in the file, else exit 6.
- **Window:** by default a split above the code, as high as the diagram (at most 60 % of the code
  window). `--split above|below|left|right` puts it on another side; left or right, the code and the
  diagram share the width equally, also when the panel opens or closes. `--split full` opens the diagram in a tab page of its own, so it fills the screen; `<CR>` on a link and `]w` go back to the code tab. A diagram window on another side moves. Later diagram windows, also
  the one that `]w` opens again, use the last `--split` until `start` or `clear`.
- **Header line:** the participant names of a Mermaid sequence diagram stay in the winbar of the
  diagram window when they scroll out of view, above their lifelines, also when you scroll sideways.
  `--header N` makes line N the header line of any diagram, `--header 0` turns it off. The code window
  keeps the tour position in its winbar.
- `diagram` again with the same name replaces the lines. `--no-show` does not open the window. `clear` and
  `start` delete the diagrams, so make them after `start`.

---

## 📖 Command reference

**Instances**

| command | what it does |
|---|---|
| `attach [ID\|PID\|SOCKET]`, `attach --clear` | select and pin an instance (`ID`: the [nvtour ID](#which-nvim-the-nvtour-id)) |
| `instances [--prune]` | list instances (`live`, `stale`, `unresponsive`, `blocked`) |
| `doctor` | check the setup |

**Building a tour**

| command | what it does |
|---|---|
| `start [TITLE] [--sheet SHEET]` | start a new tour (keeps an open panel); `--sheet`: the sheet of the tour |
| `step FILE:L1[-L2]\|FILE:/TEXT/ [--ref GITREF] [--diff GITREF] [--diff-view VIEW] [--note TEXT\|-] [--label] [--role] [--expect TEXT]... [--part AT [--part-text TEXT]]... [--via TEXT] [--from N] [--suggest TEXT\|-] [--at N] [--sheet SHEET#STEP] [--jump\|--no-jump]` | add a step (`--ref`: on the file at that git ref; `--diff`: the range with its old code at that ref, `--diff-view inline\|split\|flip`: the view of a diff or a suggestion; `--via`: why the tour goes there from the step before, or from step `--from N`; `--suggest`: the code that would replace the range, drawn as a diff; `--sheet`: show that step of a [sheet](#sheets) when the step becomes current) |
| `edit N [FILE:L1[-L2]\|FILE:/TEXT/ [--ref GITREF]] [--diff GITREF] [--diff-view VIEW] [--note] [--label] [--role] [--expect] [--part [--part-text]] [--via] [--from N] [--suggest] [--sheet SHEET#STEP] [--jump]` | change a step (`''` removes a label, note, link text, suggestion, sheet link, diff, diff view or the `--expect` texts; a new `--expect` list replaces the old one; `--from 0` links from the step before again; a new location without `--ref` is on the working tree) |
| `step L1[-L2] --diagram NAME [...]`, `edit N L1[-L2] --diagram NAME` | a step on lines of a diagram |
| `remove N` | remove a step |
| `apply [FILE\|-] [--append] [--check] [--no-jump]` | a whole tour from a TOML or JSON file: a new tour by default; `--append` adds to the current tour; `--check` only checks (see [Tour files](#tour-files-apply)) |
| `chapter "NAME" [--at N]`, `chapter --remove N`, `chapter --list` | a heading in front of step N, or of the next step added; remove one; list them (see [Chapters](#chapters)) |
| `panel [TEXT\|-\|--file PATH] [--toggle] [--clear]` | side panel text |

**Navigation and state**

| command | what it does |
|---|---|
| `goto N`, `next`, `prev`, `first`, `last` | navigate (a lost step: `goto` is exit 6, the others skip it) |
| `status` | the tour, focus, panel, diff tabs and installed keys; chapters; steps that moved `(was L1-L2)` or are lost `(lost)`; `modified:` files; `follow: on` and `marks: N` when they apply |
| `where` | cursor, live or previous selection (exact text), visible range of the user's file window |
| `marks [--wait SECONDS] [--clear]` | the places that the user marked with `<leader>wm`; `--wait`: wait for a mark (exit 6 after the time); `--clear`: remove what is printed (see [Marks](#marks)) |
| `open FILE[:LINE[-END][:COL]] [--flash SECONDS]` | open FILE at a line in your file window and make it current, and highlight lines LINE to END for SECONDS (default 2, 0 = off); for clickable links, for example from an agent's terminal (the workspace is the one of FILE) |

**View**

| command | what it does |
|---|---|
| `focus FILE:L1-L2 [L3-L4 ...] [--context N] [--dim]` (a range can be `/TEXT/` too), `unfocus [FILE]` | fold or dim the rest of a file |
| `focus --steps [FILE] [--context N] [--dim]` | fold or dim every toured file (or FILE) to the lines of its steps; the focus follows the steps (see [Focus on the steps](#focus-on-the-steps)) |
| `diff FILE (--ref REF\|--file PATH\|--stdin) [--title]`, `diff-close` | read-only diff tab |
| `diagram NAME [FILE\|-] [--format mermaid\|dot\|easy\|text] [--link TEXT=FILE:L1[-L2]\|FILE:/text/]... [--ascii] [--header N] [--split SIDE] [--no-show]` | render a diagram above the code (see [Diagrams](#diagrams)) |
| `clear [--keep-buffers]` | remove everything nvtour created |

**Ranges:** `FILE:L1`, `FILE:L1-L2`, `FILE:L1,L2` and `FILE:L:COL` (the column is ignored, so compiler and
`rg --column` output works as is). By text: `FILE:/TEXT/`, `FILE:/TEXT/+N`, `FILE:/START/../END/`,
`FILE:/TEXT/@N`, `FILE:/TEXT/~L` (see [Ranges by text](#ranges-by-text)).

**Global flags:** `--json`, `--socket PATH`, `--workspace DIR`, `--timeout SECONDS`. They are also accepted
after the subcommand.

---

## ⌨️ Keys

Default keys are set only if they are free. If a key is already mapped, a warning is shown once and the key
is skipped. The tour keys are set when a tour starts and removed by `clear`. The mark keys (`<leader>wm`,
`<leader>wM`) are set when nvtour loads in nvim and stay.

| key | action |
|---|---|
| `]w` / `[w` | next / previous step |
| `]W` / `[W` | last / first step |
| `]c` / `[c` | first step of the next chapter / of this chapter (or the one before) |
| `<leader>wp` | toggle panel |
| `<leader>wk` | peek at the step under the cursor in a float (see [Peek at a step](#follow-and-peek)) |
| `<leader>wv` | switch between the inline view and the [side view](#side-view) |
| `<leader>ws` | hide / show the step card of the side view (turns the side view on) |
| `<leader>wr` | next range style of the side view (turns the side view on) |
| `<leader>wd` | next view of the current [diff step](#changes-as-a-step---diff) or [suggestion](#suggested-fix): `inline`, `split`, `flip` |
| `<leader>wf` | flip the tour window of the current [diff step](#changes-as-a-step---diff) to its old code, or of a [suggestion](#suggested-fix) to the proposed file, and back |
| `<leader>wa` | turn the [animation](#animation) of jumps on or off |
| `]r` / `[r` | focus the next / previous [part](#parts) of the current step (after the last one: no focus) |
| `<leader>wm` / `<leader>wM` | mark the cursor line or the selection for the agent / the same, then ask for a comment (see [Marks](#marks)); normal and visual mode; always installed, also without a tour |
| `<leader>wq` | ask pi about the cursor line or the selection: write the question in the box below the answers, `<C-s>` sends it, `q` closes the box and keeps the text; the answer shows on the right (see [Questions to pi](#questions-to-pi)); normal and visual mode |
| `<leader>wQ` | show or hide the answers of pi (the panel comes back if it was open) |
| `<leader>wi` | copy `Use nvtour nvim otter.` (the [nvtour ID](#which-nvim-the-nvtour-id) of this nvim), to tell the agent which nvim to use; installed by any probe of the agent, or by the `init.lua` line |
| `<leader>wc` | clear everything |

**In the panel:** `<CR>` or a click jumps to the step under the cursor (on a chapter line, a file name or a link
line: the step after it), `K` peeks at that step, `<Tab>` shows the answers of pi, `q` closes the panel.

**In the answers:** `<CR>` or a click opens the `file:line` under the cursor, `<Tab>` shows the panel, `q`
closes the answers.

**In the step card:** `<CR>` or a click on the Next or Previous block goes to that step, and on a link of the
note to its [part](#parts) (the cursor goes into the code). The cursor on a link focuses its part. `q` hides
the card.

A click works with the mouse on (`'mouse'` has `n`, the default). nvtour maps `<LeftRelease>` in the panel and
the card, so a drag still selects text.

**In a diagram:** `<CR>` on an underlined link text opens its code; elsewhere it moves down as usual.

**Commands:** `:NvtourNext`, `:NvtourPrev`, `:NvtourFirst`, `:NvtourLast`, `:NvtourNextChapter`,
`:NvtourPrevChapter`, `:NvtourGoto N`, `:NvtourPanel`, `:NvtourClear`, `:NvtourPeek [N]` (see
[Peek at a step](#follow-and-peek)), `:NvtourFollow` (turn [follow mode](#follow-and-peek) on or off),
`:NvtourView [inline|side|toggle]`, `:NvtourCard`, `:NvtourRangeStyle [STYLE]` (see [Side view](#side-view)),
`:NvtourDiffView [inline|split|flip|auto]`, `:NvtourFlip` (see [Changes as a step](#changes-as-a-step---diff)),
`:NvtourAnimate [on|off|toggle]` (see [Animation](#animation)), `:NvtourMarksClear` (remove all [marks](#marks)),
`:NvtourAsk [QUESTION]`, `:NvtourAnswers [show|hide|toggle|clear]` (see [Questions to pi](#questions-to-pi)).

**Quickfix:** the list `nvtour: <title>` works too (`:cnext`, `:cprev`), but it only moves the cursor. It does
not change the current step of the tour.

---

## ⚙️ Configuration

Set these in `init.lua` before the first step:

```lua
vim.g.nvtour_keys = { next = "]w", prev = "[w", first = "[W", last = "]W", panel = "<leader>wp", clear = "<leader>wc",
                      next_chapter = "]c", prev_chapter = "[c", peek = "<leader>wk",
                      view = "<leader>wv", card = "<leader>ws", range_style = "<leader>wr", diff_view = "<leader>wd",
                      flip = "<leader>wf", animate = "<leader>wa", mark = "<leader>wm", mark_note = "<leader>wM" }
vim.g.nvtour_auto_panel = false               -- do not open the panel on the first step
vim.g.nvtour_steal_focus = "unless_terminal"  -- "always" | "never"; default keeps the focus in a terminal window
vim.g.nvtour_winbar = false                   -- do not show the tour position in the winbar of the tour window
vim.g.nvtour_flash = 0                        -- ms the range flashes after a jump (default 300; 0 = off)
vim.g.nvtour_animate = false                  -- no animation of jumps (default: on when nvim has a UI)
vim.g.nvtour_scroll_ms = 500                  -- ms of the scroll in the same file (default 500; 0 = off)
vim.g.nvtour_fade_ms = 500                    -- ms of the fade to another file (default 500; 0 = off)
vim.g.nvtour_title_ms = 1500                  -- ms a new chapter is lit in the card / on the title card (default 1500; 0 = off)
vim.g.nvtour_file_ms = 1500                   -- ms a new file or version is lit / on the title card (default 1500; 0 = off)
vim.g.nvtour_follow_cursor = true             -- the step under the cursor becomes the current step (default false)
vim.g.nvtour_note_style = "band"              -- a background band instead of the frame (default "frame")
vim.g.nvtour_note_width = 160                 -- wrap notes at most this many cells wide (default: the window width)
vim.g.nvtour_view = "inline"                  -- notes in the code instead of the step card on the left (default "side")
vim.g.nvtour_range_style = "rules+spotlight"  -- how the side view marks the range (default "rules")
vim.g.nvtour_diff_view = "inline"             -- the view of diff steps and suggestions: "inline" | "split" | "flip" (default "auto": chosen from the change)
vim.g.nvtour_diff_bg = false                  -- no tint on the changed lines of a diff step or a suggestion (default true; signs and changed words stay)
vim.g.nvtour_sheet_cmd = "sheet"              -- the command for steps with --sheet (default "sheet")
vim.g.nvtour_palette = false                  -- the colours of the colorscheme, not the soft palette of nvtour (see Highlight groups)
```

- **Winbar:** set only in a window that has no winbar of its own (from you or a plugin). `clear` removes it.
  When the window is narrow, the "next" part is shortened or left out, and the chapter name goes first.
- **Windows:** files are shown in a normal file window, never in a terminal, quickfix, help or other special
  window. When you type in a terminal window (for example a Claude Code split), the tour moves the file window
  but the terminal keeps the focus.

<details>
<summary><b>🎨 Highlight groups</b></summary>

<br>

Each role takes its accent colour from the colorscheme (see [Roles](#roles)). The range has no background,
so syntax highlighting stays intact. Only the changed lines of a diff step or a suggestion get a light tint.

With **gruvbox** (dark), nvtour uses its own softer palette instead: the gruvbox-material "mix" colours, the
same as the deck reader (gruvbox defines no `Diagnostic*` groups, so the accents would be the pastel
defaults of nvim). The card, the panel and the answers remap their markdown groups (`Normal`, the headings,
lists, quotes, links) with `winhighlight` to `NvtourPane*` groups: the palette colours with gruvbox, else
links to the groups of the colorscheme. `vim.g.nvtour_palette = false` turns the palette off.

In the names below, `{...}` is one of `Fault`, `Flow`, `Fix`, `Context`, `Info`.

| group | used for |
|---|---|
| `NvtourNumber{...}` | line numbers of the range |
| `NvtourSign{...}` | the bar, the step number in the end-of-line marker, the panel and the winbar |
| `NvtourLabel{...}` | end-of-line label |
| `NvtourMark{...}` | the `--expect` texts |
| `NvtourPartLink`, `NvtourPartText` | the linked words of a note, the expression of a [part](#parts) (dotted) |
| `NvtourPartRef`, `NvtourPartRefOn`, `NvtourPartFocus` | the `(a)` tags, the letter of the focused part, the words linked to it |
| `NvtourDiffAdd`, `NvtourDiffDelete` | the tint of the new lines and of the old lines of a [diff step](#changes-as-a-step---diff) (from `Added` and `Removed`) |
| `NvtourDiffAddText`, `NvtourDiffDeleteText` | the changed words in them |
| `NvtourDiffSignAdd`, `NvtourDiffSignDelete`, `NvtourDiffSignChange` | the `+`, `-` and `~` signs |
| `NvtourDiffOldNr` | the numbers of the old lines |
| `NvtourDiffFiller` | the `╱` filler lines of the `split` view |
| `NvtourStrike`, `NvtourSuggest` | the lines that a suggestion replaces, when `nvtour_diff_bg` is off (strikethrough); code without a syntax group |
| `NvtourNote`, `NvtourNoteCode`, `NvtourNoteBold` | the note of the current step |
| `NvtourNoteCollapsed` | one-line note of the other steps |
| `NvtourNoteBorder` | note border |
| `NvtourVia`, `NvtourViaLoc`, `NvtourVersion` | link text, link location, version (`@ref`, `working tree`) |
| `NvtourFrame{...}` | the frame around the note, the `╶─` lead of the "next" line, the rules of the side view |
| `NvtourNoteBg` | the band behind all nvtour lines (`nvtour_note_style = "band"`) |
| `NvtourDim`, `NvtourFlash` | `focus --dim` and the `spotlight` range style, the flash after a jump |
| `NvtourDiagramLine`, `NvtourDiagramLink` | the box and arrow characters of a diagram, the underlined link texts |
| `NvtourPanelCurrent`, `NvtourPanelFile`, `NvtourPanelProgress` | panel |
| `NvtourCardTitle` | the label in the step card of the side view |
| `NvtourPanelChapter` | the `## Name` line of a chapter in the panel, and the name in the winbar (links to `Title`) |
| `NvtourLost` | `✗ lost` of a step whose lines were deleted (links to `DiagnosticError`) |
| `NvtourUserMark` | the `◆` sign of a mark of the user (links to `DiagnosticHint`) |

The groups are defined with `default = true`, so a plain `vim.api.nvim_set_hl(0, "NvtourSignFault", {...})`
in `init.lua` wins on first load. To survive colorscheme changes and runtime upgrades, set overrides in an
autocmd:

```lua
vim.api.nvim_create_autocmd("User", {
  pattern = "NvtourHighlights",
  callback = function() vim.api.nvim_set_hl(0, "NvtourSignFault", { fg = "#ff5555", bold = true }) end,
})
```

</details>

---

## 🚪 Exit codes

| code | meaning |
|:---:|---|
| `0` | ok |
| `2` | usage error (also a bad tour file, an unknown key in it, a range with `focus --steps`, or a bad combination of `--diff` with `--diagram` or `--suggest`, or `--diff-view` without `--diff` or `--suggest`) |
| `3` | no unique matching nvim, or no nvim with that ID (table of live instances with their IDs on stderr) |
| `4` | no live nvim at all, or the `--socket` path does not exist |
| `5` | RPC failure or timeout; `waiting for input` means nvim is at a prompt and nothing ran |
| `6` | bad file, range, text range or `--expect` (also a step at the same commit as its `--diff`, `goto` on a lost step, or a failed entry of `apply`: `step[4]: ...`); `marks --wait`: `no marks after S s` |

With `--json`, errors are printed on stdout too: `{"ok": false, "code": N, "error": "..."}`. Warnings (for
example a key that is already mapped) are in the `warnings` list, or on stderr as `warning: ...`.

---

## 🔌 How nvtour finds your Neovim

**Socket precedence:**

```
--socket PATH  →  $NVTOUR_SOCKET  →  $NVIM  →  pinned socket for the workspace (if alive)  →  discovery
```

**Discovery** scans `$XDG_RUNTIME_DIR/nvim.*.0`, `/tmp/nvim.$USER/*/nvim.*.0` and `/tmp/nvim.*.0` (probed in
parallel):

- sockets whose pid is gone or belongs to another program are `stale`;
- sockets that fail a 2 s probe are `unresponsive`;
- an nvim at a prompt is `blocked`.

The workspace `W` is `--workspace`, else the git toplevel of the cwd (in a submodule: of its outermost superproject), else the cwd. Each live instance gets a
score:

| condition | score |
|---|:---:|
| nvim cwd == `W` | 100 |
| `W` is an ancestor of nvim cwd | 80 |
| nvim cwd is an ancestor of `W` | 60 |
| otherwise, a listed buffer is under `W` | 40 |
| none | 0 |

The unique highest score > 0 wins. If only one nvim runs, it is used even with score 0 (with a note on
stderr). Ties, or several instances that all score 0, give exit 3.

The choice is pinned in `$XDG_RUNTIME_DIR/nvtour/<sha256(W)[:16]>` (fallback `~/.cache/nvtour/`).
`nvtour attach [ID|PID|SOCKET]` pins explicitly; `nvtour attach --clear` removes the pin.

### Which nvim: the nvtour ID

Each nvim gets a short word (`otter`, `heron`, ...) that no other live nvim of yours has. When the agent
cannot tell which nvim you use (exit 3), or before it asks, press `<leader>wi` in that nvim: it copies
`Use nvtour nvim otter.` to the clipboard. Paste it to the agent; it runs `nvtour attach otter` and uses that
nvim from then on (the pin of its workspace).

- Each probe of the agent (`instances`, `attach`, any discovery) gives every live nvim an ID and the key, so no
  plugin is needed. The ID is then there after the agent looked once.
- To have the ID and the key from the start, add this line to `init.lua`, after `mapleader`
  (`nvtour doctor` prints the path of your checkout):

  ```lua
  pcall(dofile, vim.fn.expand("~/projects/nvtour/nvtour/lua/nvtour_id.lua"))
  ```

- `nvtour instances` lists the ID first; `status` shows it in its last line; `:echo g:nvtour_id` shows it too.
- The key is `g:nvtour_keys.id` (`""`: no key). A word is claimed with an exclusive create of
  `$XDG_RUNTIME_DIR/nvtour/ids/<word>` (it holds the pid); the file is removed when nvim exits, and a file of a
  dead nvim is taken over.

<details>
<summary><b>🐳 Using a host nvim from a container</b></summary>

<br>

A pin stores the socket and, when it is visible in `/proc`, the pid. A socket with a custom name
(`nvim --listen PATH`), or one that belongs to an nvim in another pid namespace, is checked by existence only.
So an agent in a container can use a host nvim whose socket is mounted into the container:

```sh
nvtour attach /mounted/nvim.sock   # or set $NVTOUR_SOCKET
```

> [!WARNING]
> Access to the socket gives full control of that nvim.

</details>

---

## 🧩 Design notes

The full design is in [`DESIGN.md`](DESIGN.md).

<details>
<summary><b>Choices where the design was open</b></summary>

<br>

**Discovery and environment**

- `NVTOUR_RUNTIME_ONLY=1` skips the `/tmp` scan patterns (used by the tests so they cannot see real instances).
- A `$NVIM` or `$NVTOUR_SOCKET` value that points to a missing file is ignored (stale env), not an error.
  `--socket` to a missing path is exit 4.
- Global flags (`--json`, `--socket`, ...) are also accepted after the subcommand.
- Before each command the CLI calls `nvim_get_mode()`. When nvim waits for input (a prompt), the command is
  refused with exit 5 instead of being queued until the user answers.

**Drawing**

- The range never gets a background colour (no line tint): a background over many lines is heavy, and
  colorschemes that define `Diff*` with `reverse` paint it in one solid colour. The bar and the line numbers
  show the range. The step number is not in the sign column: `10` would run into the line number (`10348`).
- The one exception to "no background" is a diff step: its changed lines get a light tint of the `Added` and
  `Removed` colours. The tint is `hl_group` with `hl_eol`, not `line_hl_group`, which would hide the marks of
  the changed words.
- Only the current step is drawn in full. With many steps in one file, every note at full size is noise.
- The winbar and the flash use window-local state that nvtour removes: the winbar is set with `:setlocal`
  and restored by `clear`; a remembered tour winbar that comes back with a buffer is removed on `BufWinEnter`.
- The panel opens automatically only on the first step of a tour, before the first note is drawn. `start`
  keeps an open panel but clears its text.

**Buffers, windows and folds**

- The Lua runtime sets `vim.o.hidden = true` (the only global option changed). It is what lets nvtour show
  another file in a window whose buffer has unsaved changes.
- A modified buffer that cannot be hidden (`'bufhidden'` is `unload`, `delete` or `wipe`, or `'hidden'` is
  off) is never replaced in its window: nvtour opens a split instead and warns, so `'autowrite'` cannot write it.
- A file that has a swap file (open in another nvim) is shown anyway, with a warning.
- `focus` before the first step shows the file; during a tour it does not move the view, and the folds are
  applied when the file is shown. Fold mode runs `zE` in the window (existing manual folds there are lost) and
  on `unfocus`; fold options are set with `:setlocal` and restored per window, and only on the focused buffer.
- `clear` unlists the buffers nvtour added to the buffer list (not shown and not modified); `--keep-buffers`
  keeps them listed. Buffers are never unloaded or wiped.

**Edits by the user**

- Each step on a file has an anchor extmark (namespace `nvtour_anchor`). `nvim_buf_attach` watches the buffer;
  150 ms after the last edit only that buffer is drawn again. Deleting all lines of a range makes the step
  lost (undo restores it). A reload (`:e!`) anchors again from the last lines and checks `--expect`.

**Quickfix**

- Quickfix item text is `[role] label`; a lost step ends with `(lost)`. `clear` empties the nvtour quickfix list (retitled `nvtour (cleared)`)
  because a single list cannot be deleted without dropping the user's others; if it is the current list, the
  previous list becomes current again. The next tour reuses the list while it is still the current one.

**Output and errors**

- A single-line step prints as `file:L`, a range as `file:L1-L2`. `focus` prints the context-expanded merged ranges.
- Lua errors carry an exit code (`code` in the JSON result) so range errors found in nvim map to exit 6.
- `where` reports the user's file window: when the current window is a terminal, the panel or another special
  window, it uses the previous window. It uses the live visual selection when in visual mode (`live`), else
  the `'<`/`'>` marks (`previous`); characterwise and blockwise selections give the exact text.
- Marks (`<leader>wm`) are in the Lua state only, with an anchor extmark and a `◆` sign on the first line of the
  range. They survive `start` and `clear` because they belong to the user, not to the tour. The CLI polls
  `marks_count` for `--wait`, so a prompt in nvim is found at each check, and `--clear` clears in the same
  call that returns the marks.
- The runtime version is a hash of the Lua source, so any change to it is loaded into nvim on the next command.

</details>

---

## 🛠️ Development

```sh
pip install --user --break-system-packages -e '.[test]'
pytest -n auto
node --test pi/*.test.ts   # the pi bridge (Node 24 strips the types)
```

Regenerate the images in `docs/`:

```sh
python3 scripts/render_demo.py    # docs/tour.gif, docs/screenshot.png
python3 scripts/render_roles.py   # docs/roles-dark.png, docs/roles-light.png
python3 scripts/render_trailer.py # docs/nvtour.mp4, docs/trailer-poster.png (needs imageio-ffmpeg)
```

They render a private headless nvim with Pillow and run the real CLI against it; no display is needed.
