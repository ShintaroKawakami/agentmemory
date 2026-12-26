#!/bin/bash
# PostToolUse (Edit|Write|MultiEdit) reminder: まとまった実装は委譲するほうが得、と編集が続いた時に知らせる。
#
# [2026-11-11][fix] 先頭の説明を今の動きに合わせた（動きは変えていない）。
# 背景: 伸太郎さん 2026-11-11「作業終了。終了整理して」。2026-11-10 の Fable 5.2 向け見直し（PR #5008）で、
#   文面は「費用を先に書く・1ファイル数行の直しは Claude の PM 役が直接やってよい」（正本:
#   agents.yaml fable_usage_policy.small_direct_edit）に変わったが、この行は前の言い方のままだった。
#   下の 2026-08-12 の経緯は、当時の依頼の記録なのでそのまま残す。
#
# [2026-08-12][feat] Fable セッションでの実装編集に対する事後リマインダー hook
# 背景:
#   - ユーザー依頼意図: 「Fable は頭脳であって実装者ではない。Fable で実装はしない」という
#     三役体制の原則（ai-model-selection.md §4 Fable使用条件）を、Fable セッションで
#     実装系ツール（Edit/Write/MultiEdit）が実際に使われた直後に、モデル自身へ1回だけ
#     気づかせたい。100%の強制ブロックは意図せず、非ブロック・リマインドに留める。
#   - 守るべき業務ルール: delegation-routing-backstop.sh と同型の構造・fail-open 方針
#     （失敗時は必ず exit 0・非ブロック）を踏襲する。session_id は sha256 hex 化してから
#     marker ファイル名に使う（パス注入対策・backstop と同じ手法）。stdin JSON に model
#     情報が無い場合は transcript_path の JSONL 末尾（最大200行の tail）から拾い、
#     transcript 全体は読み込まない（大きい可能性があるため）。
#   - 他案不採用理由: PreToolUse で Edit 自体をブロックする案は、「緊急時のみ利用者の明示指示で
#     PM 直実装可」という例外運用と衝突し、正当な緊急対応まで止める誤爆コストが高いため不採用
#     （本リポは非ブロック優先の個人開発スケール）。stdin JSON にモデル名が無いことを理由に
#     常時無音化する案も、Fable セッションでの検知漏れが大きくなるため不採用し、
#     transcript フォールバックを持たせた。
# 対応: stdin JSON 直下の "model" フィールド → 無ければ "transcript_path" の JSONL 末尾
#   （tail -n 200）から最新の "model":"..." を正規表現で拾う、の2段で判定する。値に
#   "fable" を含む（大文字小文字無視）場合のみ、セッションごとに1回だけ PostToolUse の
#   JSON フィードバック（decision/reason）でモデルへ気づかせる。判定不能時・エラー時は
#   常に何もせず exit 0（fail-open）。FABLE_GUARD_DISABLED=1 で無効化できる escape hatch を持つ。
#
# [2026-08-13][feat] 対象モデルと強さを agents.yaml から読む（詳細 CaD は本文中の該当ブロック）。
#   上記「対応」にあった `*fable*` の直書き判定は撤去済み。現行は
#   model_catalog.pm_models[*].implementation_guard（tier / runtime_match / after_edits）を引き、
#   台帳が読めない時だけ fable=strict / 1回目 へ縮退して従来挙動を保つ。
#
# [2026-10-08][fix] Issue #2133: 初回リマインド後も実装編集が続く場合に repeat_edits 回ごとへ
#   「緊急例外の解除確認」の再リマインドを追加。
# 背景:
#   - 緊急例外での PM 直実装が、障害収束後の非緊急作業へ惰性延長される逸脱が3件計測された。
#     初回警告は発火するが1回きり・非ブロックのため止まらなかった（Issue コメント実測）。
#   - 強制ブロック化はしない（正当な緊急対応の連続編集を止めない方針は不変）。
#   - 間隔は台帳 implementation_guard.repeat_edits で決める（未指定・0 = 従来どおり1回だけ）。
#     台帳が読めない縮退時は組み込み既定 fable=strict / 1回目 / 5回ごと再リマインド。
# 対応: セッション内の実装編集回数を常にカウンタで数え、after_edits 回目で初回リマインド、
#   それ以降は (回数 - after_edits) が repeat_edits の倍数になる度に解除確認の再リマインドを出す。
#
# [2026-10-08][fix] Issue #1921: 警告文に「今すぐ委譲する定型プロンプト」へのポインタを載せる
# 背景:
#   - 観測: 2026-08-18 Fable セッションで本 hook と delegation-routing-backstop が2回警告を
#     出したにも関わらず、Fable が HTML 文書の整形を v1〜v4 まで自前で続けた
#     （警告だけでは行動が変わらなかった）。
#   - 守るべき業務ルール: 定型プロンプトの本文は agents.yaml
#     fable_usage_policy.document_drafting.delegate_prompt が正本。hook はポインタだけを
#     出し、本文を複製しない（reference-over-hardcode）。非ブロック方針も変えない。
#   - 他案不採用理由: 定型プロンプト全文を MSG へ埋め込む案は、台帳変更と drift する
#     二重正本になるため不採用。
# 対応: 初回リマインド（strict/soft）と再リマインド（strict/soft）の4文面へ、
#   文書の整形・反復修正は sonnet サブエージェントへ委譲する既定があることと、
#   delegate_prompt の在り処を示す共通の1文を添える。
#
# [2026-11-16][fix] Issue #5117: 委譲先サブエージェントの編集を「サブエージェント自身の
#   モデル」で判定する（haiku/sonnet は黙る、親モデルを継いだ Fable は従来どおり出す）。
# 背景:
#   - 観測: Fable の PM が Agent ツール（model: haiku）＋ SendMessage 再開で文書修正を
#     委譲したところ、委譲先の Edit/Write でも本 hook が発火し `decision: block` が
#     委譲先へ返った。カウンタは親の session_id で共有されるため、委譲先の編集回数が
#     PM の累計へ混入した（PM 13 回 + 委譲先 30 回 + PM 5 回 = 警告「累計 48 回」で一致）。
#   - 実測（Claude Code 2.1.325・ヘッドレス再現）: サブエージェント内の PostToolUse 入力は
#     親と同じ session_id・transcript_path（親 transcript）を持ち、model フィールドは無い。
#     見分けは agent_id（#4833 で導入済み）。ただし agent_id だけで exit 0 すると、
#     モデル未指定で親モデルを継いだ Fable サブエージェント（#2489 系）の編集も黙ってしまう。
#   - サブエージェント自身の実モデルは、親 transcript と同じ階層の
#     <session>/subagents/agent-<agent_id>.jsonl にある message.model（最後の値）で分かる。
#     この transcript には advisor_tool / api-request-shape 等の「生成モデルではない」
#     model 記録も混ざるため、message.model だけを読む（緩い正規表現は誤検知する）。
# 対応: agent_id 付き呼び出しはサブエージェント transcript（無ければ transcript_path が
#   既に subagents/agent-*.jsonl を指す場合はそれ）から message.model を拾って通常判定へ
#   流す。モデルが解決できなければ exit 0（fail-open）。
#
# [2026-11-05][fix] Issue #4833: 委譲先サブエージェントの編集と auto-memory への
#   書き込みを PM の実装編集として数えない。
# 背景:
#   - Opus セッションで、委譲先サブエージェント（haiku）が docs へ追記した PostToolUse でも
#     本 hook が「実装編集が続いている。文書の整形は sonnet サブエージェントへ委譲」を出し、
#     委譲された側へ委譲を促す誤リマインドになった。同じセッションで auto-memory
#     （~/.claude/projects/*/memory/）への Write でも発火した。セッションマーカーは親の
#     session_id で共有されるため、サブエージェントの編集が PM 本体の編集回数へ混入していた。
#   - 守るべき業務ルール: PM 本体がリポジトリのファイルを直接編集した時だけ数える
#     （after_edits / repeat_edits による検知は従来どおり維持する）。
#   - 根拠: インストール済み Claude Code 2.1.318 の hook 入力スキーマ記述で、agent_id は
#     "Present only when the hook fires from within a subagent ... Use this field (not
#     agent_type) to distinguish subagent calls" と明記されている。agent_type は --agent
#     セッションの本スレッドにも載るため、サブエージェント判定には agent_id を使う。
# 対応: stdin JSON に非空の agent_id（互換で agentId）がある呼び出しはサブエージェント内の
#   呼び出しとして扱う（判定の中身は #5117 で精緻化）。tool_input.file_path が
#   $HOME/.claude/projects/<slug>/memory/ 配下なら数えず exit 0。

