#!/bin/bash
# UserPromptSubmit hook for gbrain-recall reminders.
# Quiet by default (except the one-line current date/time): only prints the reminder block when the prompt contains a known keyword group
# (bug/investigation or management-consultation/strategy), or when
# GBRAIN_RECALL_PREFLIGHT_FORCE=1 is set.
# Availability is a model/user check. This hook only prints a reminder; it does
# not inspect a catalog or call an MCP tool.
#
# [2026-08-04][feat] G-Brain ハーネス Phase 1（gbrain-recall rule と対の hook）
# 背景:
#   - ユーザー依頼意図: .claude/rules/general/gbrain-recall.md の発火条件表（バグ修正/障害調査→
#     tech-gbrain、経営相談/戦略→shintaro-gbrain）を、通常の会話でも軽量に思い出させたい。
#   - 守るべき業務ルール: 重い処理は禁止（軽量 grep のみ）。検索を実行するかどうかの判断はモデル側に
#     残す（rule §2）。既存の agent-memory-preflight.sh / handover-preflight.sh と同型の
#     UserPromptSubmit hook 実装様式に倣う（quiet-by-default・JSON stdin パース・FORCE env）。
#   - 他案不採用理由: hook 側で自動的に search ツールを呼ぶ案は、誤爆時にノイズ・不要な MCP 呼び出しが
#     発生するため不採用（rule §2 のとおりリマインドに留める）。
#   - tool availability は初期 tool 一覧の欠落を OFF と見なさず、共通 rule の証拠順序を案内する。
# 対応: 新規 hook を追加。settings/gbrain-recall-preflight.json（Claude）と
#   settings-codex/gbrain-recall-preflight.json（Codex）を同一 PR で追加する。
#
# [2026-09-26][feat] 出パンダ区分・権限リマインダーを本 hook に相乗り（伸太郎さん承認）。
# 背景:
#   - ユーザー依頼意図: 従業員の区分・権限・グループ分けを設計・変更する会話で、
#     depanda-staff-roles スキル（正本は出パンダ）を思い出させたい。
#   - 守るべき業務ルール: 発火語・案内文は hook-library/lib/depanda-roles-policy.json
#     （新規・独立ファイル）から読む。既存 gbrain-recall-policy.json は変更しない
#     （相談/バグ/経営の既存3パターンの挙動は変えない）。JSON が無い・壊れている場合は
#     無言でスキップし exit 0（既存の gbrain-recall-policy.json 読込失敗時のような
#     エラー出力はしない — 本リマインダーは付加機能のため fail-open を静かに保つ）。
#   - 他案不採用理由: 新規スクリプト+settings配線は最小変更に反するため不採用
#     （既存 UserPromptSubmit matcher にそのまま相乗りできる）。
# 対応: depanda-roles-policy.json を読み、キーワード一致時に案内行を1行追加する。
#   既存3パターンの出力・判定には触れない。
#
# [2026-10-30][feat] 現在日時（曜日つき・JST）を、発火語に関係なく毎回1行だけ出す。
# 背景:
#   - ユーザー依頼意図: AI が日付・曜日を学習の cutoff や記憶で手書きして間違える（2026-10-30 に
#     11/4（水）を「火」、11/7（土）を「金」と書いた）。date コマンドの値を毎回の発話に注入し、
#     「記憶で書かない」を仕組みにしたい（伸太郎さん発言 2026-10-30）。
#   - 守るべき業務ルール: 値は hook 実行時の `TZ=Asia/Tokyo date` から取る（locale 依存を避けるため
#     LC_ALL=C 固定、曜日は %u から日本語へ変換）。既存の発火語ロジック・出力（相談/バグ/経営/
#     出パンダ区分）は変えない。ルール本文は response-style.md「日付・曜日の書き方」。
#   - 他案不採用理由: 「AI の記憶に任せる」案は今日まさに曜日を間違えたので不採用。新しい hook を
#     1本増やす案は配布登録（manifest・settings・各 client 同期）が増えるため不採用で、全 PJ に
#     既に配線済みの本 hook に1行足す。
# 対応: スクリプト冒頭（python 呼出しの前）で1行 print する。発火語なしの時は、この1行だけが出る。

set -euo pipefail

RAW_INPUT="$(cat || true)"

