#!/usr/bin/env bash
# [2026-11-02][test] block-physical-pointer.sh の判定表。
# ask（確認を出す）/ deny（確認が出せない動かし方で止める）/ pass（何も出さず exit 0）を固定する。
set -uo pipefail

SCRIPT="$(cd "$(dirname "$0")" && pwd)/block-physical-pointer.sh"
PASS=0
FAIL=0

# payload 生成: tool_name / tool_input の command（空なら tool_input は {}）/ permission_mode
mk_payload() {
  python3 -c '
import json, sys
tool_name, command, mode = sys.argv[1], sys.argv[2], sys.argv[3]
data = {"tool_name": tool_name, "tool_input": {"command": command} if command else {}}
if mode:
    data["permission_mode"] = mode
print(json.dumps(data, ensure_ascii=False))
' "$1" "$2" "$3"
}

# 判定: $1=名前 $2=期待(ask|deny|pass) $3=payload $4=環境変数の前置き（任意, 例 "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"）
expect_decision() {
  local name="$1"
  local expect="$2"
  local payload="$3"
  local envset="${4:-}"
  local out rc
  if [ -n "$envset" ]; then
    out="$(printf '%s' "$payload" | env "$envset" bash "$SCRIPT" 2>&1)" || true
    printf '%s' "$payload" | env "$envset" bash "$SCRIPT" >/dev/null 2>&1; rc=$?
  else
    out="$(printf '%s' "$payload" | bash "$SCRIPT" 2>&1)" || true
    printf '%s' "$payload" | bash "$SCRIPT" >/dev/null 2>&1; rc=$?
  fi
  if [ "$rc" -ne 0 ]; then
    printf '[FAIL] %s: exit %s (%s)\n' "$name" "$rc" "$out"
    FAIL=$((FAIL + 1))
    return
  fi
  if OUT="$out" EXPECT="$expect" python3 - <<'PY'
import json
import os
import sys

out = os.environ["OUT"]
expect = os.environ["EXPECT"]
if expect == "pass":
    sys.exit(0 if out.strip() == "" else 1)

try:
    data = json.loads(out)
except Exception as exc:
    print(f"invalid json: {exc}", file=sys.stderr)
    sys.exit(1)

payload = data.get("hookSpecificOutput", {})
if payload.get("hookEventName") != "PreToolUse":
    sys.exit(1)
if payload.get("permissionDecision") != expect:
    sys.exit(1)
if not payload.get("permissionDecisionReason", "").strip():
    sys.exit(1)
if "reason" in payload:
    sys.exit(1)
PY
  then
    printf '[PASS] %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '[FAIL] %s: %s\n' "$name" "$out"
    FAIL=$((FAIL + 1))
  fi
}

# --- ask: 確認を出す（通常モード） ---
expect_decision "computer-use left_click default -> ask" ask \
  "$(mk_payload mcp__computer-use__left_click "" default)"
expect_decision "remote-devices computer_screenshot default -> ask" ask \
  "$(mk_payload mcp__remote-devices__computer_screenshot "" default)"
expect_decision "agent-desktop click --headed default -> ask" ask \
  "$(mk_payload Bash "agent-desktop click @e3 --headed" default)"
expect_decision "npx agent-desktop snapshot --headed default -> ask" ask \
  "$(mk_payload Bash "npx agent-desktop snapshot --headed" default)"
expect_decision "agent-desktop after cd && default -> ask" ask \
  "$(mk_payload Bash "cd /tmp && agent-desktop click @e3 --headed" default)"
expect_decision "bash -c quoted agent-desktop --headed default -> ask" ask \
  "$(mk_payload Bash "bash -c \"agent-desktop click @e3 --headed\"" default)"
expect_decision "bash -c unquoted agent-desktop --headed default -> ask" ask \
  "$(mk_payload Bash "bash -c agent-desktop click @e3 --headed" default)"
expect_decision "agent-desktop --headed without permission_mode -> ask" ask \
  "$(mk_payload Bash "agent-desktop click @e3 --headed" "")"

# --- deny: 確認が出せない動かし方（bypassPermissions / dontAsk / Codex 強制） ---
expect_decision "computer-use left_click bypassPermissions -> deny" deny \
  "$(mk_payload mcp__computer-use__left_click "" bypassPermissions)"
