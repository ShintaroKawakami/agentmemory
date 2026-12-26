#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/gbrain-recall-preflight.sh"

# [2026-10-04][fix] grep -q の早期終了で echo が SIGPIPE にならないよう、
# here-string で出力を渡す。案内文が長くなっても誤検知で回帰を止めない。
# 他案不採用: pipefail の無効化は本当のパイプ失敗まで見逃すため採らない。

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

run_hook() {
  local prompt="$1"
  # [2026-11-18][feat] Issue #5142: concurrent-claude 検知は実プロセスを見るため、
  # 既存テストの hermetic 性を保つため無効化する（本機能の試験は末尾の専用節で行う）。
  printf '{"user_prompt": "%s"}' "$prompt" | AGENT_HUB_CONCURRENT_CLAUDE_DISABLE=1 bash "$HOOK"
}

# [2026-10-30][feat] 現在日時の1行は発火語に関係なく毎回出る。それ以外（preflight 本体）は無音のまま。
NOW_LINE_RE='^現在日時: [0-9]{4}-[0-9]{2}-[0-9]{2}（(月|火|水|木|金|土|日)）[0-9]{2}:[0-9]{2} JST'
only_now_line() {
  # 現在日時の1行だけで、preflight 本体が出ていないことを確かめる
  local out="$1"
  [ "$(wc -l <<< "$out" | tr -d ' ')" = "1" ] || return 1
  grep -qE "$NOW_LINE_RE" <<< "$out" || return 1
  ! grep -q "gbrain-recall preflight:" <<< "$out"
}

normal_output="$(run_hook "今日は天気だけ確認")"
only_now_line "$normal_output" || fail "通常プロンプトは現在日時の1行だけであるべき: $normal_output"

# 日付と曜日が date コマンドの値と一致する（日本語曜日は %u から）
expected_wd="$(TZ=Asia/Tokyo LC_ALL=C date +%u)"
expected_date="$(TZ=Asia/Tokyo LC_ALL=C date +%Y-%m-%d)"
case "$expected_wd" in 1) wd=月;; 2) wd=火;; 3) wd=水;; 4) wd=木;; 5) wd=金;; 6) wd=土;; 7) wd=日;; esac
grep -q "現在日時: ${expected_date}（${wd}）" <<< "$normal_output" \
  || fail "現在日時が date の値と合わない（期待 ${expected_date}（${wd}））: $normal_output"

fix_both_output="$(run_hook "修正して")"
grep -qE "$NOW_LINE_RE" <<< "$fix_both_output" || fail "発火語ありでも現在日時の1行が出る: $fix_both_output"
grep -q "My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手" <<< "$fix_both_output" \
  || fail "修正プロンプトで両方の案内が出ない: $fix_both_output"

think_both_output="$(run_hook "どう思う？")"
grep -q "My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手" <<< "$think_both_output" \
  || fail "どう思うプロンプトで両方の案内が出ない: $think_both_output"

bug_output="$(run_hook "このAPIのバグを直して")"
grep -q "My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手" <<< "$bug_output" \
  || fail "直してを含むバグ修正プロンプトで両方の案内が出ない: $bug_output"

business_output="$(run_hook "この施策について相談したい")"
grep -q "My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手" <<< "$business_output" \
  || fail "相談プロンプトで両方の案内が出ない: $business_output"

tech_only_output="$(run_hook "なぜこのエラーが出るか調べて")"
grep -q "My GBrainでsource tech-gbrain-shared を検索してから着手" <<< "$tech_only_output" \
  || fail "純粋な障害調査プロンプトで tech-gbrain 案内が出ない: $tech_only_output"
grep -q "両方を検索" <<< "$tech_only_output" \
  && fail "純粋な障害調査プロンプトで両方案内が出てはいけない: $tech_only_output"

force_output="$(printf '{"user_prompt": "ただの雑談"}' | GBRAIN_RECALL_PREFLIGHT_FORCE=1 AGENT_HUB_CONCURRENT_CLAUDE_DISABLE=1 bash "$HOOK")"
grep -q "gbrain-recall preflight:" <<< "$force_output" || fail "FORCE時の preflight が出ない: $force_output"
grep -q "該当キーワードなし" <<< "$force_output" || fail "FORCE時に無該当メッセージが出ない: $force_output"

for status in AVAILABLE NOT_SELECTED RUNTIME_UNAVAILABLE UNPROVEN; do
  grep -q "$status" <<< "$fix_both_output" \
    || fail "availability status $status の案内が出ない: $fix_both_output"
