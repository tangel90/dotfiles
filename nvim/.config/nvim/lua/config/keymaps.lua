local map = vim.keymap.set
local function run_in_term(cmd, opts)
    opts = opts or {}
    vim.cmd('tabnew | term ' .. cmd)
    vim.cmd 'startinsert'
    if opts.auto_close then
        local buf = vim.api.nvim_get_current_buf()
        vim.api.nvim_create_autocmd('TermClose', {
            buffer = buf,
            once = true,
            callback = function()
                local code = (vim.v.event and vim.v.event.status) or 0
                vim.schedule(function()
                    if code ~= 0 then
                        vim.notify('command exited ' .. code .. ' — leaving terminal open', vim.log.levels.WARN)
                        return
                    end
                    if vim.api.nvim_buf_is_valid(buf) then
                        vim.api.nvim_buf_delete(buf, { force = true })
                    end
                end)
            end,
        })
    end
end

--- markdown keymaps ---

map('n', '<leader>id', '<cmd>r!date +\\%b-\\%d<CR>', { desc = "Insert today's date" })

-- Snowflake / Postgres runners: scoped to .sql files under ~/data or ~/dev
local sql_runner_dirs = {
    vim.fn.expand '~' .. '/data/',
    vim.fn.expand '~' .. '/dev/',
}