expect_decision "computer-use left_click dontAsk -> deny" deny \
  "$(mk_payload mcp__computer-use__left_click "" dontAsk)"
expect_decision "remote-devices computer_screenshot dontAsk -> deny" deny \
  "$(mk_payload mcp__remote-devices__computer_screenshot "" dontAsk)"
expect_decision "agent-desktop click --headed bypassPermissions -> deny" deny \
  "$(mk_payload Bash "agent-desktop click @e3 --headed" bypassPermissions)"
expect_decision "agent-desktop click --headed dontAsk -> deny" deny \
  "$(mk_payload Bash "agent-desktop click @e3 --headed" dontAsk)"
expect_decision "FORCE_DENY=1 agent-desktop --headed default -> deny" deny \
  "$(mk_payload Bash "agent-desktop click @e3 --headed" default)" \
  "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"
expect_decision "FORCE_DENY=1 computer-use default -> deny" deny \
  "$(mk_payload mcp__computer-use__left_click "" default)" \
  "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"
# [2026-11-02] Codex レビュー指摘: Kimi の Shell 経路と echo <(...) のすり抜け
expect_decision "Shell agent-desktop --headed default -> ask" ask \
  "$(mk_payload Shell "agent-desktop click @e3 --headed" default)"
expect_decision "FORCE_DENY=1 Shell agent-desktop --headed -> deny" deny \
  "$(mk_payload Shell "agent-desktop click @e3 --headed" default)" \
  "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"
expect_decision "echo <(agent-desktop --headed) default -> ask" ask \
  "$(mk_payload Bash "echo <(agent-desktop click @e3 --headed)" default)"
expect_decision "FORCE_DENY=1 echo >(agent-desktop --headed) -> deny" deny \
  "$(mk_payload Bash "echo >(agent-desktop click @e3 --headed)" default)" \
  "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"

# --- pass: カーソルを動かさない道具・文字列は何も出さない ---
expect_decision "kimi-cu click passes" pass \
  "$(mk_payload mcp__kimi-cu__click "" default)"
expect_decision "kimi-cu click bypassPermissions passes" pass \
  "$(mk_payload mcp__kimi-cu__click "" bypassPermissions)"
expect_decision "kimi-webbridge navigate passes" pass \
  "$(mk_payload mcp__kimi-webbridge__navigate "" default)"
expect_decision "agent-desktop click without --headed passes" pass \
  "$(mk_payload Bash "agent-desktop click @e3" default)"
expect_decision "playwright test --headed passes" pass \
  "$(mk_payload Bash "npx playwright test --headed" default)"
expect_decision "echo of agent-desktop --headed text passes" pass \
  "$(mk_payload Bash "echo \"--headed agent-desktop の説明\"" default)"
expect_decision "agent-desktop-like word with --headed passes" pass \
  "$(mk_payload Bash "my-agent-desktop-tool --headed" default)"
expect_decision "non-target Bash passes" pass \
  "$(mk_payload Bash "git status" default)"
expect_decision "unrelated mcp tool passes" pass \
  "$(mk_payload mcp__plugin_chrome-devtools-mcp_chrome-devtools__click "" default)"
expect_decision "broken JSON passes (exit 0, no output)" pass \
  '{not json'
expect_decision "empty stdin passes (exit 0, no output)" pass ""

