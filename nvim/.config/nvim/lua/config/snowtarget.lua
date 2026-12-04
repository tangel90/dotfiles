-- The Snowflake target: which environment {{ENV}} expands to and which
-- connections.toml entry runs it, always as one pair in vim.g.snow_target.
--
-- Seeded once at startup the old way (what nvim inherited from direnv, else
-- the nearest .envrc above cwd), afterwards the only source: :SnowUse and the
-- cycle key change it without leaving the folder or restarting nvim.
--
-- Named targets, each with the folder whose .envrc holds its credentials:
--   dev      DEV + connection dev     ~/data/snowflake/dev
--   staging  TST + connection tst     ~/data/snowflake/staging   (alias tst)
--   admin    DEV + connection admin   ~/data/snowflake/admin     (:SnowUse only)
-- prd is refused.
--
-- Each target gets its own FIFO session, /tmp/snow_session_<target>.fifo, read
-- by a `snow sql -i` in a tab named snow-<target>, started on the first send.
-- Switching targets never stops a reader, and a send only reaches the reader
-- of the target it was sent for.
local M = {}

M.targets = {
  dev = { env = 'DEV', connection = 'dev', dir = '~/data/snowflake/dev' },
  staging = { env = 'TST', connection = 'tst', dir = '~/data/snowflake/staging' },
  admin = { env = 'DEV', connection = 'admin', dir = '~/data/snowflake/admin' },
}
local ALIAS = { tst = 'staging' }
local CYCLE = { 'dev', 'staging' } -- admin only through :SnowUse admin

-- --- seeding (the old resolution, run once) -----------------------------------

local function envrc_var(name)
  local found = vim.fs.find('.envrc', { upward = true, path = vim.fn.getcwd(), type = 'file' })[1]
  if not found then
    return nil
  end
  local pat = '^%s*export%s+' .. name .. '=([%w_]+)'
  for line in io.lines(found) do
    local v = line:match(pat)
    if v then
      return v
    end
  end
  return nil
end

-- SNOWFLAKE_ENV is the real name; plain ENV is the fallback older .envrc files
-- and scripts outside this repo still use.
local function first_set(names, from)
  for _, name in ipairs(names) do
    local v = from(name)
    if v and v ~= '' then
      return v
    end
  end
end

local function seed()
  local env = first_set({ 'SNOWFLAKE_ENV', 'ENV' }, function(n)
    return vim.env[n]
  end) or first_set({ 'SNOWFLAKE_ENV', 'ENV' }, envrc_var)
  local conn = vim.env.SNOWFLAKE_DEFAULT_CONNECTION_NAME
  if not conn or conn == '' then
    conn = envrc_var 'SNOWFLAKE_DEFAULT_CONNECTION_NAME'
  end
  if not env and not conn then
    return M.set_named 'dev'
  end
  env = (env or conn):upper()
  -- connections.toml spells its entries lower case, and its lookup is exact
  conn = (conn or env):lower()
  vim.g.snow_target = { env = env, connection = conn }
end

-- --- the target ---------------------------------------------------------------

function M.get()
  if not vim.g.snow_target then
    seed()
  end
  return vim.g.snow_target
end

-- The target's name, or nil for a pair no named target has (after :SnowEnv or
-- :SnowConn split it).
function M.name(t)
  t = t or M.get()
  for name, spec in pairs(M.targets) do
    if spec.env == t.env and spec.connection == t.connection then
      return name
    end
  end
end

-- Used for the FIFO and the tab: the name, else env-connection.
function M.key(t)
  t = t or M.get()
  return M.name(t) or (t.env:lower() .. '-' .. t.connection)
end

-- The folder whose .envrc carries the target's credentials, if it exists.
function M.dir(t)
  local spec = M.targets[M.name(t) or '']
  local d = spec and vim.fn.expand(spec.dir)
  if d and vim.fn.isdirectory(d) == 1 then
    return d
  end
end

local function changed()
  vim.cmd 'redrawstatus!'
end

function M.set_named(name)
  local spec = M.targets[name]
  vim.g.snow_target = { env = spec.env, connection = spec.connection }
end

function M.use(name)
  name = (name or ''):lower()
  name = ALIAS[name] or name
  if name == 'prd' or name == 'prod' then
    vim.notify('snow: prd is not a target here', vim.log.levels.ERROR)
    return
  end
  if not M.targets[name] then
    vim.notify(('snow: no target %q (dev, staging, admin)'):format(name), vim.log.levels.ERROR)
    return
  end
  M.set_named(name)
  changed()
  local t = M.get()
  vim.notify(('snow target: %s (%s, connection %s)'):format(name, t.env, t.connection), vim.log.levels.INFO)
end

