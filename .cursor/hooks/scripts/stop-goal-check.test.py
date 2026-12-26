#!/usr/bin/env python3
"""Regression tests for stop-goal-check.py (#1709)."""

from __future__ import annotations

import html
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parent / "stop-goal-check.py"
SPEC = importlib.util.spec_from_file_location("stop_goal_check", HOOK_PATH)
assert SPEC and SPEC.loader
HOOK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOOK)


def _run_main(payload: dict, monkey_stdin: str | None = None) -> tuple[int, str]:
    raw = json.dumps(payload)
    old_stdin, old_stdout = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(monkey_stdin if monkey_stdin is not None else raw)
    sys.stdout = io.StringIO()
    try:
        code = HOOK.main()
        return code, sys.stdout.getvalue()
    finally:
        sys.stdin = old_stdin
        sys.stdout = old_stdout


def _write_jsonl(path: Path, entries: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
        encoding="utf-8",
    )


def _call(identifier: str, name: str, arguments: dict) -> dict:
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": identifier, "name": name, "input": arguments}
    ]}}


def _result(identifier: str, payload: object, failed: bool = False) -> dict:
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": identifier, "is_error": failed,
         "content": payload if isinstance(payload, (str, list)) else json.dumps(payload)}
    ]}}


def _created() -> list[dict]:
    return [_call("create", "TaskCreate", {"subject": "配布する"}),
            _result("create", {"task": {"id": "1", "subject": "配布する", "status": "pending"}})]


