# hp — persistent agents, disposable clients

`hp` targets the **original Herdr TUI** (`herdr`), not `hc`, herdr-core, or herdr-app.
It launches an agent in a Herdr-owned pane while showing an interactive client in
your current terminal. Closing Neovim or its terminal buffer disconnects that
client; it does not terminate an established backing agent.

## Requirements and deployment

- Linux, Python 3.9+, original Herdr TUI with public `layout.apply`, `pane.move`,
  event subscriptions, and `terminal session control` (source baseline: 0.9.5).
- `herdr` and the selected agent executable on the invoking shell's `PATH`.
  Default pi launches additionally require both `lite` and `pi`.
- Invocation inside a managed Herdr pane, with terminal stdin and stdout.

The repository's stow layout provides `.local/bin/hp` and
`.local/share/hp/hp_lib`. Deploy **both**, preserving the executable bit, and
ensure `~/.local/bin` is on `PATH`. No dependency installation, global stow run,
Herdr plugin registration, or Neovim mapping change is necessary. An old fish
`hp` function was removed from this checkout; already-running shells may retain
it until you run `functions --erase hp` or restart your shell.

The fish configuration has a pre-existing unrelated trailing conflict marker;
resolve that independently before sourcing the entire file. hp does not require
sourcing it.

## Commands

```sh
hp                              # lite pi, with the same provider/model as fish mp
hp --provider NAME --model MODEL # forwarded to lite pi as ordered values
hp 'Inspect @HERDER.md; do not edit'
hp run lite pi ARGUMENTS         # explicit Lite launch; still identified as pi
hp run pi ARGUMENTS              # native pi; deliberately bypass Lite
hp run /path/to/codex ARGUMENTS   # exact executable, not a shell alias/function
hp -- attach                    # literal pi prompt "attach", not wrapper command
hp attach                       # reconnect to a live run from this origin tab
hp help                         # wrapper usage; works without a TTY or Herdr
```

Bare `hp` and `hp -- ...` launch `lite pi` using the caller's exported PATH,
with `--provider litellm --model 'litellm/gpt-6.1-sol-claude-compatible[1m]'`
as defaults matching the fish `mp` function. These defaults precede your
arguments; override them with `--provider NAME --model MODEL` (separate option
and value tokens). hp does not source fish configuration at runtime.
Lite prepares credentials and the proxy model configuration before handing off
in the same original child process on Linux. No shell alias/function is used,
and missing Lite/pi binaries fail preflight rather than silently falling back
to native pi. Explicit `hp run ...` commands do not receive these defaults:
`hp run pi ...` keeps native launch behavior, and other explicitly selected
executables are unchanged.

Both default launches and the explicit `hp run lite pi ...` form retain logical
agent kind `pi`, pi-specific mode validation, and final resume-hint capture.
The explicit form recognizes an executable whose basename is `lite` followed
immediately by `pi`; arbitrary wrapper commands are not inferred. Lite's
`--skip-verify` flag and first `--` separator are accounted for during validation
but launch arguments are not rewritten. Lite's own option parsing still applies.

There is no `hp start`, `hp result`, or automatic reconnect. Use `lite pi` outside
hp for print/json/rpc, help/version/export, and configuration/package maintenance;
hp rejects those requests before creating backing resources. Known pi options'
values are distinguished from flags; unknown extension option arities are not
generically inferred. This is an interactive coding-agent wrapper, not an
arbitrary process launcher or machine-protocol proxy.

## Placement and selection

Origin is your **current Herdr tab identity**, not its cwd or label. Each origin
has one positively owned visible `[origin tab name]` tab in the same
workspace, with no `-Agents` suffix. The full origin label is preserved and
surrounded by square brackets. For example, `ComputerConfiguration` becomes
`[ComputerConfiguration]` and `Review` becomes `[Review]`. Empty labels become
`[]`. Repeated launches create new panes and independent agents there.
Unrelated equal-label tabs are not borrowed. Explicit renames of the origin
update the backing label; manual backing renames are corrected. hp-owned backing
tabs are eventually moved after ordinary tabs, preserving each group's order.

Each new run and its pane are named `hp-1`, `hp-2`, … across the selected server
instance; numbers are not reused after exit. Allocation failures can leave gaps.

`hp attach` connects directly when one live run matches. With several matches,
it presents a terminal-native fuzzy picker with identifying names, status/title, and refreshed
visible ANSI-screen previews. Browsing does not control or focus the agents.
Preview failure is shown explicitly; selection revalidates the original run and
never falls back to a replacement occupant or another origin's agent.

## Client keys and takeover

hp has no dedicated detach shortcut and installs no Herdr key-injection binding.
In Neovim terminal-input mode:

- **Ctrl+B / F12:** ordinary agent input, forwarded once; no prefix or doubling.
- **Ctrl+C / Ctrl+D:** agent-owned input, not hp detach commands.

Run `hp attach` in another terminal within the same origin Herdr tab to take over
the live agent. The displaced client returns to its shell; simply switching
Neovim buffers does not take over. Bare `hp` or `hp --session ...` starts a new run.
No Neovim mappings, other-buffer discovery or automatic mode switches are added.
Intervening editor/outer bindings can still intercept keys. Bracketed paste
remains opaque. Outer Herdr departure is not an hp detach request.

## Local scrolling

hp delivers ordinary original-agent output to the invoking terminal, rather
than continually painting Herdr screen frames in an alternate screen. In the
same Neovim terminal buffer, leave terminal-input mode and use native Ctrl+B or
Ctrl+u to browse Pi output. Mouse-wheel up/down browses that same local history;
it can naturally leave terminal-input mode. Return to the bottom and reenter
terminal-input mode to type to the same agent. No agent restart is involved.

