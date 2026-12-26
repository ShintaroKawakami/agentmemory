#!/usr/bin/env bash
set -euo pipefail

# [2026-08-12][test] fable-implementation-guard.sh の回帰テスト。
# 背景:
#   - 依頼意図: Fable セッションで Edit/Write/MultiEdit が使われた直後に1回だけ
#     「Fable は実装者ではない」リマインダーが出ること、Fable でないセッションや
#     2回目以降は無音であることを機械的に固定する。model 判定が stdin JSON 直下 →
#     transcript_path の JSONL 末尾（tail 200行）の2段フォールバックであることも固定する。
#   - 守るべき業務ルール: CLAUDE_PROJECT_DIR を一時ディレクトリへ切り替え、実リポの
#     .claude/hooks/.delegation-reminder-cache/ を汚染しない。
# 対応: 非Fableモデル無音・Fable初回発火・2回目無音・transcriptフォールバック発火・
#   tail窓外は無音・FABLE_GUARD_DISABLED・不正session_idでもexit0・stdin不正でもexit0、を検証する。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/fable-implementation-guard.sh"

TMP_PROJECT="$(mktemp -d)"
CACHE_DIR="$TMP_PROJECT/runtime-cache"
trap 'rm -rf "$TMP_PROJECT"' EXIT
export DELEGATION_REMINDER_CACHE_DIR="$CACHE_DIR"
mkdir -p "$CACHE_DIR"

# [2026-11-10][fix] 台帳を指定しないケースが、本体の作業場所の本物の agents.yaml を読まないようにする。
# 背景: 伸太郎さん 2026-11-10「進めて」（Fable 5.2 向けのプロンプト見直し）。PR #5008 で本物の台帳の
#   claude-fable を after_edits=3 にした。取り込んで本体へ届いた後、台帳を指定しないケース（下の 2〜7 など）が
#   hook の既定パス（$HOME/business/AGENT-HUB/agents.yaml）の新しい値を読み、「1回目で出る」の期待と食い違って落ちた。
#   守る決まり: 下の「台帳の場所は AGENT_HUB_AGENTS_YAML で差し替え、実 agents.yaml を読まない」。
#   他案不採用: 各ケースの期待を「3回目で出る」に書き換える案は、台帳の値を変えるたびにテストが壊れるので採らない。
#   本物の台帳の値は 12-ter のケースだけが確かめる。
# 対応: 「1回目で出る」台帳を既定として export する。台帳を明示するケースは従来どおりその指定が勝つ。
DEFAULT_LEDGER="$TMP_PROJECT/default-agents.yaml"
cat > "$DEFAULT_LEDGER" <<'YAML'
model_catalog:
  pm_models:
    claude-fable:
      display_name: "Claude Fable"
      implementation_guard:
        tier: "strict"
        runtime_match: "fable"
        after_edits: 1
        repeat_edits: 5
YAML
export AGENT_HUB_AGENTS_YAML="$DEFAULT_LEDGER"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

payload() {
  # $1=session_id $2=model(空文字可) $3=transcript_path(空文字可)
  # $4=agent_id(空文字可) $5=file_path(空文字可)
  python3 -c '
import json, sys
session, model, transcript = sys.argv[1], sys.argv[2], sys.argv[3]
agent_id = sys.argv[4] if len(sys.argv) > 4 else ""
file_path = sys.argv[5] if len(sys.argv) > 5 else ""
obj = {"session_id": session, "tool_name": "Edit", "tool_input": {"file_path": file_path or "foo.py"}}
if model:
    obj["model"] = model
if transcript:
    obj["transcript_path"] = transcript
if agent_id:
    obj["agent_id"] = agent_id
print(json.dumps(obj))
' "$@"
}

session_hash() {
  python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode("utf-8", errors="surrogatepass")).hexdigest())' "$1"
}

# 1) 非Fableモデル（stdin直下）は無音
out1="$(printf '%s' "$(payload "sess-a" "claude-sonnet-5" "")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
[ -z "$out1" ] || fail "非FableモデルなのにJSONが出た: $out1"

# 2) Fableモデル（stdin直下）初回 Edit は JSON フィードバックを出す
out2="$(printf '%s' "$(payload "sess-b" "us.anthropic.fable-5" "")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
echo "$out2" | grep -q '"decision"' || fail "Fable初回Editでdecision JSONが出ない: $out2"
echo "$out2" | grep -q '"block"' || fail "Fable初回Editでblock decisionでない: $out2"
echo "$out2" | grep -q 'Fable' || fail "reasonにFable言及が無い: $out2"
# [2026-10-08][test] Issue #1921: 警告文に「今すぐ委譲する定型プロンプト」へのポインタ
#   （agents.yaml fable_usage_policy.document_drafting.delegate_prompt）を含める。
echo "$out2" | grep -q 'document_drafting' || fail "初回strictにdelegate_promptへのポインタが無い: $out2"