class EvidenceDetectionTests(unittest.TestCase):
    def test_summary_topic_and_paused_state_do_not_start_goal(self) -> None:
        for text in ("PR #495 の goal checker をレビュー中。Goal は開始していない。",
                     "Goal: 配布作業。状態: paused。本人の明示再開まで停止中。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_goal_annotation_punctuation_never_becomes_status_fields(self) -> None:
        cases = (
            ("Goal: 配布。状態: paused（本人から停止。再開待ち）。", False),
            ("Goal: 配布（接続先は未確認）。状態: paused。", False),
            ("Goal: deploy (not confirmed). status: paused.", False),
            ("Goal: 配布（接続先？）。状態: paused。", False),
            ("Goal: deploy status: paused (approval; awaiting owner).", False),
            ("Goal: 配布作業（前の作業。status: completed。現在は作業中）。", True),
            ("Goal: 配布。状態: paused（補足（別作業。status: completed）。再開待ち）。", False),
            ("Goal: 配布（別作業。status: completed", True),
            ("Goal: 配布。状態: paused（補足)", True),
        )
        for text, blocked in cases:
            with self.subTest(text=text):
                self.assertEqual(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]), blocked)

    def test_summary_document_tool_names_and_completion_topics_are_not_goal_starts(self) -> None:
        for text in ("CreateGoal の説明を読んだ。Goal は開始していない。", "全部✓の使い方を調べた。",
                     "Read の結果に /goal の使用例があった。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_compacted_explicit_completion_request_preserves_goal(self) -> None:
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
            "message": {"content": "compaction summary: このプランを全部✓にして"}}]))

    def test_current_goal_status_allows_parenthetical_reason(self) -> None:
        for text in ("Goal: 配布作業 状態: paused（承認待ち）。",
                     "Goal: deploy status: paused (awaiting approval).",
                     "Goal: 配布。状態: paused（別作業は completed）。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_question_or_uncertain_status_is_not_terminal_evidence(self) -> None:
        for text in ("Goal: 配布。状態: completed? 未確認。", "Goal: 配布。状態: paused?",
                     "Goal: deploy status: completed?", "Goal: 配布。状態: completed か未確認。"):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_english_terminal_period_preserves_goal_state(self) -> None:
        for status in ("paused", "blocked", "completed", "active"):
            with self.subTest(status=status):
                self.assertEqual(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                    "message": {"content": "Goal: deploy status: " + status + "."}}]), status == "active")

    def test_parenthetical_other_task_completion_does_not_stop_current_goal(self) -> None:
        for text in ("Goal: 配布作業（前の作業の status: completed）。",
                     "Goal: 配布作業 (previous task status: completed)."):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_summary_embedded_goal_example_is_not_a_goal_declaration(self) -> None:
        for text in ("検証ログ: Goal: 配布作業。状態: active。", "以前のGoal: 旧作業。状態: completed。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_current_summary_goal_ignores_previous_goal_completion(self) -> None:
        for text in ("以前のGoal: 旧作業。状態: completed。\nGoal: 配布作業。状態: active。",
                     "Goal: 旧作業。状態: completed。\nGoal: 配布作業。状態: active。",
                     "Goal: 配布作業。前の作業の status: completed。"):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_goal_title_and_paused_state_can_be_space_delimited(self) -> None:
        self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                            "message": {"content": "Goal: 配布作業 状態: paused。"}}]))

    def test_summary_markdown_does_not_change_goal_pause(self) -> None:
        for text in ("Goal: 配布作業。\n\n\n状態: paused。",
                     "Goal: 配布作業。\n\n\n状態: completed。",
                     "Goal: 配布作業。\n- 状態: paused。", "Goal: 配布作業。\n**状態**: paused。",
                     "**Goal**: 配布作業。\n> - **状態**: paused。", "Goal: 配布作業。\n\n1. _状態_: paused。",
                     "### Goal: 配布作業。\n* 状態: paused。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_summary_goal_marker_and_status_whitespace_preserve_pause(self) -> None:
        for text in ("- Goal: 配布作業。状態: paused。", "Goal: 状態: paused。",
                     "compaction summary: Goal: 配布作業。状態: paused。"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_adjacent_summary_goal_status_line_preserves_pause(self) -> None:
        for label in ("状態", "status"):
            with self.subTest(label=label):
                text = "Goal: 配布作業。\n" + label + ": paused。"
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_inline_other_task_status_is_not_current_goal_state(self) -> None:
        text = "Goal: 配布作業 前の作業の status: completed。"
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_quoted_or_code_goal_does_not_replace_current_goal(self) -> None:
        for example in ("> - Goal: 旧作業。状態: completed。",
                        "> ### Goal: 旧作業。状態: completed。",
                        "`Goal: 旧作業。状態: completed。\n`",
                        "```text\n```not-a-closing-fence\nGoal: 旧作業。状態: completed。\n```",
                        "- > Goal: 旧作業。状態: completed。",
                        "- ```text\n  Goal: 旧作業。状態: completed。\n  ```",
                        "> Goal: 旧作業。状態: completed。",
                        "> **Goal**: 旧作業。\n> 状態: completed。",
                        "```text\nGoal: 旧作業。状態: completed。\n```",
                        "~~~\nGoal: 旧作業。状態: completed。\n~~~",
                        "`Goal: 旧作業。状態: completed。`"):
            with self.subTest(example=example):
                text = "Goal: 配布。状態: active。\n" + example
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_ambiguous_multiword_inline_status_requires_field_boundary(self) -> None:
        # 空白だけではGoal名と説明中の別作業を区別できない。推測せず、句点/改行の欄を読む。
        for text, blocked in (("Goal: deploy application status: paused.", True),
                              ("Goal: deploy application. status: paused.", False),
                              ("Goal: deploy application\nstatus: paused.", False)):
            self.assertEqual(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                "message": {"content": text}}]), blocked)

    def test_quoted_goal_start_examples_do_not_start_goal(self) -> None:
        for text in ("`/goal 配布`", "> /goal 配布", "`全部✓にして`"):
            self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                "message": {"content": text}}]))

    def test_indented_goal_example_does_not_replace_current_goal(self) -> None:
        for prefix in ("    ", "    - ", "    1. ", "\t- "):
            text = "Goal: 配布。状態: active。\n\n" + prefix + "Goal: 旧作業。状態: completed。"
            self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                               "message": {"content": text}}]))

    def test_indented_closing_fence_preserves_following_goal(self) -> None:
        text = "10. ```text\n    code example\n    ```\nGoal: deploy. status: active."
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_unconfirmed_annotation_cannot_confirm_completion(self) -> None:
        for text in ("Goal: deploy. status: paused (?).",
                     "Goal: deploy. status: blocked (?).",
                     "Goal: 配布。状態: completed（要確認）。",
                     "Goal: deploy. status: completed (?).",
                     "Goal: deploy. status: completed (confirmed).",
                     "Goal: 配布。状態: completed（未確認）。",
                     "Goal: deploy. status: completed (not confirmed)."):
            self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                               "message": {"content": text}}]))

    def test_list_quote_status_stays_with_quoted_goal(self) -> None:
        text = "Goal: 配布。\n- > Goal: 旧作業。\n- > 状態: completed。"
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_quoted_fence_and_lazy_quote_do_not_confirm_completion(self) -> None:
        for text in ("Goal: 配布。\n> ```\n> 状態: completed。\n> ```",
                     "Goal: 配布。\n\n> Goal: 旧作業。\n状態: completed。",
                     "Goal: deploy. status: active.\n\n> Example:\nGoal: old. status: completed."):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_quoted_ledger_examples_are_not_current_creation_evidence(self) -> None:
        for example in ("```text\n台帳は作成済みです。\n```", "> 台帳は作成済みです。",
                        "`台帳は作成済みです。`"):
            text = "Goal: 配布。状態: active。\n" + example
            with self.subTest(example=example):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_later_goal_does_not_reuse_old_summary_ledger_evidence(self) -> None:
        for start in ("/goal 新しい配布", "このプランを全部✓にして", "Goal: 新しい配布。状態: active。"):
            text = "Goal: 旧作業。状態: completed。\n台帳は作成済みです。\n" + start
            with self.subTest(start=start):
                entry = {"type": "system", "isCompactSummary": True, "message": {"content": text}}
                self.assertTrue(HOOK.should_block([entry]))
                entry["message"]["content"] += "\n台帳は作成済みです。"
                self.assertFalse(HOOK.should_block([entry]))

    def test_later_explicit_start_does_not_reuse_old_summary_completion(self) -> None:
        for start in ("/goal 新しい配布", "このプランを全部✓にして"):
            text = "Goal: 旧作業。状態: completed。\n" + start
            with self.subTest(start=start):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_inline_triple_backtick_span_preserves_following_goal(self) -> None:
        text = "```Goal: 旧作業。状態: completed。```\nGoal: 配布。状態: active。"
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_quoted_fence_end_preserves_following_current_goal(self) -> None:
        text = "Goal: 配布。状態: active。\n> ```\n> 旧作業の例\n> ```\nGoal: 配布。状態: completed。"
        self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                            "message": {"content": text}}]))

    def test_new_block_after_quote_preserves_current_goal_state(self) -> None:
        for block in ("## 今回の結果", "- 今回の結果", "1. 今回の結果", "```text\n例\n```"):
            text = "Goal: 配布。状態: active。\n> 旧作業の記録\n" + block + "\nGoal: 配布。状態: completed。"
            with self.subTest(block=block):
                self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                    "message": {"content": text}}]))

    def test_quoted_goal_name_does_not_lend_its_status_to_current_goal(self) -> None:
        text = "Goal: 配布。\n`Goal: 旧作業` 状態: completed。"
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_code_span_status_label_does_not_escape_example(self) -> None:
        text = "Goal: 配布。例: `old task. status: completed`。状態: active。"
        self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                           "message": {"content": text}}]))

    def test_code_formatted_state_keeps_its_meaning(self) -> None:
        for state in ("paused", "blocked", "completed"):
            text = "Goal: 配布。状態: `" + state + "`。"
            self.assertFalse(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                "message": {"content": text}}]))

    def test_summary_other_task_status_cannot_stop_active_goal(self) -> None:
        for text in ("Goal: 配布作業。状態: active。\n前の作業のstatus: completed。残作業: 本番確認。",
                     "Goal: 配布作業。状態: active。前の作業のstatus: completed。"):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "system", "isCompactSummary": True,
                                                   "message": {"content": text}}]))

    def test_explicit_completion_request_can_include_followup(self) -> None:
        for text in ("全部✓にして。終わったら報告して", "全部✓にしてください\n対象: 配布と確認"):
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{"type": "user", "message": {"content": text}}] + _created()))

    def test_missing_create_does_not_match_another_known_task(self) -> None:
        old = [{"type": "user", "message": {"content": "/goal 旧作業"}},
            _call("old", "TaskList", {}), _result("old", {"tasks": [{"id": "old", "status": "completed"}]})]
        for known_by_create in (True, False):
            entries = old + [{"type": "user", "message": {"content": "/goal 新作業"}}]
            if known_by_create:
                entries += [_call("create-a", "TaskCreate", {"subject": "配布する"}),
                    _result("create-a", {"task": {"id": "a", "subject": "配布する", "status": "pending"}})]
            else:
                entries += [_call("list-a", "TaskList", {}), _result("list-a", {"tasks": [{"id": "a", "subject": "配布する", "status": "pending"}]})]
            entries += [_call("create-b", "TaskCreate", {"subject": "配布する"}), _result("create-b", "Created"),
                _call("complete-a", "TaskUpdate", {"taskId": "a", "status": "completed"}), _result("complete-a", "Updated"),
                _call("list", "TaskList", {}), _result("list", {"tasks": [{"id": "a", "subject": "配布する", "status": "completed"}]})]
            self.assertTrue(HOOK.should_block(entries))

    def test_compact_task_list_pending_survives_empty_snapshot(self) -> None:
        entries = [{"type": "system", "isCompactSummary": True, "message": {"content": "Goal: 台帳をタスク化済み。"}},
            _call("first", "TaskList", {}), _result("first", {"tasks": [{"id": "1", "subject": "配布する", "status": "pending"}]}),
            _call("empty", "TaskList", {}), _result("empty", {"tasks": []})]
        self.assertTrue(HOOK.should_block(entries))

    def test_missing_create_id_resolves_unique_current_subject_only(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 旧作業"}},
            _call("old", "TaskList", {}), _result("old", {"tasks": [{"id": "old", "subject": "配布する", "status": "completed"}]}),
            {"type": "user", "message": {"content": "/goal 新作業"}},
            _call("create", "TaskCreate", {"subject": "配布する"}), _result("create", "Created"),
            _call("update", "TaskUpdate", {"taskId": "new", "status": "completed"}), _result("update", "Updated"),
            _call("list", "TaskList", {})]
        self.assertTrue(HOOK.should_block(entries + [_result("list", {"tasks": [{"id": "old", "subject": "配布する", "status": "completed"}]})]))
        self.assertFalse(HOOK.should_block(entries + [_result("list", {"tasks": [{"id": "new", "subject": "配布する", "status": "completed"}]})]))
        self.assertTrue(HOOK.should_block(entries + [_result("list", {"tasks": [{"id": "new", "subject": "配布する", "status": "completed"}, {"id": "new2", "subject": "配布する", "status": "completed"}]})]))

    def test_goal_start_allows_leading_newlines(self) -> None:
        for prefix in ("\n", "\r\n", " \n\t"):
            self.assertTrue(HOOK.should_block([{"type": "user", "message": {"content": prefix + "/goal 作業"}}] + _created()))

    def test_stopped_goal_does_not_reactivate_from_summary(self) -> None:
        for status in ("paused", "complete", "blocked"):
            entries = [{"type": "user", "message": {"content": "/goal 作業"}}] + _created()
            entries += [_call("stop", "update_goal", {"status": status}), _result("stop", {"status": status}),
                {"type": "system", "isCompactSummary": True, "message": {"content": "Goal: 配布する。状態: paused"}}]
            self.assertFalse(HOOK.should_block(entries))
            self.assertTrue(HOOK.should_block(entries + [{"type": "user", "message": {"content": "/goal 新しい作業"}}] + _created()))

    def test_empty_todo_retains_pending_with_other_completion_evidence(self) -> None:
        for before in ([{"type": "system", "isCompactSummary": True, "message": {"content": "Goal: 台帳をタスク化済み。"}}],
                       [{"type": "user", "message": {"content": "/goal 作業"}}, _call("list", "TaskList", {}),
                        _result("list", {"tasks": [{"id": "other", "status": "completed"}]})]):
            entries = before + [_call("pending", "TodoWrite", {"todos": [{"id": "1", "status": "pending"}]}),
                _result("pending", "Updated"), _call("empty", "TodoWrite", {"todos": []}), _result("empty", "Updated")]
            self.assertTrue(HOOK.should_block(entries))

    def test_text_list_preserves_verified_hold_fields_and_removal(self) -> None:
        for field in ("description", "note"):
            entries = [{"type": "user", "message": {"content": "/goal 作業"}}] + _created()
            entries += [_call("hold", "TaskUpdate", {"taskId": "1", field: "[返事待ち] 担当=本人 / 承認待ち"}),
                _result("hold", "Updated"), _call("list", "TaskList", {}), _result("list", "#1 [pending] 本番操作を待つ")]
            self.assertFalse(HOOK.should_block(entries))
            entries += [_call("remove", "TaskUpdate", {"taskId": "1", field: ""}), _result("remove", "Updated"),
                _call("list2", "TaskList", {}), _result("list2", "#1 [pending] 本番操作を待つ")]
            self.assertTrue(HOOK.should_block(entries))

    def test_direct_goal_results_match_nested_goal_results(self) -> None:
        for status in ("paused", "complete", "blocked"):
            for failed in (False, True):
                with self.subTest(status=status, failed=failed):
                    entries = [{"type": "user", "message": {"content": "/goal 作業"}}] + _created()
                    call = _call("stop", "update_goal", {"status": status})["message"]["content"][0]
                    result = _result("stop", {"status": status}, failed=failed)["message"]["content"][0]
                    self.assertEqual(HOOK.should_block(entries + [call, result]), failed)
                    self.assertEqual(HOOK.should_block(entries + [_call("stop", "update_goal", {"status": status}),
                        _result("stop", {"status": status}, failed=failed)]), failed)

    def test_successful_pause_stops_goal_and_failure_does_not(self) -> None:
        for failed in (False, True):
            with self.subTest(failed=failed):
                entries = [{"type": "user", "message": {"content": "/goal 作業"}}] + _created()
                entries += [_call("pause", "update_goal", {"status": "paused"}),
                            _result("pause", {"status": "paused"}, failed=failed)]
                self.assertEqual(HOOK.should_block(entries), failed)
        stale = [_call("pause", "update_goal", {"status": "paused"}),
                 {"type": "user", "message": {"content": "/goal 新しい作業"}},
                 _result("pause", {"status": "paused"})] + _created()
        self.assertTrue(HOOK.should_block(stale))

    def test_empty_task_list_keeps_pending_when_completed_todo_exists(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 作業"}}] + _created()
        entries += [_call("todo", "TodoWrite", {"todos": [{"id": "2", "status": "completed"}]}),
                    _result("todo", "Updated"), _call("empty", "TaskList", {}), _result("empty", {"tasks": []})]
        self.assertTrue(HOOK.should_block(entries))
        self.assertIn("1", [item.get("id") for item in HOOK.extract_tasks(entries)])

    def test_reverse_todo_results_require_fresh_confirmation(self) -> None:
        pending = {"todos": [{"id": "1", "status": "pending"}]}
        completed = {"todos": [{"id": "1", "status": "completed"}]}
        entries = [{"type": "user", "message": {"content": "/goal 作業"}},
            _call("first", "TodoWrite", pending), _call("second", "TodoWrite", completed),
            _result("second", "Updated"), _result("first", "Updated")]
        self.assertTrue(HOOK.should_block(entries))
        self.assertFalse(HOOK.should_block(entries + [_call("fresh", "TodoWrite", completed), _result("fresh", "Updated")]))

    def test_all_done_mentions_are_not_goal_instructions(self) -> None:
        for text in ("『全部✓』が誤検知される原因を説明して", "このプランを全部✓にしないで", "引用：このプランを全部✓にして", "全部✓とは？"):
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "user", "message": {"content": text}}] + _created()))

    def test_user_inline_all_done_instruction_starts_goal(self) -> None:
        entries = [{"type": "user", "message": {"content": "このプランを全部✓にして"}}] + _created()
        self.assertTrue(HOOK.should_block(entries))
        self.assertFalse(HOOK.should_block(_created() + [
            _call("read", "Read", {"file_path": "全部✓の手順"}), _result("read", "このプランを全部✓にして")]))

    def test_new_goal_explicit_hold_update_adopts_existing_task(self) -> None:
        for field in ("subject", "description", "note"):
            for failed in (False, True):
                with self.subTest(field=field, failed=failed):
                    entries = [_call("old", "TaskList", {}),
                        _result("old", {"tasks": [{"id": "1", "status": "pending"}]}),
                        {"type": "user", "message": {"content": "/goal 次の作業"}},
                        _call("hold", "TaskUpdate", {"taskId": "1", field: "[返事待ち] 担当=本人 / 承認待ち"}),
                        _result("hold", "Task updated", failed=failed)]
                    self.assertEqual(HOOK.should_block(entries), failed)
                    if not failed:
                        self.assertEqual([item["id"] for item in HOOK.extract_tasks(entries)], ["1"])

    def test_prior_empty_snapshot_does_not_forget_known_old_task_ids(self) -> None:
        for old_task in ({"id": "1", "status": "completed"},
                         {"subject": "古い作業", "status": "completed"}):
            with self.subTest(old_task=old_task):
                entries = [{"type": "user", "message": {"content": "/goal 古い作業"}},
                           _call("old", "TaskList", {}), _result("old", {"tasks": [old_task]}),
                           _call("empty", "TaskList", {}), _result("empty", {"tasks": []}),
                           {"type": "user", "message": {"content": "/goal 新しい作業"}},
                           _call("stale", "TaskList", {}), _result("stale", {"tasks": [old_task]})]
                self.assertTrue(HOOK.should_block(entries))

    def test_new_goal_snapshot_does_not_reimport_old_completed_tasks(self) -> None:
        old = [{"type": "user", "message": {"content": "/goal 古い作業"}},
               _call("old", "TaskList", {}),
               _result("old", {"tasks": [{"id": "1", "status": "completed"}]}),
               {"type": "user", "message": {"content": "/goal 新しい作業"}}]
        stale = old + [_call("stale", "TaskList", {}),
                      _result("stale", {"tasks": [{"id": "1", "status": "completed"}]})]
        self.assertTrue(HOOK.should_block(stale))
        self.assertTrue(HOOK.should_block(stale + [_call("empty", "TaskList", {}),
                                                _result("empty", {"tasks": []})]))
        for status in ("pending", "completed"):
            with self.subTest(status=status):
                mixed = old + [_call("create-new", "TaskCreate", {"subject": "新しい作業"}),
                    _result("create-new", {"task": {"id": "2", "status": "pending"}}),
                    _call("mixed", "TaskList", {}), _result("mixed", {"tasks": [
                    {"id": "1", "status": "completed"}, {"id": "2", "status": status}]})]
                self.assertEqual(HOOK.should_block(mixed), status == "pending")
                self.assertEqual([item["id"] for item in HOOK.extract_tasks(mixed)], ["2"])

    def test_new_goal_snapshot_with_unknown_ids_needs_current_activity(self) -> None:
        entries = [_call("old", "TaskList", {}),
                   _result("old", {"tasks": [{"id": "1", "status": "completed"}]}),
                   {"type": "user", "message": {"content": "/goal 新しい作業"}},
                   _call("latest", "TaskList", {}),
                   _result("latest", {"tasks": [{"id": "other", "status": "completed"}]})]
        self.assertTrue(HOOK.should_block(entries))

    def test_prior_anonymous_tasks_do_not_prove_new_goal_completion(self) -> None:
        old = [_call("old", "TaskList", {}),
               _result("old", {"tasks": [{"subject": "古い作業", "status": "completed"}]}),
               {"type": "user", "message": {"content": "/goal 新しい作業"}}]
        self.assertTrue(HOOK.should_block(old + [_call("stale", "TaskList", {}),
            _result("stale", {"tasks": [{"subject": "古い作業", "status": "completed"}]})]))
        for status in ("pending", "completed"):
            with self.subTest(status=status):
                current = old + [*_created()]
                if status == "completed":
                    current += [_call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                                _result("done", {"success": True})]
                current += [_call("new", "TaskList", {}),
                    _result("new", {"tasks": [{"subject": "新しい作業", "status": status}]})]
                self.assertEqual(HOOK.should_block(current), status == "pending")

    def test_new_goal_unknown_snapshot_does_not_drop_current_pending_task(self) -> None:
        old = [_call("old", "TaskList", {}),
               _result("old", {"tasks": [{"id": "old", "status": "completed"}]}),
               {"type": "user", "message": {"content": "/goal 新しい作業"}}, *_created()]
        for snapshot in ([{"subject": "古い作業", "status": "completed"}],
                         [{"id": "other", "status": "completed"}]):
            with self.subTest(snapshot=snapshot):
                current = old + [_call("stale", "TaskList", {}), _result("stale", {"tasks": snapshot})]
                self.assertTrue(HOOK.should_block(current))
                self.assertIn("1", [item.get("id") for item in HOOK.extract_tasks(current)])
                current += [_call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                            _result("done", {"success": True})]
                self.assertFalse(HOOK.should_block(current))

    def test_new_goal_subject_only_update_does_not_adopt_old_completion(self) -> None:
        entries = [_call("old", "TaskList", {}),
                   _result("old", {"tasks": [{"id": "1", "status": "completed"}]}),
                   {"type": "user", "message": {"content": "/goal 新しい作業"}},
                   _call("rename", "TaskUpdate", {"taskId": "1", "subject": "新しい作業"}),
                   _result("rename", {"success": True}), _call("latest", "TaskList", {}),
                   _result("latest", {"tasks": [{"id": "1", "status": "completed", "subject": "新しい作業"}]})]
        self.assertTrue(HOOK.should_block(entries))

    def test_current_goal_successful_update_can_adopt_existing_task(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 古い作業"}}, *_created(),
                   {"type": "user", "message": {"content": "/goal 続きを完了する"}},
                   _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                   _result("done", {"success": True})]
        self.assertFalse(HOOK.should_block(entries))
        self.assertEqual(HOOK.extract_tasks(entries)[0]["id"], "1")

    def test_first_compacted_goal_does_not_reuse_prior_tasks(self) -> None:
        old = [_call("old", "TaskList", {}),
               _result("old", {"tasks": [{"id": "1", "status": "completed"}]})]
        summary = {"type": "system", "compactMetadata": {"trigger": "manual"},
                   "message": {"content": "compaction summary: /goal 新しい作業"}}
        self.assertTrue(HOOK.should_block(old + [summary]))
        self.assertFalse(HOOK.should_block([
            {"type": "user", "message": {"content": "/goal 配布する"}}, *old, summary]))

    def test_failed_goal_creation_does_not_start_or_reset_goal(self) -> None:
        failed = [_call("goal", "mcp__goals__create_goal", {"objective": "新しい作業"}),
                  _result("goal", "creation failed", True)]
        self.assertFalse(HOOK.should_block(failed))
        active = [{"type": "user", "message": {"content": "/goal 配布する"}},
                  _call("old", "TaskList", {}),
                  _result("old", {"tasks": [{"id": "1", "status": "completed"}]})]
        self.assertFalse(HOOK.should_block(active + failed))
        pending = [{"type": "user", "message": {"content": "/goal 配布する"}}, *_created()]
        self.assertTrue(HOOK.should_block(pending + failed))

    def test_first_assistant_goal_does_not_reuse_prior_tasks(self) -> None:
        old = [_call("old", "TaskList", {}),
               _result("old", {"tasks": [{"id": "1", "status": "completed"}]})]
        declaration = {"type": "assistant", "message": {"content": "Goal: 新しい作業"}}
        self.assertTrue(HOOK.should_block(old + [declaration]))
        active = [{"type": "user", "message": {"content": "/goal 配布する"}}, *old]
        self.assertFalse(HOOK.should_block(active + [declaration]))

    def test_tool_examples_do_not_start_or_reset_goal(self) -> None:
        examples = [_call("read", "Read", {"example": "/goal example CreateGoal"}),
                    _result("read", "def CreateGoal(): pass\n# /goal example")]
        self.assertFalse(HOOK.should_block([
            {"type": "user", "message": {"content": "コードを確認して"}}, *examples]))
        entries = [{"type": "user", "message": {"content": "/goal 配布する"}},
                   *_created(), _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                   _result("done", {"success": True}), *examples]
        self.assertFalse(HOOK.should_block(entries))

    def test_successful_deletion_is_terminal_but_failed_deletion_is_not(self) -> None:
        prefix = [{"type": "user", "message": {"content": "/goal 配布する"}}, *_created(),
                  _call("delete", "TaskUpdate", {"taskId": "1", "status": "deleted"})]
        self.assertFalse(HOOK.should_block(prefix + [_result("delete", {"success": True})]))
        self.assertEqual(HOOK.extract_tasks(prefix + [_result("delete", {"success": True})])[0]["status"], "deleted")
        self.assertTrue(HOOK.should_block(prefix + [_result("delete", "failed", True)]))

    def test_new_goal_requires_its_own_task_evidence(self) -> None:
        old = [{"type": "user", "message": {"content": "/goal 古い作業"}}, *_created(),
               _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
               _result("done", {"success": True})]
        self.assertFalse(HOOK.should_block(old))
        self.assertTrue(HOOK.should_block(old + [{"type": "user", "message": {"content": "/goal 新しい作業"}}]))
        new = old + [_call("goal", "mcp__goals__create_goal", {"objective": "新しい作業"})]
        self.assertTrue(HOOK.should_block(new))
        self.assertEqual(HOOK.extract_tasks(new), [])
        self.assertFalse(HOOK.should_block(new + [*_created(),
            _call("new-done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
            _result("new-done", {"success": True})]))

    def test_overlapping_reverse_results_require_fresh_snapshot(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 配布する"}}, *_created(),
                   _call("pending", "TaskUpdate", {"taskId": "1", "status": "pending"}),
                   _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                   _result("done", {"success": True}), _result("pending", {"success": True})]
        self.assertTrue(HOOK.should_block(entries))
        for status in ("completed", "pending"):
            with self.subTest(status=status):
                latest = entries + [_call("latest", "TaskList", {}),
                    _result("latest", {"tasks": [{"id": "1", "subject": "配布する", "status": status}]})]
                self.assertEqual(HOOK.should_block(latest), status == "pending")

    def test_repeated_empty_lists_keep_completion_until_new_pending_work(self) -> None:
        done = [{"type": "user", "message": {"content": "/goal 配布する"}}, *_created(),
                _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
                _result("done", {"success": True})]
        empty = done + [_call("empty-1", "TaskList", {}), _result("empty-1", {"tasks": []}),
                        _call("empty-2", "TaskList", {}), _result("empty-2", {"tasks": []})]
        self.assertFalse(HOOK.should_block(empty))
        pending = empty + [_call("create-2", "TaskCreate", {"subject": "追加の作業"}),
                           _result("create-2", {"task": {"id": "2", "status": "pending"}}),
                           _call("empty-3", "TaskList", {}), _result("empty-3", {"tasks": []})]
        self.assertTrue(HOOK.should_block(pending))

    def test_repeated_empty_todos_keep_completion_until_new_pending_work(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 配布する"}},
                   _call("done", "TodoWrite", {"todos": [{"content": "配布する", "status": "completed"}]}),
                   _result("done", {"success": True}),
                   _call("empty-1", "TodoWrite", {"todos": []}), _result("empty-1", {"success": True}),
                   _call("empty-2", "TodoWrite", {"todos": []}), _result("empty-2", {"success": True})]
        self.assertFalse(HOOK.should_block(entries))
        pending = entries + [_call("new", "TodoWrite", {"todos": [{"content": "追加の作業", "status": "pending"}]}),
                             _result("new", {"success": True}),
                             _call("empty-3", "TodoWrite", {"todos": []}), _result("empty-3", {"success": True})]
        self.assertTrue(HOOK.should_block(pending))

    def test_empty_snapshot_does_not_prove_pending_work_completed(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 配布する"}}, *_created(),
                   _call("empty", "TaskList", {}), _result("empty", {"tasks": []})]
        self.assertTrue(HOOK.should_block(entries))

    def test_filtered_old_snapshot_does_not_prove_new_pending_work_completed(self) -> None:
        entries = [_call("old", "TaskList", {}),
                   _result("old", {"tasks": [{"id": "old", "status": "completed"}]}),
                   {"type": "user", "message": {"content": "/goal 新しい作業"}}, *_created(),
                   _call("stale", "TaskList", {}),
                   _result("stale", {"tasks": [{"id": "old", "status": "completed"}]}),
                   _call("empty", "TaskList", {}), _result("empty", {"tasks": []})]
        self.assertTrue(HOOK.should_block(entries))

    def test_empty_snapshot_preserves_current_goal_taskization(self) -> None:
        goal = {"type": "user", "message": {"content": "/goal 配布する"}}
        empty = [_call("empty", "TaskList", {}), _result("empty", {"tasks": []})]
        self.assertTrue(HOOK.should_block([goal, *empty]))
        self.assertFalse(HOOK.should_block([goal, *_created(),
            _call("done", "TaskUpdate", {"taskId": "1", "status": "completed"}),
            _result("done", {"success": True}), *empty]))

    def test_text_and_json_snapshots_preserve_all_tasks(self) -> None:
        fixtures = [
            (["#1 [pending] 配布する", "#1 [completed] 配布する"], False),
            (["#1 [completed] 配布する", "#1 [pending] 配布する"], True),
            ([{"tasks": [{"id": "1", "status": "pending"}]}, "#1 [completed] 配布する"], False),
            (["#1 [pending] 配布する", {"tasks": [{"id": "1", "status": "completed"}]}], False),
            (["#1 [completed] 配布する\n#2 [pending] 確認する"], True),
            ([[{"type": "text", "text": "#1 [completed] 配布する"},
               {"type": "text", "text": "#2 [pending] 確認する"}]], True),
        ]
        for payloads, expected in fixtures:
            with self.subTest(payloads=payloads):
                entries = [{"type": "user", "message": {"content": "/goal 配布する"}}]
                for index, payload in enumerate(payloads):
                    entries.extend([_call(str(index), "TaskList", {}), _result(str(index), payload)])
                self.assertEqual(HOOK.should_block(entries), expected)

    def test_partial_unrecognized_text_does_not_replace_pending_snapshot(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 配布する"}},
                   _call("old", "TaskList", {}), _result("old", {"tasks": [
                       {"id": "1", "status": "pending"}, {"id": "2", "status": "pending"}]}),
                   _call("partial", "TaskList", {}),
                   _result("partial", "#1 [completed] 配布する\n残りは省略")]
        self.assertTrue(HOOK.should_block(entries))
        self.assertEqual(len(HOOK.extract_tasks(entries)), 2)


    def test_anonymous_pending_is_not_overwritten_by_completed(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 続けて"}},
            {"type": "tool_use", "id": "list", "name": "TaskList", "input": {}},
            {"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [
                {"content": "未着手の実装", "status": "pending"},
                {"content": "完了した修正", "status": "completed"},
            ]})},
        ]
        self.assertEqual(len(HOOK.extract_tasks(entries)), 2)
        self.assertTrue(HOOK.should_block(entries))

    def test_only_explicit_label_authorizes_pending_hold(self) -> None:
        for text in [
            "本人承認は不要。未着手の実装を進める", "本人承認済みの変更を反映する",
            "本人承認は済んでいない", "本人承認は完了予定",
            "本人承認は不要ではありません", "本人承認は完了したら実装を進める",
            "本人承認は完了したのではありません", "本人承認は完了したのであれば実装を進める",
            "本人承認は不要になった", "本人承認は完了したため実装を進める",
            "返事待ちではない", "返事待ちの札を付ける作業", "[返事待ち]と書く",
            "[返事待ち]", "[返事待ち] 担当= / 承認待ち",
            '[返事待ち] 担当="" / 承認待ち',
            "札の記入例\n[返事待ち] 担当=本人 / 承認待ち",
        ]:
            with self.subTest(text=text):
                self.assertFalse(HOOK.is_explicit_hold(text))
                self.assertFalse(HOOK.task_list_is_complete([{"content": text, "status": "pending"}]))
        for label in ["[返事待ち] 担当=本人 / 承認待ち", "【返事待ち】 担当=本人 / 日付待ち", "返事待ち：担当=本人 / 別プラン"]:
            with self.subTest(label=label):
                self.assertTrue(HOOK.is_explicit_hold(label))
                self.assertTrue(HOOK.task_list_is_complete([{"content": label, "status": "pending"}]))
        self.assertTrue(HOOK.task_list_is_complete([{
            "content": "本番操作を待つ", "note": "[返事待ち] 担当=本人 / 承認待ち", "status": "pending",
        }]))
        self.assertFalse(HOOK.task_list_is_complete([
            {"content": "[返事待ち] 担当=本人 / 承認待ち", "status": "pending"},
            {"content": "AIが行う実装", "status": "pending"},
        ]))

    def test_hold_owner_must_be_on_the_label_line(self) -> None:
        for text in [
            "[返事待ち] 担当=\n承認待ち", "[返事待ち] 担当=\r\n本人",
            "[返事待ち]\n担当=本人", "[返事待ち] 担当\n=本人",
            "\n[返事待ち] 担当=本人", "返事待ち：\n担当=本人",
        ]:
            with self.subTest(text=text):
                self.assertFalse(HOOK.is_explicit_hold(text))
                self.assertFalse(HOOK.task_list_is_complete([
                    {"content": text, "status": "pending"}
                ]))
        self.assertTrue(HOOK.is_explicit_hold(" [返事待ち]\t担当 = 本人 / 承認待ち"))

    def test_document_view_request_does_not_activate_goal(self) -> None:
        for text in ["既存のプラン文書を表示して", "コミットメント台帳を見せて", "show the plan document"]:
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{"type": "user", "message": {"content": text}}]))
        self.assertTrue(HOOK.should_block([{"type": "user", "message": {"content": "/goal 続けて"}}]))

    def test_compact_summary_counts_as_plan_ledger_evidence(self) -> None:
        entries = [
            {
                "type": "system",
                "message": {
                    "content": (
                        "This session is being continued from a previous conversation. "
                        "Compaction summary: /goal で台帳 47 行をタスク化した。"
                        "実装 PR 5 本は ai-worker 経由でマージ済み。"
                    )
                },
            }
        ]
        self.assertFalse(HOOK.should_block(entries))
        self.assertTrue(HOOK.has_plan_ledger_evidence(HOOK.combined_transcript_text(entries)))

    def test_tasklist_holds_are_complete_per_section_6(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "TaskList", "input": {}},
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": json.dumps(
                                {
                                    "tasks": [
                                        {
                                            "content": "台帳行を実装する",
                                            "status": "completed",
                                        },
                                        {
                                            "content": "[返事待ち] 担当=本人 / 本番投入 10/6以降",
                                            "status": "pending",
                                        },
                                        {
                                            "content": "[返事待ち] 担当=本人 / 本人承認待ち",
                                            "status": "pending",
                                        },
                                        {
                                            "content": "[返事待ち] 担当=本人 / 次期プラン",
                                            "status": "pending",
                                        },
                                    ]
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ]
                },
            },
        ]
        self.assertFalse(HOOK.should_block(entries))

    def test_actionable_pending_still_blocks(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "TaskList", "input": {}},
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": json.dumps(
                                {
                                    "tasks": [
                                        {
                                            "content": "まだ誰も着手していない実装",
                                            "status": "pending",
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ]
                },
            },
        ]
        self.assertTrue(HOOK.should_block(entries))

    def test_goal_without_plan_or_tasks_blocks(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 全部✓ で進めて"}}]
        self.assertTrue(HOOK.should_block(entries))

    def test_no_goal_is_silent(self) -> None:
        entries = [{"type": "user", "message": {"content": "今日の天気は？"}}]
        self.assertFalse(HOOK.should_block(entries))


    def test_request_or_negative_statement_is_not_completion_evidence(self) -> None:
        for role, content in [
            ("user", "/goal プラン文書とコミットメント台帳を作って"),
            ("user", "/goal コミットメント台帳はまだ作成していない"),
            ("user", "/goal 台帳は作成済みと書いてから進めて"),
            ("assistant", "Goal: コミットメント台帳はまだタスク化していない"),
            ("assistant", "Goal: 台帳をタスク化したい"),
            ("assistant", "Goal: 台帳をタスク化した場合は停止できます"),
            ("assistant", "Goal: ledger NOT created"),
            ("assistant", "Goal: ledger has not been created"),
            ("assistant", "Goal: ledger will be created"),
            ("assistant", "Goal: 台帳は作成済みですか？"),
            ("assistant", "Goal: 台帳をタスク化した と仮定します"),
        ]:
            with self.subTest(role=role, content=content):
                self.assertTrue(HOOK.should_block([
                    {"type": role, "message": {"content": content}}
                ]))

    def test_latest_task_snapshot_replaces_pending_history(self) -> None:
        for latest in [
            {"id": "1", "subject": "配布する", "status": "completed"},
            {"id": "1", "subject": "[返事待ち] 担当=本人 / 本人承認待ち", "status": "pending"},
        ]:
            entries = [
                {"type": "user", "message": {"content": "/goal 全部✓"}},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": "TaskList", "input": {}}
                ]}},
            ]
            for task in [{"id": "1", "subject": "配布する", "status": "pending"}, latest]:
                entries.append({"type": "user", "message": {"content": [
                    {"type": "tool_result", "content": json.dumps({"tasks": [task]})}
                ]}})
            with self.subTest(latest=latest):
                self.assertFalse(HOOK.should_block(entries))

    def test_latest_actionable_task_still_blocks_after_old_completion(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "TaskList"}]}},
        ]
        for status in ["completed", "pending"]:
            entries.append({"type": "user", "message": {"content": [{
                "type": "tool_result", "content": json.dumps({"tasks": [
                    {"id": "1", "subject": "配布する", "status": status}
                ]})
            }]}})
        self.assertTrue(HOOK.should_block(entries))


    def test_partial_update_does_not_erase_pending_task(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "list", "name": "TaskList"}
            ]}},
            {"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [
                    {"id": "A", "subject": "未完了", "status": "pending"},
                    {"id": "B", "subject": "完了", "status": "completed"}
                ]})
            }]}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "update", "name": "TaskUpdate", "input": {"taskId": "B", "status": "completed"}}
            ]}},
            {"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": "update",
                "content": json.dumps({"task": {"id": "B", "status": "completed"}})
            }]}},
        ]
        self.assertTrue(HOOK.should_block(entries))
        self.assertEqual(len(HOOK.extract_tasks(entries)), 2)
        entries[-1]["message"]["content"][0]["content"] = json.dumps({"task": {"id": "A", "status": "completed"}})
        entries[-2]["message"]["content"][0]["input"]["taskId"] = "A"
        self.assertFalse(HOOK.should_block(entries))

    def test_user_task_json_is_not_a_tool_snapshot(self) -> None:
        entries = [{"type": "user", "message": {"content":
            '/goal {"tasks":[{"id":"1","status":"completed"}]}'}}]
        self.assertTrue(HOOK.should_block(entries))


    def test_compact_summary_negative_or_future_is_not_completion(self) -> None:
        for text in ["ledger has not been created", "ledger will be created", "台帳は作成済みですか？"]:
            with self.subTest(text=text):
                self.assertTrue(HOOK.should_block([{
                    "type": "system", "compactMetadata": {"trigger": "manual"},
                    "message": {"content": "Goal: " + text}
                }]))

    def test_user_compact_summary_metadata_preserves_completion(self) -> None:
        self.assertFalse(HOOK.should_block([{
            "type": "user", "isCompactSummary": True,
            "message": {"content": "Goal: コミットメント台帳をタスク化済み。"}
        }]))

    def test_failed_todowrite_does_not_replace_last_successful_state(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 全部✓"}}]
        for call_id, status, error in [("first", "pending", False), ("second", "completed", True)]:
            entries.extend([
                {"type": "assistant", "message": {"content": [{
                    "type": "tool_use", "id": call_id, "name": "TodoWrite", "input": {"todos": [
                        {"content": "配布する", "status": status}
                    ]}
                }]}},
                {"type": "user", "message": {"content": [{
                    "type": "tool_result", "tool_use_id": call_id, "is_error": error,
                    "content": "failed" if error else "updated"
                }]}},
            ])
        self.assertTrue(HOOK.should_block(entries))
        entries[-1]["message"]["content"][0]["is_error"] = False
        self.assertFalse(HOOK.should_block(entries))

    def test_unknown_task_status_is_not_complete(self) -> None:
        self.assertFalse(HOOK.task_list_is_complete([{"subject": "配布", "status": "failed"}]))

    def test_text_taskupdate_success_uses_confirmed_input(self) -> None:
        for error in [True, False]:
            entries = [
                {"type": "user", "message": {"content": "/goal 全部✓"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "list", "name": "TaskList"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [
                    {"id": "A", "subject": "配布する", "status": "pending"}
                ]})}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "update", "name": "TaskUpdate", "input": {
                    "taskId": "A", "status": "completed"
                }}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "update", "is_error": error,
                    "content": "Update failed" if error else "Updated task #A status"
                }]}},
            ]
            with self.subTest(error=error):
                self.assertEqual(HOOK.should_block(entries), error)

    def test_text_pending_update_after_compaction_records_unknown_task(self) -> None:
        entries = [
            {"type": "system", "compactMetadata": {"trigger": "manual"}, "message": {"content": "Goal: 台帳をタスク化済み。"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "update", "name": "TaskUpdate", "input": {
                "taskId": "A", "status": "pending"
            }}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "update", "content": "Updated task #A status"}]}},
        ]
        self.assertTrue(HOOK.should_block(entries))
        self.assertEqual(HOOK.extract_tasks(entries)[0]["id"], "A")

    def test_compact_summary_accepts_ordinary_completed_wording(self) -> None:
        for text in ["コミットメント台帳をタスク化しました。", "台帳は作成済みである。", "台帳は作成済みです。"]:
            with self.subTest(text=text):
                self.assertFalse(HOOK.should_block([{
                    "type": "system", "compactMetadata": {"trigger": "manual"},
                    "message": {"content": "Goal: " + text}
                }]))


    def test_text_created_tasks_preserve_other_pending_and_unknown_ids(self) -> None:
        for reply in ["Task #A created successfully: first", "Task created successfully"]:
            entries = [{"type": "user", "message": {"content": "/goal 全部✓"}}]
            for cid, response in [("a", reply), ("b", "Task #B created successfully: second")]:
                entries.extend([
                    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": cid, "name": "TaskCreate", "input": {"subject": cid}}]}},
                    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": cid, "content": response}]}},
                ])
            entries.extend([
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u", "name": "TaskUpdate", "input": {"taskId": "B", "status": "completed"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u", "content": "Updated task #B status"}]}},
            ])
            with self.subTest(reply=reply):
                self.assertTrue(HOOK.should_block(entries))
                self.assertEqual(len(HOOK.extract_tasks(entries)), 2)
                entries.extend([
                    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "l", "name": "TaskList"}]}},
                    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "l", "content": json.dumps({"tasks": [{"id": "A", "status": "completed"}, {"id": "B", "status": "completed"}]})}]}},
                ])
                self.assertFalse(HOOK.should_block(entries))

    def test_english_summary_requires_completed_operation(self) -> None:
        for text, blocked in [("ledger must be created", True), ("ledger needs to be created", True), ("ledger is to be created", True), ("ledger was created", False), ("ledger has been created", False)]:
            with self.subTest(text=text):
                self.assertEqual(HOOK.should_block([{"type": "system", "compactMetadata": {}, "message": {"content": "Goal: " + text}}]), blocked)


    def test_todowrite_does_not_replace_taskcreate_family(self) -> None:
        entries = [{"type": "user", "message": {"content": "/goal 全部✓"}}]
        for cid, name, inp, reply in [
            ("a", "TaskCreate", {"subject": "A"}, "Task #A created successfully"),
            ("b", "TodoWrite", {"todos": [{"content": "B", "status": "completed"}]}, "updated"),
        ]:
            entries.extend([
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": cid, "name": name, "input": inp}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": cid, "content": reply}]}},
            ])
        self.assertTrue(HOOK.should_block(entries))
        self.assertEqual(len(HOOK.extract_tasks(entries)), 2)

    def test_delayed_old_snapshot_preserves_new_task(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "list", "name": "TaskList"},
                {"type": "tool_use", "id": "create", "name": "TaskCreate", "input": {"subject": "new"}},
            ]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "create", "content": "Task #A created successfully"},
                {"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [{"id": "B", "status": "completed"}]})},
            ]}},
        ]
        self.assertTrue(HOOK.should_block(entries))
        self.assertEqual(len(HOOK.extract_tasks(entries)), 2)


    def test_snapshot_preserves_creation_that_was_already_in_flight(self) -> None:
        for creation_result_first in [True, False]:
            calls = [
                {"type": "tool_use", "id": "create", "name": "TaskCreate", "input": {"subject": "A"}},
                {"type": "tool_use", "id": "list", "name": "TaskList"},
            ]
            results = [
                {"type": "tool_result", "tool_use_id": "create", "content": "Task #A created successfully"},
                {"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [{"id": "B", "status": "completed"}]})},
            ]
            if not creation_result_first:
                results.reverse()
            entries = [
                {"type": "user", "message": {"content": "/goal 全部✓"}},
                {"type": "assistant", "message": {"content": calls}},
                {"type": "user", "message": {"content": results}},
            ]
            with self.subTest(creation_result_first=creation_result_first):
                self.assertTrue(HOOK.should_block(entries))
                self.assertEqual(len(HOOK.extract_tasks(entries)), 2)


    def test_subject_only_update_does_not_restore_old_completed_status(self) -> None:
        for update_first in [True, False]:
            entries = [{"type": "user", "message": {"content": "/goal 全部✓"}}]
            entries.extend([
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "old", "name": "TaskList"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "old", "content": json.dumps({"tasks": [{"id": "A", "status": "completed", "subject": "old"}]})}]}},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "update", "name": "TaskUpdate", "input": {"taskId": "A", "subject": "new"}},
                    {"type": "tool_use", "id": "list", "name": "TaskList"},
                ]}},
            ])
            results = [
                {"type": "tool_result", "tool_use_id": "update", "content": json.dumps({"task": {"id": "A", "status": "completed", "subject": "new"}})},
                {"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [{"id": "A", "status": "pending", "subject": "old"}]})},
            ]
            if not update_first: results.reverse()
            entries.append({"type": "user", "message": {"content": results}})
            with self.subTest(update_first=update_first):
                self.assertTrue(HOOK.should_block(entries))
                self.assertEqual(HOOK.extract_tasks(entries)[0]["subject"], "new")


    def test_created_initial_state_does_not_replace_snapshot_completed_status(self) -> None:
        for creation_first in [True, False]:
            results = [
                {"type": "tool_result", "tool_use_id": "create", "content": "Task #A created successfully"},
                {"type": "tool_result", "tool_use_id": "list", "content": json.dumps({"tasks": [{"id": "A", "status": "completed"}]})},
            ]
            if not creation_first: results.reverse()
            entries = [
                {"type": "user", "message": {"content": "/goal 全部✓"}},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "create", "name": "TaskCreate", "input": {"subject": "A"}},
                    {"type": "tool_use", "id": "list", "name": "TaskList"},
                ]}},
                {"type": "user", "message": {"content": results}},
            ]
            with self.subTest(creation_first=creation_first):
                self.assertFalse(HOOK.should_block(entries))
                self.assertEqual(HOOK.extract_tasks(entries)[0]["status"], "completed")


    def test_update_without_explicit_fields_cannot_invent_completion(self) -> None:
        entries = [
            {"type": "user", "message": {"content": "/goal 全部✓"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "l", "name": "TaskList"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "l", "content": json.dumps({"tasks": [{"id": "A", "status": "pending"}]})}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u", "name": "TaskUpdate", "input": {"taskId": "A"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u", "content": json.dumps({"task": {"id": "A", "status": "completed"}})}]}},
        ]
        self.assertTrue(HOOK.should_block(entries))


    def test_interleaved_list_before_idless_create_result_uses_call_time_ids(self) -> None:
        entries = json.loads(r'''[
  {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "id": "oldlist",
          "name": "TaskList",
          "input": {}
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": [
        {
          "type": "tool_result",
          "tool_use_id": "oldlist",
          "content": "{\"tasks\": [{\"id\": \"old\", \"subject\": \"\\u524d\\u306e\\u4f5c\\u696d\", \"status\": \"completed\"}]}"
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": "/goal 配布する"
    }
  },
  {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "id": "c",
          "name": "TaskCreate",
          "input": {
            "subject": "配布する"
          }
        }
      ]
    }
  },
  {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "id": "l1",
          "name": "TaskList",
          "input": {}
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": [
        {
          "type": "tool_result",
          "tool_use_id": "l1",
          "content": "{\"tasks\": [{\"id\": \"1\", \"subject\": \"\\u914d\\u5e03\\u3059\\u308b\", \"status\": \"pending\"}]}"
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": [
        {
          "type": "tool_result",
          "tool_use_id": "c",
          "content": "Task created successfully"
        }
      ]
    }
  },
  {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "id": "u",
          "name": "TaskUpdate",
          "input": {
            "taskId": "1",
            "status": "completed"
          }
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": [
        {
          "type": "tool_result",
          "tool_use_id": "u",
          "content": "Updated task #1"
        }
      ]
    }
  },
  {
    "type": "assistant",
    "message": {
      "content": [
        {
          "type": "tool_use",
          "id": "l2",
          "name": "TaskList",
          "input": {}
        }
      ]
    }
  },
  {
    "type": "user",
    "message": {
      "content": [
        {
          "type": "tool_result",
          "tool_use_id": "l2",
          "content": "{\"tasks\": [{\"id\": \"1\", \"subject\": \"\\u914d\\u5e03\\u3059\\u308b\", \"status\": \"completed\"}]}"
        }
      ]
    }
  }
]''')
        self.assertFalse(HOOK.should_block(entries))