local function in_sql_runner_dir(path)
    for _, dir in ipairs(sql_runner_dirs) do
        if path:sub(1, #dir) == dir then
            return true
        end
    end
    return false
end

-- Ask the DB to EXPLAIN the buffer's SQL before running (sqlrun --check).
-- Returns true if the query is structurally valid, or the user chooses to
-- proceed despite an error. Postgres only; snowflake runs unchecked.
local function explain_check_psql(sql)
    local res = vim.system({ 'sqlrun', '--engine', 'psql', '--check', '-' }, { stdin = sql, text = true, cwd = vim.fn.getcwd() }):wait()
    if res.code == 0 then
        return true
    end
    local msg = (res.stderr or ''):gsub('\n*$', '')
    local ans = vim.fn.confirm('Query rejected by DB:\n' .. msg .. '\n\nRun anyway?', '&Yes\n&No', 2)
    return ans == 1
end

local function explain_check_snow(path)
    local out = vim.fn.systemlist {
        vim.fn.expand '~/.local/bin/snow',
        'sql',
        '--format',
        'json',
        '-q',
        'EXPLAIN USING TEXT SELECT 1', -- warm check that snow is reachable
    }
    -- snow doesn't support EXPLAIN on arbitrary SQL files directly;
    -- fall through without blocking if we can't validate.
    return true
end

local function buf_sql(buf)
    return table.concat(vim.api.nvim_buf_get_lines(buf, 0, -1, false), '\n')
end

-- Linewise text of the active visual selection. Must be called while still in
-- visual mode ('v is only set on exit), so it reads the range first and then
-- leaves the mode itself. Linewise is enough for SQL.
local function visual_sql(buf)
    local s, e = vim.fn.line 'v', vim.fn.line '.'
    if s > e then
        s, e = e, s
    end
    vim.api.nvim_feedkeys(vim.keycode '<Esc>', 'nx', false)
    return table.concat(vim.api.nvim_buf_get_lines(buf, s - 1, e, false), '\n')
end

-- The single line under the cursor. For one-liner probes (SELECT count(*) …,
-- SHOW TABLES) where sending the whole buffer would run every other statement
-- in it too.
local function line_sql(buf)
    local lnum = vim.fn.line '.'
    return vim.api.nvim_buf_get_lines(buf, lnum - 1, lnum, false)[1] or ''
end

-- Descriptive basename for query-result scratch files: reuses nvim's
-- per-session random tempdir (still unique / auto-cleaned) but names the
-- file after the source .sql file + a timestamp, so it's meaningful if it
-- later gets saved (e.g. via VisiData's save prompt) instead of a bare
-- tempname() counter like "0.jsonl".
local function query_out_path(sql_path, ext)
    local dir = vim.fn.fnamemodify(vim.fn.tempname(), ':h')
    local stem = vim.fn.fnamemodify(sql_path, ':t:r')
    return string.format('%s/%s_%s.%s', dir, stem, os.date '%Y%m%dT%H%M%S', ext)
end

-- Snowflake target (env + connection, one pair) and per-target FIFO sessions
-- live in config/snowtarget.lua: :SnowUse dev|staging|admin, <leader>re cycles
-- dev and staging, the status line shows the target.
local snow = require 'config.snowtarget'

vim.api.nvim_create_user_command('SnowUse', function(o)
    if o.args == '' then
        vim.notify('snow target: ' .. snow.status(), vim.log.levels.INFO)
        return
    end
    snow.use(o.args)
end, {
    nargs = '?',
    complete = function()
        return { 'dev', 'staging', 'admin' }
    end,
    desc = 'set the snowflake target: env and connection together',
})

vim.api.nvim_create_user_command('SnowConn', function(o)
    if o.args == '' then
        vim.notify('snow connection: ' .. snow.get().connection, vim.log.levels.INFO)
        return
    end
    snow.set_half('connection', o.args)
end, {
    nargs = '?',
    complete = function()
        return { 'dev', 'tst', 'admin' }
    end,
    desc = 'override only the snowflake connection (splits the target; prefer :SnowUse)',
})

vim.api.nvim_create_user_command('SnowEnv', function(o)
    if o.args == '' then
        vim.notify('snow env: ' .. snow.get().env, vim.log.levels.INFO)
        return
    end
    snow.set_half('env', o.args)
end, {
    nargs = '?',
    complete = function()
        return { 'dev', 'tst' }
    end,
    desc = 'override only what {{ENV}} expands to (splits the target; prefer :SnowUse)',
})

map('n', '<leader>re', snow.cycle, { desc = 'snow target: cycle dev / staging' })

-- Queries under ~/data/snowflake/database_explorer are env-neutral: they write
-- {{ENV}}_RV.CORE.X. snow-parquet substitutes it for `-f` runs, but the FIFO
-- session receives raw buffer text, so it happens here too, from the target.
local function expand_env(sql)
    return (sql:gsub('{{ENV}}', snow.get().env))
end

-- Writing to a FIFO blocks until a reader shows up, so this must never run on
-- nvim's main loop: vim.system pipes the SQL in via stdin asynchronously. The
-- target's reader is started first when it has none.
local function snow_session_send(sql, label)
    local bad = snow.mismatch(sql)
    if bad then
        vim.notify(bad, vim.log.levels.ERROR)
        return false
    end
    local t = snow.get()
    local fifo = snow.ensure_reader(t, true)
    if not fifo then
        return false
    end
    sql = expand_env(sql)
    if not sql:match '\n$' then
        sql = sql .. '\n'
    end
    vim.system({ 'sh', '-c', 'cat > ' .. vim.fn.shellescape(fifo) }, { stdin = sql }, function(res)
        if res.code ~= 0 then
            vim.schedule(function()
                vim.notify('snow session write failed: ' .. (res.stderr or ('exit ' .. res.code)), vim.log.levels.ERROR)
            end)
        end
    end)
    vim.notify(('sent %s to snow-%s'):format(label, snow.key(t)), vim.log.levels.INFO)
    return true
end

local function snow_session_start()
    snow.ensure_reader()
end

-- Notify a failed job: the tail of stderr (snow-parquet raises full python
-- tracebacks, whose last lines carry the actual error).
local function notify_failure(label, res)
    local err = (res.stderr ~= '' and res.stderr) or res.stdout or ''
    local lines = vim.split(vim.trim(err), '\n')
    err = table.concat(vim.list_slice(lines, math.max(1, #lines - 14)), '\n')
    vim.notify(label .. ' failed:\n' .. (err ~= '' and err or ('exit ' .. res.code)), vim.log.levels.ERROR)
end

-- Run a query through sqlrun (scripts/.local/bin), which owns the whole
-- pipeline: direnv, {{ENV}}, snow-parquet / psql, the parquet conversion and,
-- with --open, visidata in a new multiplexer tab. nvim only builds the
-- arguments and reports. Runs async with the editor's cwd, where the .envrc
-- that picks the environment lives; on success on_done gets the result path.
local function sqlrun(args, label, on_done, cwd)
    vim.notify('running ' .. label .. ' …', vim.log.levels.INFO)
    vim.system(vim.list_extend({ 'sqlrun' }, args), { text = true, cwd = cwd or vim.fn.getcwd() }, function(res)
        vim.schedule(function()
            if res.code ~= 0 then
                notify_failure(label, res)
                return
            end
            if on_done then
                on_done(vim.trim(res.stdout))
            end
        end)
    end)
end

-- sqlrun's snowflake arguments from the target; it runs in the target's folder,
-- so its direnv pass loads that target's credentials (admin's key passphrase)
-- whichever folder nvim was started in. --env/--connection win over that .envrc.
local function snow_args(path, format)
    local t = snow.get()
    return { '--engine', 'snow', '--format', format, '--env', t.env, '--connection', t.connection, path }
end

-- A one-shot snow run of the buffer through sqlrun, refused when the buffer
-- hard-codes another environment than the target.
local function snow_run(buf, path, format, label, extra, on_done)
    local bad = snow.mismatch(buf_sql(buf))
    if bad then
        vim.notify(bad, vim.log.levels.ERROR)
        return
    end
    sqlrun(vim.list_extend(snow_args(path, format), extra or {}), label .. ' (' .. snow.key() .. ')', on_done, snow.dir())
end

local function open_in_buffer(label)
    return function(out)
        vim.cmd('edit ' .. vim.fn.fnameescape(out))
        vim.notify(label .. ' → opened in buffer', vim.log.levels.INFO)
    end
end

vim.api.nvim_create_autocmd('FileType', {
    pattern = 'sql',
    callback = function(args)
        local path = vim.api.nvim_buf_get_name(args.buf)
        if not in_sql_runner_dir(path) then
            return
        end
        local bufopt = { buffer = args.buf }

        -- snow-parquet underneath: arrow straight from the connector to
        -- parquet, so warehouse types (TIMESTAMP, NUMBER) reach visidata intact.
        vim.keymap.set('n', '<leader>rs', function()
            snow_run(args.buf, path, 'parquet', 'snow query', { '--open' })
        end, vim.tbl_extend('force', bufopt, { desc = 'snow → parquet → visidata (sqlrun)' }))

        -- Feed the long-lived session instead of a one-shot run.
        vim.keymap.set('n', '<leader>rq', function()
            snow_session_send(buf_sql(args.buf), 'buffer')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow session ← buffer' }))

        -- Run `sql` on the warm snow session and open the result in visidata.
        -- The session writes the CSV itself (out/format header) and touches
        -- <out>.done when finished, so nvim just waits on that marker.
        local function snow_session_to_visidata(sql, label)
            local out = query_out_path(path, 'csv')
            local done = out .. '.done'
            vim.fn.delete(done)
            if not snow_session_send(('-- out: %s\n-- format: csv\n%s'):format(out, sql), label .. ' → visidata') then
                return
            end
            -- Wait for the session to signal completion, then open the result.
            local wait = ('for i in $(seq 1 6000); do [ -f %s ] && break; sleep 0.1; done; grep -q "^ok$" %s && exec mux-open --label vd --cwd %s -- visidata %s'):format(
                vim.fn.shellescape(done),
                vim.fn.shellescape(done),
                vim.fn.shellescape(vim.fn.expand '~/data/snowflake'),
                vim.fn.shellescape(out)
            )
            vim.system({ 'sh', '-c', wait }, { text = true }, function(res)
                if res.code ~= 0 then
                    vim.schedule(function()
                        notify_failure('snow session', res)
                    end)
                end
            end)
        end

        vim.keymap.set('n', '<leader>rv', function()
            snow_session_to_visidata(line_sql(args.buf), 'line')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow session ← line -> visidata (warm)' }))

        vim.keymap.set('n', '<leader>rV', function()
            snow_session_to_visidata(buf_sql(args.buf), 'buffer')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow session ← buffer -> visidata (warm)' }))

        vim.keymap.set('x', '<leader>rv', function()
            snow_session_to_visidata(visual_sql(args.buf), 'selection')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow session ← selection -> visidata (warm)' }))

        vim.keymap.set('x', '<leader>rq', function()
            snow_session_send(visual_sql(args.buf), 'selection')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow session ← selection' }))

        vim.keymap.set('n', '<leader>rQ', snow_session_start, vim.tbl_extend('force', bufopt, { desc = 'start the snow session of the current target (tab snow-<target>)' }))

        vim.keymap.set('n', '<leader>rp', function()
            if explain_check_psql(buf_sql(args.buf)) then
                sqlrun({ '--engine', 'psql', '--open', path }, 'psql query')
            end
        end, vim.tbl_extend('force', bufopt, { desc = 'psql → EXPLAIN → parquet → visidata (sqlrun)' }))

        vim.keymap.set('n', '<leader>rj', function()
            if explain_check_psql(buf_sql(args.buf)) then
                sqlrun({ '--engine', 'psql', '--format', 'jsonl', '--open', path }, 'psql query (json)')
            end
        end, vim.tbl_extend('force', bufopt, { desc = 'psql → JSONL → visidata (sqlrun)' }))

        -- Same queries, but results land in a new vim buffer (CSV) instead of visidata.
        vim.keymap.set('n', '<leader>rS', function()
            snow_run(args.buf, path, 'csv', 'snow query', nil, open_in_buffer 'snow query')
        end, vim.tbl_extend('force', bufopt, { desc = 'snow → CSV → vim buffer' }))

        vim.keymap.set('n', '<leader>rP', function()
            if explain_check_psql(buf_sql(args.buf)) then
                sqlrun({ '--engine', 'psql', '--format', 'csv', path }, 'psql query', open_in_buffer 'psql query')
            end
        end, vim.tbl_extend('force', bufopt, { desc = 'psql → EXPLAIN → CSV → vim buffer' }))
    end,
})

--- custom keymaps ---

map('n', '<leader>T', function()
    require('config.timetracking').open_week()
end, { desc = 'Open time tracker' })

-- Code runner: write the buffer and run it in a tmux pane beside nvim. Replaces
-- the old `:!python3 %`, which blocked nvim and threw the output away on the
-- next keypress. See config/coderunner.lua for the interpreter table.
map('n', '<leader>xx', function()
    require('config.coderunner').run()
end, { desc = 'run this file in the tmux run window' })
map('n', '<leader>xv', function()
    require('config.coderunner').run { split = 'h' }
end, { desc = 'run this file in a side pane instead of the run window' })

-- Run the current buffer in tmux's "run" window, reusing the same resolution as
-- prefix+r: .tmux-run, then RUN_COMMAND from .envrc via direnv, then
-- just/make, then the interpreter for the file's extension. The buffer path is
-- substituted for `{}` in the command, or appended if there is no placeholder.
--
-- Beats `:!python3 %` for anything long-running: output stays in a real pane you
-- can scroll and keep, and nvim is not blocked while it runs.
map('n', '<leader>rr', function()
    if vim.bo.buftype ~= '' or vim.api.nvim_buf_get_name(0) == '' then
        vim.notify('no file in this buffer', vim.log.levels.WARN)
        return
    end
    if not vim.env.TMUX and not vim.env.HERDR_PANE_ID then
        vim.notify('neither in herdr nor tmux', vim.log.levels.ERROR)
        return
    end
    vim.cmd 'silent write'
    local file = vim.api.nvim_buf_get_name(0)
    vim.system({ 'mux-run', file }, { text = true }, function(res)
        if res.code ~= 0 then
            vim.schedule(function()
                vim.notify('mux-run failed: ' .. ((res.stderr ~= '' and res.stderr) or ('exit ' .. res.code)), vim.log.levels.ERROR)
            end)
        end
    end)
end, { desc = 'run current buffer in the run tab (herdr) or window (tmux)' })
map('n', '<leader>e', function()
    if vim.bo.filetype == 'netrw' then
        vim.cmd 'bd'
    else
        vim.cmd 'Ex'
    end
end, { desc = 'Toggle NetRW' })
map('n', '<leader>"', '<cmd>registers<cr>', { desc = 'List registers' })
map('n', '<leader>tw', '<cmd>set wrap!<cr>', { desc = 'Toggle word wrap' })
-- map({ 'n', 'v' }, 'p', ']p')

-- German umlaut shortcuts, buffer-local to ~/notes. They used to be global,
-- which mangled ordinary typing everywhere else: "queue" became "qü"+"ue",
-- "value" -> "valü", and `sz` hit variable names. Prose in ~/notes is where the
-- trade is worth it.
--
-- BufNewFile as well as BufReadPost, so a brand new note gets them too. The
-- pattern is an absolute path, and `*` in an autocmd pattern spans `/`, so
-- subdirectories of ~/notes are covered.
local umlauts = { ue = 'ü', oe = 'ö', ae = 'ä', sz = 'ß' }

vim.api.nvim_create_autocmd({ 'BufReadPost', 'BufNewFile' }, {
    group = vim.api.nvim_create_augroup('notes-umlauts', { clear = true }),
    pattern = vim.fn.expand '~/notes' .. '/*',
    desc = 'umlaut digraphs for notes',
    callback = function(args)
        for lhs, rhs in pairs(umlauts) do
            vim.keymap.set('i', lhs, rhs, { buffer = args.buf, desc = 'insert ' .. rhs })
        end
    end,
})

-- Vim motion keymaps
map({ 'n', 'i' }, '<C-k>', '<C-a>', { noremap = true })
map('i', 'kj', '<ESC>', { noremap = true })
map({ 'n', 'v' }, 'gl', 'L')
map({ 'n', 'v' }, 'L', '%')
map({ 'n', 'v' }, 'J', '<C-e>j')
map({ 'n', 'v' }, 'K', '<C-y>k')
map({ 'n', 'v' }, 'gh', 'H')
map({ 'n', 'v' }, 'H', 'J')
map('n', 'zk', 'zt')
map('n', 'zj', 'zb')
-- map({ 'n', 'v' }, '<C-e>', 'J')
map({ 'n', 'v' }, '<C-d>', '<C-d>zz')
map({ 'n', 'v' }, '<C-u>', '<C-u>zz')
map('n', '<Esc>', '<cmd>nohlsearch<CR>')
-- https://github.com/mhinz/vim-galore#saner-behavior-of-n-and-n
map('n', 'n', "'Nn'[v:searchforward].'zv'", { expr = true, desc = 'Next Search Result' })
map('x', 'n', "'Nn'[v:searchforward]", { expr = true, desc = 'Next Search Result' })
map('o', 'n', "'Nn'[v:searchforward]", { expr = true, desc = 'Next Search Result' })
map('n', 'N', "'nN'[v:searchforward].'zv'", { expr = true, desc = 'Prev Search Result' })
map('x', 'N', "'nN'[v:searchforward]", { expr = true, desc = 'Prev Search Result' })
map('o', 'N', "'nN'[v:searchforward]", { expr = true, desc = 'Prev Search Result' })
-- better up/down
map({ 'n', 'x' }, 'j', "v:count == 0 ? 'gj' : 'j'", { desc = 'Down', expr = true, silent = true })
map({ 'n', 'x' }, 'k', "v:count == 0 ? 'gk' : 'k'", { desc = 'Up', expr = true, silent = true })
--
--keywordprg
map('n', '<leader>K', '<cmd>norm! K<cr>', { desc = 'Keywordprg' })

-- better indenting
map('x', '<', '<gv')
map('x', '>', '>gv')

-- commenting
map('n', 'gco', 'o<esc>Vcx<esc><cmd>normal gcc<cr>fxa<bs>', { desc = 'Add Comment Below' })
map('n', 'gcO', 'O<esc>Vcx<esc><cmd>normal gcc<cr>fxa<bs>', { desc = 'Add Comment Above' })

-- yank / delete / visual behavior
map('n', '<leader>d.', 'diwsdb', { noremap = false, silent = true })
map('n', '<leader>w', 'yiw', { noremap = true, silent = true })
map('v', '<leader>p', '"_dP')
map({ 'n', 'v' }, '<leader>d', '"_d')
-- map({ 'n', 'i', 'v' }, '<C-_>', '<Plug>(comment_toggle_linewise)')
map('n', '<leader>yf', function()
    vim.fn.setreg('+', vim.fn.expand '%:p')
    vim.notify('copied: ' .. vim.fn.expand '%:p')
end, { desc = 'Yank full path of current buffer' })

-- Buffer/window management
map(
    { 'n', 'i', 'v' },
    '<C-s>',
    '<cmd>noautocmd w<cr>',
    { noremap = true, desc = 'Save current buffer (without formatting)' }
)
map({ 'n', 'i' }, '<C-W><C-Q>', '<cmd>qa<cr>', { noremap = true, desc = 'Quit all windows', silent = true })
map({ 'n', 'i' }, '<C-W><C-X>', '<cmd>q!<cr>', { noremap = true, desc = 'Quit all windows', silent = true })
map({ 'n', 'i' }, '<C-S><C-S>', '<cmd>wq<cr>', { noremap = true, desc = 'Quit all windows', silent = true })
map('n', '<leader>q', ':bdelete<CR>', { noremap = true, desc = 'Close current buffer' })
map({ 'n', 'v' }, '<Leader>v', ':vsplit<CR>', { noremap = true, silent = true, desc = 'New vertical split' })
map({ 'n', 'v' }, '<Leader>tn', ':tabnew<CR>', { noremap = true, silent = true, desc = 'New vertical split' })
map({ 'n', 'v' }, '<Tab>', '<C-^>', { noremap = true, silent = true, desc = 'Last buffer' }) -- this is defined in functions.lua
map('n', '<Leader>rm', 'mz:%s/\\r//g<CR>`z', { desc = 'Remove Carriage Returns From Buffer' })

map({ 'n', 'v' }, '<Leader>n', function()
    vim.cmd 'enew'
    vim.opt_local.buftype = 'nofile'
    vim.opt_local.bufhidden = 'wipe'
    vim.opt_local.swapfile = false
    vim.opt_local.modifiable = true
end, {
    noremap = true,
    silent = true,
    desc = 'Open scratch buffer',
})
map({ 'n', 'v' }, '<Leader>rr', function()
    vim.cmd 'e!'
    vim.cmd 'LspRestart'
    vim.cmd [[echo "file reloaded"]]
end, {
    noremap = true,
    desc = 'Force reload current buffer (discard any changes)',
})

-- Plugin specific keymaps
-- map('n', '<leader>i', ':lua require("iris").toggle_quick_menu()<CR>', { noremap = true, silent = true })
-- map('n', '<leader>co', ':lua require("iris").prompt_openai()<CR>', { noremap = true, silent = true })
-- map('n', '<leader>cc', ':lua require("iris").prompt_claudeai()<CR>', { noremap = true, silent = true })

-- Diagnostic keymaps
local enabled = true
function ToggleDiagnosticsVirtualText()
    enabled = not enabled
    vim.diagnostic.config { virtual_text = enabled }
end
map('n', '[d', vim.diagnostic.goto_prev, { desc = 'Go to previous [D]iagnostic message' })
map('n', ']d', vim.diagnostic.goto_next, { desc = 'Go to next [D]iagnostic message' })
map('n', '<leader>de', vim.diagnostic.open_float, { desc = 'Show [d]iagnostic [E]rror messages' })
map('n', '<leader>dq', vim.diagnostic.setloclist, { desc = 'Open [d]iagnostic [q]uickfix list' })
map('n', '<leader>td', ToggleDiagnosticsVirtualText, { desc = '[T]oggle [d]iagnostics (usercmd)}' })

-- NOTE: This won't work in all terminal emulators/tmux/etc. Try your own mapping
-- or just use <C-\><C-n> to exit terminal mode
map('t', '<Esc><Esc>', '<C-\\><C-n>', { desc = 'Exit terminal mode' })

--  See `:help wincmd` for a list of all window commands
map('n', '<C-h>', '<C-w><C-h>', { desc = 'Move focus to the left window' })
map('n', '<C-l>', '<C-w><C-l>', { desc = 'Move focus to the right window' })
map('n', '<C-j>', '<C-w><C-j>', { desc = 'Move focus to the lower window' })
map('n', '<C-k>', '<C-w><C-k>', { desc = 'Move focus to the upper window' })
