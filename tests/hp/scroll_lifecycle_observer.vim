" Passive clean-Neovim state observer for LIFE-REATTACH. Reads only; no mappings,
" mode changes, input, buffer writes, query responses or Neovim scroll calls.
let s:hp_lifecycle_events = getenv('HP_LIFECYCLE_EVENTS')

function! HpLifecycleRecord(event) abort
  if empty(s:hp_lifecycle_events)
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
        \ 'time': l:time_us / 1000000.0,
        \ 'time_us': l:time_us
        \ }
  call writefile([json_encode(l:entry)], s:hp_lifecycle_events, 'a')
endfunction

function! HpLifecycleTick(timer) abort
  call HpLifecycleRecord('Tick')
endfunction

function! HpLifecycleEvent(event) abort
  call HpLifecycleRecord(a:event)
endfunction

if empty(s:hp_lifecycle_events)
  finish
endif
if !exists('s:hp_lifecycle_timer')
  let s:hp_lifecycle_timer = timer_start(100, 'HpLifecycleTick', {'repeat': -1})
endif
autocmd TermOpen * call HpLifecycleEvent('TermOpen')
autocmd TermEnter * call HpLifecycleEvent('TermEnter')
autocmd TermLeave * call HpLifecycleEvent('TermLeave')
autocmd TermClose * call HpLifecycleEvent('TermClose')
autocmd ModeChanged * call HpLifecycleEvent('ModeChanged')
autocmd WinScrolled * call HpLifecycleEvent('WinScrolled')
autocmd CursorMoved * call HpLifecycleEvent('CursorMoved')