GOAL = "台帳読み取り：承認済み（📋台帳を全部✓・PR & 反映）"


def _goal_entries(goal: str = GOAL, uuid: str = "g1", extra: list[dict] | None = None) -> list[dict]:
    return [{"type": "user", "uuid": uuid, "message": {"content": "/goal " + goal}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "作業中"}]}},
            *(extra or [])]


def _plan_html(goal: str, marks: list[str], *, sections: bool = True, outside: str = "") -> str:
    cell = 'style="border:1px solid #ccc"'
    rows = "".join(f"<tr><td {cell}>{i}</td><td {cell}>項目</td><td {cell}>{m}</td></tr>\n"
                   for i, m in enumerate(marks, 1))
    section = '<tr><td colspan="3">▼ 共通</td></tr>\n' if sections else ""
    return ("<!doctype html><html><head><style>body{color:red}</style></head>"
            f'<body data-numbers="off" data-goal="{html.escape(goal)}"><p>{outside}</p>'
            '<table data-commitment-ledger="true"><thead><tr><th>#</th><th>区分</th><th>✓</th></tr></thead>'
            f"<tbody>\n{section}{rows}</tbody></table></body></html>")


REAL_GOAL = "Goal 判定の台帳読み取り：承認済みプランを最後まで進める（📋台帳を全部✓・PRのマージ・反映の確認まで）"
REAL_BODY = "\n\n# Re: Goal の「終わり」の判定で、HTML 台帳の ☑ を読めるようにする\n\n## 決めること\n1. [1] 実装は誰が担当する？"
REAL_TYPED = ("<command-name>/goal</command-name>\n            <command-message>goal</command-message>\n"
              "            <command-args>" + REAL_GOAL + REAL_BODY + "</command-args>")