set -uo pipefail

# [2026-08-12][fix] stdin は disabled チェックより先に必ず読み切る。
# 背景: escape hatch を stdin 読み取りより前に置くと、呼び出し元（Claude Code /
#   テストの `printf ... | bash "$HOOK"`）が書き込み中のパイプを誰も読まないまま
#   exit してしまい、書き込み側が SIGPIPE を受けて非0終了しうる（実測: テストの
#   FABLE_GUARD_DISABLED=1 ケースで pipefail 経由の異常終了を確認）。
# 対応: RAW_INPUT の読み取りを最初に行い、その後で disabled 判定する（fail-open の
#   非ブロック方針は変わらない。exit 0 のタイミングだけをstdin読了後にずらす）。
RAW_INPUT="$(cat 2>/dev/null || true)"

# escape hatch: 無効化フラグ
if [ "${FABLE_GUARD_DISABLED:-0}" = "1" ]; then
  exit 0
fi

PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
# [2026-08-12] backstop と同じ cache ディレクトリを再利用する（設計で明示された配置）。
# marker ファイル名は "fable-guard-<hash>" prefix で backstop 側の marker
# （"<hash>" / "<hash>.backstop"）と衝突しない。
# [2026-08-13][fix] #1701: runtime marker をリポ外 XDG cache へ移し git dirty を防ぐ。
# shellcheck source=../lib/delegation-reminder-cache.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)/delegation-reminder-cache.sh"
CACHE_DIR="$(resolve_delegation_reminder_cache_dir "$PROJECT_DIR")"
mkdir -p "$CACHE_DIR" 2>/dev/null || true