# 3) 同一セッションの2回目は無音
out3="$(printf '%s' "$(payload "sess-b" "us.anthropic.fable-5" "")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
[ -z "$out3" ] || fail "2回目は無音であるべき: $out3"

# 4) model 大文字小文字混在（"FABLE"）でも検知する（新規セッション）
out4="$(printf '%s' "$(payload "sess-c" "FABLE-Preview" "")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
echo "$out4" | grep -q '"decision"' || fail "大文字FABLEでdecision JSONが出ない: $out4"

# 5) stdin直下にmodelが無く、transcript_path のJSONL末尾（tail圏内）にFableが出てくる場合に発火する
TRANSCRIPT_OK="$TMP_PROJECT/transcript-ok.jsonl"
{
  echo '{"type":"user","message":{"role":"user","content":"hi"}}'
  echo '{"type":"assistant","message":{"model":"claude-sonnet-5","content":"..."}}'
  echo '{"type":"assistant","message":{"model":"fable-5-2026","content":"..."}}'
} > "$TRANSCRIPT_OK"
out5="$(printf '%s' "$(payload "sess-d" "" "$TRANSCRIPT_OK")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
echo "$out5" | grep -q '"decision"' || fail "transcriptフォールバックでdecision JSONが出ない: $out5"

# 6) transcript の tail 圏外（200行より前）にだけ Fable がある場合は無音（全体を読み込まない設計の確認）
TRANSCRIPT_OUT_OF_WINDOW="$TMP_PROJECT/transcript-out-of-window.jsonl"
{
  echo '{"type":"assistant","message":{"model":"fable-5-2026","content":"..."}}'
  i=0
  while [ "$i" -lt 250 ]; do
    echo '{"type":"assistant","message":{"model":"claude-sonnet-5","content":"..."}}'
    i=$((i + 1))
  done
} > "$TRANSCRIPT_OUT_OF_WINDOW"
out6="$(printf '%s' "$(payload "sess-e" "" "$TRANSCRIPT_OUT_OF_WINDOW")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK")"
[ -z "$out6" ] || fail "tail窓外のFableで発火してしまった（全体走査になっている）: $out6"

# 7) transcript_path が存在しない/読めない場合は無音・exit 0（fail-open）
set +e
out7="$(printf '%s' "$(payload "sess-f" "" "$TMP_PROJECT/does-not-exist.jsonl")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK" 2>&1)"
exit7=$?
set -e
[ "$exit7" -eq 0 ] || fail "transcript読めない時にexit 0にならない（exit=$exit7）: $out7"
[ -z "$out7" ] || fail "transcript読めない時は無音であるべき: $out7"

# 8) FABLE_GUARD_DISABLED=1 は Fable モデルでも常に無音
out8="$(printf '%s' "$(payload "sess-g" "fable-5" "")" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" FABLE_GUARD_DISABLED=1 bash "$HOOK")"
[ -z "$out8" ] || fail "FABLE_GUARD_DISABLED=1でも発火した: $out8"

# 9) session_id が不正でも exit 0・固定長hexの marker ファイル名になる（W2と同型の対策）
find "$CACHE_DIR" -maxdepth 1 -type f -name 'fable-guard-*' | xargs -I{} rm -f {} 2>/dev/null || true
malicious_session=$'../../evil\ninjected'
malicious_payload="$(payload "$malicious_session" "fable-5" "")"
set +e
malicious_output="$(printf '%s' "$malicious_payload" | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK" 2>&1)"
malicious_exit=$?
set -e
[ "$malicious_exit" -eq 0 ] || fail "不正session_idでexit 0にならない（exit=$malicious_exit）: $malicious_output"
echo "$malicious_output" | grep -q '"decision"' || fail "不正session_idでも発火自体はするはず: $malicious_output"
cache_files="$(find "$CACHE_DIR" -maxdepth 1 -type f -name 'fable-guard-*' 2>/dev/null)"
[ -n "$cache_files" ] || fail "fable-guard-* marker が作られていない"
while IFS= read -r f; do
  [ -n "$f" ] || continue
  base="$(basename "$f")"
  suffix="${base#fable-guard-}"
  case "$suffix" in
    [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]*) : ;;
    *) fail "marker ファイル名がhexハッシュでない: $base" ;;
  esac
done <<< "$cache_files"