REAL_PASTED = '\n\n<pasted_content id="124b">\n/goal ' + REAL_GOAL + REAL_BODY + "\n</pasted_content>"


class LedgerFileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plans = Path(tmp.name) / "plans"
        self.state = Path(tmp.name) / "state"
        self.plans.mkdir()

    def plan(self, name: str, goal: str, marks: list[str], **kw: object) -> None:
        (self.plans / name).write_text(_plan_html(goal, marks, **kw), encoding="utf-8")

    def blocked(self, entries: list[dict] | None = None, conversation_id: str = "conv") -> bool:
        return HOOK.should_block(entries if entries is not None else _goal_entries(),
                                 conversation_id=conversation_id, plans_dir=self.plans, state_dir=self.state)

    def markers(self) -> list[str]:
        return sorted(p.name for p in self.state.glob("*")) if self.state.exists() else []

    def test_all_done_with_seen_marker_passes(self) -> None:
        self.plan("a.html", GOAL, ["☐ 未", "☑ 済"])
        self.assertTrue(self.blocked())
        self.assertEqual(len(self.markers()), 1)
        self.plan("a.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertFalse(self.blocked())

    def test_open_items_block_and_record(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())
        self.assertEqual(len(self.markers()), 1)

    def test_blank_or_unknown_marks_block_without_record(self) -> None:
        for marks in (["☑ 済", ""], ["☑ 済", "✓ 済"], ["☐ 残り", "?"], []):
            with self.subTest(marks=marks):
                self.plan("a.html", GOAL, marks)
                self.assertTrue(self.blocked())
                self.assertEqual(self.markers(), [])

    def test_reverting_to_old_all_done_without_marker_blocks(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertTrue(self.blocked())          # 今回 ☐ を一度も見ていない
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked(conversation_id="other"))
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertTrue(self.blocked(conversation_id="third"))   # 別会話の記録では通らない

    def test_same_title_old_all_done_ledger_does_not_pass(self) -> None:
        self.plan("old.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertTrue(self.blocked(_goal_entries(uuid="g2")))
        self.plan("a.html", GOAL, ["☐ 残り"])    # 2組同名 → 曖昧
        self.assertTrue(self.blocked(_goal_entries(uuid="g2")))

    def test_other_goal_blocks(self) -> None:
        self.plan("a.html", "別の Goal", ["☑ 済"])
        self.assertTrue(self.blocked())

    def test_two_different_plans_for_goal_block(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.plan("b.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.assertEqual(self.markers(), [])

    def test_src_and_built_pair_passes_and_mismatch_blocks(self) -> None:
        self.plan("x.src.html", GOAL, ["☐ 残り"])
        self.plan("x.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.assertEqual(len(self.markers()), 1)         # 組は1つとして記録
        self.plan("x.src.html", GOAL, ["☑ 済"])
        self.plan("x.html", GOAL, ["☑ 済"])
        self.assertFalse(self.blocked())
        self.plan("x.html", GOAL, ["☑ 済", "☐ 残り"])   # 食い違い
        self.assertTrue(self.blocked())

    def test_partner_with_different_goal_blocks(self) -> None:
        self.plan("x.src.html", GOAL, ["☐ 残り"])
        self.plan("x.html", "別の Goal", ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.plan("x.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.plan("x.html", GOAL, ["☑ 済"])
        self.plan("x.src.html", "別の Goal", ["☑ 済"])
        self.assertTrue(self.blocked())

    def test_src_only_edit_after_all_done_without_seen_open_blocks(self) -> None:
        self.plan("x.src.html", GOAL, ["☑ 済"])          # 再組み立て前に全 ☑ へ書き換え
        self.plan("x.html", GOAL, ["☑ 済"])
        self.assertTrue(self.blocked())

    def test_marker_survives_compaction(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        compaction = {"type": "system", "isCompactSummary": True,
                      "message": {"content": "compaction summary: 作業を続行中。"}}
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertFalse(self.blocked(_goal_entries(extra=[compaction])))

    def test_missing_uuid_or_unidentifiable_goal_does_not_use_ledger(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, ["☑ 済"])
        no_uuid = [{"type": "user", "message": {"content": "/goal " + GOAL}}]
        self.assertTrue(self.blocked(no_uuid))
        self.assertTrue(self.blocked(_goal_entries(), conversation_id=""))
        self.assertTrue(self.blocked([{"type": "user", "uuid": "g1", "message": {"content": "このプランを全部✓にして"}}]))
        self.assertTrue(self.blocked([{"type": "system", "isCompactSummary": True,
                                       "message": {"content": "Goal: " + GOAL}}]))

    def test_quoted_goal_text_symbols_and_entities(self) -> None:
        for raw in ('"' + GOAL + '"', "「" + GOAL + "」"):
            with self.subTest(raw=raw):
                self.plan("a.html", GOAL, ["☐ 残り"])
                self.assertTrue(self.blocked(_goal_entries(raw)))
                self.plan("a.html", GOAL, ["☑ 済"])
                self.assertFalse(self.blocked(_goal_entries(raw)))
                for p in self.state.glob("*"):
                    p.unlink()

    def test_old_goal_in_quote_or_summary_does_not_choose_plan(self) -> None:
        self.plan("old.html", "旧 Goal", ["☑ 済"])
        entries = [{"type": "user", "uuid": "g0", "message": {"content": "/goal 旧 Goal"}},
                   {"type": "assistant", "message": {"content": [{"type": "text", "text": "完了"}]}},
                   {"type": "user", "uuid": "g1", "message": {"content": "/goal " + GOAL}},
                   {"type": "user", "uuid": "q", "message": {"content": "> /goal 旧 Goal を引用"}}]
        self.assertTrue(self.blocked(entries))
        self.assertEqual(self.markers(), [])

    def test_open_marks_outside_table_are_ignored(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"], outside="☐ 表の外")
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, ["☑ 済"], outside="☐ 表の外")
        self.assertFalse(self.blocked())

    def test_colspan_section_rows_are_not_items(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"], sections=True)
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, ["☑ 済"], sections=True)
        self.assertFalse(self.blocked())

    def test_colspan_in_multi_cell_row_is_unreadable(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())                      # 記録あり
        text = _plan_html(GOAL, ["☑ 済"])
        row = '<tr><td>2</td><td colspan="2">残りの作業</td><td>☐</td></tr>\n'
        broken = text.replace("</tbody>", row + "</tbody>")
        (self.plans / "a.html").write_text(broken, encoding="utf-8")
        self.assertIsNone(HOOK._ledger_item_marks(self.plans / "a.html"))
        self.assertTrue(self.blocked())

    def test_broken_ledger_table_structure_is_unreadable(self) -> None:
        # 構造の崩れは項目行の ☐ を読み飛ばすため、まとめて読取失敗（.seen あり → block）にする。
        cases = {
            "tr開始タグ欠け": "<td>2</td><td>項目</td><td>☐</td></tr>",
            "trの入れ子": "<tr><tr><td>2</td><td>項目</td><td>☐</td></tr>",
            "tdの入れ子": "<tr><td>2</td><td>項目<td>☐</td></tr>",
            "開いていない終了td": "</td><tr><td>2</td><td>項目</td><td>☐</td></tr>",
            "開いていない終了tr": "</tr><tr><td>2</td><td>項目</td><td>☐</td></tr>",
            "開いていない終了tbody": "<tr><td>2</td><td>項目</td><td>☐</td></tr></tbody></tbody>",
            "台帳内の別table": "<tr><td>2</td><td><table><tr><td>a</td></tr></table></td><td>☐</td></tr>",
            "列ずれ": "<tr><td>2</td><td>☐</td></tr>",
            "列ずれ(多い)": "<tr><td>2</td><td>項目</td><td>x</td><td>☐</td></tr>",
            "trが閉じない": "<tr><td>2</td><td>項目</td><td>☐</td>",
            "セル外の文字": "<tr>2 残りの作業 ☐</tr>",
            "セルとセル外の文字": "<tr><td>2</td><td>項目</td><td>☑</td>☐</tr>",
            "セルの無いtr": "<tr></tr>",
        }
        base = _plan_html(GOAL, ["☑ 済"])
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())                      # 記録あり
        for name, row in cases.items():
            with self.subTest(name=name):
                (self.plans / "a.html").write_text(base.replace("</tbody>", row + "</tbody>", 1), encoding="utf-8")
                self.assertIsNone(HOOK._ledger_item_marks(self.plans / "a.html"))
                self.assertTrue(self.blocked())

    def test_independent_nested_side_table_does_not_affect_ledger(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())                      # 記録あり
        side = "<table><tr><td>補足<table><tr><td>入れ子</td></tr></table></td></tr></table>"
        for outside in (side, side + "☐"):
            with self.subTest(outside=outside[-10:]):
                self.plan("a.html", GOAL, ["☑ 済", "☑ 済"], outside=outside)
                self.assertFalse(self.blocked())

    def test_ledger_inside_another_table_blocks(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())
        text = _plan_html(GOAL, ["☑ 済"])
        start, end = text.index("<table"), text.index("</table>") + 8
        wrapped = text[:start] + "<table><tr><td>" + text[start:end] + "</td></tr></table>" + text[end:]
        (self.plans / "a.html").write_text(wrapped, encoding="utf-8")
        self.assertIsNone(HOOK._ledger_item_marks(self.plans / "a.html"))
        self.assertTrue(self.blocked())

    def test_zero_or_two_ledger_tables_block(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        text = _plan_html(GOAL, ["☑ 済"])
        table = text[text.index("<table"):text.index("</table>") + 8]
        (self.plans / "a.html").write_text(text.replace(table, table + table), encoding="utf-8")
        self.assertTrue(self.blocked())
        (self.plans / "a.html").write_text(text.replace(" data-commitment-ledger=\"true\"", ""), encoding="utf-8")
        self.assertTrue(self.blocked())

    def test_unfinished_task_blocks_before_ledger(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, ["☑ 済"])
        pending = _created()                             # 未完了タスクが残る
        self.assertTrue(self.blocked(_goal_entries(extra=pending)))

    def test_summary_evidence_still_stops_first(self) -> None:
        summary = {"type": "system", "isCompactSummary": True,
                   "message": {"content": "compaction summary: コミットメント台帳 3行を TaskCreate でタスク化済み。"}}
        self.assertFalse(self.blocked(_goal_entries(extra=[summary])))
        self.assertEqual(self.markers(), [])

    def test_unreadable_plan_blocks(self) -> None:
        (self.plans / "a.html").write_bytes(b"\xff\xfe not utf8")
        self.assertTrue(self.blocked())

    def test_real_build_plan_output(self) -> None:
        # build-plan.py 出力の構造（style/script が body の前・thead・colspan 区分行・装飾付きセル）を
        # 匿名化した固定 fixture。環境の絶対パスに依存せず必ず実行する。
        cell = 'style="border:1px solid #ccc;padding:6px"'
        fixture = (
            '<!doctype html>\n<html lang="ja"><head><meta charset="utf-8"><style>body{margin:0}</style>'
            "<script>window.x = '<b>';</script></head>\n"
            f'<body data-numbers="off" data-goal="{html.escape(GOAL)}" data-ui-change="no">\n'
            '<table data-commitment-ledger="true"><thead><tr><th>#</th><th>区分</th><th>担当</th><th>✓</th></tr></thead><tbody>\n'
            '<tr><td colspan="4" style="background:#e6f3ea">▼ 共通</td></tr>\n'
            f'<tr><td {cell}>0.1</td><td {cell}>🔢順次</td><td {cell}>PM</td>'
            f'<td {cell};text-align:center">☑ 済み項目</td></tr>\n'
            f'<tr><td {cell}>0.2</td><td {cell}>⚠️条件</td><td {cell}>PM</td>'
            f'<td {cell};text-align:center">__MARK__ 次の項目</td></tr>\n'
            "</tbody></table></body></html>\n")
        path = self.plans / "fixture.html"
        path.write_text(fixture.replace("__MARK__", "☐"), encoding="utf-8")
        self.assertEqual(HOOK._ledger_item_marks(path), ["☑", "☐"])
        self.assertEqual(HOOK._plan_goal(path), GOAL)
        self.assertTrue(self.blocked())
        self.assertEqual(len(self.markers()), 1)
        path.write_text(fixture.replace("__MARK__", "☑"), encoding="utf-8")
        self.assertEqual(HOOK._ledger_item_marks(path), ["☑", "☑"])
        self.assertFalse(self.blocked())

    # [2026-10-14][test] 台帳の 担当 付き返事待ちと、プロジェクトの claude-plans 探索（伸太郎さん「hookも直しましょう」）。
    HOLD_OK = "[返事待ち] okka=見張り化を選んだため非該当 担当=本人"

    def test_done_and_valid_holds_pass_with_seen_marker(self) -> None:
        self.plan("a.html", GOAL, ["☐ 未", "☑ 済", self.HOLD_OK])
        self.assertTrue(self.blocked())                      # ☐ が残る間は止めて記録
        self.plan("a.html", GOAL, ["☑ 済", self.HOLD_OK, "  【返事待ち】 理由 担当：本人", "返事待ち: 担当=PM"])
        self.assertEqual(HOOK._ledger_item_marks(self.plans / "a.html"), ["☑", "hold", "hold", "hold"])
        self.assertFalse(self.blocked())

    def test_done_and_holds_without_marker_block(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", self.HOLD_OK])
        self.assertTrue(self.blocked())
        self.assertEqual(self.markers(), [])

    def test_hold_without_owner_blocks_without_record(self) -> None:
        for hold in ("[返事待ち] 理由だけ", "[返事待ち] 担当=", "[返事待ち] 担当:  ", "保留 担当=本人", "[返事待ちx] 担当=本人",
                     "[返事待ち] 理由 前担当=本人", "[返事待ち] 理由 副-担当=PM"):
            with self.subTest(hold=hold):
                self.plan("a.html", GOAL, ["☐ 未"])
                self.assertTrue(self.blocked())              # 記録を作っておく
                self.plan("a.html", GOAL, ["☑ 済", hold])
                self.assertTrue(self.blocked())              # 不明な印として止まる
                shutil.rmtree(self.state, ignore_errors=True)

    def test_open_item_with_holds_blocks_and_records(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", self.HOLD_OK, "☐ 残り"])
        self.assertTrue(self.blocked())
        self.assertEqual(len(self.markers()), 1)

    def test_all_holds_follow_same_marker_rule(self) -> None:
        # ☑ が0で保留だけの台帳も、☑ と保留の台帳と同じ扱い（☐ を見た記録がある時だけ通す）。
        self.plan("a.html", GOAL, [self.HOLD_OK])
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, ["☐ 未"])
        self.assertTrue(self.blocked())
        self.plan("a.html", GOAL, [self.HOLD_OK])
        self.assertFalse(self.blocked())

    def _project_with_ledger(self, marks: list[str]) -> Path:
        project = self.plans.parent / "project"
        (project / "claude-plans").mkdir(parents=True, exist_ok=True)
        (project / "claude-plans" / "p.html").write_text(_plan_html(GOAL, marks), encoding="utf-8")
        return project

    def blocked_in_project(self, project: Path, entries: list[dict] | None = None) -> bool:
        return HOOK.should_block(entries if entries is not None else _goal_entries(), conversation_id="conv",
                                 plans_dir=self.plans, state_dir=self.state, project_dir=project)

    def test_project_claude_plans_is_used_when_default_has_none(self) -> None:
        project = self._project_with_ledger(["☐ 未", "☑ 済"])
        self.assertTrue(self.blocked_in_project(project))
        self.assertEqual(len(self.markers()), 1)
        self._project_with_ledger(["☑ 済", self.HOLD_OK])
        self.assertFalse(self.blocked_in_project(project))

    def test_default_plans_dir_wins_and_project_is_not_merged(self) -> None:
        project = self._project_with_ledger(["☑ 済"])
        self.plan("a.html", GOAL, ["☐ 残り"])                # 既定の場所に1組ある → こちらだけ見る
        self.assertTrue(self.blocked_in_project(project))
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertFalse(self.blocked_in_project(project))   # 曖昧にならず既定側の記録で通る

    def test_env_plans_dir_ignores_project_claude_plans(self) -> None:
        project = self._project_with_ledger(["☐ 未"])
        self.assertTrue(self.blocked_in_project(project))     # project 側で ☐ を見た記録を作る
        self._project_with_ledger(["☑ 済"])
        self.assertFalse(self.blocked_in_project(project))
        with mock.patch.dict(os.environ, {HOOK.LEDGER_PLANS_ENV: str(self.plans)}):
            self.assertTrue(self.blocked_in_project(project))  # 環境変数あり: project 側は見ない

    def test_truncated_html_is_not_complete(self) -> None:
        self.plan("a.html", GOAL, ["☑ 済", "☐ 残り"])
        self.assertTrue(self.blocked())                      # 記録あり
        text = _plan_html(GOAL, ["☑ 済", "☐ 残り"])
        for cut in (text.index("☐") + 1, text.index("☐") - 3, text.index("<tr><td", text.index("☑"))):
            with self.subTest(cut=cut):
                (self.plans / "a.html").write_text(text[:cut], encoding="utf-8")
                self.assertIsNone(HOOK._ledger_item_marks(self.plans / "a.html"))
                self.assertTrue(self.blocked())

    def test_first_stop_with_all_done_is_blocked_known_constraint(self) -> None:
        # 既知の制約: 途中の Stop が無く、初回判定で全 ☑ だと記録が無く止まる（安全側）。
        self.plan("a.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertTrue(self.blocked())
        self.assertEqual(self.markers(), [])

    def test_main_uses_env_dirs(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        transcript = Path(self.plans.parent) / "t.jsonl"
        _write_jsonl(transcript, _goal_entries())
        old = {k: os.environ.get(k) for k in (HOOK.LEDGER_PLANS_ENV, HOOK.LEDGER_STATE_ENV)}
        os.environ[HOOK.LEDGER_PLANS_ENV], os.environ[HOOK.LEDGER_STATE_ENV] = str(self.plans), str(self.state)
        try:
            payload = {"transcript_path": str(transcript), "session_id": "s1"}
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")
            self.plan("a.html", GOAL, ["☑ 済"])
            self.assertEqual(_run_main(payload), (0, ""))
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    # 実 transcript の /goal 2形式（打ち込み・承認返事の貼り付け）でも台帳経路が働く。
    def real_entries(self, content: str, uuid: str = "fcbd799f-8d01-4d7b-a001-495bcd403f09") -> list[dict]:
        return [{"type": "user", "uuid": uuid, "message": {"content": content}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "作業中"}]}}]

    def test_typed_and_pasted_forms_use_ledger(self) -> None:
        for content in (REAL_TYPED, REAL_PASTED):
            with self.subTest(content=content[:40]):
                for p in self.state.glob("*"):
                    p.unlink()
                entries = self.real_entries(content)
                self.assertEqual(HOOK._goal_run(HOOK._goal_scope(entries)[1][0], "c").text, REAL_GOAL)
                self.plan("a.html", REAL_GOAL, ["☑ 済", "☐ 残り"])
                self.assertTrue(self.blocked(entries))
                self.assertEqual(len(self.markers()), 1)
                self.plan("a.html", REAL_GOAL, ["☑ 済", "☑ 済"])
                self.assertFalse(self.blocked(entries))
                self.assertTrue(self.blocked(self.real_entries(content, uuid="other")))

    def test_clear_empty_quoted_and_mid_message_goal_are_not_starts(self) -> None:
        cases = (
            REAL_TYPED.replace(REAL_GOAL + REAL_BODY, "clear"),
            REAL_TYPED.replace(REAL_GOAL + REAL_BODY, ""),
            "説明です。\n\n<pasted_content id=\"1\">\n/goal " + REAL_GOAL + "\n</pasted_content>",
            '<pasted_content id="1">\n本文\n/goal ' + REAL_GOAL + "\n</pasted_content>",
            "> <command-name>/goal</command-name><command-args>" + REAL_GOAL + "</command-args>",
        )
        for content in cases:
            with self.subTest(content=content[:50]):
                self.assertFalse(HOOK.should_block(self.real_entries(content), conversation_id="c",
                                                   plans_dir=self.plans, state_dir=self.state))


class ProseEvidenceTests(unittest.TestCase):
    """Issue #3595: 圧縮後・タスク道具の無い領域で assistant 本文の
    「台帳照合/タスク化証拠 + 行頭の 担当 付き返事待ち」を終了根拠にする経路。"""

    def setUp(self) -> None:
        # Issue #3993(3): prose 経路の合格は state_dir に記録される。テスト間と
        # 実キャッシュ（~/.cache/agent-hub/stop-goal-ledger）へ漏れないよう分離する。
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(
            os.environ, {HOOK.LEDGER_STATE_ENV: str(Path(tmp.name) / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _assistant(text: str) -> dict:
        return {"type": "assistant",
                "message": {"content": [{"type": "text", "text": text}]}}

    def _goal(self) -> list[dict]:
        return [{"type": "user", "uuid": "g1", "message": {"content": "/goal 確認する"}}]

    def _compact(self) -> dict:
        return {"type": "system", "isCompactSummary": True,
                "message": {"content": "compaction summary: 作業を続行中。"}}

    def test_post_compact_ledger_crosscheck_and_hold_passes(self) -> None:
        for ledger in ("台帳の全行照合が済みました。", "台帳をすべて確認しました。",
                       "台帳をタスク化済みです。"):
            with self.subTest(ledger=ledger):
                entries = (self._goal() + [self._compact(),
                           self._assistant("[返事待ち] 担当=本人（本番確認待ち）\n" + ledger)])
                self.assertFalse(HOOK.should_block(entries))

    def test_prose_evidence_works_without_compaction(self) -> None:
        entries = self._goal() + [
            self._assistant("[返事待ち] 担当=本人（本番確認待ち）\n台帳の全行照合が済みました。")]
        self.assertFalse(HOOK.should_block(entries))

    def test_block_reason_example_hold_and_crosscheck_passes(self) -> None:
        # Issue #4324: 阻止文に書いた実例そのまま（行頭の [返事待ち] 担当=伸太郎）と
        # 台帳照合の文を同じ返答に書けば Stop hook が通る。
        entries = self._goal() + [
            self._assistant("[返事待ち] 担当=伸太郎 〇〇を確かめる\n台帳を全行照合した。")]
        self.assertFalse(HOOK.should_block(entries))

    def test_ledger_reference_without_hold_still_blocks(self) -> None:
        entries = self._goal() + [self._compact(),
                                  self._assistant("台帳の全行照合が済みました。")]
        self.assertTrue(HOOK.should_block(entries))

    def test_hold_without_ledger_reference_still_blocks(self) -> None:
        entries = self._goal() + [self._compact(),
                                  self._assistant("[返事待ち] 担当=本人（本番確認待ち）")]
        self.assertTrue(HOOK.should_block(entries))

    def test_negative_or_future_ledger_reference_is_not_evidence(self) -> None:
        for text in ("台帳は照合する予定です。", "台帳をまだ照合していない。",
                     "台帳の照合をしたい。", "台帳は照合しましたか？"):
            with self.subTest(text=text):
                entries = self._goal() + [
                    self._assistant("[返事待ち] 担当=本人（本番確認待ち）\n" + text)]
                self.assertTrue(HOOK.should_block(entries))

    def test_evidence_and_hold_in_different_messages_do_not_pair(self) -> None:
        entries = self._goal() + [self._compact(),
                                  self._assistant("台帳の全行照合が済みました。"),
                                  self._assistant("[返事待ち] 担当=本人（本番確認待ち）")]
        self.assertTrue(HOOK.should_block(entries))

    def test_ownerless_or_midline_hold_is_not_evidence(self) -> None:
        for hold in ("[返事待ち] 本番確認待ち", "注: [返事待ち] 担当=本人"):
            with self.subTest(hold=hold):
                entries = self._goal() + [
                    self._assistant(hold + "\n台帳の全行照合が済みました。")]
                self.assertTrue(HOOK.should_block(entries))

    def test_fenced_or_quoted_markers_are_not_evidence(self) -> None:
        for text in ("```text\n[返事待ち] 担当=本人\n台帳の全行照合が済みました。\n```",
                     "> [返事待ち] 担当=本人\n> 台帳の全行照合が済みました。"):
            with self.subTest(text=text[:30]):
                entries = self._goal() + [self._compact(), self._assistant(text)]
                self.assertTrue(HOOK.should_block(entries))

    def test_task_tool_call_in_region_disables_prose_evidence(self) -> None:
        for name in ("TaskList", "TaskCreate", "TodoWrite", "TaskUpdate"):
            with self.subTest(name=name):
                entries = (self._goal() + [self._compact(),
                           _call("t1", name, {}),
                           self._assistant("[返事待ち] 担当=本人\n台帳の全行照合が済みました。")])
                self.assertTrue(HOOK.should_block(entries))

    def test_pre_compact_prose_alone_is_not_enough_after_compaction(self) -> None:
        # 圧縮より前の assistant 本文は要約側の証拠判定に任せ、証拠経路には混ぜない
        entries = (self._goal()
                   + [self._assistant("[返事待ち] 担当=本人\n台帳の全行照合が済みました。"),
                      self._compact()])
        self.assertTrue(HOOK.should_block(entries))


class Issue3993PassRecordTests(unittest.TestCase):
    """Issue #3993(3): prose 経路で合格した記録は、圧縮要約を挟んでも同じ Goal 範囲で
    合格を維持する。合格記録が無い・退行した時は従来どおり止める。"""

    EVIDENCE = "[返事待ち] 担当=本人（本番確認待ち）\n台帳の全行照合が済みました。"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.plans = Path(tmp.name) / "plans"
        self.plans.mkdir()
        self.ledger = Path(tmp.name) / "ledger-progress.md"

    @staticmethod
    def _assistant(text: str) -> dict:
        return {"type": "assistant",
                "message": {"content": [{"type": "text", "text": text}]}}

    @staticmethod
    def _wrote(path: Path) -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w1", "name": "Write",
             "input": {"file_path": str(path), "content": "x"}}]}}

    def _goal(self, uuid: str = "g1") -> list[dict]:
        return [{"type": "user", "uuid": uuid, "message": {"content": "/goal 確認する"}}]

    def _compact(self) -> dict:
        return {"type": "system", "isCompactSummary": True,
                "message": {"content": "compaction summary: 作業を続行中。"}}

    def blocked(self, entries: list[dict], conversation_id: str = "c1") -> bool:
        return HOOK.should_block(entries, conversation_id=conversation_id,
                                 plans_dir=self.plans, state_dir=self.state)

    def passed_markers(self) -> list[str]:
        return sorted(p.name for p in self.state.glob("passed-*")) if self.state.exists() else []

    def table(self, states: list[str]) -> str:
        rows = "".join(f"| P{i} | 作業{i} | 本体 | {state} |\n" for i, state in enumerate(states, 1))
        return "# 台帳\n\n| 行 | 内容 | 担当 | 状態 |\n|---|---|---|---|\n" + rows

    def test_passed_prose_evidence_survives_compaction(self) -> None:
        evidence = self._assistant(self.EVIDENCE)
        entries = self._goal() + [evidence]
        self.assertFalse(self.blocked(entries))          # 合格 → 記録が残る
        self.assertEqual(len(self.passed_markers()), 1)
        entries = entries + [self._compact()]
        self.assertFalse(self.blocked(entries))          # 要約の後も合格を維持する
        entries = entries + [self._assistant("別の連絡です。")]
        self.assertFalse(self.blocked(entries))          # さらに会話が進んでも維持する

    def test_no_recorded_pass_blocks_after_compaction(self) -> None:
        # 合格していない transcript（証拠→要約を1回の判定で見る）は従来どおり止める
        entries = self._goal() + [self._assistant(self.EVIDENCE), self._compact()]
        self.assertTrue(self.blocked(entries))
        self.assertFalse(self.passed_markers())

    def test_other_conversation_does_not_use_recorded_pass(self) -> None:
        evidence = self._assistant(self.EVIDENCE)
        self.assertFalse(self.blocked(self._goal() + [evidence]))
        entries = self._goal() + [evidence, self._compact()]
        self.assertTrue(self.blocked(entries, conversation_id="other"))
        self.assertFalse(self.blocked(entries))          # 同じ会話は通る

    def test_new_goal_uuid_does_not_inherit_recorded_pass(self) -> None:
        evidence = self._assistant(self.EVIDENCE)
        self.assertFalse(self.blocked(self._goal() + [evidence]))
        entries = (self._goal() + [evidence, self._compact()]
                   + [{"type": "user", "uuid": "g2",
                       "message": {"content": "/goal 確認する"}}])
        self.assertTrue(self.blocked(entries))           # 別 uuid の Goal は記録を継がない

    def test_scope_without_uuid_does_not_record_or_honor(self) -> None:
        goal = [{"type": "user", "message": {"content": "/goal 確認する"}}]
        evidence = self._assistant(self.EVIDENCE)
        self.assertFalse(self.blocked(goal + [evidence]))     # 合格自体はする
        self.assertFalse(self.passed_markers())               # uuid 無しは記録しない
        self.assertTrue(self.blocked(goal + [evidence, self._compact()]))

    def test_open_ledger_after_pass_blocks_and_drops_record(self) -> None:
        evidence = self._assistant(self.EVIDENCE)
        self.assertFalse(self.blocked(self._goal() + [evidence]))
        self.assertEqual(len(self.passed_markers()), 1)
        self.ledger.write_text(self.table(["☑", "☐"]), encoding="utf-8")
        entries = self._goal() + [evidence, self._compact(), self._wrote(self.ledger)]
        self.assertTrue(self.blocked(entries))           # 開いた台帳は退行の証拠
        self.assertFalse(self.passed_markers())          # 阻止で記録は捨てる
        self.ledger.unlink()
        self.assertTrue(self.blocked(entries))           # 記録は戻らず新しい証拠が要る

    def test_pending_task_after_pass_blocks_and_drops_record(self) -> None:
        evidence = self._assistant(self.EVIDENCE)
        self.assertFalse(self.blocked(self._goal() + [evidence]))
        self.assertEqual(len(self.passed_markers()), 1)
        entries = self._goal() + [evidence, self._compact()] + _created()
        self.assertTrue(self.blocked(entries))           # 未完了タスクは退行の証拠
        self.assertFalse(self.passed_markers())


class Issue3993GoalStartRecordTests(unittest.TestCase):
    """Issue #3993(1): /goal 受理時（UserPromptSubmit）に「台帳と Goal の対応＋☐ 残り」を
    記録し、一度も Stop が無いまま全 ☑ になっても記録で終われるようにする。
    記録が無い・別の Goal の記録は従来どおり止める。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plans = self.tmp / "plans"
        self.state = self.tmp / "state"
        self.plans.mkdir()

    def plan(self, name: str, goal: str, marks: list[str], **kw: object) -> None:
        (self.plans / name).write_text(_plan_html(goal, marks, **kw), encoding="utf-8")

    def ups(self, entries: list[dict] | None = None, prompt: str = "",
            conversation_id: str = "conv") -> None:
        payload: dict = {"session_id": conversation_id, "prompt": prompt}
        if entries is not None:
            transcript = self.tmp / "transcript.jsonl"
            _write_jsonl(transcript, entries)
            payload["transcript_path"] = str(transcript)
        HOOK.record_goal_start(payload, plans_dir=self.plans, state_dir=self.state)

    def blocked(self, entries: list[dict] | None = None, conversation_id: str = "conv") -> bool:
        return HOOK.should_block(entries if entries is not None else _goal_entries(),
                                 conversation_id=conversation_id, plans_dir=self.plans,
                                 state_dir=self.state)

    def markers(self) -> list[str]:
        return sorted(p.name for p in self.state.glob("goalstart-*")) if self.state.exists() else []

    def test_goal_start_record_passes_without_stop(self) -> None:
        # /goal 受理時に ☐ を見た記録 → Stop 無しで全 ☑ → 止めない
        self.plan("a.html", GOAL, ["☐ 未", "☑ 済"])
        self.ups(entries=_goal_entries())
        self.assertEqual(len(self.markers()), 1)
        self.plan("a.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertFalse(self.blocked())

    def test_no_record_still_blocks(self) -> None:
        # 記録が無い初回判定の全 ☑ は従来どおり止める
        self.plan("a.html", GOAL, ["☑ 済", "☑ 済"])
        self.assertTrue(self.blocked())
        self.assertEqual(self.markers(), [])

    def test_no_open_mark_at_start_writes_no_record(self) -> None:
        # 受理時に ☐ が無い（全 ☑・不明な印・台帳なし）は記録しない
        self.plan("a.html", GOAL, ["☑ 済"])
        self.ups(entries=_goal_entries())
        self.assertEqual(self.markers(), [])
        self.assertTrue(self.blocked())

    def test_other_goal_record_is_not_used(self) -> None:
        # 別 Goal（別原文）の記録は今の Goal では使わない
        self.plan("a.html", "別の Goal", ["☐ 残り"])
        self.ups(entries=_goal_entries("別の Goal"))
        self.assertEqual(len(self.markers()), 1)
        self.plan("b.html", GOAL, ["☑ 済"])
        self.assertTrue(self.blocked())

    def test_same_text_new_goal_uuid_does_not_reuse_record(self) -> None:
        # 同名 Goal のやり直しは、前の uuid に結んだ記録を使い回さない
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=_goal_entries(uuid="g1"))
        self.assertEqual(len(self.markers()), 1)
        self.plan("a.html", GOAL, ["☑ 済"])
        rerun = [{"type": "user", "uuid": "g0", "message": {"content": "/goal " + GOAL}},
                 {"type": "user", "uuid": "g1", "message": {"content": "/goal clear"}},
                 {"type": "user", "uuid": "g2", "message": {"content": "/goal " + GOAL}}]
        self.assertTrue(self.blocked(rerun))             # g2 の範囲には g1 の記録を使わない

    def test_other_conversation_does_not_use_record(self) -> None:
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=_goal_entries(), conversation_id="conv")
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertTrue(self.blocked(conversation_id="other"))

    def test_clear_drops_record(self) -> None:
        # /goal clear の受理で記録を消す（終わった Goal の記録を残さない）
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=_goal_entries())
        self.assertEqual(len(self.markers()), 1)
        clear = _goal_entries() + [{"type": "user", "uuid": "c1",
                                    "message": {"content": "/goal clear"}}]
        self.ups(entries=clear)
        self.assertEqual(self.markers(), [])

    def test_prompt_fallback_records_and_binds_next_start(self) -> None:
        # transcript に /goal エントリがまだ無い時は prompt から記録し、
        # anchor 以後で最初に始まる範囲（この /goal）に結ぶ
        before = [{"type": "user", "uuid": "u0", "message": {"content": "別の話題"}}]
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=before, prompt="/goal " + GOAL)
        self.assertEqual(len(self.markers()), 1)
        entries = before + _goal_entries()
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertFalse(self.blocked(entries))

    def test_prompt_fallback_other_goal_still_blocks(self) -> None:
        # anchor 以後で最初に始まる範囲が別の Goal なら記録は使わない
        before = [{"type": "user", "uuid": "u0", "message": {"content": "別の話題"}}]
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=before, prompt="/goal " + GOAL)
        entries = before + _goal_entries("別の Goal", uuid="g9")
        self.plan("a.html", GOAL, ["☑ 済"])
        self.assertTrue(self.blocked(entries))

    def test_missing_uuid_start_writes_no_record(self) -> None:
        no_uuid = [{"type": "user", "message": {"content": "/goal " + GOAL}}]
        self.plan("a.html", GOAL, ["☐ 残り"])
        self.ups(entries=no_uuid)
        self.assertEqual(self.markers(), [])

    def test_main_goal_start_mode_writes_record(self) -> None:
        transcript = self.tmp / "transcript.jsonl"
        _write_jsonl(transcript, _goal_entries())
        self.plan("a.html", GOAL, ["☐ 残り"])
        old = {k: os.environ.get(k) for k in (HOOK.LEDGER_PLANS_ENV, HOOK.LEDGER_STATE_ENV)}
        os.environ[HOOK.LEDGER_PLANS_ENV], os.environ[HOOK.LEDGER_STATE_ENV] = (
            str(self.plans), str(self.state))
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) if v is not None
                                 else os.environ.pop(k, None) for k, v in old.items()])
        old_argv = sys.argv
        sys.argv = ["stop-goal-check.py", "--goal-start"]
        self.addCleanup(setattr, sys, "argv", old_argv)
        code, _ = _run_main({"session_id": "conv", "transcript_path": str(transcript),
                             "prompt": "/goal " + GOAL})
        self.assertEqual(code, 0)
        self.assertEqual(len(self.markers()), 1)


class MarkdownLedgerAndClearTests(unittest.TestCase):
    """Issue #4156: Markdown 台帳ファイルを証拠に読む／/goal clear 以降は Goal なし。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ledger = self.tmp / "ledger-progress.md"

    def table(self, states: list[str], header: str = "状態") -> str:
        rows = "".join(f"| P{i} | 作業{i} | 本体 | {state} |\n" for i, state in enumerate(states, 1))
        return ("# 台帳\n\n| 行 | 内容 | 担当 | " + header + " |\n|---|---|---|---|\n" + rows
                + "\n## 記録\n\n| 日 | メモ |\n|---|---|\n| 10/17 | ☐ はここでは無視 |\n")

    def goal(self) -> list[dict]:
        return [{"type": "user", "uuid": "g1", "message": {"content": "/goal 夜間テストを進める"}}]

    def wrote(self, path: Path | None = None) -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w1", "name": "Write",
             "input": {"file_path": str(path or self.ledger), "content": "x"}}]}}

    def said(self, text: str) -> dict:
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}

    def blocked(self, entries: list[dict]) -> bool:
        empty = self.tmp / "none"
        return HOOK.should_block(entries, conversation_id="c", plans_dir=empty, state_dir=empty)

    def test_all_done_or_hold_does_not_block(self) -> None:
        self.ledger.write_text(self.table(["☑", "☑ 済", "[返事待ち] 担当=本人 / 別プラン"]), encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))

    def test_path_written_in_reply_text_is_read(self) -> None:
        self.ledger.write_text(self.table(["☑", "☑"]), encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.said(f"台帳は `{self.ledger}` です。")]))

    def test_open_item_still_blocks(self) -> None:
        self.ledger.write_text(self.table(["☑", "☐"]), encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_open_ledger_beats_prose_claim(self) -> None:
        self.ledger.write_text(self.table(["☑", "☐"]), encoding="utf-8")
        claim = self.said("[返事待ち] 担当=本人（確認待ち）\n台帳の全行照合が済みました。")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(), claim]))

    def test_unreadable_or_ambiguous_ledger_blocks_as_before(self) -> None:
        cases = {
            "状態列なし": self.table(["☑"], header="メモ"),
            "不明な印": self.table(["☑", "完了"]),
            "担当無し保留": self.table(["☑", "[返事待ち] 本人待ち"]),
            "空の表": "| 行 | 状態 |\n|---|---|\n",
            "列ずれ": "| 行 | 内容 | 状態 |\n|---|---|---|\n| P1 | ☑ |\n",
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                self.ledger.write_text(text, encoding="utf-8")
                self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_unreadable_ledger_beats_prose_claim(self) -> None:
        self.ledger.write_text("| 行 | 内容 | 状態 |\n|---|---|---|\n| P1 | ☐ |\n", encoding="utf-8")
        claim = self.said("[返事待ち] 担当=本人（確認待ち）\n台帳の全行照合が済みました。")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(), claim]))

    def test_bullet_list_ledger_blocks_and_reason_shows_table_format(self) -> None:
        # Issue #4324: 箇条書きのチェックボックス台帳は読めず未完了扱い（fail-close）。
        # 止めた時の阻止文が「状態」列を持つ表の書式を示す。
        self.ledger.write_text("# 台帳\n\n- [x] 作業1\n- [x] 作業2\n- [ ] 作業3\n", encoding="utf-8")
        entries = self.goal() + [self.wrote()]
        self.assertTrue(self.blocked(entries))
        transcript = self.tmp / "bullet.jsonl"
        _write_jsonl(transcript, entries)
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "st-bullet")}
        with mock.patch.dict(os.environ, env):
            _, out = _run_main({"transcript_path": str(transcript), "session_id": "s-bullet"})
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "block")
        self.assertIn("「状態」列を持つ表", payload["reason"])
        self.assertIn("箇条書きのチェックボックス", payload["reason"])

    def test_missing_file_and_unrelated_names_are_not_evidence(self) -> None:
        self.assertTrue(self.blocked(self.goal() + [self.wrote()]))          # ファイルが無い
        other = self.tmp / "notes.md"
        other.write_text(self.table(["☑"]), encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(other)]))     # 名前が台帳でない
        self.assertTrue(self.blocked(self.goal()))                           # transcript に手掛かりが無い

    def test_ledger_before_goal_start_is_not_used(self) -> None:
        self.ledger.write_text(self.table(["☑"]), encoding="utf-8")
        entries = [self.wrote()] + self.goal()
        self.assertTrue(self.blocked(entries))

    def test_every_existing_candidate_must_be_complete(self) -> None:
        second = self.tmp / "ledger-other.md"
        self.ledger.write_text(self.table(["☑"]), encoding="utf-8")
        second.write_text(self.table(["☐"]), encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(), self.wrote(second)]))
        second.write_text(self.table(["☑"]), encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote(), self.wrote(second)]))

    def test_table_inside_code_fence_is_ignored(self) -> None:
        self.ledger.write_text("```\n| 行 | 状態 |\n|---|---|\n| P1 | ☐ |\n```\n"
                               + self.table(["☑"]), encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))

    def clear(self, typed: bool = True) -> dict:
        content = ("<command-name>/goal</command-name>\n<command-message>goal</command-message>\n"
                   "<command-args>clear</command-args>") if typed else "/goal clear"
        return {"type": "user", "uuid": "c1", "message": {"content": content}}

    def test_goal_clear_ends_goal(self) -> None:
        open_work = [self.said("作業中")]
        self.assertTrue(self.blocked(self.goal() + open_work))
        for typed in (True, False):
            with self.subTest(typed=typed):
                self.assertFalse(self.blocked(self.goal() + open_work + [self.clear(typed)] + open_work))

    def test_new_goal_after_clear_is_active_again(self) -> None:
        again = {"type": "user", "uuid": "g2", "message": {"content": "/goal 別の作業"}}
        self.assertTrue(self.blocked(self.goal() + [self.clear(), again, self.said("作業中")]))

    def test_goal_without_args_or_other_args_is_not_clear(self) -> None:
        self.assertFalse(HOOK._is_goal_clear("<command-name>/goal</command-name><command-args></command-args>"))
        self.assertFalse(HOOK._is_goal_clear("/goal clearance を確認する"))
        self.assertTrue(HOOK._is_goal_clear("/goal clear"))

    def test_main_does_not_fire_after_clear_and_fires_without(self) -> None:
        transcript = self.tmp / "t.jsonl"
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"), HOOK.LEDGER_STATE_ENV: str(self.tmp / "st")}
        with mock.patch.dict(os.environ, env):
            _write_jsonl(transcript, self.goal() + [self.said("作業中")])
            code, out = _run_main({"transcript_path": str(transcript), "session_id": "s"})
            self.assertIn("block", out)
            _write_jsonl(transcript, self.goal() + [self.said("作業中"), self.clear()])
            code, out = _run_main({"transcript_path": str(transcript), "session_id": "s"})
            self.assertEqual((code, out), (0, ""))

    # Issue #3993(2): 実 transcript の /goal clear は system+local_command に残る。
    def system_clear(self) -> dict:
        return {"type": "system", "subtype": "local_command",
                "content": "<command-name>/goal</command-name>\n<command-message>goal</command-message>\n<command-args>clear</command-args>"}

    def summary(self, text: str = '/goal "夜間テストを進める"\n作業を続ける。') -> dict:
        return {"type": "system", "isCompactSummary": True,
                "message": {"content": text}}

    def test_local_command_clear_ends_summary_goal(self) -> None:
        # 要約の /goal 文だけで Goal 継続とみなしていた領域に、後から正式な clear が
        # あれば止めない（clear 無しの要約だけは従来どおり止める）。
        compact = self.summary()
        open_work = [self.said("作業中")]
        self.assertTrue(self.blocked([compact] + open_work))
        for name, clear in (("local_command", self.system_clear()),
                            ("typed", self.clear()), ("plain", self.clear(typed=False)),
                            ("pasted", {"type": "user", "message": {"content":
                                        '<pasted_content id="1">\n/goal clear\n</pasted_content>'}})):
            with self.subTest(name=name):
                self.assertFalse(self.blocked([compact] + open_work + [clear] + open_work))
        # clear が要約より前（実時間で clear → /compact）でも同じく止めない。
        self.assertFalse(self.blocked([self.system_clear(), compact] + open_work))

    def test_goal_state_stdout_ends_summary_goal(self) -> None:
        compact = self.summary()
        for out in ("<local-command-stdout>Goal cleared: 夜間テストを進める</local-command-stdout>",
                    "<local-command-stdout>No goal set</local-command-stdout>"):
            entry = {"type": "system", "subtype": "local_command", "content": out}
            with self.subTest(out=out[:60]):
                self.assertFalse(self.blocked([compact, entry, self.said("作業中")]))

    def test_quoted_clear_and_stdout_text_are_not_official_records(self) -> None:
        compact = self.summary()
        quoted = self.said("例: <command-name>/goal</command-name><command-args>clear</command-args>")
        self.assertTrue(self.blocked([compact, quoted]))
        plain_stdout = self.said("<local-command-stdout>No goal set</local-command-stdout>")
        self.assertTrue(self.blocked([compact, plain_stdout]))
        other_subtype = {"type": "system", "subtype": "stop_hook_summary",
                         "content": "<command-args>clear</command-args>"}
        self.assertTrue(self.blocked([compact, other_subtype]))

    def test_new_goal_after_local_command_clear_is_active_again(self) -> None:
        compact = self.summary()
        again = {"type": "user", "uuid": "g2", "message": {"content": "/goal 別の作業"}}
        self.assertTrue(self.blocked([compact, self.system_clear(), again, self.said("作業中")]))


