"""Tests that only make sense on Windows.

The first Linux and macOS runs of the suite (2026-11-10 and -11) failed these
because the TEST is about a Windows thing: a Windows-style path written in the
test, a Store app, Edge's install folder, Windows OCR, Excel, cmd.exe, a
``.cmd`` shim, ``kernel32``, or a recorded answer that holds the Windows words.
``conftest.pytest_collection_modifyitems`` skips them everywhere but Windows.

A test goes here ONLY when the thing it checks does not exist off Windows. A
test that fails on Linux because Iron Jarvis has a gap there stays out of this
list and stays red, so the gap is seen.

``"*"`` = the whole file. A name covers every parametrized case of that test.
"""

from __future__ import annotations

WINDOWS_ONLY: dict[str, tuple[str, ...]] = {
    # 29-f: the fence is Windows' own integrity levels and Job objects.
    "test_fenced_windows.py": (
        "test_a_write_outside_fails_and_a_write_inside_works",
        "test_a_fenced_program_and_what_it_starts_read_low",
        "test_what_a_fenced_program_starts_stays_in_the_fences_job",
        "test_a_fenced_start_that_cannot_be_made_starts_nothing",
        "test_the_measured_trial_on_this_pc_holds_every_step",
        "test_a_step_that_does_not_hold_makes_the_fence_not_ready_and_says_it_in_words",
        "test_a_fenced_sessions_shell_command_runs_fenced_and_says_so",
        "test_a_fenced_shell_command_that_cannot_be_fenced_is_refused_and_nothing_runs",
        "test_a_fenced_sessions_program_runs_fenced",
        "test_a_fenced_sessions_bash_words_are_cmds",
        "test_host_git_in_a_fenced_copy_stays_guarded_after_a_forged_link",
        "test_the_folders_check_is_tried_once_per_command_under_one_lock",
        "test_a_check_that_fails_fenced_is_said_and_tried_again_only_after_a_week",
        "test_a_night_task_runs_fenced_and_its_record_never_says_sealed",
        "test_chat_says_a_folders_fence_once_its_check_was_tried",
        "test_a_folder_whose_check_fails_fenced_runs_as_before_and_says_why",
        "test_a_fenced_program_cannot_use_iron_jarvis_whatever_it_carries",
        "test_a_fenced_job_never_outlives_its_daemon_even_when_windows_are_kept",
        "test_a_caller_on_this_pc_that_cannot_be_told_is_refused_while_a_fenced_program_runs",
        "test_a_known_caller_that_is_not_fenced_is_served_and_a_fenced_one_refused",
        "test_the_trial_on_this_pc_fails_when_iron_jarvis_would_serve_a_fenced_program",
        "test_the_fence_check_command_and_the_health_row_say_the_trial",
        "test_a_fenced_task_that_types_into_its_own_program_is_still_fenced",
        "test_a_label_that_fails_on_the_copy_is_put_back",
        "test_a_failure_kept_inside_its_week_is_handed_back_for_its_own_command_only",
        "test_a_fenced_sessions_helper_runs_cmd_fenced_and_it_and_its_lead_are_told_cmds_words",
        "test_the_trials_own_programs_start_no_grace_but_a_tasks_do",
        "test_a_fenced_program_cannot_use_the_code_host_whatever_it_carries",
        "test_the_code_hosts_question_fails_closed",
        "test_the_trial_on_this_pc_fails_when_the_code_host_would_serve_a_fenced_program",
        "test_a_fenced_program_counts_as_fenced_before_it_runs_its_first_instruction",
        # H-40 part B: off Windows the setup is not read for a fence at all.
        "test_a_coding_session_whose_setup_cannot_be_read_runs_nothing_plainly",
    ),
    # Store apps and their aliases (reparse points under WindowsApps).
    "test_app_alias_v14071.py": (
        "test_a_store_program_is_recognised_by_its_folder",
        "test_a_uwp_alias_is_never_started_directly",
        "test_an_alias_whose_target_exists_resolves_to_it",
        "test_direct_argv_keeps_the_arguments_and_never_changes_the_callers_list",
    ),
    # A Windows path is written in the test itself.
    "test_attachment_handoff_v1196.py": ("test_live_file_line_change_arg_moves_ONLY_the_change_clause",),
    "test_auto_approve_v14060.py": ("test_an_edit_inside_the_folder_passes_and_outside_asks",),
    "test_generate_media_tool_v1346.py": ("test_append_inline_media_never_doubles_a_path_the_reply_shows",),
    "test_capability_proposal_v1178.py": ("test_a_windows_suffixed_interpreter_is_the_same_shell",),
    "test_desktop_logs_v1229.py": ("test_open_logs_handler_behaviour",),
    # cmd.exe's words and a .cmd shim.
    "test_bash_dialect_review_v1386.py": ("test_the_posix_hint_checks_the_path_the_line_ran_with",),
    "test_cli_resolution_v1124.py": ("test_which_cli_falls_past_bare_path",),
    # Edge's and Chrome's Windows install folders.
    "test_browser_setup_edge_v1261.py": (
        "test_an_edge_only_pc_reports_exactly_edge",
        "test_both_installed_reports_chrome_first_then_edge_once_each",
        "test_the_answer_is_cached_for_the_process",
    ),
    # A native Windows shell with no child (the stray mouse-report filter).
    "test_build_panes_v1333.py": (
        "test_a_mouse_report_typed_into_an_idle_windows_shell_is_dropped_and_the_pane_told_to_stop",
        "test_a_program_relaunched_during_the_grace_is_watched_not_reset",
        "test_a_program_that_left_the_console_does_not_count_as_running_in_the_pane",
        "test_a_program_that_switches_tracking_off_itself_gets_no_reset",
        "test_a_switch_on_while_the_watcher_finishes_gets_a_watcher_of_its_own",
        "test_the_child_check_reads_the_process_table_at_most_once_a_second",
        "test_the_mouse_watcher_switches_tracking_off_when_the_program_that_asked_dies",
    ),
    # Excel and its workbook links (Windows paths, COM).
    "test_excel_live_v1466.py": ("test_a_name_with_a_dot_never_picks_another_workbook",),
    "test_excel_workbook_links_v14691.py": (
        "test_a_check_that_fails_is_a_refusal",
        "test_a_colour_rule_cannot_read_another_workbook_jarvis_may_not_read",
        "test_a_file_name_alone_is_judged_by_where_that_workbook_is_open_from",
        "test_a_formula_written_without_its_equals_sign_is_judged_too",
        "test_a_link_by_name_is_judged_by_where_excel_has_that_workbook_open_from",
        "test_a_link_into_a_folder_jarvis_may_not_read_is_refused",
        "test_a_link_into_a_protected_folder_is_refused_with_no_limit_set",
        "test_a_link_with_its_folder_is_judged_without_asking_excel",
        "test_the_edit_tool_writes_a_link_jarvis_may_read_and_refuses_one_it_may_not",
        "test_the_users_own_setting_limits_links_too",
    ),
    # A path typed in other capitals is the same file only on Windows.
    "test_browser_downloads_v14430.py": ("test_find_by_id_path_or_unique_name",),
    "test_build_accounts_v1302.py": ("test_an_adopted_default_home_sets_no_home_var_in_a_pane",),
    "test_build_app_parity_v1439.py": ("test_opencodes_commands_are_kept_per_folder",),
    # kernel32 and Windows OCR.
    "test_freeze_trace_v14091.py": (
        "test_a_healthy_process_writes_no_dump",
        "test_a_held_interpreter_lock_still_dumps_every_threads_stack",
    ),
    "test_ocr_isolation_v14102.py": ("test_a_stuck_engine_costs_one_answer_never_the_app",),
    # Recorded answers that hold the Windows shell's words or Windows line ends.
    "test_build_app_antigravity_v1439.py": ("test_the_golden_file_is_what_the_real_daemon_sends_for_antigravity",),
    "test_build_app_codex_plan_v14410.py": ("test_the_dashboards_seam_is_what_the_daemon_sends",),
    "test_build_app_grok_v1416.py": ("test_the_golden_file_is_what_the_real_daemon_sends_for_grok",),
    "test_build_app_opencode_v1413.py": ("test_the_golden_file_is_what_the_real_daemon_sends_for_opencode",),
    "test_team_first_prompt_v1400.py": (
        "test_a_team_turn_with_team_first_off_is_what_v1399_4_sent",
        "test_team_first_on_adds_the_instruction_after_the_members_and_leads_every_helper_tool",
        "test_team_first_set_off_is_what_v1399_4_sent_too",
    ),
    "test_harness_bench_frontier_v1383.py": ("test_the_core_and_hard_tasks_did_not_change",),
    "test_harness_bench_team_tasks_v1400.py": (
        "test_the_earlier_tiers_did_not_change",
        "test_the_team_tasks_did_not_change",
    ),
    # Two recorded runs whose commands FAILED in cmd.exe (a here-document, a
    # nested quote) and succeed in a POSIX shell: the recording is Windows'.
    "test_finish_replay_v1386.py": (
        "test_control_without_the_finish_check_the_glm_run_still_fails",
        "test_the_glm_run_is_shown_its_scratch_test_file_and_then_passes",
    ),
    # The hint for a POSIX command typed into cmd.exe: the test turns the
    # process into "Windows" (os.name), which pathlib refuses elsewhere. The
    # rule itself (`_posix_guess_hint`) is still checked on every system.
    "test_shell_honesty_v1205.py": (
        "test_hint_fires_on_failed_posix_command",
        "test_no_hint_on_non_posix_failure",
        "test_no_hint_on_successful_command",
    ),
    # Drive letters, backslashes, a share (``\\server\share``) and "other
    # capitals are the same folder": Windows' spellings. The same rules in
    # Linux spelling: test_a_folder_belongs_to_one_client_posix.
    "test_clients_store_v1499.py": (
        "test_a_folder_belongs_to_one_client",
        "test_rename_aliases_and_folders_change_and_say_so",
    ),
    "test_work_recaps_review2_v1492.py": ("test_remember_a_folder_spelled_another_way",),
    "test_review_fixes_tools_v1499_3.py": ("test_a_workspace_on_a_share_keeps_its_own_paths",),
    # The same rule in every system's spelling:
    # test_a_session_on_a_mounted_share_can_comment_on_its_own_files.
    "test_code_comments_v1544.py": ("test_a_session_on_a_network_share_can_comment_on_its_own_files",),
    # The registry, and a path on another computer told by its spelling.
    "test_script_power_review_v1473.py": (
        "test_a_script_cannot_even_ask_about_a_path_on_another_computer",
        "test_a_script_cannot_read_the_windows_registry",
    ),
}