done
grep -q "catalog 探索・MCP tool 呼出しは自動実行しない" <<< "$fix_both_output" \
  || fail "hookが自動探索・自動呼出しをしない案内を出さない: $fix_both_output"
grep -q "tool-availability-resolution.md" <<< "$fix_both_output" \
  || fail "共通availability ruleへの参照が出ない: $fix_both_output"

# --- [2026-09-26][feat] 出パンダ区分・権限リマインダー（独立 policy） ---------------------

depanda_hit_output="$(run_hook "リーダーだけが使える権限にしたい")"
grep -q "区分・権限の正本は出パンダ。スキル depanda-staff-roles を読んでから進める。" <<< "$depanda_hit_output" \
  || fail "区分・権限プロンプトで depanda-staff-roles 案内が出ない: $depanda_hit_output"

depanda_nohit_output="$(run_hook "今日は天気だけ確認")"
only_now_line "$depanda_nohit_output" \
  || fail "無関係なプロンプトで depanda-staff-roles 案内が出てはいけない: $depanda_nohit_output"

depanda_missing_json_output="$(DEPANDA_ROLES_POLICY_PATH=/tmp/does-not-exist-depanda-roles-policy.json run_hook "権限を変えたい")"
only_now_line "$depanda_missing_json_output" \
  || fail "depanda-roles-policy.json が無い時は無言で終わるべき: $depanda_missing_json_output"

grep -q "depanda-staff-roles" <<< "$fix_both_output" \
  && fail "既存の相談・判断プロンプトで depanda-staff-roles 案内が意図せず出ている: $fix_both_output"

# --- [2026-11-02][feat] 説明の依頼の案内（独立 policy） ----------------------------------

EXPLAIN_MSG_RE="説明の依頼: 先に My GBrain『分かりやすいのレパートリー』を読む"

explain_hit_output="$(run_hook "やった内容をわかりやすくビフォーアフターで教えて")"
grep -q "$EXPLAIN_MSG_RE" <<< "$explain_hit_output" \
  || fail "説明の依頼プロンプトで説明の案内が出ない: $explain_hit_output"

explain_plain_output="$(run_hook "これを分かりやすくまとめて")"
grep -q "$EXPLAIN_MSG_RE" <<< "$explain_plain_output" \
  || fail "「分かりやすく」だけの依頼で説明の案内が出ない: $explain_plain_output"

# [2026-11-07][fix] 形容詞の「分かりやすい」と苦情の「わかりづらい」でも案内が出ること（以前は「分かりやすく」だけだった）
for explain_prompt in "分かりやすいHTMLで見せて" "分かりやすい内容にして" "わかりやすいページにして" "この説明わかりづらい"; do
  explain_adj_output="$(run_hook "$explain_prompt")"
  grep -q "$EXPLAIN_MSG_RE" <<< "$explain_adj_output" \
    || fail "「$explain_prompt」で説明の案内が出ない: $explain_adj_output"
done

explain_nohit_output="$(run_hook "今日の天気を教えて")"
only_now_line "$explain_nohit_output" \
  || fail "「教えて」だけの依頼で説明の案内が出てはいけない: $explain_nohit_output"

explain_missing_json_output="$(EXPLAIN_VISUAL_POLICY_PATH=/tmp/does-not-exist-explain-visual-policy.json run_hook "分かりやすく説明して修正して")"
grep -q "$EXPLAIN_MSG_RE" <<< "$explain_missing_json_output" \
  && fail "explain-visual-policy.json が無い時に説明の案内が出てはいけない: $explain_missing_json_output"
grep -q "My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手" <<< "$explain_missing_json_output" \
  || fail "台帳が無い時も既存の相談・判断の案内は変わってはいけない: $explain_missing_json_output"

grep -q "$EXPLAIN_MSG_RE" <<< "$fix_both_output" \
  && fail "既存の相談・判断プロンプトで説明の案内が意図せず出ている: $fix_both_output"

# --- [2026-11-18][feat] Issue #5142: 同じ cwd の別 claude 検知（1回だけ通知・fail-open） -----

CC_TMP="$(mktemp -d "${TMPDIR:-/tmp}/concurrent-claude-test.XXXXXX")"
CC_WORK="$CC_TMP/work"
CC_OTHER="$CC_TMP/other"
mkdir -p "$CC_WORK" "$CC_OTHER"
CC_TABLE="$CC_TMP/table.tsv"
CC_CACHE="$CC_TMP/cache"