# [2026-11-06] 本人の画面を変える agent-desktop 命令（--headed なし）
Q="'"
B_PRESS_NOTARGET="agent-desktop batch ${Q}[{\"command\":\"click\",\"args\":{\"ref_id\":\"@e1\"}},{\"command\":\"press\",\"args\":{\"combo\":\"tab\"}}]${Q}"
B_PRESS_OK="agent-desktop batch ${Q}[{\"command\":\"press\",\"args\":{\"combo\":\"tab\",\"app\":\"X\"}}]${Q}"
B_PRESS_CMD="agent-desktop batch ${Q}[{\"command\":\"press\",\"args\":{\"combo\":\"cmd+c\",\"app\":\"X\"}}]${Q}"
B_FOCUS="agent-desktop batch ${Q}[{\"command\":\"focus-window\",\"args\":{\"app\":\"X\"}}]${Q}"
B_ACTIVATE="agent-desktop batch ${Q}[{\"command\":\"launch\",\"args\":{\"app\":\"X\",\"activate\":true}}]${Q}"
B_TYPE_OK="agent-desktop batch ${Q}[{\"command\":\"type\",\"args\":{\"ref_id\":\"@e2\",\"text\":\"a (b) ; c | d\"}}]${Q} --stop-on-error"
B_TYPE_CLOSE="agent-desktop batch ${Q}[{\"command\":\"type\",\"args\":{\"ref_id\":\"@e2\",\"text\":\"x; y\"}},{\"command\":\"close-app\",\"args\":{\"app\":\"X\"}}]${Q}"
B_OK_TRAILING="$B_PRESS_OK && echo [done]"
B_VAR="agent-desktop batch \"\$STEPS\" --stop-on-error"
B_SUBST="agent-desktop batch \"\$(cat steps.json)\""
B_VAR_LATER_JSON="agent-desktop batch \"\$STEPS\"; echo ${Q}[]${Q}"
B_VAR_NEWLINE_JSON="agent-desktop batch \"\$STEPS\"
echo ${Q}[]${Q}"
B_OPTS_FOCUS="env A=1 agent-desktop --session s batch --timeout-ms 500 \"[{\\\"command\\\":\\\"focus-window\\\",\\\"args\\\":{\\\"app\\\":\\\"X\\\"}}]\""
B_DQ_VAR_COMBO="agent-desktop batch \"[{\\\"command\\\":\\\"press\\\",\\\"args\\\":{\\\"combo\\\":\\\"\$COMBO\\\",\\\"app\\\":\\\"X\\\"}}]\""
B_DQ_VAR_CMD="agent-desktop batch \"[{\\\"command\\\":\\\"\$ACTION\\\",\\\"args\\\":{\\\"app\\\":\\\"X\\\"}}]\""
B_OVERLAY="agent-desktop batch ${Q}[{\"command\":\"cursor-overlay\",\"args\":{\"command\":\"enable\"}}]${Q}"

# --- ask: 前面・窓・クリップボード・キーを変える命令 ---
for cmd in \
  "agent-desktop focus-window --app Orca" \
  "agent-desktop press cmd+s" \
  "agent-desktop press cmd+s --app Orca" \
  "agent-desktop press shift+cmd+c --app Orca" \
  "agent-desktop press ctrl+shift+z --window-id=w-1" \
  "agent-desktop --session s1 press tab" \
  "agent-desktop press return && agent-desktop snapshot --app Finder" \
  "agent-desktop launch Orca --activate" \
  "agent-desktop clipboard-set -- --help" \
  "agent-desktop clipboard-clear" \
  "agent-desktop permissions --guide" \
  "agent-desktop permissions --request" \
  "agent-desktop cursor-overlay enable" \
  "agent-desktop --session s1 cursor-overlay enable --agent-id a1" \
  "$B_OVERLAY" \
  "cd /tmp && agent-desktop maximize --app X" \
  "bash -c \"agent-desktop focus-window --app X\"" \
  "bash -lc \"agent-desktop focus-window --app Orca\"" \
  "zsh -ec \"agent-desktop clipboard-clear\"" \
  "npx agent-desktop close-app Orca" \
  "/Users/shintaro/.npm-global/bin/agent-desktop minimize --app X" \
  "echo <(agent-desktop focus-window)" \
  "$B_PRESS_NOTARGET" \
  "$B_PRESS_CMD" \
  "$B_FOCUS" \
  "$B_ACTIVATE" \
  "$B_TYPE_CLOSE" \
  "$B_VAR" \
  "$B_SUBST" \
  "$B_VAR_LATER_JSON" \
  "$B_VAR_NEWLINE_JSON" \
  "$B_OPTS_FOCUS" \
  "$B_DQ_VAR_COMBO" \
  "$B_DQ_VAR_CMD" \
  "npx -y agent-desktop focus-window --app X" \
  "env -u DEBUG agent-desktop focus-window --app X" \
  "sudo -u bob agent-desktop clipboard-clear" \
  "agent-desktop --session \"s;1\" focus-window --app X" \
  "agent-desktop \"\$SUB\" --app X" \
  "agent-desktop press \"\$(echo cmd+q)\" --app X"; do
  expect_decision "disruptive default -> ask: $cmd" ask "$(mk_payload Bash "$cmd" default)"
done
expect_decision "Shell agent-desktop focus-window default -> ask" ask \
  "$(mk_payload Shell "agent-desktop focus-window --app Orca" default)"