# python スクリプト1: session_id を sha256 hex 化し、stdin JSON 直下の "model" /
# "transcript_path" / "agent_id" / "tool_input.file_path" を拾う
# （プロセス置換でファイル引数として渡す。stdin は RAW_INPUT 専用）。
FABLE_GUARD_PARSE_INPUT_PY() {
  cat <<'PY'
import hashlib
import json
import os
import sys


def _clean(value: str) -> str:
    # tab区切り出力を壊さないよう制御文字を空白へ正規化する。
    return value.replace("\t", " ").replace("\n", " ").replace("\r", " ")


def _is_auto_memory_path(file_path: str) -> bool:
    # auto-memory（~/.claude/projects/<slug>/memory/）配下かを判定する。
    # slug 直下の "memory" ディレクトリだけを対象にし、同名の別パスは除外しない。
    expanded = os.path.expanduser(file_path).replace("\\", "/")
    prefix = os.path.expanduser("~").replace("\\", "/") + "/.claude/projects/"
    if not expanded.startswith(prefix):
        return False
    parts = expanded[len(prefix):].split("/")
    return len(parts) >= 2 and bool(parts[0]) and parts[1] == "memory"


def main() -> None:
    raw = sys.stdin.read()
    session_hash = ""
    model = ""
    transcript_path = ""
    agent_id = ""
    auto_memory = ""
    if raw.strip():
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            for key in ("session_id", "sessionId"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    session_hash = hashlib.sha256(
                        value.encode("utf-8", errors="surrogatepass")
                    ).hexdigest()
                    break
            model_value = payload.get("model")
            if isinstance(model_value, str) and model_value:
                model = _clean(model_value)
            tp_value = payload.get("transcript_path")
            if isinstance(tp_value, str) and tp_value:
                transcript_path = _clean(tp_value)
            # [2026-11-05][fix] Issue #4833: サブエージェント内の PostToolUse には
            # agent_id が載る（agent_type は --agent 本スレッドにも載るため使わない）。
            # [2026-11-16][fix] Issue #5117: 判定ではなく値そのものを返す
            # （サブエージェント transcript のパス解決に使う）。
            for key in ("agent_id", "agentId"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    agent_id = _clean(value)
                    break
            tool_input = payload.get("tool_input")
            if isinstance(tool_input, dict):
                fp_value = tool_input.get("file_path")
                if isinstance(fp_value, str) and fp_value:
                    if _is_auto_memory_path(fp_value):
                        auto_memory = "1"
    # 1行1フィールドで出力する（tab区切りは bash の read が tab を IFS-whitespace
    # として連続デリミタ扱いし、空フィールドを消し去るため不採用。改行区切りなら
    # グループ化した複数回の `read -r` で空行も正しく1フィールドとして拾える）。
    print(session_hash)
    print(model)
    print(transcript_path)
    print(agent_id)
    print(auto_memory)


try:
    main()
except Exception:
    print("")
    print("")
    print("")
    print("")
    print("")
PY
}

PARSED="$(printf '%s' "$RAW_INPUT" | command python3 <(FABLE_GUARD_PARSE_INPUT_PY) 2>/dev/null)"
PARSED_STATUS=$?
if [ "$PARSED_STATUS" -ne 0 ]; then
  # python 実行自体が失敗しても非ブロックを維持する（fail-open）。
  exit 0
fi

SESSION_HASH=""
MODEL=""
TRANSCRIPT_PATH=""
AGENT_ID=""
AUTO_MEMORY=""
{
  IFS= read -r SESSION_HASH || true
  IFS= read -r MODEL || true
  IFS= read -r TRANSCRIPT_PATH || true
  IFS= read -r AGENT_ID || true
  IFS= read -r AUTO_MEMORY || true
} <<< "$PARSED"

# [2026-11-05][fix] Issue #4833: auto-memory 配下への書き込みは PM の実装編集ではない。
# カウンタへ載せる前に抜ける（マーカー・カウンタの混入と誤リマインドの両方を防ぐ）。
if [ "$AUTO_MEMORY" = "1" ]; then
  exit 0
fi

if [ -n "$AGENT_ID" ]; then
  # [2026-11-16][fix] Issue #5117: サブエージェント内の呼び出しは、サブエージェント自身の
  #   モデルで判定する。stdin の model（あっても親セッションのもの）や親 transcript では
  #   なく、<親transcript>/<session>/subagents/agent-<agent_id>.jsonl の message.model
  #   （最後の値）を見る。haiku/sonnet なら台帳に合致せず黙り、親モデルを継いだ Fable
  #   サブエージェントは従来どおり数えて出す。
  #   agent_id はパスに使うため、想定文字（hex と - _ のみ）以外は fail-open で抜ける。
  case "$AGENT_ID" in
    *[!A-Za-z0-9_-]*) exit 0 ;;
  esac
  MODEL=""
  if [ -n "$TRANSCRIPT_PATH" ]; then
    SUB_TRANSCRIPT="$(dirname -- "$TRANSCRIPT_PATH")/$(basename -- "$TRANSCRIPT_PATH" .jsonl)/subagents/agent-$AGENT_ID.jsonl"
    if [ ! -f "$SUB_TRANSCRIPT" ]; then
      # 世代によっては transcript_path がサブエージェント自身の transcript を指す。
      case "$TRANSCRIPT_PATH" in
        */subagents/agent-*.jsonl) SUB_TRANSCRIPT="$TRANSCRIPT_PATH" ;;
      esac
    fi
    if [ -f "$SUB_TRANSCRIPT" ]; then
      FABLE_GUARD_EXTRACT_SUBAGENT_MODEL_PY() {
        cat <<'PY'
import json
import sys


def main() -> None:
    # サブエージェントの実モデルは assistant メッセージの message.model。
    # advisor_tool や api-request-shape 等の別用途 model 記録は拾わない
    # （緩い正規表現だと親モデルの名前が混ざって誤検知する）。
    model = ""
    for line in sys.stdin:
        try:
            entry = json.loads(line)
        except Exception:
            continue
        message = entry.get("message")
        if isinstance(message, dict):
            value = message.get("model")
            if isinstance(value, str) and value:
                model = value
    print(model)


try:
    main()
except Exception:
    print("")
PY
      }
      MODEL="$(tail -n 200 -- "$SUB_TRANSCRIPT" 2>/dev/null | command python3 <(FABLE_GUARD_EXTRACT_SUBAGENT_MODEL_PY) 2>/dev/null)"
    fi
  fi
  # サブエージェントの実モデルが解決できなければ判定不能。fail-open で抜ける。
  [ -n "$MODEL" ] || exit 0