#: Tests that cannot run on macOS only: the release gate's own shell script
#: uses GNU grep's ``-P``, which macOS's grep lacks. It runs on GitHub's Linux
#: and Windows machines, never on a Mac.
NOT_ON_MAC: dict[str, tuple[str, ...]] = {
    "test_release_gate_v13703.py": (
        "test_gate_a_dry_run_on_a_branch_builds_and_tests_but_is_marked_dry",
        "test_gate_a_tag_must_name_the_version_the_code_carries",
        "test_gate_another_branch_never_publishes_for_real",
        "test_gate_master_with_a_published_version_skips",
        "test_gate_master_with_an_unreleased_version_publishes",
    ),
}


#: 29-c: tests of a Linux-only thing (bubblewrap's sealed room), skipped
#: everywhere but Linux — on Windows too (``conftest.pytest_collection_
#: modifyitems``). A test goes here ONLY when the thing it checks does not
#: exist off Linux; its pure parts stay in the same file and run everywhere.
LINUX_ONLY: dict[str, tuple[str, ...]] = {
    "test_sealed_room_bwrap.py": (
        "test_the_five_proofs_of_room_check_hold_in_a_room_bubblewrap_makes",
        "test_a_night_task_runs_sealed_with_bubblewrap_and_no_docker",
    ),
}


def _listed(table: dict[str, tuple[str, ...]], nodeid: str) -> bool:
    path, _, rest = nodeid.partition("::")
    names = table.get(path.replace("\\", "/").rsplit("/", 1)[-1])
    if not names:
        return False
    if "*" in names:
        return True
    return rest.split("[", 1)[0].rsplit("::", 1)[-1] in names


def is_not_on_mac(nodeid: str) -> bool:
    return _listed(NOT_ON_MAC, nodeid)


def is_linux_only(nodeid: str) -> bool:
    return _listed(LINUX_ONLY, nodeid)


def is_windows_only(nodeid: str) -> bool:
    """``tests/test_x.py::test_name[case]`` is in the list."""
    path, _, rest = nodeid.partition("::")
    names = WINDOWS_ONLY.get(path.replace("\\", "/").rsplit("/", 1)[-1])
    if not names:
        return False
    if "*" in names:
        return True
    return rest.split("[", 1)[0].rsplit("::", 1)[-1] in names