# 10) 壊れたJSON stdinでも exit 0・無音
set +e
out10="$(printf 'not-json{{{' | CLAUDE_PROJECT_DIR="$TMP_PROJECT" bash "$HOOK" 2>&1)"
exit10=$?
set -e
[ "$exit10" -eq 0 ] || fail "不正JSON入力でexit 0にならない（exit=$exit10）: $out10"
[ -z "$out10" ] || fail "不正JSON入力時は無音であるべき: $out10"

# ---------------------------------------------------------------------------
# [2026-08-13][test] agents.yaml の implementation_guard 台帳を読む挙動の固定。
# 背景:
#   - 依頼意図: Fable は強め（1回目で即）、Opus は軽め（3回目まで黙る）という強さの差を
#     hook 直書きではなく台帳で決める。台帳が読めない時に静かに死なないことも固定する。
#   - 守るべき業務ルール: 台帳の場所は AGENT_HUB_AGENTS_YAML で差し替え、実 agents.yaml を読まない。
#   - 他案不採用理由:
#     1) 実 agents.yaml をそのまま読ませる案は不採用。台帳の実値（tier や after_edits）を
#        変えた瞬間にテストが壊れ、逆にテストが台帳変更の足かせになる。ここで固定したいのは
#        「台帳に書いてあるとおりに振る舞うか」であって台帳の中身ではない。
#     2) 期待値だけを持つ mock を挟む案も不採用。実際に読むのは YAML テキストなので、
#        テキストを与えて読ませないと PyYAML 非導入時のフォールバック経路を検証できない。
# ---------------------------------------------------------------------------

LEDGER="$TMP_PROJECT/agents.yaml"
cat > "$LEDGER" <<'YAML'
model_catalog:
  pm_models:
    claude-fable:
      display_name: "Claude Fable"
      implementation_guard:
        tier: "strict"
        runtime_match: "fable"
        after_edits: 1
        repeat_edits: 2
    claude-opus:
      display_name: "Claude Opus"
      implementation_guard:
        tier: "soft"
        runtime_match: "opus"
        after_edits: 3
        repeat_edits: 2
    codex-terra:
      display_name: "Codex 5.6 Terra"
    helper-pm:
      display_name: "Helper PM"
      implementation_guard:
        tier: "strict"
        runtime_match: "helperpm"
        after_edits: 1
YAML

guard_run() {
  # $1=session_id $2=model $3=ledger path（空文字なら未指定＝既定パス）
  local ledger_env=("AGENT_HUB_AGENTS_YAML=$3")
  [ -n "$3" ] || ledger_env=()
  printf '%s' "$(payload "$1" "$2" "")" \
    | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" "${ledger_env[@]}" bash "$HOOK"
}

# 11) 台帳の strict（Fable）は 1 回目の編集で発火する
out11="$(guard_run "sess-led-fable" "claude-fable-5" "$LEDGER")"
echo "$out11" | grep -q '"decision"' || fail "台帳strictが1回目で発火しない: $out11"
echo "$out11" | grep -q 'Claude Fable' || fail "reasonに台帳のdisplay_nameが出ない: $out11"

# 12) 台帳の soft（Opus）は after_edits=3 まで黙り、3回目で1度だけ出す
out12a="$(guard_run "sess-led-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out12a" ] || fail "soft tier の1回目で発火した: $out12a"
out12b="$(guard_run "sess-led-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out12b" ] || fail "soft tier の2回目で発火した: $out12b"
out12c="$(guard_run "sess-led-opus" "claude-opus-5" "$LEDGER")"
echo "$out12c" | grep -q '"decision"' || fail "soft tier の3回目で発火しない: $out12c"
echo "$out12c" | grep -q 'Claude Opus' || fail "reasonに Claude Opus が出ない: $out12c"
echo "$out12c" | grep -q 'document_drafting' || fail "初回softにdelegate_promptへのポインタが無い: $out12c"
out12d="$(guard_run "sess-led-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out12d" ] || fail "soft tier が4回目にも出た（セッション内1回のはず）: $out12d"

# 12-bis) [2026-11-10][fix] 台帳の strict で after_edits=3 の時、1回目と2回目の編集では何も出ず、3回目に出る。
#   文面は新しい「委譲するかをもう一度考える。1ファイル・数行の直しなら続行可」の形になっている。
#   背景: 伸太郎さん 2026-11-10「Fable 5.2 にともなってプロンプトの修正が必要」。承認済みプランの質問 delegate は A。
#   他案不採用: 行数で判定する仕組みの新設は、数え方の分岐を増やすだけなので不採用（回数の閾値は台帳 after_edits で足りる）。
LEDGER3="$TMP_PROJECT/agents-after3.yaml"
cat > "$LEDGER3" <<'YAML'
model_catalog:
  pm_models:
    claude-fable:
      display_name: "Claude Fable"
      implementation_guard:
        tier: "strict"
        runtime_match: "fable"
        after_edits: 3
        repeat_edits: 5
