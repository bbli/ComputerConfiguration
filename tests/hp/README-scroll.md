# hp local-scrollback regression tests

These tests validate **fresh real interactive captures**, not mocks and not a
self-launching `unittest discover` suite. Run each scenario through a compatible
Linux original-Herdr/private-tmux/clean-Neovim procedure before running validators.
The companion `scroll_*` helpers prepare offline original-child fixtures, record
public input actions and passively observe Neovim/process/private hp state. They
must not replace hp forwarding, insert buffer history or fabricate completion.

## Accumulated suite

Create a fresh capture directory for each case under the verification attempt's
single evidence root. Supply `HP_DESIGN_CAPTURE_MAP` as an absolute JSON-file path
mapping the following keys to their fresh absolute case directories:

- `KEY-CTRL-B`: one Ctrl+B, observe original receipt before sending q, then q.
- `KEY-F12`: one F12 to an established terminal-input client.
- `SCROLL-NORMAL`: genuine original output beyond the viewport, leave input mode,
  Ctrl+B, reset to tail, Ctrl+u; original stdin remains empty.
- `SCROLL-WHEEL`: real outer SGR wheel up/down over the terminal, decoded Neovim
  mouse events, then native keys over the same local original-output history.
- `SCROLL-RETURN`: browse, explicitly return to tail/input, type to the same
  original and observe its genuine distinct response in the same buffer.
- `LIFE-REATTACH`: ordinary same-origin-tab `hp attach`, original current screen
  then new output; old status 0 and usable shell; independent run preserved.
- `LIFE-EXIT`: established original emits final text/hint and exits 7; local final
  text precedes wrapper return and remains, editor/sibling preserved.
- `LIFE-LINK-ERROR`: bounded stop/resume of the exact disposable owned client,
  genuine original output exceeds pending capacity; error status 1/local release,
  same original live and subsequent output only at backing, not stale local UI.

Then run all retained identities together from the checkout being verified:

```sh
HP_DESIGN_CAPTURE_MAP=/absolute/fresh-attempt/case-capture-map.json \
python3 -m unittest -v \
  tests.hp.test_scroll_input.TestScrollInput.test_ctrl_b_is_ordinary_input \
  tests.hp.test_scroll_input.TestScrollInput.test_f12_is_ordinary_input \
  tests.hp.test_scroll_history.TestScrollHistory.test_normal_keys_reach_original_history \
  tests.hp.test_scroll_history.TestScrollHistory.test_wheel_reaches_same_local_history \
  tests.hp.test_scroll_history.TestScrollHistory.test_return_to_input_keeps_original_agent \
  tests.hp.test_scroll_lifecycle.TestScrollLifecycle.test_takeover_restores_same_agent_screen_and_output \
  tests.hp.test_scroll_lifecycle.TestScrollLifecycle.test_final_output_precedes_original_status \
  tests.hp.test_scroll_lifecycle.TestScrollLifecycle.test_output_link_error_preserves_original_agent
```

For a single case, the validators also accept `CAPTURE_DIR` or
`VERIFICATION_CAPTURE_DIR` instead of a map. Keep resources/evidence needed for
validation until the joint suite finishes; some validators inspect original
runtime paths. Capture provenance must match the actual current source/support.
Do not reuse historical captures as a current-candidate regression run.

## Resource and evidence boundaries

Use newly owned non-default Herdr sessions and private tmux sockets, real clean
Neovim, public Herdr APIs, and the offline fixtures. Never operate on default or
unrelated sessions, load production config changes, use credentials/providers,
or add editor mappings. Use a short owned private-runtime path for AF_UNIX path
limits. Archive evidence before stopping/deleting only exact owned resources;
report cleanup failures instead of broad-killing processes. Link-fault helpers
validate client PID plus kernel start and exclude original/supervisor/editor/host
identities before signals; always resume the exact stopped client.

Markers come from original fixture output, input journals from its real stdin,
status files from foreground wrappers after hp actually returns. Passive Neovim
records plus rendered screens establish actual local viewport/content; successful
API sends, source inspection, result publication or test exit alone do not prove
all these boundaries. Observations and absence claims are bounded, not indefinite
retention guarantees. These fixtures do not test live Pi/provider UI, arbitrary
terminal protocols, unlimited history, simultaneous takeover races or every
possible transport fault.

Separate existing offline repository checks:

```sh
python3 -m unittest tests.hp.test_lite tests.hp.test_labels
```