elif [ -z "$MODEL" ] && [ -n "$TRANSCRIPT_PATH" ]; then
  # stdin 直下に model が無ければ transcript_path の JSONL 末尾（最大200行）から拾う。
  # transcript 全体は読み込まない（tail コマンドでディスク末尾のみ走査する）。
  FABLE_GUARD_EXTRACT_MODEL_PY() {
    cat <<'PY'
import re
import sys


def main() -> None:
    text = sys.stdin.read()
    matches = re.findall(r'"model"\s*:\s*"([^"]+)"', text)
    print(matches[-1] if matches else "")


try:
    main()
except Exception:
    print("")
PY
  }
  MODEL="$(tail -n 200 -- "$TRANSCRIPT_PATH" 2>/dev/null | command python3 <(FABLE_GUARD_EXTRACT_MODEL_PY) 2>/dev/null)"
fi

# モデルが判定できなければ何もしない（fail-open）。
[ -n "$MODEL" ] || exit 0

MODEL_LOWER="$(printf '%s' "$MODEL" | tr '[:upper:]' '[:lower:]')"

# [2026-08-13][feat] リマインドの強さを agents.yaml（model_catalog.pm_models）から読む。
# 背景:
#   - ユーザー依頼意図: Fable は強め・Opus は軽め、という強制力の差を付けたい。
#   - 守るべき業務ルール: hook にモデル名を直書きしない（reference-over-hardcode）。
#     配布先PJから正本を引くため参照は絶対パス（相対だと配布先 cwd で解決できない）。
#   - 他案不採用理由:
#     1) 台帳が読めない時に無音化する案は、Fable での実装検知が静かに死ぬため不採用。
#        読めない時は組み込み既定（fable=strict/1回目）へ縮退し、従来の挙動を保つ。
#     2) PyYAML を必須依存にする案は不採用（2026-08-13 codex レビュー 🟡）。hook は
#        これまで stdlib だけで動いており、PyYAML が無い配布先では Opus の soft ガードが
#        「エラーも出さず一生発火しない」形で静かに落ちる。PyYAML があれば使い、無ければ
#        implementation_guard ブロックだけを読む狭い stdlib フォールバックへ落とす。
#     3) agents.yaml から JSON 派生ファイルを生成して hook に読ませる案も不採用。
#        生成物が増えると「正本を変えたのに派生が古い」という、本プランで直している当の
#        問題を新設することになる（鮮度チェックの機構も別途必要になる）。
GUARD_LEDGER="${AGENT_HUB_AGENTS_YAML:-$HOME/business/AGENT-HUB/agents.yaml}"