YAML
out12e="$(guard_run "sess-led-fable3" "claude-fable-5" "$LEDGER3")"
[ -z "$out12e" ] || fail "after_edits=3 の strict が1回目で発火した: $out12e"
out12f="$(guard_run "sess-led-fable3" "claude-fable-5" "$LEDGER3")"
[ -z "$out12f" ] || fail "after_edits=3 の strict が2回目で発火した: $out12f"
out12g="$(guard_run "sess-led-fable3" "claude-fable-5" "$LEDGER3")"
echo "$out12g" | grep -q '"decision"' || fail "after_edits=3 の strict が3回目で発火しない: $out12g"
echo "$out12g" | grep -q '3 回になりました' || fail "文面に編集回数が出ない: $out12g"
echo "$out12g" | grep -q '委譲するかをもう一度考えてください' || fail "新しい strict の文面が出ない: $out12g"
echo "$out12g" | grep -q '1ファイル・数行の直しを続けているだけなら、そのまま進めて構いません' || fail "数行の直しは続行可の一文が出ない: $out12g"
echo "$out12g" | grep -q '実装者ではありません' && fail "旧文面（実装者ではありません）が残っている: $out12g" || true

# 12-ter) [2026-11-10][fix] 本物の agents.yaml（claude-fable）が after_edits=3 になっている。
#   上の fixture は台帳の振る舞いを固定するもの。ここは本物の台帳の値（1→3 への変更）を1つだけ確かめる。
REAL_LEDGER="$SCRIPT_DIR/../../agents.yaml"
if [ -f "$REAL_LEDGER" ]; then
  out12h="$(guard_run "sess-real-fable" "claude-fable-5" "$REAL_LEDGER")"
  [ -z "$out12h" ] || fail "本物の台帳で1回目に発火した（after_edits が 3 でない）: $out12h"
  out12i="$(guard_run "sess-real-fable" "claude-fable-5" "$REAL_LEDGER")"
  [ -z "$out12i" ] || fail "本物の台帳で2回目に発火した: $out12i"
  out12j="$(guard_run "sess-real-fable" "claude-fable-5" "$REAL_LEDGER")"
  echo "$out12j" | grep -q '"decision"' || fail "本物の台帳で3回目に発火しない: $out12j"
fi

# 13) 台帳に implementation_guard が無いモデル（Terra）は対象外＝無音
out13="$(guard_run "sess-led-terra" "gpt-5.6-terra" "$LEDGER")"
[ -z "$out13" ] || fail "台帳で対象外のモデルが発火した: $out13"

# 14) 台帳が読めない時は組み込み既定（fable=strict/1回目）へ縮退する
out14="$(guard_run "sess-fallback-fable" "fable-5" "$TMP_PROJECT/no-such-ledger.yaml")"
echo "$out14" | grep -q '"decision"' || fail "台帳欠落時にFableで縮退発火しない: $out14"

# 15) 台帳が壊れている時も縮退し、対象外モデルは無音のまま
BROKEN_LEDGER="$TMP_PROJECT/broken.yaml"
printf 'model_catalog: [this is: not, a mapping\n' > "$BROKEN_LEDGER"
out15a="$(guard_run "sess-broken-fable" "fable-5" "$BROKEN_LEDGER")"
echo "$out15a" | grep -q '"decision"' || fail "壊れた台帳でFableが縮退発火しない: $out15a"
out15b="$(guard_run "sess-broken-opus" "claude-opus-5" "$BROKEN_LEDGER")"
[ -z "$out15b" ] || fail "縮退時はFable以外を見ないはず: $out15b"

# 16) PyYAML が無い配布先でも台帳を読める（soft ガードが静かに無効化されない）
# [2026-08-13][test] codex レビュー 🟡 対応。import yaml を失敗させるスタブを PYTHONPATH の
# 先頭に置き、stdlib フォールバック経路だけで soft/strict が解決されることを確認する。
NOYAML_DIR="$TMP_PROJECT/noyaml"
mkdir -p "$NOYAML_DIR"
printf 'raise ImportError("PyYAML is intentionally unavailable in this test")\n' > "$NOYAML_DIR/yaml.py"

guard_run_noyaml() {
  # $1=session_id $2=model
  printf '%s' "$(payload "$1" "$2" "")" \
    | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$LEDGER" \
          PYTHONPATH="$NOYAML_DIR${PYTHONPATH:+:$PYTHONPATH}" bash "$HOOK"
}

