" Passive terminal events only; no mappings, mode changes, or terminal input.
let s:hp_scroll_events = getenv('HP_SCROLL_EVENTS')
function! HpScrollInputEvent(event) abort
  if empty(s:hp_scroll_events)
    return
  endif
  let l:buf = bufnr('%')
  let l:channel = getbufvar(l:buf, '&channel')
  let l:job_pid = 0
  try
    if l:channel > 0
      let l:job_pid = jobpid(l:channel)
    endif
  catch
    let l:job_pid = 0
  endtry
  let l:terminal_job_id = getbufvar(l:buf, 'terminal_job_id')
  if l:job_pid <= 0 && type(l:terminal_job_id) == v:t_number
    try
      let l:job_pid = jobpid(l:terminal_job_id)
    catch
    endtry
  endif
  let l:entry = {
        \ 'event': a:event,
        \ 'nvim_pid': getpid(),
        \ 'buffer': l:buf,
        \ 'channel': l:channel,
        \ 'job_pid': l:job_pid,
        \ 'mode': mode(1),
        \ 'bufname': bufname(l:buf),
        \ 'time_ns': reltimefloat(reltime()) * 1000000000.0
        \ }
  call writefile([json_encode(l:entry)], s:hp_scroll_events, 'a')
endfunction
autocmd TermOpen * call HpScrollInputEvent('TermOpen')
autocmd TermEnter * call HpScrollInputEvent('TermEnter')
autocmd TermLeave * call HpScrollInputEvent('TermLeave')
