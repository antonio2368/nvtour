-- The nvtour ID of this nvim: a short word (`otter`) that is unique among the live nvims of this user.
-- You give it to the agent ("Use nvtour nvim otter."), and the agent runs `nvtour attach otter`.
--
-- This chunk runs from three places, and it is safe to run it many times:
--   1. each discovery probe of the nvtour CLI (so every nvim that the agent can see has an ID);
--   2. the nvtour runtime, when it loads;
--   3. optionally init.lua, so that the ID exists before an agent connects (put it after mapleader):
--        pcall(dofile, vim.fn.expand("~/projects/nvtour/nvtour/lua/nvtour_id.lua"))
--      (`nvtour doctor` prints the path of your checkout).
--
-- It claims a word with an exclusive create of `<runtime>/nvtour/ids/<word>` (the file holds the pid),
-- keeps it in `g:nvtour_id`, installs the key `<leader>wi` (`g:nvtour_keys.id`; "" for no key) that
-- copies "Use nvtour nvim <id>." to the clipboard, and removes the file when nvim exits. A file whose
-- pid is not a live nvim is stale and is taken over. Returns the ID.

local uv = vim.uv or vim.loop

local WORDS = vim.split([[
acorn adder alder anchor ant apple arrow aspen aster badger bat bay beaver bee beetle birch bison bloom boar bobcat
brook bumble buzzard cactus camel canary canyon cedar cheetah cherry clam clover cobra comet condor coral cougar crab
crane cricket crow cypress daisy deer delta dingo dolphin dove dragon drake dune eagle egret elk elm ember falcon fern
ferret finch fir flint fox frog gannet gazelle gecko ginkgo goose grouse gull hare harrier hawk hazel hemlock heron
hickory hornet ibis iris jackal jaguar jay juniper kestrel kite koala lark laurel lemur lichen lily linden lion lotus
lynx magpie mallard mamba mantis maple marmot marten meadow merlin mink mole moose moss moth newt nutmeg oak ocelot
olive orca osprey otter owl panda panther parrot peach pebble pelican pepper petrel pike pine plover plum poppy puffin
quail quartz rabbit raven reed robin rook rowan sable sage salmon sparrow spruce squid stork swan swift tapir teal tern
thistle thrush tiger toad trout tulip turtle viper vole walnut walrus wasp willow wolf wren yak yarrow zebra]], "%s+",
  { trimempty = true })

local DEFAULT_KEY = "<leader>wi"
local DESC = "nvtour id: copy 'Use nvtour nvim <id>.'"

--- The directory of the claims: next to the pins of the CLI (discover.pin_path).
local function ids_dir()
  local xdg = os.getenv("XDG_RUNTIME_DIR")
  local base = (xdg and xdg ~= "") and (xdg .. "/nvtour") or (vim.fn.expand("~") .. "/.cache/nvtour")
  local dir = base .. "/ids"
  if vim.fn.isdirectory(dir) == 0 then
    vim.fn.mkdir(dir, "p", tonumber("700", 8))
  end
  return dir
end

local function read_pid(path)
  local f = io.open(path, "r")
  if not f then
    return nil
  end
  local s = f:read("*a")
  f:close()
  return tonumber((s or ""):match("%d+"))
end

--- True if `pid` is a live nvim (a reused pid of another program is not).
local function is_nvim(pid)
  if not pid or pid <= 0 then
    return false
  end
  local r, _, name = uv.kill(pid, 0)
  if r ~= 0 and name ~= "EPERM" then
    return false
  end
  local f = io.open("/proc/" .. pid .. "/comm", "r")
  if not f then
    return true -- no /proc (or not readable): a live pid is enough
  end
  local comm = f:read("*l") or ""
  f:close()
  return comm:sub(1, 4) == "nvim"
end

local function create(path, pid)
  local fd = uv.fs_open(path, "wx", tonumber("600", 8))
  if not fd then
    return false
  end
  uv.fs_write(fd, tostring(pid) .. "\n", -1)
  uv.fs_close(fd)
  return true
end

--- Claim `word` for `pid`: true when the claim is ours (new, already ours, or taken over from a dead nvim).
local function claim(dir, word, pid)
  local path = dir .. "/" .. word
  if create(path, pid) then
    return true
  end
  local owner = read_pid(path)
  if owner == pid then
    return true
  end
  if owner and is_nvim(owner) then
    return false
  end
  if owner == nil then
    -- No pid yet: another nvim may be writing it at this moment. Take it over only when it is old.
    local st = uv.fs_stat(path)
    if st and os.time() - st.mtime.sec < 5 then
      return false
    end
  end
  os.remove(path)
  return create(path, pid)
end

local function ensure()
  local pid = vim.fn.getpid()
  local dir = ids_dir()
  local cur = vim.g.nvtour_id
  if type(cur) == "string" and cur ~= "" and claim(dir, cur, pid) then
    return cur
  end
  local n = #WORDS
  local start = math.floor((uv.hrtime() / 1000 + pid * 7919) % n)
  for round = 1, 100 do
    local suffix = round == 1 and "" or tostring(round)
    for i = 0, n - 1 do
      local word = WORDS[(start + i) % n + 1] .. suffix
      if claim(dir, word, pid) then
        vim.g.nvtour_id = word
        return word
      end
    end
  end
  return ""
end

local function copy()
  local id = ensure()
  if id == "" then
    vim.notify("nvtour: no ID (cannot write " .. ids_dir() .. ")", vim.log.levels.WARN)
    return
  end
  local text = "Use nvtour nvim " .. id .. "."
  vim.fn.setreg('"', text)
  if vim.fn.has("clipboard") == 1 and pcall(vim.fn.setreg, "+", text) then
    vim.notify("nvtour: copied: " .. text)
  else
    vim.notify("nvtour: " .. text .. " (no clipboard: it is in the unnamed register)")
  end
end

local function install_key()
  local cfg = type(vim.g.nvtour_keys) == "table" and vim.g.nvtour_keys or {}
  local lhs = cfg.id
  if lhs == nil then
    lhs = DEFAULT_KEY
  end
  if type(lhs) ~= "string" or lhs == "" then
    return
  end
  local cur = vim.fn.maparg(lhs, "n", false, true)
  if type(cur) == "table" and cur.desc == DESC then
    return -- ours already (from init.lua, a probe or the runtime)
  end
  if vim.fn.maparg(lhs, "n") ~= "" then
    if not vim.g.nvtour_id_key_warned then
      vim.g.nvtour_id_key_warned = true
      vim.notify("nvtour: key " .. lhs .. " is already mapped; skipping 'id'", vim.log.levels.WARN)
    end
    return
  end
  vim.keymap.set("n", lhs, copy, { desc = DESC, silent = true })
end

local function release()
  local id = vim.g.nvtour_id
  if type(id) == "string" and id ~= "" then
    local path = ids_dir() .. "/" .. id
    if read_pid(path) == vim.fn.getpid() then
      os.remove(path)
    end
  end
end

local id = ensure()
install_key()
vim.api.nvim_create_autocmd("VimLeavePre", {
  group = vim.api.nvim_create_augroup("nvtour_id", { clear = true }),
  callback = release,
})
return id