# スタブが実際に import を壊していることを先に確認する（テスト自体の空振り防止）。
if PYTHONPATH="$NOYAML_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -c 'import yaml' 2>/dev/null; then
  fail "PyYAML 無効化スタブが効いていない（テストが空振りする）"
fi

out16a="$(guard_run_noyaml "sess-noyaml-fable" "claude-fable-5")"
echo "$out16a" | grep -q 'Claude Fable' || fail "PyYAML無しで台帳のdisplay_nameが読めていない: $out16a"

out16b="$(guard_run_noyaml "sess-noyaml-opus" "claude-opus-5")"
[ -z "$out16b" ] || fail "PyYAML無しでsoft tierの1回目が発火した（after_edits が読めていない）: $out16b"
out16c="$(guard_run_noyaml "sess-noyaml-opus" "claude-opus-5")"
[ -z "$out16c" ] || fail "PyYAML無しでsoft tierの2回目が発火した: $out16c"
out16d="$(guard_run_noyaml "sess-noyaml-opus" "claude-opus-5")"
echo "$out16d" | grep -q 'Claude Opus' || fail "PyYAML無しでsoft tierの3回目が発火しない: $out16d"

# 17) PyYAML 無しでも、台帳で対象外のモデルは無音のまま
out17="$(guard_run_noyaml "sess-noyaml-terra" "gpt-5.6-terra")"
[ -z "$out17" ] || fail "PyYAML無しで対象外モデルが発火した: $out17"

# ---------------------------------------------------------------------------
# [2026-10-08][test] Issue #2133: repeat_edits — 初回リマインド後も実装編集が続く場合に
# 「緊急例外の解除確認」を N 回ごとに再リマインドする挙動の固定。
# 背景:
#   - 緊急PM直実装の例外が非緊急の後続作業へ惰性延長される実測が3件あり、1回きりの
#     非ブロック警告では止まらなかった。解除条件の確認を促す再リマインドを追加したため、
#     間隔・文面（解除確認を含むこと）・repeat_edits 未指定時の無再発火・台帳縮退時の
#     組み込み既定（fable=5回ごと）・PyYAML 無し経路を固定する。
#   - fixture の repeat_edits=2 は実台帳値（5）と意図的に違える（テストは台帳記述どおりに
#     振る舞うことだけを固定し、実値の変更で壊れないようにする）。
# ---------------------------------------------------------------------------

# 18) strict + repeat_edits=2: 初回(1回目)の後、2回おきに解除確認を再リマインドする
out18a="$(guard_run "sess-repeat-fable" "claude-fable-5" "$LEDGER")"
echo "$out18a" | grep -q '"decision"' || fail "strict初回(1回目)で発火しない: $out18a"
out18b="$(guard_run "sess-repeat-fable" "claude-fable-5" "$LEDGER")"
[ -z "$out18b" ] || fail "repeat途中(2回目)で発火した: $out18b"
out18c="$(guard_run "sess-repeat-fable" "claude-fable-5" "$LEDGER")"
echo "$out18c" | grep -q '"decision"' || fail "repeat_edits到達(3回目)で再リマインドしない: $out18c"
echo "$out18c" | grep -q '解除' || fail "再リマインドに解除確認が無い: $out18c"
echo "$out18c" | grep -q 'document_drafting' || fail "再リマインドstrictにdelegate_promptへのポインタが無い: $out18c"
out18d="$(guard_run "sess-repeat-fable" "claude-fable-5" "$LEDGER")"
[ -z "$out18d" ] || fail "repeat途中(4回目)で発火した: $out18d"
out18e="$(guard_run "sess-repeat-fable" "claude-fable-5" "$LEDGER")"
echo "$out18e" | grep -q '解除' || fail "repeat_edits再々到達(5回目)で再リマインドしない: $out18e"

# 19) soft + repeat_edits=2: after_edits=3 で初回、その後2回おきに解除確認
out19a="$(guard_run "sess-repeat-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out19a" ] || fail "soft repeat fixture の1回目で発火した: $out19a"
out19b="$(guard_run "sess-repeat-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out19b" ] || fail "soft repeat fixture の2回目で発火した: $out19b"
out19c="$(guard_run "sess-repeat-opus" "claude-opus-5" "$LEDGER")"
echo "$out19c" | grep -q '"decision"' || fail "soft repeat fixture の3回目で初回発火しない: $out19c"
out19d="$(guard_run "sess-repeat-opus" "claude-opus-5" "$LEDGER")"
[ -z "$out19d" ] || fail "soft repeat fixture の4回目で発火した: $out19d"
out19e="$(guard_run "sess-repeat-opus" "claude-opus-5" "$LEDGER")"
echo "$out19e" | grep -q '解除' || fail "soft tier の再リマインドに解除確認が無い: $out19e"
echo "$out19e" | grep -q 'document_drafting' || fail "再リマインドsoftにdelegate_promptへのポインタが無い: $out19e"

