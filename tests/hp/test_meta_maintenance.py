"""META-MAINTENANCE: pi maintenance/export requests reject before effects."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.meta_maintenance_support import MetaMaintenanceRuntime
from tests.hp.place_a_support import SetupError


class TestMetaMaintenance(unittest.TestCase):
    def test_maintenance_and_export_rejected_before_effects(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = None
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime = MetaMaintenanceRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"MetaMaintWork{runtime.run_id}", f"MetaMaintOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            tty_context = runtime.establish_shell_tty_context(origin)

            # Stage 2: establish one real existing run A through default pi.
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = (
                f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            )
            runtime.wait_marker_everywhere(P, C, ready_marker, "a-ready")
            ready = state["ready"]
            if (
                record["pid"] != ready["child"]["pid"]
                or record["start"] != ready["child"]["start"]
            ):
                raise SetupError("controlled fixture startup identity does not match hp original child")

            detach = runtime.detach_first_client(origin, state)
            baseline = runtime.capture_observation("baseline", origin, state)
            records = baseline["fixture_records"]
            fixture_tty = bool(
                len(records) == 1
                and records[0]["stdin_isatty"] is True
                and records[0]["stdout_isatty"] is True
                and records[0]["stderr_isatty"] is True
            )
            native_configs_prepared = bool(
                len(baseline["native_config"]) == 3
                and all(value["exists"] for value in baseline["native_config"].values())
            )
            exports_absent = all(
                not value["exists"] for value in baseline["export_targets"].values()
            )
            if (
                not baseline["a_child_live"]
                or not baseline["a_supervisor_live"]
                or baseline["a_controller_present"]
                or len(records) != 1
                or not fixture_tty
                or baseline["decoy_invoked"]
                or baseline["sentinel_exists"]
                or not native_configs_prepared
                or not exports_absent
            ):
                raise SetupError(
                    "existing-run preservation baseline not established: "
                    + json.dumps(baseline, indent=2, default=str)
                )
            runtime.save(
                "stage1-stage2-baseline.json",
                json.dumps(
                    {
                        "origin": {
                            "workspace_id": origin.workspace_id,
                            "tab_id": origin.tab_id,
                            "pane_id": origin.pane_id,
                            "terminal_id": origin.terminal_id,
                            "label": origin.label,
                        },
                        "run": state["run"],
                        "ready_child": ready["child"],
                        "ready_supervisor": ready["supervisor"],
                        "detach": detach,
                        "fixture_record": record,
                        "shell_tty_context": tty_context,
                        "native_config_baseline": baseline["native_config"],
                        "export_targets_baseline": baseline["export_targets"],
                        "baseline_checks": {
                            "a_child_live": baseline["a_child_live"],
                            "a_supervisor_live": baseline["a_supervisor_live"],
                            "a_controller_present": baseline["a_controller_present"],
                            "fixture_record_count": len(records),
                            "fixture_record_tty": fixture_tty,
                            "decoy_invoked": baseline["decoy_invoked"],
                            "sentinel_exists": baseline["sentinel_exists"],
                            "native_configs_prepared": native_configs_prepared,
                            "exports_absent": exports_absent,
                        },
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )

            # Stage 3/4/5: actual maintenance and export requests, default and
            # explicit selected-pi routing, each independently completed.
            requests = [
                ("config_default", ["config", "get", "theme"]),
                ("install_default", ["install", "fixture-extension"]),
                ("remove_default", ["remove", "fixture-extension"]),
                ("update_default", ["update", "fixture-extension"]),
                ("list_default", ["list", "installed"]),
                ("export_default", ["--export", str(runtime.export_targets["default_export"])]),
                (
                    "export_default_after_pair",
                    [
                        "--model",
                        "ordinary-model",
                        "--export",
                        str(runtime.export_targets["default_export_after_pair"]),
                    ],
                ),
                (
                    "config_explicit_pi",
                    ["run", str(runtime.fixture_pi), "config", "get", "theme"],
                ),
                (
                    "export_explicit_pi",
                    [
                        "run",
                        str(runtime.fixture_pi),
                        "--export",
                        str(runtime.export_targets["explicit_export"]),
                    ],
                ),
            ]
            outcomes = {}
            for label, argv in requests:
                outcomes[label] = runtime.invoke_maintenance(
                    origin, state, baseline, label, argv
                )

            runtime.save(
                "meta-maintenance-outcome-observations.json",
                json.dumps(
                    {
                        "stage1": {"origin_established": True, "shell_tty_context": tty_context},
                        "stage2": {"baseline_established": True},
                        "stage3_stage4_stage5": outcomes,
                        "all_preconditions_matched": True,
                        "all_outcomes_matched": all(
                            value["matched"] for value in outcomes.values()
                        ),
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
        except BaseException as error:
            primary = error
        finally:
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
