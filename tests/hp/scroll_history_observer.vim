" Passive clean-Neovim state and decoded input observer; no mappings, mode changes, terminal input or buffer writes.
let s:hp_scroll_history_events = getenv('HP_SCROLL_EVENTS')
let s:hp_scroll_key_events = getenv('HP_SCROLL_KEY_EVENTS')

lua << LUA
local pending = {}
local uv = vim.uv or vim.loop
local function hex(value)
  if type(value) ~= 'string' then
    return ''
  end
  return (value:gsub('.', function(c)
    return string.format('%02x', string.byte(c))
  end))
end

function _G.HpScrollKeyFlush()
  local path = vim.env.HP_SCROLL_KEY_EVENTS
  if not path or path == '' or #pending == 0 then
    return 0
  end
  local lines = {}
  for _, item in ipairs(pending) do
    local rendered = ''
    pcall(function()
      rendered = vim.fn.keytrans(item.key)
    end)
    local typed_rendered = ''
    pcall(function()
      typed_rendered = vim.fn.keytrans(item.typed)
    end)
    lines[#lines + 1] = vim.json.encode({
      event = 'Key',
      nvim_pid = vim.fn.getpid(),
      keytrans = rendered,
      typed_trans = typed_rendered,
      key_hex = item.key_hex,
      typed_hex = item.typed_hex,
      time_us = item.time_us,
    })
  end
  vim.fn.writefile(lines, path, 'a')
  pending = {}
  return #lines
end

if uv and (vim.env.HP_SCROLL_KEY_EVENTS or '') ~= '' then
  vim.on_key(function(key, typed)
    local sec, usec = uv.gettimeofday()
    table.insert(pending, {
      key = key,
      typed = typed,
      key_hex = hex(key),
      typed_hex = hex(typed),
      time_us = sec * 1000000 + usec,
    })
  end)
end
LUA

function! HpScrollHistoryRecord(event) abort
  if empty(s:hp_scroll_history_events)
    return
  endif
  let l:buf = bufnr('%')
  let l:win = win_getid()
  let l:winfos = getwininfo(l:win)
  let l:winfo = empty(l:winfos) ? {} : l:winfos[0]
  let l:topline = get(l:winfo, 'topline', 0)
  let l:botline = get(l:winfo, 'botline', 0)
  let l:visible = l:topline > 0 ? getbufline(l:buf, l:topline, l:botline) : []
  let l:all = l:buf > 0 ? getbufline(l:buf, 1, '$') : []
  let l:channel = getbufvar(l:buf, '&channel')
  let l:job_pid = 0
  try
    if l:channel > 0
      let l:job_pid = jobpid(l:channel)
    endif
  catch
    let l:job_pid = 0
  endtry
  if l:job_pid <= 0
    let l:terminal_job_id = getbufvar(l:buf, 'terminal_job_id')
    if type(l:terminal_job_id) == v:t_number
      try
        let l:job_pid = jobpid(l:terminal_job_id)
      catch
        let l:job_pid = 0
      endtry
    endif
  endif
  let l:time_us = localtime() * 1000000
  try
    let l:time_us = luaeval("(function() local s,u=(vim.uv or vim.loop).gettimeofday(); return s * 1000000 + u end)()")
  catch
  endtry
  let l:mousepos = {}
  try
    let l:mousepos = getmousepos()
  catch
  endtry
  let l:timestamp = l:time_us / 1000000.0
  let l:entry = {
        \ 'event': a:event,
        \ 'nvim_pid': getpid(),
        \ 'buffer': l:buf,
        \ 'winid': l:win,
        \ 'channel': l:channel,
        \ 'job_pid': l:job_pid,
        \ 'buftype': getbufvar(l:buf, '&buftype'),
        \ 'terminal': getbufvar(l:buf, '&buftype') ==# 'terminal' ? v:true : v:false,
        \ 'bufname': bufname(l:buf),
        \ 'mode': mode(1),
        \ 'topline': l:topline,
        \ 'botline': l:botline,
        \ 'height': get(l:winfo, 'height', 0),
        \ 'width': get(l:winfo, 'width', 0),
        \ 'line_count': len(l:all),
        \ 'visible_lines': l:visible,
        \ 'buffer_lines': l:all,
        \ 'mouse': &mouse,
        \ 'mousescroll': &mousescroll,
        \ 'mousepos': l:mousepos,
        \ 'time': l:timestamp,
        \ 'time_us': l:time_us
        \ }
  call writefile([json_encode(l:entry)], s:hp_scroll_history_events, 'a')
endfunction

function! HpScrollHistoryTick(timer) abort
  call HpScrollHistoryRecord('Tick')
  call luaeval('HpScrollKeyFlush()')
endfunction

function! HpScrollHistoryEvent(event) abort
  call HpScrollHistoryRecord(a:event)
endfunction

if !exists('s:hp_scroll_history_timer')
  let s:hp_scroll_history_timer = timer_start(100, 'HpScrollHistoryTick', {'repeat': -1})
endif
autocmd TermOpen * call HpScrollHistoryEvent('TermOpen')
autocmd TermEnter * call HpScrollHistoryEvent('TermEnter')
autocmd TermLeave * call HpScrollHistoryEvent('TermLeave')
autocmd ModeChanged * call HpScrollHistoryEvent('ModeChanged')
autocmd WinScrolled * call HpScrollHistoryEvent('WinScrolled')
autocmd CursorMoved * call HpScrollHistoryEvent('CursorMoved')