# 20) repeat_edits 未指定のモデルは初回以降ずっと無音（従来挙動を維持）
out20a="$(guard_run "sess-norepeat" "helperpm-1" "$LEDGER")"
echo "$out20a" | grep -q '"decision"' || fail "repeat未指定モデルの初回で発火しない: $out20a"
for _i in 2 3 4 5 6; do
  out20="$(guard_run "sess-norepeat" "helperpm-1" "$LEDGER")"
  [ -z "$out20" ] || fail "repeat_edits 未指定なのに再リマインドした: $out20"
done

# 21) 台帳欠落の縮退でも組み込み既定（fable=strict/1回目/5回ごと）で再リマインドする
out21a="$(guard_run "sess-fallback-repeat" "fable-5" "$TMP_PROJECT/no-such-ledger.yaml")"
echo "$out21a" | grep -q '"decision"' || fail "縮退時の初回で発火しない: $out21a"
for _i in 2 3 4 5; do
  out21="$(guard_run "sess-fallback-repeat" "fable-5" "$TMP_PROJECT/no-such-ledger.yaml")"
  [ -z "$out21" ] || fail "縮退時に repeat 間隔の途中で発火した: $out21"
done
out21b="$(guard_run "sess-fallback-repeat" "fable-5" "$TMP_PROJECT/no-such-ledger.yaml")"
echo "$out21b" | grep -q '解除' || fail "縮退時の6回目で解除確認の再リマインドが出ない: $out21b"

# 22) PyYAML 無しでも repeat_edits を読み、再リマインドが出る（stdlib フォールバック経路）
out22a="$(guard_run_noyaml "sess-noyaml-repeat-fable" "claude-fable-5")"
echo "$out22a" | grep -q '"decision"' || fail "PyYAML無しで初回が発火しない: $out22a"
out22b="$(guard_run_noyaml "sess-noyaml-repeat-fable" "claude-fable-5")"
[ -z "$out22b" ] || fail "PyYAML無しでrepeat途中に発火した（repeat_edits が読めていない）: $out22b"
out22c="$(guard_run_noyaml "sess-noyaml-repeat-fable" "claude-fable-5")"
echo "$out22c" | grep -q '解除' || fail "PyYAML無しで再リマインドが出ない: $out22c"

# ---------------------------------------------------------------------------
# [2026-11-05][test] Issue #4833: 委譲先サブエージェント内の PostToolUse（agent_id
# 付き）と auto-memory（$HOME/.claude/projects/*/memory/）への Write を PM の
# 実装編集として数えないことの固定。
# 背景: Opus セッションで委譲先 haiku の docs 追記・auto-memory Write が本 hook の
#   実装編集カウンタへ混入し、「sonnet へ委譲しろ」の誤リマインドが委譲された側へ
#   出た。台帳をわざと欠落させ（縮退= fable strict/1回目）、除外が無ければ必ず発火する
#   条件で「無音・カウンタ不増」を検証する。agent_id が実際の PostToolUse 入力に載る
#   根拠は Claude Code 2.1.318 の hook 入力スキーマ記述（hook 側 CaD コメント参照）。
# ---------------------------------------------------------------------------

# 23) agent_id 付き（サブエージェント内）の Edit は無音でカウンタも増えない
SUB_HASH="$(session_hash "sess-sub-agent")"
rm -f "$CACHE_DIR/fable-guard-$SUB_HASH" "$CACHE_DIR/fable-guard-$SUB_HASH.count"
out23="$(printf '%s' "$(payload "sess-sub-agent" "us.anthropic.fable-5" "" "agent-abc123")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out23" ] || fail "agent_id 付き（サブエージェント内）の呼び出しで発火した: $out23"
[ ! -e "$CACHE_DIR/fable-guard-$SUB_HASH.count" ] || fail "agent_id 付き呼び出しがカウンタへ計上された"

# 24) auto-memory 配下への Write は無音でカウンタも増えない（HOME を差し替えて検証）
FAKE_HOME="$TMP_PROJECT/fakehome"
mkdir -p "$FAKE_HOME/.claude/projects/slug-proj/memory"
MEM_PATH="$FAKE_HOME/.claude/projects/slug-proj/memory/topic.md"
MEM_HASH="$(session_hash "sess-mem")"
rm -f "$CACHE_DIR/fable-guard-$MEM_HASH" "$CACHE_DIR/fable-guard-$MEM_HASH.count"
out24="$(printf '%s' "$(payload "sess-mem" "us.anthropic.fable-5" "" "" "$MEM_PATH")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" HOME="$FAKE_HOME" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out24" ] || fail "auto-memory への Write で発火した: $out24"
[ ! -e "$CACHE_DIR/fable-guard-$MEM_HASH.count" ] || fail "auto-memory Write がカウンタへ計上された"