run_hook_cc() {
  # session_id・cwd・プロセス表を制御して concurrent-claude 判定だけを試す。
  # プロセス表は hook 内の実 ps/lsof 呼出しを差し替える TSV フィクスチャ。
  local session="$1"
  printf '{"user_prompt": "確認して", "session_id": "%s", "cwd": "%s"}' "$session" "$CC_WORK" \
    | AGENT_HUB_CONCURRENT_CLAUDE_TABLE="$CC_TABLE" \
      AGENT_HUB_CONCURRENT_CLAUDE_SELF_PID=200 \
      AGENT_HUB_CONCURRENT_CLAUDE_CACHE="$CC_CACHE" \
      bash "$HOOK"
}

# 1) 同じ cwd に別 claude（親が違う）がいる → 知らせが出る・同じセッションでは1回だけ・別セッションにも出る
{
  printf '1\t0\tlaunchd\t\n'
  printf '50\t1\tzsh\t\n'
  printf '100\t1\tclaude\t%s\n' "$CC_WORK"
  printf '200\t100\tbash\t\n'
  printf '300\t50\tclaude\t%s\n' "$CC_WORK"
} > "$CC_TABLE"

cc_first="$(run_hook_cc sess-fork)"
grep -q "concurrent-claude notice:" <<< "$cc_first" \
  || fail "同じ cwd の別 claude がいるのに知らせが出ない: $cc_first"
grep -q "ListAgents" <<< "$cc_first" \
  || fail "ListAgents の案内が出ない: $cc_first"
grep -q "SendMessage" <<< "$cc_first" \
  || fail "SendMessage の案内が出ない: $cc_first"

cc_second="$(run_hook_cc sess-fork)"
! grep -q "concurrent-claude notice:" <<< "$cc_second" \
  || fail "同じセッションで2回目の知らせが出てはいけない: $cc_second"

cc_other_session="$(run_hook_cc sess-original)"
grep -q "concurrent-claude notice:" <<< "$cc_other_session" \
  || fail "別セッションには別に1回知らせが出るべき: $cc_other_session"

# 2) 自分だけ（別 cwd の claude はいても関係ない）→ 出ない
{
  printf '1\t0\tlaunchd\t\n'
  printf '50\t1\tzsh\t\n'
  printf '100\t1\tclaude\t%s\n' "$CC_WORK"
  printf '200\t100\tbash\t\n'
  printf '600\t50\tclaude\t%s\n' "$CC_OTHER"
} > "$CC_TABLE"
cc_solo="$(run_hook_cc sess-solo)"
! grep -q "concurrent-claude notice:" <<< "$cc_solo" \
  || fail "自分だけ・別 cwd の時は出てはいけない: $cc_solo"

# 3) 自分の子プロセス（サブエージェント）と、親が同じプロセスは数えない → 出ない
{
  printf '1\t0\tlaunchd\t\n'
  printf '100\t1\tclaude\t%s\n' "$CC_WORK"
  printf '200\t100\tbash\t\n'
  printf '400\t100\tclaude\t%s\n' "$CC_WORK"
  printf '500\t1\tclaude\t%s\n' "$CC_WORK"
} > "$CC_TABLE"
cc_family="$(run_hook_cc sess-family)"
! grep -q "concurrent-claude notice:" <<< "$cc_family" \
  || fail "サブエージェント・親が同じプロセスを数えてはいけない: $cc_family"

# 4) 見張りが失敗しても発言の処理は止まらない（プロセス表が読めない → 無言で exit 0）
cc_broken="$(printf '{"user_prompt":"確認して","session_id":"sess-broken","cwd":"%s"}' "$CC_WORK" \
  | AGENT_HUB_CONCURRENT_CLAUDE_TABLE="$CC_TMP/missing.tsv" \
    AGENT_HUB_CONCURRENT_CLAUDE_SELF_PID=200 \
    AGENT_HUB_CONCURRENT_CLAUDE_CACHE="$CC_CACHE" \
    bash "$HOOK")"
grep -qE "$NOW_LINE_RE" <<< "$cc_broken" \
  || fail "検知が壊れても現在日時は出るべき: $cc_broken"
! grep -q "concurrent-claude notice:" <<< "$cc_broken" \
  || fail "検知不能の時は出てはいけない: $cc_broken"

rm -rf "$CC_TMP"

echo "PASS: gbrain-recall-preflight"