function M.cycle()
  local cur = M.name()
  local next_name = CYCLE[1]
  for i, n in ipairs(CYCLE) do
    if n == cur then
      next_name = CYCLE[i % #CYCLE + 1]
    end
  end
  M.use(next_name)
end

-- :SnowEnv / :SnowConn: change one half, and say that the pair is split.
function M.set_half(field, value)
  local t = vim.deepcopy(M.get())
  t[field] = field == 'env' and value:upper() or value:lower()
  vim.g.snow_target = t
  changed()
  local name = M.name(t)
  vim.notify(
    ('snow: %s set to %s, target is now %s with connection %s%s'):format(
      field,
      t[field],
      t.env,
      t.connection,
      name and (' (= ' .. name .. ')') or '; this splits the pair, :SnowUse dev|staging|admin sets both'
    ),
    name and vim.log.levels.INFO or vim.log.levels.WARN
  )
end

-- --- checks -------------------------------------------------------------------

-- A query that names an environment itself (DEV_RV..., TST_RV...) instead of
-- {{ENV}}_ must match the target, or it would run against the other one with
-- this connection. Line comments are ignored. Returns nil, or the message.
function M.mismatch(sql)
  local env = M.get().env
  local text = sql:gsub('%-%-[^\n]*', ''):upper()
  for prefix in text:gmatch '%f[%w_]([A-Z]+)_' do
    if (prefix == 'DEV' or prefix == 'TST' or prefix == 'PRD') and prefix ~= env then
      return ('snow: the query names %s_ but the target is %s (%s); not run. Use {{ENV}}_ or :SnowUse'):format(prefix, env, M.key())
    end
  end
end

-- --- sessions -----------------------------------------------------------------

function M.fifo(t)
  return ('/tmp/snow_session_%s.fifo'):format(M.key(t))
end

-- A reader has the FIFO open when a non-blocking open for writing succeeds;
-- without one it fails with ENXIO.
local O_WRONLY_NONBLOCK = 1 + 2048
function M.reader_alive(fifo)
  local fd = vim.uv.fs_open(fifo, O_WRONLY_NONBLOCK, 0)
  if fd then
    vim.uv.fs_close(fd)
    return true
  end
  return false
end

-- Make sure the target's FIFO exists and has a reader: start one in a tab
-- named snow-<target> (mux-open: herdr or tmux), under the target folder's
-- direnv for its credentials, with the connection set explicitly.
function M.ensure_reader(t, quiet)
  t = t or M.get()
  local fifo = M.fifo(t)
  if vim.fn.getftype(fifo) ~= 'fifo' then
    vim.fn.system { 'mkfifo', fifo }
    if vim.v.shell_error ~= 0 then
      vim.notify('snow: mkfifo ' .. fifo .. ' failed', vim.log.levels.ERROR)
      return nil
    end
  end
  if M.reader_alive(fifo) then
    if not quiet then
      vim.notify('snow: session ' .. M.key(t) .. ' already running', vim.log.levels.INFO)
    end
    return fifo
  end
  local dir = M.dir(t) or vim.fn.getcwd()
  local cmd = { 'mux-open', '--label', 'snow-' .. M.key(t), '--no-focus', '--cwd', dir, '--' }
  if vim.fn.filereadable(dir .. '/.envrc') == 1 then
    vim.list_extend(cmd, { 'direnv', 'exec', dir })
  end
  -- tail -f keeps the write end open, so the reader doesn't stop after a send
  vim.list_extend(cmd, {
    'env',
    'SNOWFLAKE_DEFAULT_CONNECTION_NAME=' .. t.connection,
    'SNOWFLAKE_ENV=' .. t.env,
    'sh',
    '-c',
    'tail -f ' .. vim.fn.shellescape(fifo) .. ' | snow sql -i',
  })
  vim.system(cmd, { text = true }, function(res)
    vim.schedule(function()
      if res.code ~= 0 then
        vim.notify('snow: failed to start session ' .. M.key(t) .. ': ' .. (res.stderr or ''), vim.log.levels.ERROR)
      else
        vim.notify(('snow: session %s started (%s, connection %s)'):format(M.key(t), t.env, t.connection), vim.log.levels.INFO)
      end
    end)
  end)
  return fifo
end

-- --- status line --------------------------------------------------------------

-- dev and staging show just their env (DEV, TST), admin shows ADMIN, and a
-- split pair env/connection.
function M.status()
  local t = M.get()
  local name = M.name(t)
  if name == 'admin' then
    return 'ADMIN'
  elseif name then
    return t.env
  end
  return t.env .. '/' .. t.connection
end

function M.status_color()
  local name = M.name()
  if name == 'staging' then
    return { fg = '#191724', bg = '#eb6f92', gui = 'bold' }
  elseif name == 'admin' then
    return { fg = '#191724', bg = '#f6a14a', gui = 'bold' }
  elseif name == 'dev' then
    return { fg = '#999cba', bg = '#282C34' }
  end
  return { fg = '#191724', bg = '#f6c177' } -- a split pair
end

return M