FABLE_GUARD_RESOLVE_TIER_PY() {
  cat <<'PY'
from __future__ import annotations

import os

model = (os.environ.get("HOOK_MODEL_LOWER") or "").strip()
ledger = os.environ.get("HOOK_GUARD_LEDGER") or ""


def emit(tier: str, after_edits: str, repeat_edits: str, label: str) -> None:
    print(tier)
    print(after_edits)
    print(repeat_edits)
    print(label)


def pick(pm_models: dict) -> tuple[str, str, str, str] | None:
    """Return (tier, after_edits, repeat_edits, label) for the first model matching `model`."""
    for name, entry in pm_models.items():
        if not isinstance(entry, dict):
            continue
        guard = entry.get("implementation_guard")
        if not isinstance(guard, dict):
            continue
        needle = str(guard.get("runtime_match") or "").strip().lower()
        if not needle or needle not in model:
            continue
        tier = str(guard.get("tier") or "strict").strip().lower()
        try:
            after_edits = max(1, int(guard.get("after_edits", 1)))
        except (TypeError, ValueError):
            after_edits = 1
        # [2026-10-08][fix] Issue #2133: 初回リマインド後の再リマインド間隔。
        # 未指定・0・不正値は「再リマインドしない」（従来挙動）。
        try:
            repeat_edits = max(0, int(guard.get("repeat_edits", 0)))
        except (TypeError, ValueError):
            repeat_edits = 0
        return (
            tier,
            str(after_edits),
            str(repeat_edits),
            str(entry.get("display_name") or name),
        )
    return None


def load_with_yaml(text: str) -> dict:
    import yaml  # type: ignore

    data = yaml.safe_load(text) or {}
    pm_models = ((data.get("model_catalog") or {}).get("pm_models")) or {}
    if not isinstance(pm_models, dict):
        raise ValueError("pm_models is not a mapping")
    return pm_models


def load_without_yaml(text: str) -> dict:
    """Narrow stdlib fallback for hosts without PyYAML.

    Not a YAML parser: it only walks the fixed two-level shape
    `model_catalog: -> pm_models: -> <model>: -> implementation_guard: -> <scalar>`
    at the indentation agents.yaml actually uses.  Anything it fails to
    recognise simply yields no match, which degrades to the same built-in
    default as an unreadable ledger — never to a wrong tier.
    """
    pm_models: dict[str, dict] = {}
    in_catalog = in_pm = False
    current: dict | None = None
    in_guard = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if indent == 0:
            in_catalog = stripped == "model_catalog:"
            in_pm = False
            current = None
            in_guard = False
            continue
        if not in_catalog:
            continue
        if indent == 2:
            in_pm = stripped == "pm_models:"
            current = None
            in_guard = False
            continue
        if not in_pm:
            continue
        if indent == 4 and stripped.endswith(":"):
            current = {}
            pm_models[stripped[:-1].strip()] = current
            in_guard = False
            continue
        if current is None:
            continue
        if indent == 6:
            in_guard = stripped == "implementation_guard:"
            if not in_guard and ":" in stripped:
                key, _, value = stripped.partition(":")
                if key.strip() == "display_name":
                    current["display_name"] = value.strip().strip('"').strip("'")
            continue
        if indent == 8 and in_guard and ":" in stripped:
            key, _, value = stripped.partition(":")
            guard = current.setdefault("implementation_guard", {})
            guard[key.strip()] = value.strip().strip('"').strip("'")
    return pm_models


try:
    with open(ledger, encoding="utf-8") as handle:
        text = handle.read()
    try:
        pm_models = load_with_yaml(text)
    except ImportError:
        pm_models = load_without_yaml(text)
    hit = pick(pm_models)
    if hit is None:
        # 台帳は読めたが該当モデルなし＝このモデルは対象外。無音にする。
        emit("", "", "", "")
    else:
        emit(*hit)
except Exception:
    # 台帳が開けない・壊れている等。組み込み既定へ縮退する。
    emit("FALLBACK", "", "", "")
PY
}