# 現在日時（JST・曜日つき）。date が使えない環境では無言でスキップ（fail-open）。
_now_jst="$(TZ=Asia/Tokyo LC_ALL=C date '+%Y-%m-%d %u %H:%M' 2>/dev/null || true)"
if [ -n "$_now_jst" ]; then
  _now_date="${_now_jst%% *}"
  _now_rest="${_now_jst#* }"
  _now_wd="${_now_rest%% *}"
  _now_time="${_now_rest#* }"
  case "$_now_wd" in
    1) _now_wd_ja="月" ;; 2) _now_wd_ja="火" ;; 3) _now_wd_ja="水" ;; 4) _now_wd_ja="木" ;;
    5) _now_wd_ja="金" ;; 6) _now_wd_ja="土" ;; 7) _now_wd_ja="日" ;; *) _now_wd_ja="" ;;
  esac
  if [ -n "$_now_wd_ja" ]; then
    printf '現在日時: %s（%s）%s JST（date の値。日付・曜日はこれかコマンドで確かめる。記憶で書かない）\n' \
      "$_now_date" "$_now_wd_ja" "$_now_time"
  fi
fi

# [2026-11-18][feat] Issue #5142: 同じ作業フォルダで別の claude が動いていたら1回だけ知らせる。
# 背景:
#   - ユーザー依頼意図: Orca で同じ会話を `claude --resume <id> --fork-session` として端末側にも
#     開いた時、2つの Claude が同じ作業場所（同じ worktree・同じ Git 管理外の成果物フォルダ）で
#     同じ文書の作り直しを同時に進め、気づかなければ片方の変更が消える所だった。発言のたびに
#     同じ cwd の別 claude プロセスを機械検知し、書き込み前に分担を決めさせたい（Issue #5142）。
#   - 守るべき業務ルール: 新しい hook（settings 配線）は増やさず、全 PJ に配線済みの本 hook に
#     相乗りする（「新しい hook は増やさず、既存の UserPromptSubmit の見張りに足す」）。
#     発火語に関係なく毎回軽く調べ、該当した時だけ短く出す（止めない）。セッション1回スロットルは
#     XDG cache のマーカーで行いリポを dirty にしない（#1701 教訓）。検知が失敗しても発言の処理を
#     止めない（python 呼び出しに || true・python 内の全経路で exit 0 の fail-open）。
#   - 他案不採用理由: 自分の claude 祖先が見つかる時だけ検知する（Codex 等では自分を特定できず
#     無言で終わる）。自分の子プロセス（サブエージェント）と、親が同じプロセス（同一起動元の兄弟）
#     は数えない（Issue #5142 の受け入れ条件どおり）。
#   - テスト用の差し替え口: AGENT_HUB_CONCURRENT_CLAUDE_TABLE（pid/ppid/comm/cwd の TSV）、
#     AGENT_HUB_CONCURRENT_CLAUDE_SELF_PID（自分 pid）、AGENT_HUB_CONCURRENT_CLAUDE_CACHE
#     （マーカー置き場）、AGENT_HUB_CONCURRENT_CLAUDE_DISABLE=1（本検知だけを止める）。
HOOK_INPUT="$RAW_INPUT" command python3 - <<'PY' || true
import hashlib
import json
import os
import subprocess