# 25) 同じセッションでも PM 本体の通常 Edit は従来どおり発火する（除外し過ぎの確認）
out25="$(printf '%s' "$(payload "sess-mem" "us.anthropic.fable-5" "" "" "$TMP_PROJECT/normal.py")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" HOME="$FAKE_HOME" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
echo "$out25" | grep -q '"decision"' || fail "auto-memory 除外のあと PM 本体の Edit が発火しない: $out25"
[ -e "$CACHE_DIR/fable-guard-$MEM_HASH.count" ] || fail "PM 本体の Edit がカウンタへ計上されていない"

# ---------------------------------------------------------------------------
# [2026-11-16][test] Issue #5117: agent_id 付き（サブエージェント内）の呼び出しは
# サブエージェント自身の transcript（<親transcript名>/subagents/agent-<id>.jsonl）の
# message.model で判定する。haiku/sonnet は無音・不計上、親モデルを継いだ Fable
# サブエージェントは従来どおり発火する。
# 背景: Fable PM が Agent(model: haiku)＋SendMessage 再開で文書修正を委譲したところ、
#   委譲先の編集が親 session_id のカウンタへ混入し警告が委譲先へ返った。実測（2.1.325）で
#   サブエージェントの hook 入力は親と同じ session_id・transcript_path を持ち model は無い。
#   transcript には api-request-shape 等の別用途 model 記録（親モデル名入り）も混ざるため、
#   message.model だけを見る厳密抽出でないと haiku が fable と誤判定される罠がある。
# ---------------------------------------------------------------------------

SUB_TRANS_ROOT="$TMP_PROJECT/claude-projects"
mkdir -p "$SUB_TRANS_ROOT"

make_sub_transcript() {
  # $1=session uuid（親 transcript の basename） $2=agent_id $3=サブエージェントの実モデル
  local sess="$1" agent="$2" model="$3"
  local dir="$SUB_TRANS_ROOT/$sess/subagents"
  mkdir -p "$dir"
  python3 - "$dir/agent-$agent.jsonl" "$model" <<'PY'
import json, sys
path, model = sys.argv[1], sys.argv[2]
lines = [
    {"type": "user", "isSidechain": True, "message": {"role": "user", "content": "go"}},
    {"type": "assistant", "isSidechain": True,
     "message": {"role": "assistant", "model": model, "content": []}},
    # 末尾に「生成モデルではない」親モデル名入りの記録を置く罠。
    # 緩い正規表現だとこれを拾って fable と誤判定する（message.model 以外は見ない検証）。
    {"type": "api-request-shape", "model": "claude-fable-5-2"},
]
with open(path, "w") as fh:
    for line in lines:
        fh.write(json.dumps(line) + "\n")
PY
}

# 26) haiku サブエージェントの Edit は無音でカウンタも増えない
#    （末尾に親モデル名入りの非メッセージ記録があっても誤判定しない）
SESS_SUB_HAIKU="sess-sub-haiku"
make_sub_transcript "$SESS_SUB_HAIKU" "a0haiku001" "claude-haiku-5-5"
SUB_HAIKU_HASH="$(session_hash "$SESS_SUB_HAIKU")"
rm -f "$CACHE_DIR/fable-guard-$SUB_HAIKU_HASH" "$CACHE_DIR/fable-guard-$SUB_HAIKU_HASH.count"
out26="$(printf '%s' "$(payload "$SESS_SUB_HAIKU" "" "$SUB_TRANS_ROOT/$SESS_SUB_HAIKU.jsonl" "a0haiku001")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out26" ] || fail "haiku サブエージェントの編集で発火した: $out26"
[ ! -e "$CACHE_DIR/fable-guard-$SUB_HAIKU_HASH.count" ] || fail "haiku サブエージェントの編集がカウンタへ計上された"

# 27) sonnet サブエージェントの Edit も無音（委譲定型の既定モデル）
SESS_SUB_SONNET="sess-sub-sonnet"
make_sub_transcript "$SESS_SUB_SONNET" "a0sonnet01" "claude-sonnet-5"
SUB_SONNET_HASH="$(session_hash "$SESS_SUB_SONNET")"
rm -f "$CACHE_DIR/fable-guard-$SUB_SONNET_HASH" "$CACHE_DIR/fable-guard-$SUB_SONNET_HASH.count"
out27="$(printf '%s' "$(payload "$SESS_SUB_SONNET" "" "$SUB_TRANS_ROOT/$SESS_SUB_SONNET.jsonl" "a0sonnet01")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out27" ] || fail "sonnet サブエージェントの編集で発火した: $out27"
[ ! -e "$CACHE_DIR/fable-guard-$SUB_SONNET_HASH.count" ] || fail "sonnet サブエージェントの編集がカウンタへ計上された"