GUARD_TIER=""
GUARD_AFTER_EDITS=""
GUARD_REPEAT_EDITS=""
GUARD_LABEL=""
GUARD_RESOLVED="$(HOOK_MODEL_LOWER="$MODEL_LOWER" HOOK_GUARD_LEDGER="$GUARD_LEDGER" \
  command python3 <(FABLE_GUARD_RESOLVE_TIER_PY) 2>/dev/null)"
{
  IFS= read -r GUARD_TIER || true
  IFS= read -r GUARD_AFTER_EDITS || true
  IFS= read -r GUARD_REPEAT_EDITS || true
  IFS= read -r GUARD_LABEL || true
} <<< "$GUARD_RESOLVED"

if [ -z "$GUARD_TIER" ] || [ "$GUARD_TIER" = "FALLBACK" ]; then
  # 縮退: 従来どおり Fable だけを strict / 1回目で見る。
  # [2026-10-08][fix] Issue #2133: 縮退時も初回警告で止まらないよう、組み込み既定として
  #   5回ごとの解除確認を持たせる（台帳側の fable 既定と同じ間隔）。
  case "$MODEL_LOWER" in
    *fable*)
      GUARD_TIER="strict"
      GUARD_AFTER_EDITS="1"
      GUARD_REPEAT_EDITS="5"
      GUARD_LABEL="Fable"
      ;;
    *) exit 0 ;;
  esac