try:
    if os.environ.get("AGENT_HUB_CONCURRENT_CLAUDE_DISABLE", "0") == "1":
        raise SystemExit(0)


    def _payload(text):
        try:
            parsed = json.loads(text)
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}


    def _is_claude(comm):
        return os.path.basename(comm or "") in {"claude", "claude.exe"}


    def _parse_table(text):
        rows = {}
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            try:
                pid, ppid = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            rows[pid] = (ppid, parts[2].strip(), parts[3].strip())
        return rows


    def _probe_cwds(pids):
        cwds = {}
        if not pids:
            return cwds
        try:
            result = subprocess.run(
                ["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(str(p) for p in pids)],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except Exception:
            return cwds
        current = None
        for line in result.stdout.splitlines():
            if line.startswith("p"):
                try:
                    current = int(line[1:])
                except ValueError:
                    current = None
            elif line.startswith("n") and current is not None:
                cwds[current] = line[1:]
        return cwds


    def _probe_table():
        try:
            result = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,comm="],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except Exception:
            return {}
        if result.returncode != 0:
            return {}
        rows = {}
        claude_pids = []
        for line in result.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            try:
                pid, ppid = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            comm = os.path.basename(parts[2].strip())
            rows[pid] = (ppid, comm, "")
            if comm in {"claude", "claude.exe"}:
                claude_pids.append(pid)
        for pid, cwd in _probe_cwds(claude_pids).items():
            if pid in rows:
                rows[pid] = (rows[pid][0], rows[pid][1], cwd)
        return rows


    def _table():
        fixture = os.environ.get("AGENT_HUB_CONCURRENT_CLAUDE_TABLE", "").strip()
        if fixture:
            with open(fixture, encoding="utf-8") as fh:
                return _parse_table(fh.read())
        return _probe_table()


    def _ancestors(rows, start, limit=64):
        chain = []
        seen = set()
        current = start
        while len(chain) < limit:
            row = rows.get(current)
            if row is None:
                break
            ppid = row[0]
            if ppid <= 0 or ppid == current or ppid in seen:
                break
            seen.add(ppid)
            chain.append(ppid)
            current = ppid
        return chain


    payload = _payload(os.environ.get("HOOK_INPUT", ""))
    rows = _table()
    if not rows:
        raise SystemExit(0)

    raw_self = os.environ.get("AGENT_HUB_CONCURRENT_CLAUDE_SELF_PID", "").strip()
    self_pid = int(raw_self) if raw_self.isdigit() else os.getpid()
    chain = [self_pid] + _ancestors(rows, self_pid)
    my_claude = next(
        (pid for pid in chain if _is_claude(rows.get(pid, (0, "", ""))[1])),
        None,
    )
    if my_claude is None:
        raise SystemExit(0)
    my_ppid = rows[my_claude][0]
    family = set(chain)

    cwd_value = payload.get("cwd")
    if not isinstance(cwd_value, str) or not cwd_value.strip():
        cwd_value = os.getcwd()
    my_cwd = os.path.realpath(cwd_value)

    hits = []
    for pid, (ppid, comm, cwd) in rows.items():
        if not _is_claude(comm) or pid in family or ppid == my_ppid:
            continue
        if my_claude in _ancestors(rows, pid):
            continue
        if not cwd or os.path.realpath(cwd) != my_cwd:
            continue
        hits.append(pid)
    if not hits:
        raise SystemExit(0)

    session_id = payload.get("session_id") or payload.get("sessionId") or ""
    if isinstance(session_id, str) and session_id:
        key = hashlib.sha256(session_id.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
    else:
        key = f"pid-{my_claude}"
    cache_base = os.environ.get("AGENT_HUB_CONCURRENT_CLAUDE_CACHE", "").strip() or os.path.join(
        os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache"),
        "agent-hub",
        "hooks",
        "concurrent-claude",
    )
    marker_dir = os.path.join(cache_base, hashlib.sha256(my_cwd.encode("utf-8", errors="surrogatepass")).hexdigest()[:16])
    marker = os.path.join(marker_dir, key)
    if os.path.exists(marker):
        raise SystemExit(0)
    try:
        os.makedirs(marker_dir, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("notified\n")
    except Exception:
        pass  # 永続化に失敗しても通知は出す（見逃すより毎回の短い通知を選ぶ）

    print("concurrent-claude notice:")
    print("- 同じ作業場所（cwd）で別の Claude が動いています。")
    print("- 書き込む前に ListAgents で相手を確かめ、SendMessage で分担を決めてください。")
    print("- 本人への報告では「この会話の写し（同じ Claude）」のように、何の事かを先に書いてください。")
except SystemExit:
    raise
except Exception:
    raise SystemExit(0)
PY

HOOK_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" 2>/dev/null && pwd || true)"
HOOK_INPUT="$RAW_INPUT" HOOK_LIB_DIR="$HOOK_LIB_DIR" command python3 - <<'PY'
import json
import os
import re
import sys


def prompt_from_payload(text: str) -> str:
    if not text.strip():
        return ""
    try:
        payload = json.loads(text)
    except Exception:
        return text
    if not isinstance(payload, dict):
        return ""
    for key in ("user_prompt", "userPrompt", "prompt", "message", "text"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
    nested = payload.get("tool_input")
    if isinstance(nested, dict):
        for key in ("user_prompt", "userPrompt", "prompt", "message", "text"):
            value = nested.get(key)
            if isinstance(value, str):
                return value
    return ""


# [2026-09-08][feat] 発火語は hook-library/lib/gbrain-recall-policy.json（正本）から読む。
# 背景: 以前は本スクリプトの3配列・registries/gbrain-recall-policy.yaml・rule §1 の3か所に散り、
#   人間の注意書き（「同一 PR で直す」）だけで揃えていた。tests/test_hook_policy_registry.py が
#   ハードコード配列の残存と registry⊆lib のずれを赤にする。
_POLICY_PATH = os.environ.get("GBRAIN_RECALL_POLICY_PATH") or os.path.join(
    os.environ.get("HOOK_LIB_DIR", ""), "gbrain-recall-policy.json"
)
try:
    with open(_POLICY_PATH, encoding="utf-8") as _f:
        _PATTERNS = json.load(_f).get("patterns", {})
except Exception as _exc:  # fail-open だが黙らない
    print("gbrain-recall preflight:")
    print(f"- 台帳 gbrain-recall-policy.json が読めません（{_exc}）。詳細: .claude/rules/general/gbrain-recall.md")
    raise SystemExit(0)


def _words(key: str):
    return [w for w in _PATTERNS.get(key, {}).get("keywords", []) if isinstance(w, str) and w]


CONSULT_BOTH_KEYWORDS = _words("consult_both")
TECH_ONLY_KEYWORDS = _words("tech_only")
BUSINESS_ONLY_KEYWORDS = _words("business_only")

CONSULT_BOTH_RE = re.compile("|".join(re.escape(w) for w in CONSULT_BOTH_KEYWORDS))
TECH_ONLY_RE = re.compile("|".join(re.escape(w) for w in TECH_ONLY_KEYWORDS))
BUSINESS_ONLY_RE = re.compile("|".join(re.escape(w) for w in BUSINESS_ONLY_KEYWORDS))

# [2026-09-26][feat] 出パンダ区分・権限リマインダー（独立 policy・fail-open は静かにスキップ）。
# 台帳が無い・壊れている場合でも、既存3パターンの判定・出力には影響しない。
_DEPANDA_POLICY_PATH = os.environ.get("DEPANDA_ROLES_POLICY_PATH") or os.path.join(
    os.environ.get("HOOK_LIB_DIR", ""), "depanda-roles-policy.json"
)
def _depanda_words(policy: dict):
    return [w for w in policy.get("keywords", ()) if isinstance(w, str) and w]


def _depanda_reminder_text(policy: dict) -> str:
    value = policy.get("reminder", "")
    return value if isinstance(value, str) and value else ""


_DEPANDA_KEYWORDS = _depanda_words({})
_DEPANDA_REMINDER = _depanda_reminder_text({})
try:
    with open(_DEPANDA_POLICY_PATH, encoding="utf-8") as _df:
        _depanda_policy = json.load(_df)
    _DEPANDA_KEYWORDS = _depanda_words(_depanda_policy)
    _DEPANDA_REMINDER = _depanda_reminder_text(_depanda_policy)
except Exception:
    pass  # missing/invalid JSON: 無言でスキップ（本リマインダーだけ機能しない）

DEPANDA_ROLES_RE = re.compile("|".join(re.escape(w) for w in _DEPANDA_KEYWORDS)) if _DEPANDA_KEYWORDS else None

# [2026-11-02][feat] 説明の依頼の案内（独立 policy・fail-open は静かにスキップ）。
# 背景: 伸太郎さん 2026-11-02「言われないと動かないのはあってはならない」。説明の依頼で
#   分かりやすい説明ページ（図つき・検品つき）を作る手順を、毎回の発言で思い出させたい。
# 守るべき業務ルール: 発火語・案内文は hook-library/lib/explain-visual-policy.json から読む。
#   台帳が無い・壊れている時は無言でスキップし、既存の判定・出力は変えない。
# 他案不採用理由: ルール文の追記だけでは既に3か所にあっても守れなかったため不採用。
_EXPLAIN_POLICY_PATH = os.environ.get("EXPLAIN_VISUAL_POLICY_PATH") or os.path.join(
    os.environ.get("HOOK_LIB_DIR", ""), "explain-visual-policy.json"
)
def _explain_words(policy: dict):
    return [w for w in policy.get("keywords", ()) if isinstance(w, str) and w]


def _explain_message_text(policy: dict) -> str:
    value = policy.get("message", "")
    return value if isinstance(value, str) and value else ""


_EXPLAIN_KEYWORDS = _explain_words({})
_EXPLAIN_MESSAGE = _explain_message_text({})
try:
    with open(_EXPLAIN_POLICY_PATH, encoding="utf-8") as _ef:
        _explain_policy = json.load(_ef)
    _EXPLAIN_KEYWORDS = _explain_words(_explain_policy)
    _EXPLAIN_MESSAGE = _explain_message_text(_explain_policy)
except Exception:
    pass  # missing/invalid JSON: 無言でスキップ（本案内だけ出ない）

EXPLAIN_VISUAL_RE = re.compile("|".join(re.escape(w) for w in _EXPLAIN_KEYWORDS)) if _EXPLAIN_KEYWORDS else None

raw = os.environ.get("HOOK_INPUT", "")
prompt = prompt_from_payload(raw)
forced = os.environ.get("GBRAIN_RECALL_PREFLIGHT_FORCE", "0") == "1"

consult_both_hit = bool(CONSULT_BOTH_RE.search(prompt))
tech_hit = bool(TECH_ONLY_RE.search(prompt))
business_hit = bool(BUSINESS_ONLY_RE.search(prompt))
depanda_roles_hit = bool(DEPANDA_ROLES_RE and DEPANDA_ROLES_RE.search(prompt))
explain_hit = bool(EXPLAIN_VISUAL_RE and EXPLAIN_VISUAL_RE.search(prompt))
any_hit = consult_both_hit or tech_hit or business_hit or depanda_roles_hit or explain_hit

if not forced and not any_hit:
    raise SystemExit(0)

print("gbrain-recall preflight:")
if not any_hit:
    print("- 該当キーワードなし（FORCE 表示）")
if consult_both_hit:
    # [2026-08-30] jtt-gbrain（3つ目・会社そのもの）は「あるなら追加で見る」。必須2つの検索は止めない。
    # [2026-10-04] 接続はMy GBrainへ統一。必要sourceの確認と案内専用の境界は保つ。
    print("- My GBrainでsource shintaro-gbrain と tech-gbrain-shared の両方を検索してから着手（相談・直し・判断）")
    print("- My GBrainの会社source jtt-gbrainは許可・取得可能なら追加で見る。不足は明示する")
elif tech_hit:
    print("- My GBrainでsource tech-gbrain-shared を検索してから着手（バグ修正・障害調査・回帰）")
elif business_hit:
    print("- My GBrainでsource shintaro-gbrain を検索してから着手（経営相談・戦略・クレーム対応）")
    print("- My GBrainの会社source jtt-gbrainは許可・取得可能なら追加で見る")
if depanda_roles_hit and _DEPANDA_REMINDER:
    # [2026-09-26][feat] 既存3パターンと独立の追加行。他パターンの出力を変更しない。
    print(f"- {_DEPANDA_REMINDER}")
if explain_hit and _EXPLAIN_MESSAGE:
    # [2026-11-02][feat] 既存の判定と独立の追加行。他パターンの出力を変更しない。
    print(f"- {_EXPLAIN_MESSAGE}")
print("- tool availability: 初期 tool 一覧の欠落だけでは可否を決めない")
print("- status の証拠順序: セッション catalog → 遅延 catalog → 選択状態 → runtime 実測 → 結論")
print("- status: AVAILABLE / NOT_SELECTED / RUNTIME_UNAVAILABLE / UNPROVEN")
print("- hook は案内のみ。catalog 探索・MCP tool 呼出しは自動実行しない")
# [2026-10-04][fix] 配布先で読めるruntimeパスを案内する。HUB専用パス固定は参照切れになるため採らない。
print("- 接続名とsourceは別。source確認・legacy read条件・二重保存防止は.claude/skills/agentmemory-routing/SKILL.mdを読む（HUB正本: skills/agentmemory-routing/SKILL.md）")
print("- 詳細: .claude/rules/general/gbrain-recall.md")
print("- 共通ルール: .claude/rules/general/tool-availability-resolution.md")
PY