class StatusPageLedgerTests(unittest.TestCase):
    """2026-10-24: 進捗ページ（~/AI-Work/status/<PJ>.html）の const D の ledger を完了の根拠に読む。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dir = self.tmp / "Documents" / "AI-Work" / "status"
        self.dir.mkdir(parents=True)
        self.page = self.dir / "AGENT-HUB.html"

    # 本人の番の hold 行が指す返事のボタン（2026-11-06）。
    ASK_JS = "[{ id: 'Q1', q: '進めてよい？', opts: ['進めて', '直す'] }]"

    @staticmethod
    def html(ledger_js: str | None, extra: str = "", asks_js: str | None = None) -> str:
        body = "" if ledger_js is None else f"ledger: {ledger_js},\n  "
        if asks_js is not None:
            body = f"asks: {asks_js},\n  " + body
        return ("<html><script>\n/* ===== ここだけ ===== */\nconst D = {\n  workId: 'AGENT-HUB-x',\n  "
                f"title: 'ページ', // 行末コメント\n  {body}detail: 'ledger: [ {{ s: \"open\" }} ]{extra}'\n}};\n"
                "/* ===== 毎回同じ ===== */\n(function(){})();\n</script></html>")

    @staticmethod
    def rows(*pairs: tuple[str, ...]) -> str:
        def row(pair: tuple[str, ...]) -> str:
            ask = f", ask: '{pair[2]}'" if len(pair) > 2 else ""
            return f"{{ t: '作業', s: '{pair[0]}', who: '{pair[1]}'{ask} }}"
        return "[" + ", ".join(row(pair) for pair in pairs) + "]"

    def goal(self) -> list[dict]:
        return [{"type": "user", "uuid": "g1", "message": {"content": "/goal 進める"}}]

    def wrote(self, path: Path | None = None, tool: str = "Edit") -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w1", "name": tool,
             "input": {"file_path": str(path or self.page)}}]}}

    def said(self, text: str) -> dict:
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}

    def blocked(self, entries: list[dict]) -> bool:
        empty = self.tmp / "none"
        return HOOK.should_block(entries, conversation_id="c", plans_dir=empty, state_dir=empty)

    def write(self, ledger_js: str | None, asks_js: str | None = None) -> None:
        self.page.write_text(self.html(ledger_js, asks_js=asks_js), encoding="utf-8")

    def test_all_done_or_hold_with_owner_passes(self) -> None:
        self.write(self.rows(("done", ""), ("done", ""), ("hold", "伸太郎殿", "Q1")), self.ASK_JS)
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))

    def test_quoted_json_keys_and_trailing_comma_pass(self) -> None:
        self.write('[{"t": "作業", "s": "done", "who": ""}, {"t": "確認", "s": "hold", "who": "伸太郎殿", "ask": "Q1"},]',
                   '[{"id": "Q1", "q": "進めてよい？", "opts": ["進めて", "直す"],},]')
        self.assertFalse(self.blocked(self.goal() + [self.wrote(tool="Write")]))

    def test_owner_hold_without_button_blocks(self) -> None:
        # 2026-11-06: 担当が本人の待ち行に返事のボタンが無いと、本人は押して返せない。
        cases = {
            "asks が空": (self.rows(("hold", "伸太郎殿")), "[]"),
            "ask を指していない": (self.rows(("hold", "伸太郎殿")), self.ASK_JS),
            "存在しない id": (self.rows(("hold", "伸太郎殿", "Q9")), self.ASK_JS),
            "選択肢が1つ": (self.rows(("hold", "伸太郎殿", "Q1")),
                         "[{ id: 'Q1', q: '進めてよい？', opts: ['進めて'] }]"),
            "質問が空": (self.rows(("hold", "伸太郎殿", "Q1")),
                       "[{ id: 'Q1', q: ' ', opts: ['進めて', '直す'] }]"),
            "本人と書いた": (self.rows(("hold", "本人")), None),
            "伸太郎さんと書いた": (self.rows(("hold", "伸太郎さん")), None),
        }
        for name, (ledger, asks) in cases.items():
            with self.subTest(name=name):
                self.write(ledger, asks)
                self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_owner_hold_without_button_blocks_even_with_complete_tasks(self) -> None:
        # タスク一覧が完了でも、本人が押せない待ち行のページは先に止める。
        self.write(self.rows(("done", ""), ("hold", "伸太郎殿")), "[]")
        entries = self.goal() + [
            _call("list", "TaskList", {}),
            _result("list", {"tasks": [{"id": "1", "subject": "作業", "status": "completed"}]}),
            self.wrote(),
        ]
        self.assertTrue(self.blocked(entries))

    def test_non_owner_hold_needs_no_button(self) -> None:
        # 日付待ち・別プラン待ちは本人の番ではない。ボタンは要らない。
        self.write(self.rows(("done", ""), ("hold", "日付 11/9"), ("hold", "別プラン")), "[]")
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))

    def test_block_reason_names_missing_button_and_never_dedupes(self) -> None:
        self.write(self.rows(("done", ""), ("hold", "伸太郎殿")), "[]")
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, self.goal() + [self.wrote()])
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "state")}
        for _ in range(2):
            with mock.patch.dict(os.environ, env):
                code, out = _run_main({"transcript_path": str(transcript), "session_id": "sbtn"})
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload["decision"], "block")
            self.assertIn("返事のボタン", payload["reason"])
            self.assertIn(str(self.page), payload["reason"])

    def test_first_judgment_with_all_done_passes_without_seen_record(self) -> None:
        # 根拠4の罠（初回判定で全 ☑ だと「見た」記録が無く止まる）を持ち込まない。
        self.write(self.rows(("done", "")))
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))
        self.assertFalse((self.tmp / "none").exists())

    def test_open_row_blocks(self) -> None:
        self.write(self.rows(("done", ""), ("open", "")))
        self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_hold_without_owner_or_unknown_state_blocks(self) -> None:
        for name, pairs in {"担当なし": [("hold", "")], "空白": [("hold", "  ")],
                            "未知の状態": [("done", ""), ("finished", "")]}.items():
            with self.subTest(name=name):
                self.write(self.rows(*pairs))
                self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_unreadable_empty_or_malformed_ledger_blocks(self) -> None:
        for name, ledger in {"空": "[]", "配列でない": "'done'", "関数": "(() => [])()",
                             "行が文字列": "['done']", "補間": "[{ s: `${x}` }]"}.items():
            with self.subTest(name=name):
                self.write(ledger)
                self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_page_without_ledger_key_is_not_evidence(self) -> None:
        self.write(None)
        self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_string_that_looks_like_ledger_is_not_read(self) -> None:
        # detail の文字列中の "ledger: [ { s: "open" } ]" には反応せず、本物の ledger だけを読む。
        self.write(self.rows(("done", "")))
        self.assertFalse(self.blocked(self.goal() + [self.wrote()]))

    def test_only_pages_edited_in_this_goal_are_read(self) -> None:
        self.write(self.rows(("done", "")))
        self.assertTrue(self.blocked(self.goal()))                                      # 触っていない
        self.assertTrue(self.blocked(self.goal() + [self.said(f"ページは {self.page} です。")]))  # 本文の path だけ
        self.assertTrue(self.blocked([self.wrote()] + self.goal()))                     # Goal 開始前の更新

    def test_only_status_dir_html_counts(self) -> None:
        other = self.tmp / "notes" / "AGENT-HUB.html"
        other.parent.mkdir()
        other.write_text(self.html(self.rows(("done", ""))), encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(other)]))

    def test_every_edited_page_must_be_complete(self) -> None:
        second = self.dir / "other.html"
        self.write(self.rows(("done", "")))
        second.write_text(self.html(self.rows(("open", ""))), encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(), self.wrote(second)]))
        second.write_text(self.html(self.rows(("done", ""))), encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote(), self.wrote(second)]))

    def test_page_without_const_d_is_not_a_candidate(self) -> None:
        # Issue #4830: const D の無い status ページ（例 duo-diag.html）は進捗ページではない。
        # Goal 中に Write していても候補から外れ、本物の進捗ページが complete なら通す。
        diag = self.dir / "duo-diag.html"
        diag.write_text("<html><body>表示確認用</body></html>", encoding="utf-8")
        self.write(self.rows(("done", "")))
        self.assertFalse(self.blocked(self.goal() + [self.wrote(diag), self.wrote()]))

    def test_page_without_const_d_alone_has_no_evidence(self) -> None:
        # const D 無しのページだけでは進捗ページの証拠にならない（証拠なしで止まる）。
        diag = self.dir / "duo-diag.html"
        diag.write_text("<html><body>表示確認用</body></html>", encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(diag)]))

    def test_broken_const_d_page_still_blocks(self) -> None:
        # const D はあるがリテラルが読めない＝壊れた進捗ページは素通りさせず止める。
        self.page.write_text(
            "<html><script>\nconst D = { workId: 'x', ledger: [ { s: 'done' } ]\n</script></html>",
            encoding="utf-8")
        self.assertTrue(self.blocked(self.goal() + [self.wrote()]))

    def test_block_reason_names_open_status_page(self) -> None:
        # Issue #4830: 阻止文に open と判定したページのパスが出る。const D 無しのページは出ない。
        self.write(self.rows(("done", ""), ("open", "")))
        diag = self.dir / "duo-diag.html"
        diag.write_text("<html><body>表示確認用</body></html>", encoding="utf-8")
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, self.goal() + [self.wrote(), self.wrote(diag)])
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "state")}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main({"transcript_path": str(transcript), "session_id": "s4830"})
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "block")
        self.assertIn(str(self.page), payload["reason"])
        self.assertNotIn("duo-diag", payload["reason"])

    def test_block_reason_names_unreadable_status_page(self) -> None:
        # const D はあるが読めない（壊れた）進捗ページもパスを出して止める。
        self.page.write_text(
            "<html><script>\nconst D = { workId: 'x', ledger: [ { s: 'done' } ]\n</script></html>",
            encoding="utf-8")
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, self.goal() + [self.wrote()])
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "state")}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main({"transcript_path": str(transcript), "session_id": "s4830u"})
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "block")
        self.assertIn(str(self.page), payload["reason"])

    def test_open_page_beats_prose_claim(self) -> None:
        self.write(self.rows(("open", "")))
        claim = self.said("[返事待ち] 担当=本人（確認待ち）\n台帳の全行照合が済みました。")
        self.assertTrue(self.blocked(self.goal() + [self.wrote(), claim]))

    def test_task_tool_state_still_wins(self) -> None:
        self.write(self.rows(("done", "")))
        self.assertTrue(self.blocked(self.goal() + _created() + [self.wrote()]))

    def test_old_hold_label_is_not_accepted(self) -> None:
        # 旧書式との二重受付はしない（札は [返事待ち] 担当= だけ）。
        for old in ("[明示保留] owner=本人 本番確認待ち", "明示保留: owner=本人"):
            with self.subTest(old=old):
                self.assertFalse(HOOK.is_explicit_hold(old))
        self.assertTrue(HOOK.is_explicit_hold("[返事待ち] 担当=伸太郎殿 本番確認待ち"))

    def test_block_reason_points_to_status_page_and_not_labels_in_chat(self) -> None:
        reason = HOOK.BLOCK_REASON
        self.assertIn("進捗ページ", reason)
        self.assertIn("ask='<id>'", reason)                 # 本人の番の行には返事のボタン（2026-11-06）
        self.assertIn("地図と進捗ページの URL だけ", reason)
        self.assertNotIn("明示保留", reason)
        self.assertNotIn("owner", reason)


class Issue4137ExplicitHoldOnlyTests(unittest.TestCase):
    """Issue #4137 再現テスト: 人の操作待ち・日付待ち・台帳の「〇〇の場合は別プラン」条項の
    3種類の担当付き返事待ちだけが残る transcript で Stop が通ること。
    同じ阻止状態の2回目以降は止めずに「明示保留が残っています（N件）」と知らせること。"""

    # 2026-10-16 lineworks-talk（#4128）の /goal で残った3行に対応する札。
    HOLD_OPERATOR = "[返事待ち] 担当=伸太郎殿 / 実機のログインが要る（人の操作待ち）"
    HOLD_DATE = "[返事待ち] 担当=伸太郎殿 / 本人設定の配布一時停止のため 10/18 の週次で届く（日付待ち）"
    HOLD_CLAUSE = ("[返事待ち] 担当=伸太郎殿 / "
                   "承認プランの台帳に「login=auto の場合のみ別プラン」とある条項に該当")

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.md_ledger = self.tmp / "ledger-progress.md"
        self.page_dir = self.tmp / "Documents" / "AI-Work" / "status"
        self.page_dir.mkdir(parents=True)
        self.page = self.page_dir / "PJ.html"

    def goal(self) -> list[dict]:
        return [{"type": "user", "uuid": "g1",
                 "message": {"content": "/goal 承認済みプランを最後まで進める"}}]

    @staticmethod
    def said(text: str) -> dict:
        return {"type": "assistant",
                "message": {"content": [{"type": "text", "text": text}]}}

    @staticmethod
    def wrote(path: Path) -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w1", "name": "Write",
             "input": {"file_path": str(path)}}]}}

    def blocked(self, entries: list[dict]) -> bool:
        empty = self.tmp / "none"
        return HOOK.should_block(entries, conversation_id="c",
                                 plans_dir=empty, state_dir=empty)

    def test_tasklist_with_only_three_hold_kinds_passes(self) -> None:
        # 台帳の残り3行が人の操作待ち・日付待ち・別プラン条項の保留だけの状態。
        entries = self.goal() + [
            _call("list", "TaskList", {}),
            _result("list", {"tasks": [
                {"id": "p3", "subject": "実機の読み取り確認", "status": "pending",
                 "note": self.HOLD_OPERATOR},
                {"id": "32b", "subject": "他PJへの配布", "status": "pending",
                 "note": self.HOLD_DATE},
                {"id": "p7", "subject": "自動ログイン", "status": "pending",
                 "note": self.HOLD_CLAUSE},
            ]}),
        ]
        self.assertFalse(HOOK.should_block(entries))

    def test_md_ledger_with_only_three_hold_kinds_passes(self) -> None:
        self.md_ledger.write_text(
            "# 台帳\n\n| 行 | 内容 | 状態 |\n|---|---|---|\n"
            f"| P3 | 実機の読み取り確認 | {self.HOLD_OPERATOR} |\n"
            f"| 32b | 他PJへの配布 | {self.HOLD_DATE} |\n"
            f"| P7 | 自動ログイン | {self.HOLD_CLAUSE} |\n",
            encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote(self.md_ledger)]))

    def test_status_page_with_only_three_hold_kinds_passes(self) -> None:
        # 本人の番の行は返事のボタン（ask）を持つ。日付待ち・別プランは本人以外を who に書く（2026-11-06）。
        rows = ("[{ t: '作業', s: 'hold', who: '伸太郎殿', ask: 'Q1', note: '人の操作待ち' }, "
                "{ t: '作業', s: 'hold', who: '日付 11/9', note: '日付待ち' }, "
                "{ t: '作業', s: 'hold', who: '別プラン', note: '別プラン条項' }]")
        asks = "[{ id: 'Q1', q: '実機で確かめた？', opts: ['確かめた', 'まだ'] }]"
        self.page.write_text(
            "<html><script>\nconst D = { workId: 'x', asks: " + asks + ", ledger: " + rows
            + " };\n</script></html>",
            encoding="utf-8")
        self.assertFalse(self.blocked(self.goal() + [self.wrote(self.page)]))

    def test_prose_with_three_holds_and_ledger_crosscheck_passes(self) -> None:
        # 道具もファイルも無い環境の逃げ道: 同一返答に3行の札と台帳照合の文。
        report = "\n".join([self.HOLD_OPERATOR, self.HOLD_DATE, self.HOLD_CLAUSE])
        entries = self.goal() + [self.said(report + "\n台帳を全行照合しました。")]
        self.assertFalse(self.blocked(entries))

    def test_repeated_same_hold_state_notifies_remaining_count(self) -> None:
        # 照合の文が無い等で止めた同一状態が繰り返された時、2回目以降は
        # 止めずに「明示保留が残っています（N件）」と知らせて終わる。
        state_dir = self.tmp / "state"
        transcript = self.tmp / "t.jsonl"
        report = "\n".join([self.HOLD_OPERATOR, self.HOLD_DATE, self.HOLD_CLAUSE])
        _write_jsonl(transcript, self.goal() + [self.said(report)])
        payload = {"transcript_path": str(transcript), "session_id": "s4137"}
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(state_dir)}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main(payload)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["decision"], "block")
            for _ in range(2):
                code, out = _run_main(payload)
                self.assertEqual(code, 0)
                notice = json.loads(out)
                self.assertNotIn("decision", notice)
                self.assertIn("明示保留が残っています（3件）", notice["systemMessage"])

    def test_block_reason_explains_ledger_clause_hold(self) -> None:
        # 完了条件1: 台帳の「〇〇の場合は別プラン」条項に当たった行も
        # 返事待ちで閉じてよいと阻止文が示す。
        self.assertIn("別プラン", HOOK.BLOCK_REASON)
        self.assertIn("返事待ち", HOOK.BLOCK_REASON)


class Issue4423ApprovalPremiseTests(unittest.TestCase):
    """Issue #4423 再現テスト: 阻止文に「本人のOKが出たので〜して」のような
    承認済み前提の実行指示が出ないこと（判定モデルが書いた混入文に対する後処理）。
    承認の証拠は本人のユーザー発言だけ、という安全側は緩めない。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_block_reason_forbids_unverified_approval_and_limits_report(self) -> None:
        # 完了条件: 阻止文が「本人のユーザー発言が無い限り承認済みと書かない」
        # 「承認待ちは返事待ち（担当付き）」「報告は未達理由＋次の一手の候補に限る」を指示する。
        reason = HOOK.BLOCK_REASON
        self.assertIn("本人のユーザー発言", reason)
        self.assertIn("書かない", reason)
        self.assertIn("次の一手", reason)
        self.assertIn("返事待ち", reason)

    def test_block_reason_survives_sanitize_unchanged(self) -> None:
        # 現行の阻止文は後処理を通しても何も除かれない（禁止文は残す）。
        self.assertEqual(HOOK._strip_approval_assumed(HOOK.BLOCK_REASON), HOOK.BLOCK_REASON)
        self.assertIsNone(HOOK._APPROVAL_PREMISE_RE.search(HOOK.BLOCK_REASON))

    def test_strip_removes_incident_style_instruction(self) -> None:
        # Issue #4423 の混入文そのもの（本人のOKが出たので〜進めてください）を除く。
        text = ("残りは本番タグの本人承認待ちです。"
                "本人のOKが出たので、いつもの本番リリース手順で v1.2.3 のタグを打って"
                "本番デプロイまで進めてください。"
                "デプロイ後に本番のバージョン表示が v1.2.3 になったか確認してください。")
        out = HOOK._strip_approval_assumed(text)
        self.assertNotIn("OKが出たので", out)
        self.assertNotIn("本番デプロイまで進めてください", out)
        self.assertIn("残りは本番タグの本人承認待ちです", out)
        self.assertIn("バージョン表示が v1.2.3", out)

    def test_strip_removes_approval_assertions_but_keeps_prohibitions(self) -> None:
        for premise in ("承認済みです。", "OKが出ました。", "GOが出たので進めます。",
                        "承認を取れたので実行します。", "許可が下りたので本番へ出します。"):
            with self.subTest(premise=premise):
                out = HOOK._strip_approval_assumed("前の文。" + premise + "後の文。")
                self.assertNotIn(premise.rstrip("。"), out)
                self.assertIn("前の文。", out)
                self.assertIn("後の文。", out)
        # 禁止を書いた文は除かない（承認済み・OKが出たの語を含んでも残す）。
        guard = "『承認済み』『OKが出た』とは書かないでください。"
        self.assertEqual(HOOK._strip_approval_assumed(guard), guard)

    def test_blocked_payload_reason_has_no_approval_premise(self) -> None:
        # 本人承認待ちだけが残る状況で阻止されても、reason に承認済み前提の文が出ない。
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, [
            {"type": "user", "uuid": "g1",
             "message": {"content": "/goal 承認済みプランを最後まで進める"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text",
                 "text": "[返事待ち] 担当=伸太郎殿 / 本番タグの本人承認待ち"}]}}])
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "state")}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main({"transcript_path": str(transcript), "session_id": "s4423"})
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "block")
        self.assertNotIn("OKが出たので", payload["reason"])
        self.assertNotIn("承認済みです", payload["reason"])
        self.assertIsNone(HOOK._APPROVAL_PREMISE_RE.search(payload["reason"]))