fi

case "$GUARD_AFTER_EDITS" in
  ''|*[!0-9]*) GUARD_AFTER_EDITS="1" ;;
esac
[ "$GUARD_AFTER_EDITS" -ge 1 ] || GUARD_AFTER_EDITS=1
case "$GUARD_REPEAT_EDITS" in
  ''|*[!0-9]*) GUARD_REPEAT_EDITS="0" ;;
esac
[ "$GUARD_REPEAT_EDITS" -ge 0 ] || GUARD_REPEAT_EDITS=0
[ -n "$GUARD_LABEL" ] || GUARD_LABEL="このモデル"

# 対象モデルのセッション確定。
# セッション ID が取れなければスロットルできないため、何もせず抜ける（fail-open）。
[ -n "$SESSION_HASH" ] || exit 0

MARKER="$CACHE_DIR/fable-guard-$SESSION_HASH"
COUNTER="$CACHE_DIR/fable-guard-$SESSION_HASH.count"
# [2026-10-08][fix] Issue #2133: tier に関わらず編集回数を常に数える。
# 初回リマインドは after_edits 回目、それ以降は repeat_edits 回ごとに解除確認を出す
# 判定へカウンタが要るため、従来の「after_edits>1 の時だけ数える」分岐を撤去した。
printf 'x' >> "$COUNTER" 2>/dev/null || true
EDITS="$(wc -c < "$COUNTER" 2>/dev/null | tr -d ' ')"
case "$EDITS" in
  ''|*[!0-9]*) EDITS=0 ;;
esac

# after_edits 回目の実装編集で初めて出す（soft tier 用）。1 なら従来どおり初回で出る。
if [ "$EDITS" -lt "$GUARD_AFTER_EDITS" ]; then
  exit 0
fi

# [2026-10-08][fix] Issue #1921: 「今すぐ委譲する定型プロンプト」へのポインタ。
# 本文は agents.yaml fable_usage_policy.document_drafting.delegate_prompt が正本
# （hook へ本文を複製しない）。strict/soft・初回/再リマインドの4文面に共通で添える。
# [2026-11-10][fix]
# 背景: 伸太郎さん 2026-11-10「Fable 5.2 にともなってプロンプトの修正が必要」。承認済みプランの質問 delegate は A。
#   公式ガイド: 委譲を促す常設の文があると Fable 5.2 は進んで委譲し、費用が増える。費用を先に書いた説明で委譲は約3分の1減った。
#   守る決まり: まとまった実装・並列・大量読みの委譲と、モデルの割り振り（agents.yaml）は変えない。Sol など実装禁止のモデルは従来どおり。
#   他案不採用: 合図を消す案は、大きな実装を本体が抱えて使用量が増えるため不採用。行数で判定する仕組みの新設は、数え方の分岐を増やすだけなので不採用。
# 対応: strict の文面を「委譲するかをもう一度考える。数行の直しなら続行可」へ変更し、DOC_DELEGATE_HINT に「数行の直しは対象外」を追記。
#   soft の文面・編集回数の数え方・縮退時の既定（台帳が読めない時は1回目）は変更なし。
DOC_DELEGATE_HINT="文書（HTML・スキル本文・current.md）の整形・反復修正なら（数行の直しは対象外）、要点を箇条書きにして sonnet サブエージェントへ委譲する既定です（定型: agents.yaml task_routing.fable_usage_policy.document_drafting.delegate_prompt）。"