# 28) 親モデルを継いだ Fable サブエージェント（model 未指定。#2489 系）は従来どおり発火する
SESS_SUB_FABLE="sess-sub-fable"
make_sub_transcript "$SESS_SUB_FABLE" "a0fable001" "claude-fable-5-2"
SUB_FABLE_HASH="$(session_hash "$SESS_SUB_FABLE")"
rm -f "$CACHE_DIR/fable-guard-$SUB_FABLE_HASH" "$CACHE_DIR/fable-guard-$SUB_FABLE_HASH.count"
out28="$(printf '%s' "$(payload "$SESS_SUB_FABLE" "" "$SUB_TRANS_ROOT/$SESS_SUB_FABLE.jsonl" "a0fable001")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
echo "$out28" | grep -q '"decision"' || fail "Fable サブエージェントの編集で発火しない: $out28"
[ -e "$CACHE_DIR/fable-guard-$SUB_FABLE_HASH.count" ] || fail "Fable サブエージェントの編集がカウンタへ計上されていない"

# 29) サブエージェント transcript が無い/解決できない場合は無音・カウンタ不増（fail-open）
SESS_SUB_NOFILE="sess-sub-nofile"
NOFILE_HASH="$(session_hash "$SESS_SUB_NOFILE")"
rm -f "$CACHE_DIR/fable-guard-$NOFILE_HASH" "$CACHE_DIR/fable-guard-$NOFILE_HASH.count"
out29="$(printf '%s' "$(payload "$SESS_SUB_NOFILE" "" "$SUB_TRANS_ROOT/$SESS_SUB_NOFILE.jsonl" "a0missing1")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out29" ] || fail "サブエージェント transcript 不明で発火した: $out29"
[ ! -e "$CACHE_DIR/fable-guard-$NOFILE_HASH.count" ] || fail "transcript 不明の呼び出しがカウンタへ計上された"

# 30) transcript_path がサブエージェント自身の transcript を指す世代でも同じ判定になる
SESS_SUB_DIRECT="sess-sub-direct"
make_sub_transcript "$SESS_SUB_DIRECT" "a0direct01" "claude-haiku-5-5"
out30="$(printf '%s' "$(payload "$SESS_SUB_DIRECT" "" "$SUB_TRANS_ROOT/$SESS_SUB_DIRECT/subagents/agent-a0direct01.jsonl" "a0direct01")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out30" ] || fail "transcript_path=subagents/agent-*.jsonl の haiku で発火した: $out30"

# 31) 同一セッションで haiku サブエージェントの編集は数えず、PM 本体の Fable 編集は発火する
SESS_MIX="sess-sub-mixed"
make_sub_transcript "$SESS_MIX" "a0mix0001" "claude-haiku-5-5"
MIX_HASH="$(session_hash "$SESS_MIX")"
rm -f "$CACHE_DIR/fable-guard-$MIX_HASH" "$CACHE_DIR/fable-guard-$MIX_HASH.count"
out31a="$(printf '%s' "$(payload "$SESS_MIX" "" "$SUB_TRANS_ROOT/$SESS_MIX.jsonl" "a0mix0001")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
[ -z "$out31a" ] || fail "混在セッションで haiku 委譲先の編集が発火した: $out31a"
out31b="$(printf '%s' "$(payload "$SESS_MIX" "us.anthropic.fable-5" "$SUB_TRANS_ROOT/$SESS_MIX.jsonl" "")" \
  | env CLAUDE_PROJECT_DIR="$TMP_PROJECT" AGENT_HUB_AGENTS_YAML="$TMP_PROJECT/no-such-ledger.yaml" bash "$HOOK")"
echo "$out31b" | grep -q '"decision"' || fail "混在セッションで PM 本体の Fable 編集が発火しない: $out31b"
[ -e "$CACHE_DIR/fable-guard-$MIX_HASH.count" ] || fail "混在セッションで PM 本体の編集がカウンタへ計上されていない"
mix_count="$(wc -c < "$CACHE_DIR/fable-guard-$MIX_HASH.count" | tr -d ' ')"
[ "$mix_count" = "1" ] || fail "haiku 委譲先の編集が PM の累計へ混入している（count=$mix_count）"

echo "PASS: fable-implementation-guard"