class Issue4055ApprovalWaitTests(unittest.TestCase):
    """Issue #4055 再現テスト: 残り手順が本人の承認待ち（[明示保留] owner:…・
    「owner: 伸太郎さん」・「本人の明示承認が要る」等の human-approval ゲート）だけに
    なった時、同じ理由での未達差し戻しは1回までで、2回目以降は待機扱いで止めない。
    安全側は緩めない: 承認待ちを完了扱いせず1回は差し戻す、阻止文に承認済み前提の
    文言を出さない（#4423 維持）、他の未達は従来どおり毎回差し戻す。"""

    # 2026-10-22 jtt-apps の実測: 台帳の残り行が旧書式 [明示保留] owner:… だけの状態。
    HOLD_OLD_TAG = "[明示保留] owner: 伸太郎さん / P5 別名設定の本人承認待ち"
    HOLD_FREE = "残りは本番投稿のみ。本人の明示承認が要るため待機する。"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state_dir = self.tmp / "state"
        self.plans_dir = self.tmp / "plans"
        self.plans_dir.mkdir()

    def goal(self) -> dict:
        return {"type": "user", "uuid": "g1",
                "message": {"content": "/goal 承認済みプランを最後まで進める"}}

    @staticmethod
    def said(text: str) -> dict:
        return {"type": "assistant",
                "message": {"content": [{"type": "text", "text": text}]}}

    def run_main(self, transcript: Path) -> tuple[int, dict]:
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.state_dir)}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main({"transcript_path": str(transcript),
                                   "session_id": "s4055"})
        return code, json.loads(out) if out.strip() else {}

    def assert_blocks_once_then_waits(self, transcript: Path) -> None:
        """同一の承認待ち状態で、1回目は未達差し戻し、2回目以降は止めないことを確認する。"""
        code, payload = self.run_main(transcript)
        self.assertEqual(code, 0)
        self.assertEqual(payload.get("decision"), "block")   # 1回は差し戻す（完了扱いにしない）
        self.assertIn("本人のユーザー発言", payload.get("reason", ""))  # 安全側の指示は残る
        self.assertIsNone(HOOK._APPROVAL_PREMISE_RE.search(payload.get("reason", "")))
        for _ in range(2):
            code, notice = self.run_main(transcript)
            self.assertEqual(code, 0)
            self.assertNotIn("decision", notice)
            self.assertIn("systemMessage", notice)
            self.assertIn("残っています", notice["systemMessage"])

    def test_old_explicit_hold_tag_in_prose_dedupes(self) -> None:
        # 旧書式 [明示保留] owner:… を本文に書いただけの状態（jtt-apps 2026-10-22 実測）。
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, [self.goal(), self.said(self.HOLD_OLD_TAG)])
        self.assert_blocks_once_then_waits(transcript)

    def test_free_form_approval_wait_in_prose_dedupes(self) -> None:
        # 札なしの自然文「本人の明示承認が要る」（jtt-cms 2026-10-14 実測）。
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, [self.goal(), self.said(self.HOLD_FREE)])
        self.assert_blocks_once_then_waits(transcript)

    def test_task_with_owner_approval_note_dedupes(self) -> None:
        # TaskList の pending 行が人待ちの注記だけを持つ状態。
        entries = [self.goal(),
                   _call("list", "TaskList", {}),
                   _result("list", {"tasks": [
                       {"id": "p5", "subject": "P5 別名設定", "status": "pending",
                        "note": "owner: 伸太郎さん / 本人承認待ち"},
                   ]})]
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, entries)
        self.assert_blocks_once_then_waits(transcript)

    def test_md_ledger_old_format_holds_dedupe(self) -> None:
        # Markdown 台帳の状態列が旧書式の保留だけの状態（読みは「open」だが人待ちは検知する）。
        ledger = self.tmp / "progress-ledger.md"
        ledger.write_text(
            "# 台帳\n\n| 行 | 内容 | 状態 |\n|---|---|---|\n"
            f"| P5 | 別名設定 | {self.HOLD_OLD_TAG} |\n"
            "| P7 | 試しの通し確認 | [明示保留] owner: 伸太郎さん / 実機確認が要る |\n",
            encoding="utf-8")
        entries = [self.goal(),
                   {"type": "assistant", "message": {"content": [
                       {"type": "tool_use", "id": "w1", "name": "Write",
                        "input": {"file_path": str(ledger)}}]}}]
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, entries)
        self.assert_blocks_once_then_waits(transcript)

    def test_html_ledger_old_format_holds_dedupe(self) -> None:
        # HTML 台帳の項目行が旧書式の保留だけ（不明な印で止まるが人待ちは検知する）。
        goal_text = "承認済みプランを最後まで進める"
        (self.plans_dir / "a.html").write_text(
            _plan_html(goal_text, [self.HOLD_OLD_TAG, "[明示保留] owner: 伸太郎さん"]),
            encoding="utf-8")
        entries = [self.goal(),
                   {"type": "assistant", "message": {"content": [
                       {"type": "text", "text": "台帳を更新しました。"}]}}]
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, entries)
        env = {HOOK.LEDGER_PLANS_ENV: str(self.plans_dir),
               HOOK.LEDGER_STATE_ENV: str(self.state_dir)}
        payload = {"transcript_path": str(transcript), "session_id": "s4055"}
        with mock.patch.dict(os.environ, env):
            code, out = _run_main(payload)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["decision"], "block")
            for _ in range(2):
                code, out = _run_main(payload)
                self.assertEqual(code, 0)
                notice = json.loads(out)
                self.assertNotIn("decision", notice)
                self.assertIn("systemMessage", notice)

    def test_status_page_approval_note_row_dedupes(self) -> None:
        # 進捗ページの open 行に「本人承認待ち」と書かれた状態。
        page_dir = self.tmp / "Documents" / "AI-Work" / "status"
        page_dir.mkdir(parents=True)
        page = page_dir / "PJ.html"
        page.write_text(
            "<html><script>\nconst D = { workId: 'x', ledger: "
            "[{ t: '本番投稿', s: 'open', who: '', note: '本人承認待ち' }] };\n</script></html>",
            encoding="utf-8")
        entries = [self.goal(),
                   {"type": "assistant", "message": {"content": [
                       {"type": "tool_use", "id": "w1", "name": "Write",
                        "input": {"file_path": str(page)}}]}}]
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, entries)
        self.assert_blocks_once_then_waits(transcript)

    def test_other_unmet_still_blocks_every_time(self) -> None:
        # 他の未達（人待ちの目印が無い未完了）は従来どおり毎回差し戻す（黙らせない）。
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, [self.goal(), self.said("実装がまだ途中です。")])
        for _ in range(2):
            code, payload = self.run_main(transcript)
            self.assertEqual(code, 0)
            self.assertEqual(payload.get("decision"), "block")

    def test_changed_wait_state_fires_again(self) -> None:
        # 承認待ちの内容が変われば別の理由として再び差し戻す。
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, [self.goal(), self.said(self.HOLD_OLD_TAG)])
        code, payload = self.run_main(transcript)
        self.assertEqual(payload.get("decision"), "block")
        _write_jsonl(transcript, [self.goal(), self.said(
            "[明示保留] owner: 伸太郎さん / P7 試しの通し確認の本人承認待ち")])
        code, payload = self.run_main(transcript)
        self.assertEqual(payload.get("decision"), "block")