if [ "$EDITS" -eq "$GUARD_AFTER_EDITS" ]; then
  : > "$MARKER" 2>/dev/null || true
  if [ "$GUARD_TIER" = "soft" ]; then
    MSG="💡 ${GUARD_LABEL} セッションで実装編集が続いています。${GUARD_LABEL} はなるべく頭脳（設計・診断・承認判断・検証）に使いたいモデルです。まとまった実装は AI worker（agent-dispatch）または Claude サブエージェントへ委譲できないか一度検討してください（そのまま続けても構いません）。${DOC_DELEGATE_HINT}"
  else
    MSG="⚠️ ${GUARD_LABEL} セッションで本体の編集が ${EDITS} 回になりました。委譲するかをもう一度考えてください。1ファイル・数行の直しを続けているだけなら、そのまま進めて構いません。それより大きい実装（複数ファイル・まとまった実装）になっているなら、AI worker（agent-dispatch）または Claude サブエージェントへ委譲してください。${DOC_DELEGATE_HINT}"
  fi
else
  # [2026-10-08][fix] Issue #2133: 初回リマインド後も実装編集が続く場合、
  # repeat_edits 回ごとに「緊急例外（急ぎモード）はまだ有効か」の解除確認を出す。
  # 緊急例外はタスク単位が規約（agents.yaml fable_usage_policy.emergency_exception）。
  [ "$GUARD_REPEAT_EDITS" -ge 1 ] || exit 0
  SINCE_FIRST=$((EDITS - GUARD_AFTER_EDITS))
  [ $((SINCE_FIRST % GUARD_REPEAT_EDITS)) -eq 0 ] || exit 0
  if [ "$GUARD_TIER" = "soft" ]; then
    MSG="💡 ${GUARD_LABEL} セッションで実装編集が続いています（このセッション累計 ${EDITS} 回）。緊急例外（利用者明示の PM 直実装）で対応中なら解除条件を確認し、収束済みなら解除を宣言して以後の作業は委譲判定（use_when/use_not_when）へ戻ってください（そのまま続けても構いません）。${DOC_DELEGATE_HINT}"
  else
    MSG="⚠️ ${GUARD_LABEL} セッションで実装編集が続いています（このセッション累計 ${EDITS} 回）。緊急例外はタスク単位の措置です。まだ緊急なら解除条件を確認し、障害・急ぎ事由が収束していれば解除を宣言してください。1ファイル・数行の直しを続けているだけなら、そのまま進めて構いません。解除後の新規作業は委譲判定（use_when/use_not_when）をやり直し、実装は AI worker（agent-dispatch）または Claude サブエージェントへ委譲してください。${DOC_DELEGATE_HINT}"
  fi
fi

# lib が無い配布先でも壊れない no-op fallback（delegation-routing-backstop と同型）。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/telemetry-lib.sh" 2>/dev/null || agent_hub_telemetry_log(){ :; }
agent_hub_telemetry_log "fable_implementation_guard" "fable-implementation-guard" "fired" "" 2>/dev/null || true

# 標準の PostToolUse JSON フィードバック（delegation-routing-backstop.sh と同型の
# decision/reason スキーマ）。編集自体は取り消されず、reason がモデルへ渡る。MSG は
# ここでは固定短文（ユーザー入力に依存しない）のため env 経由でも安全。
HOOK_REASON="$MSG" python3 - <<'PY' 2>/dev/null || printf '%s\n' "$MSG" >&2
import json
import os

print(json.dumps({"decision": "block", "reason": os.environ.get("HOOK_REASON", "")}, ensure_ascii=False))
PY

exit 0
