"""Run the offline verification set. Use offscreen widgets only, no helper or listener."""

import os
import platform
import sys
import tempfile
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# Only reviewed pure tests belong here. Never pass a free-form test selector to this tool.
SUITES = {
    "aggregate": "*",
    "av": "*",
    "av_archive": "*",
    "av_history": "*",
    "av_live": "*",
    "av_ui": "*",
    "comparison": "spread_and_deltas missing_zero_and_unmatched_roles incompatible real_windows_and_provenance native_window_includes_draining_the_link roam_is_a_changed_condition an_unknown_adapter_type_is_not_a_change "
    "redacted_copy_still_shows_a_roam",
    "contract": "*",
    "discovery": "*",
    "engine": "bundled_location bundled_discovery cancelled_probe_stops_helper_and_skips_next_check only_an_endless_line_is_refused two_way_tests_need_named_directions",
    "exchange": "*",
    "groups": "*",
    "latency": "distribution_and_loss invalid_port platform_arguments ping_formats one_failed_windows_ping_is_one_lost_attempt unavailable_vs_timeout refuses_iperf_alias phase_dispatch unanswered_probe_suggests_the_address_and_route",
    "metrics": "sum_only_once server_evidence_overrides_sender_intervals final_only_reverse repeated_last_interval_keeps_iperf3s_own_reason conflicting_interval_import repeated_udp_interval two_way_file_without_iperf3s_flag mixed_boundary_stays_a_gap udp_loss_receiver_only late_packet_leaves_loss_unavailable partial_and_error invalid_metric",
    "native": "*",
    "native_cli": "*",
    "native_protocol": "*",
    "native_io": "*",
    "network": "reject_invalid_host validate_bind denied_wifi windows_wifi ambiguous_route route_changes_and_observed_endpoints unknown_speed_is_not_a_route_change adapter_types linux_labelled_address_belongs_to_its_adapter link_local_normalisation windows_link_local_owner_needs_the_right_adapter reported_link_local_address_takes_the_requested_scope reject_mapped_non_unicast",
    "packaging": "*",
    "path_safety": "*",
    "releases": "*",
    "runner": "plan stop_before_stock_setup udp_port_selection udp_port_exhaustion_and_unexpected_errors",
    "server": "bad_settings safe_preview",
    "shutdown_offline": "*",
    "storage": "private_restart_duplicate_quota interrupted_write overlapping_save_waits_instead_of_losing_the_run migration search_looks_at_values_and_not_field_names "
    "search_finds_the_time_that_history_shows local_offsets_distinguish_repeated_hours_and_keep_unknown_times "
    "details_can_be_added_to_a_saved_run annotation_respects_history_quota home_folder profiles",
    "update_storage": "*",
    "windows_package": "*",
}
if find_spec("PySide6") is not None:
    SUITES["comparison"] += " history_offline_inspect_compare_replay_and_export"
    SUITES["start_screen"] = "*"
    SUITES["av_history_ui"] = "*"
    SUITES["speed_review"] = "*"
    SUITES["ui"] = (
        "every_page_fits_the_smallest_window scrolling_moves_the_page_and_never_a_setting "
        "history_arrow_keys_open_each_run_in_turn history_gives_the_focus_back history_times_are_local "
        "history_replay_continues_when_another_test_ends "
        "native_ip_and_history_with_inert_peer client_refresh_finds_new_adapters_and_keeps_the_chosen_source "
        "refresh_never_follows_an_address_to_a_different_adapter path_check_always_ends "
        "server_page_says_when_a_server_will_not_stop simulation_and_source_preview_are_offline "
        "live_av_blocks_client_and_server failed_join_shows_its_reason "
        "mac_path_check_blocks_start_before_helper_or_connection "
        "mac_automatic_preview_never_copies_an_unbound_ipv4_command"
    )


def install_guard():
    attempted = []

    def audit(event, args):
        if event in {
            "socket.__new__",
            "socket.connect",
            "socket.bind",
            "socket.sendto",
            "socket.sendmsg",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.gethostbyaddr",
            "socket.getnameinfo",
            "subprocess.Popen",
            "os.system",
            "os.posix_spawn",
            "os.spawn",
            "os.exec",
            "os.fork",
            "os.forkpty",
            "os.startfile",
        }:
            attempted.append(event)
            raise RuntimeError("Offline test rejected " + event)

    sys.addaudithook(audit)
    return attempted


def main():
    os.environ["PINT_FLOW_OFFLINE"] = "1"
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    attempted = install_guard()
    sys.dont_write_bytecode = True
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    for key in ("FLOW_TEST_ENGINE", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        os.environ.pop(key, None)
    targets = []
    for suite, names in SUITES.items():
        path = f"tests/test_{suite}.py"
        targets.extend([path] if names == "*" else [f"{path}::test_{n}" for n in names.split()])
    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(platform, "platform", return_value="Offline"),
    ):
        os.environ["FLOW_HOME"] = root
        import pytest

        code = pytest.main(["-q", "--strict-markers", "-p", "no:cacheprovider", *targets])
    if attempted:
        print("Offline guard intercepted", sorted(set(attempted)), file=sys.stderr)
        return 1
    print("Offline audit recorded zero Python socket, resolver or child process attempts.")
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