History is bounded by Neovim's scrollback retention and the agent's own
redraw/clear behavior; it is not an immutable transcript. A later `hp attach`
restores the same live agent's current screen and subsequent output, not all
pre-attachment history.

Ordinary attach requests takeover. The displaced hp client reports displacement,
restores its terminal, and returns success; the same backing agent continues.
Only one controller owns input/resize authority. After established link loss,
hp reports an error and returns; retry with an explicit `hp attach`.

Focusing any hp backing pane redirects to the valid current controller's Herdr
host pane, when available. The public Herdr focus API moves **all connected outer
TUI clients on that server**; brief backing display is possible. It does not
activate a particular Neovim buffer or OS window. With no valid client, the
backing remains selected; no agent/client is auto-created.

## Environment, completion, and cleanup

A new agent gets the caller's exported application environment, including
absences, exact argument values, and cwd. Origin/outer terminal and nesting
markers are excluded; the backing supplies its actual Herdr/PTY identity.
Secret-bearing environment values are transferred through private state, never
Herdr command argv. Lite can then add its provider credentials/configuration in
the backing child. Later attachment does not change the original environment or
rerun Lite setup.

The inner PTY session is outside Herdr's ordinary outer-pane foreground-process
scan. hp therefore initially reports the logical agent kind `pi` (not `lite`)
with state `unknown` and assigns its `hp-N` name. A separate best-effort reporter
then bridges Herdr's actual `agent.explain` screen-classifier results to that
same original's custom authority with increasing report sequences. It validates
the current dedicated pane/terminal and occupant, skips unavailable or
full-lifecycle-authoritative classification, and stops with the original.
Idle is debounced and empty startup screens are not reported as idle. Herdr
itself derives `done` from idle completion and seen state; hp never invents a
done report. Input/output forwarding does not wait for status API calls.

Recognition is limited by the installed Herdr manifest: an unmatched nonempty
known-agent screen uses Herdr's idle fallback, and the baseline Pi rules do not
recognize every approval/question dialog as blocked. Status is not proof of
completion or approval safety. `agent-status.json` in each private run directory
records the last bridged state/sequence or reporting error. No Pi extension or
global Herdr configuration change is required.

A dedicated supervisor owns the original agent under PTYs and captures stdout
separately from stderr, relaying their actually observed merge. Original exit
and capture drain are distinct from local delivery: an established available
client consumes the remaining original output before restoring its terminal and
returning the original status. An actually emitted final pi resume hint arrives
as part of that output; hp does not synthesize or print a duplicate hint. No
historical detached results are retrieved. Quit veto leaves interaction running.
An established output-link failure reports an error and releases only the local
client, without claiming completion or stopping the live original agent.

Then hp closes only the verified dedicated original pane. Siblings, user shells,
and the workspace are preserved. Unsafe/failed cleanup warns without overriding
the original exit status. The sole pane of the sole workspace tab is retained.

A **new launch's failed first attachment** is different: hp attempts to stop/reap
that original new run and remove its dedicated pane, then reports failure.
Existing-run attach failures and established client loss never use that rollback.
A process exiting even with code 0 before first attachment is a failed interactive
launch, not success. Uncertain cleanup reports known IDs and never widens deletion.

Statuses: original established agent exit code; unhandled signal `128 + signal`;
normal detach/displacement/picker cancellation/help `0`; operational errors `1`;
invalid wrapper grammar `2`.

## Implementation boundaries and diagnostics

- Public JSON socket API owns layout/reads/events/focus; public
  `herdr terminal session control` owns input/resize/takeover. A private hp Unix
  socket delivers sequenced original output and its ordered completion marker.
  hp does not implement Herdr's private binary protocol or modify Herdr/pi.
- Initial output is buffered up to 8 MiB until first client acquisition; overflow
  fails that launch explicitly rather than pretending a suffix is complete.
  Slow output clients are disconnected, never allowed to block/kill the agent.
  Reattachment pauses original-output reads, obtains a backing terminal processing
  acknowledgment, restores one fresh full Herdr frame, then resumes original
  output. The backing terminal owns automatic terminal-query responses; duplicate
  responses from local mirroring are not forwarded as application keystrokes.
- Layout creation starts a dedicated supervisor by exact argv. For later runs,
  its setup pane moves into the owned tab **before the agent-start handoff**.
  No existing layout is replaced, no startup approval is auto-answered.
- Session-scoped private state lives under `$XDG_RUNTIME_DIR/hp`, or
  `/tmp/hp-<uid>/hp`. Files are 0600, directories 0700; socket-instance identity,
  UUID run handles, and Linux kernel process-start witnesses guard ownership.
- A detached helper observes events and rereads current state after recovery.
  `reconcile-status.json`, `focus-status.json`, and `helper.log` in the session
  state directory expose helper failures independently of editor lifetime.
  Private completed records support live exit delivery/identity only, not a
  historical-results interface; no full transcript is archived. The bounded
  startup queue and live output channel are not a historical-results archive.
- Herdr server/pane/tab termination and arbitrary agent/extension behavior are
  not prevented. No guarantee across server restart or origin deletion.
- Dedicated simultaneous-launch, numbering-allocation, and takeover-race tests
  were explicitly deferred. This does not relax ownership safeguards.

Verification status belongs in the external design's coverage ledger and saved
reports. Source compatibility and an unverified candidate are not runtime proof.