# --- deny: 確認が出せない動かし方 ---
expect_decision "agent-desktop focus-window bypassPermissions -> deny" deny \
  "$(mk_payload Bash "agent-desktop focus-window --app Orca" bypassPermissions)"
expect_decision "agent-desktop press cmd+c --app dontAsk -> deny" deny \
  "$(mk_payload Bash "agent-desktop press cmd+c --app Orca" dontAsk)"
expect_decision "FORCE_DENY=1 agent-desktop clipboard-set -> deny" deny \
  "$(mk_payload Bash "agent-desktop clipboard-set hello" default)" \
  "BLOCK_PHYSICAL_POINTER_FORCE_DENY=1"
expect_decision "batch focus-window bypassPermissions -> deny" deny \
  "$(mk_payload Bash "$B_FOCUS" bypassPermissions)"

# --- pass: 背面のまま読む・押す命令と、文中の語 ---
for cmd in \
  "agent-desktop press return --app Orca" \
  "agent-desktop press shift+tab --window-id=w-1" \
  "agent-desktop --session=s1 press tab --app X" \
  "agent-desktop press tab --app cmd+Tools" \
  "agent-desktop snapshot --app Orca" \
  "agent-desktop launch Orca" \
  "agent-desktop focus-window --help" \
  "agent-desktop clipboard-get" \
  "agent-desktop permissions" \
  "agent-desktop cursor-overlay disable" \
  "agent-desktop cursor-overlay --help" \
  "grep -n \"agent-desktop press\" SKILL.md" \
  "git commit -m \"agent-desktop focus-window を止める\"" \
  "grep -n \"agent-desktop batch [\" x" \
  "echo \"agent-desktop focus-window の説明\"" \
  "$B_PRESS_OK" \
  "$B_TYPE_OK" \
  "$B_OK_TRAILING" \
  "npx -y agent-desktop snapshot --app X" \
  "agent-desktop --session \"s;1\" snapshot --app X" \
  "agent-desktop type @e2 \"\$MSG\""; do
  expect_decision "background default -> pass: $cmd" pass "$(mk_payload Bash "$cmd" default)"
done

# --- 理由文の案内が理由別になっていること ---
expect_reason_contains() {
  local name="$1" needle="$2" payload="$3" out
  out="$(printf '%s' "$payload" | bash "$SCRIPT" 2>&1)" || true
  if OUT="$out" NEEDLE="$needle" python3 -c '
import json, os, sys
r = json.loads(os.environ["OUT"])["hookSpecificOutput"]["permissionDecisionReason"]
sys.exit(0 if os.environ["NEEDLE"] in r else 1)' 2>/dev/null; then
    printf '[PASS] %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '[FAIL] %s: %s\n' "$name" "$out"
    FAIL=$((FAIL + 1))
  fi
}
expect_reason_contains "no-target press reason suggests --app" "--app か --window-id" \
  "$(mk_payload Bash "agent-desktop press tab" default)"
expect_reason_contains "cmd press reason suggests ref ops" "ref の操作" \
  "$(mk_payload Bash "agent-desktop press cmd+c --app Orca" default)"
expect_reason_contains "focus-window reason suggests snapshot --app" "snapshot --app" \
  "$(mk_payload Bash "agent-desktop focus-window --app Orca" default)"
expect_reason_contains "unreadable batch reason asks for inline JSON" "直接書いて" \
  "$(mk_payload Bash "$B_VAR" default)"

# --- 設定断片が JSON として読めること ---
for cfg in \
  "$(cd "$(dirname "$0")/.." && pwd)/settings/block-physical-pointer.json" \
  "$(cd "$(dirname "$0")/.." && pwd)/settings-codex/block-physical-pointer.json"; do
  name="settings JSON loads: $(basename "$(dirname "$cfg")")/$(basename "$cfg")"
  if python3 -c 'import json,sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$cfg" 2>/dev/null; then
    printf '[PASS] %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '[FAIL] %s\n' "$name"
    FAIL=$((FAIL + 1))
  fi
done

TOTAL=$((PASS + FAIL))
printf '\n=== block-physical-pointer.test.sh: %d/%d PASS ===\n' "$PASS" "$TOTAL"

if [ "$FAIL" -gt 0 ]; then
  exit 1
fi
exit 0