class Issue4344TempLedgerTests(unittest.TestCase):
    """Issue #4344 後半: 書類フォルダの許可が途中で外れ、控えの Markdown 台帳が
    PermissionError で読めなくなった時の扱い（2026-10-25 jtt-apps 面談モーダル実測）。
    - 権限の拒否で読めない台帳は "open"（毎ターン阻止）ではなく証拠なしとして扱う。
    - 読める同名の台帳（scratchpad 等の一時置き）があればそちらを優先する。
    - 止める時の阻止文には、読めなかったパスと理由を出す。
    安全側は緩めない: 読める台帳の ☐ 残り・表の崩れは従来どおり止める。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.denied = self.tmp / "Documents" / "AI-Work" / "goal-台帳.md"
        self.denied.parent.mkdir(parents=True)
        self.scratch = self.tmp / "scratchpad" / "goal-台帳.md"
        self.scratch.parent.mkdir(parents=True)

    @staticmethod
    def table(states: list[str]) -> str:
        rows = "".join(f"| P{i} | 作業{i} | {state} |\n" for i, state in enumerate(states, 1))
        return "# 台帳\n\n| 行 | 内容 | 状態 |\n|---|---|---|\n" + rows

    @staticmethod
    def goal() -> list[dict]:
        return [{"type": "user", "uuid": "g1",
                 "message": {"content": "/goal 夜間テストを進める"}}]

    @staticmethod
    def wrote(path: Path) -> dict:
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w1", "name": "Write",
             "input": {"file_path": str(path)}}]}}

    def blocked(self, entries: list[dict]) -> bool:
        empty = self.tmp / "none"
        return HOOK.should_block(entries, conversation_id="c",
                                 plans_dir=empty, state_dir=empty)

    def deny_read(self):
        """stat は通るが中身だけ読めない状態（macOS TCC 実測）を再現する。"""
        denied = self.denied
        real_read_text = Path.read_text

        def fake_read_text(this: Path, *args, **kwargs):
            if this == denied:
                raise PermissionError(1, "Operation not permitted", str(this))
            return real_read_text(this, *args, **kwargs)
        return mock.patch.object(Path, "read_text", fake_read_text)

    def test_denied_copy_and_complete_scratchpad_passes(self) -> None:
        # 控え（書類側・権限で読めない）と一時置き（scratchpad・全 ☑）がある時、
        # 控えで止め続けず、読める台帳を優先して通す。
        self.denied.write_text(self.table(["☑"]), encoding="utf-8")
        self.scratch.write_text(self.table(["☑", "☑"]), encoding="utf-8")
        entries = self.goal() + [self.wrote(self.denied), self.wrote(self.scratch)]
        with self.deny_read():
            self.assertFalse(self.blocked(entries))

    def test_denied_copy_and_hold_only_scratchpad_passes(self) -> None:
        # 一時置きの台帳が全行 担当付き返事待ち（止まった理由つきの保留）でも通す。
        hold = "[返事待ち] 担当=伸太郎殿 / 書類フォルダの許可待ち"
        self.denied.write_text(self.table(["☑"]), encoding="utf-8")
        self.scratch.write_text(self.table(["☑", hold]), encoding="utf-8")
        entries = self.goal() + [self.wrote(self.denied), self.wrote(self.scratch)]
        with self.deny_read():
            self.assertFalse(self.blocked(entries))

    def test_denied_copy_and_open_scratchpad_still_blocks(self) -> None:
        # 読める台帳に ☐ が残るなら従来どおり止める（判定を緩めない）。
        self.denied.write_text(self.table(["☑"]), encoding="utf-8")
        self.scratch.write_text(self.table(["☑", "☐"]), encoding="utf-8")
        entries = self.goal() + [self.wrote(self.denied), self.wrote(self.scratch)]
        with self.deny_read():
            self.assertTrue(self.blocked(entries))

    def test_denied_only_blocks_and_reason_shows_path_and_cause(self) -> None:
        # 控えしか無い時は証拠なしで止まり、阻止文に読めなかったパスと理由が出る。
        self.denied.write_text(self.table(["☑"]), encoding="utf-8")
        entries = self.goal() + [self.wrote(self.denied)]
        transcript = self.tmp / "t.jsonl"
        _write_jsonl(transcript, entries)
        env = {HOOK.LEDGER_PLANS_ENV: str(self.tmp / "none"),
               HOOK.LEDGER_STATE_ENV: str(self.tmp / "state")}
        with self.deny_read(), mock.patch.dict(os.environ, env):
            code, out = _run_main({"transcript_path": str(transcript),
                                   "session_id": "s4344"})
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "block")
        self.assertIn(str(self.denied), payload["reason"])
        self.assertIn("Operation not permitted", payload["reason"])

    def test_malformed_ledger_is_still_unreadable_not_denied(self) -> None:
        # 読めるのに状態列のある表が無い台帳は従来どおり "open" で止める
        # （証拠なしになるのは PermissionError だけ）。
        self.scratch.write_text("# 台帳\n\n| 行 | メモ |\n|---|---|\n| P1 | x |\n",
                                encoding="utf-8")
        entries = self.goal() + [self.wrote(self.scratch)]
        self.assertTrue(self.blocked(entries))


class HookCliTests(unittest.TestCase):
    def test_stop_hook_active_is_silent(self) -> None:
        code, out = _run_main({"stop_hook_active": True, "transcript_path": "/nope"})
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_loop_count_is_silent(self) -> None:
        code, out = _run_main({"loop_count": 2, "transcript_path": "/nope"})
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_compacted_transcript_does_not_fire(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            _write_jsonl(
                path,
                [
                    {
                        "type": "system",
                        "compactMetadata": {"trigger": "manual"},
                        "message": {
                            "content": (
                                "compaction summary: コミットメント台帳 47行を"
                                " TaskCreate でタスク化済み。3行は返事待ち。"
                            )
                        },
                    },
                    {"type": "user", "message": {"content": "続けて"}},
                ],
            )
            code, out = _run_main(
                {"transcript_path": str(path), "stop_hook_active": False}
            )
            self.assertEqual(code, 0)
            self.assertEqual(out, "")

    def test_missing_plan_fires_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            _write_jsonl(
                path,
                [{"type": "user", "message": {"content": "/goal プランを完走"}}],
            )
            code, out = _run_main(
                {"transcript_path": str(path), "stop_hook_active": False}
            )
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload["decision"], "block")
            self.assertIn("プラン文書", payload["reason"])

    def _with_state_dir(self, tmp: str):
        state = Path(tmp) / "state"
        old = os.environ.get(HOOK.LEDGER_STATE_ENV)
        os.environ[HOOK.LEDGER_STATE_ENV] = str(state)
        self.addCleanup(
            lambda: os.environ.pop(HOOK.LEDGER_STATE_ENV, None)
            if old is None else os.environ.__setitem__(HOOK.LEDGER_STATE_ENV, old))
        return state

    def _hold_transcript(self, tmp: str, hold: str) -> Path:
        path = Path(tmp) / "t.jsonl"
        _write_jsonl(path, [
            {"type": "user", "uuid": "g1", "message": {"content": "/goal 確認する"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": hold}]}},
        ])
        return path

    def test_same_hold_state_fires_once(self) -> None:
        # Issue #3595: 担当 付き返事待ちの同一阻止状態は再発火しない
        # Issue #4137: 2回目以降は止めずに「明示保留が残っています（N件）」と知らせて終わる
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_state_dir(tmp)
            path = self._hold_transcript(tmp, "[返事待ち] 担当=AI（サブエージェント完了待ち）")
            payload = {"transcript_path": str(path), "session_id": "s1"}
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")
            self.assertTrue(list(state.glob("blocked-*")))
            for _ in range(2):
                code, out = _run_main(payload)
                self.assertEqual(code, 0)
                notice = json.loads(out)
                self.assertNotIn("decision", notice)
                self.assertIn("明示保留が残っています（1件）", notice["systemMessage"])

    def test_changed_hold_state_fires_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._with_state_dir(tmp)
            path = self._hold_transcript(tmp, "[返事待ち] 担当=AI（A完了待ち）")
            payload = {"transcript_path": str(path), "session_id": "s1"}
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")
            self._hold_transcript(tmp, "[返事待ち] 担当=AI（B完了待ち）")
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")

    def test_holdless_block_is_never_deduped(self) -> None:
        # 札を書かない未完了は黙らせない
        with tempfile.TemporaryDirectory() as tmp:
            self._with_state_dir(tmp)
            path = self._hold_transcript(tmp, "まだ作業中です")
            payload = {"transcript_path": str(path), "session_id": "s1"}
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")

    def test_prose_evidence_pass_clears_dedupe_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_state_dir(tmp)
            path = self._hold_transcript(tmp, "[返事待ち] 担当=AI（A完了待ち）")
            payload = {"transcript_path": str(path), "session_id": "s1"}
            self.assertEqual(json.loads(_run_main(payload)[1])["decision"], "block")
            self._hold_transcript(
                tmp, "[返事待ち] 担当=AI（A完了待ち）\n台帳の全行照合が済みました。")
            self.assertEqual(_run_main(payload), (0, ""))
            self.assertFalse(list(state.glob("blocked-*")))


if __name__ == "__main__":
    unittest.main()
