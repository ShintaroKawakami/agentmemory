#!/usr/bin/env bash
# PreToolUse: マウス（実カーソル）を実際に動かす道具の許可制（見張り）。
# [2026-11-02][feat]
# 背景: 伸太郎さん 2026-11-02「マウス操作が勝手に使われるのは絶対やりたくない・それを当たり前にしたい」
# 守る: カーソルを動かさない道具は止めない（kimi-cu・agent-desktop の普段の動き・WebBridge）
# 不採用: 文章の決まりのまま（守られる保証が無い）/ 許可の札で通す別の通り道（今回は作らない）
# 対応: computer use と agent-desktop --headed に ask。確認が出ない動かし方
#   （permission_mode が bypassPermissions・dontAsk、または Codex 配線の環境変数）では deny。
#   入力 JSON が読めない時は何も出さず exit 0（通常の許可の流れに任せる）。
# [2026-11-06][feat]
# 背景: 伸太郎さん 2026-11-06「agent-desktopを使う時は僕の作業を邪魔しない、それを前提に」。
#   --headed なしでも、前面に出す・窓を動かす・クリップボードを書く・権限の画面を開く・
#   宛先なしの press（本人が打っているアプリにキーが入る）・cmd／ctrl の press は本人の画面を変える。
# 守る: ref の操作（click・type・get）と宛先付きの return・tab・escape などは止めない。
#   止める命令名の一覧はこのファイルの DISRUPTIVE が正本（skills/agent-desktop-ja/SKILL.md は決まりだけ）。
#   命令文は1命令ずつに分けて読む（grep・commit の文中の語・echo の引数では止めない）。
#   --help の免除は `--` より前だけ（`clipboard-set -- --help` は値なので止める）。
#   batch は命令文に直接書いた JSON だけを読む。変数・$(cat …) で渡す中身は読めないので止める。
#   JSON として読むのは batch の後の最初の引数だけ（`batch "$STEPS"; echo '[]'` の [] は見ない）。
#   bash／sh／zsh の -c は -lc・-ec のようなまとめ書きも中身を読む。
#   agent-desktop の語は引用符を守って読み直す（`--session "s;1"` で切れない）。
#   命令名・press のキー・batch の JSON に $ や ` があれば中身が変わるので止める。
#   sudo -u x・npx -y・env -u X など包む命令のオプションは読み飛ばす。
#   既知の限界: 区切りの見つけ方は引用符を見ないので、文字列の中の
#   「; agent-desktop focus-window」も止める側に倒れる（取りこぼすより確認を出す）。
# 不採用: press を全部止める（宛先付きの return・tab まで本人確認になり使えない）/
#   完全なシェル解析器・agent-desktop を包む自前の命令（保守が増える）。
# [2026-11-06][fix] 実装監査（PR #4907 の後）: スキルの「使わない」にある cursor-overlay（画面に印を出す）を
#   止めていなかった。cursor-overlay enable を止める（disable は通す）。batch の cursor-overlay は
#   引数の形を確かめていないので enable／disable を問わず止める。

set -uo pipefail

input="$(cat)"

HOOK_INPUT="$input" python3 - <<'PY' 2>/dev/null || true
import json
import os
import re
import shlex

FORCE_ENV = "BLOCK_PHYSICAL_POINTER_FORCE_DENY"
FORCE_MODES = ("bypassPermissions", "dontAsk")
COMPUTER_PREFIXES = ("mcp__computer-use__", "mcp__remote-devices__computer_")
HEADED = re.compile(r"(?<![\w-])--headed(?![\w-])")
AGENT_DESKTOP = re.compile(r"(?<![\w.-])agent-desktop(?![\w.-])")
SEPARATOR_OR_SUBSHELL = re.compile(r"[;&|`\n]|\$\(|<\(|>\(")

# --- 本人の画面を変える agent-desktop 命令（--headed なし）-------------------------
# 1命令ずつに分ける区切り。閉じ括弧では分けない（batch の文字に「)」が入っても壊さない）。
SEGMENT_SPLIT = re.compile(r"\|\||&&|[;&|\n`]|\$\(|<\(|>\(")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
WRAPPERS = {"sudo", "env", "command", "exec", "nohup", "time", "npx", "bunx", "xargs"}
SHELLS = {"bash", "sh", "zsh"}
# 値を1つ取るオプション（agent-desktop --help / press --help の Options 欄）。
VALUE_OPTS = {"--session", "--agent-id", "--trace", "--screenshot", "-w", "--wait-for",
              "--wait-for-gone", "--wait-timeout", "--app", "--window-id"}
DISRUPTIVE = {"focus-window", "move-window", "resize-window", "maximize", "minimize",
              "restore", "close-app", "clipboard-set", "clipboard-clear"}
MODIFIER = re.compile(r"(?i)(?:^|\+)(?:cmd|command|ctrl|control|super|meta|win)\+")
BATCH_VALUE_OPTS = {"--timeout-ms"}
DYNAMIC = re.compile(r"[$`]")
OPERATOR = re.compile(r"[;&|()<>]+")
# bash -c / -lc / -ec など、c を含む短いオプションのまとめ書き。
SHELL_C_FLAG = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
QUOTED_DISRUPTIVE = re.compile(r'"(' + "|".join(sorted(DISRUPTIVE)) + r')"')

HINT_TARGET = "press は宛先（--app か --window-id）を付ければ、前面のアプリに触らずに送れます。"
HINT_MODIFIER = ("cmd／ctrl のキーはコピー・閉じる・終了などで本人の作業を変えます。"
                 "ref の操作（click・type・get）に替えてください。")
HINT_OTHER = "読むだけなら snapshot --app <アプリ名> で前面に出さずに読めます。"
HINT_DYNAMIC = "命令名・キー・batch の JSON は変数で渡さず、そのまま書いてください（中身を確かめられません）。"
HINT_BATCH = ("batch の JSON は命令文に '[...]' のまま直接書いてください"
              "（変数・ファイルから渡すと中身を確かめられません）。")


def split_words(text):
    try:
        words = shlex.split(text)
    except ValueError:
        words = [w.strip("'\"") for w in text.split()]
    return [w.rstrip(")") or w for w in words]


def has_target(words):
    for w in words:
        if w in ("--app", "--window-id") or w.startswith(("--app=", "--window-id=")):
            return True
    return False


def first_subcommand(words):
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":
            return None, []
        if w in VALUE_OPTS:
            i += 2
            continue
        if w.startswith("-"):
            i += 1
            continue
        return w, words[i + 1:]
    return None, []


def press_combo(args):
    """press の <COMBO>（最初の位置引数）。オプションの値（アプリ名・待機条件）は見ない。"""
    i = 0
    while i < len(args):
        w = args[i]
        if w == "--":
            return args[i + 1] if i + 1 < len(args) else ""
        if w in VALUE_OPTS:
            i += 2
            continue
        if w.startswith("-"):
            i += 1
            continue
        return w
    return ""


def item_reason(item):
    if not isinstance(item, dict):
        return None
    cmd = item.get("command")
    args = item.get("args") if isinstance(item.get("args"), dict) else {}
    if cmd in DISRUPTIVE:
        return f"agent-desktop batch（{cmd}）", HINT_OTHER
    if cmd == "cursor-overlay":
        # batch の引数の形は確かめていないので、enable／disable を問わず確認に回す。
        return "agent-desktop batch（cursor-overlay）", HINT_OTHER
    if cmd == "launch" and args.get("activate"):
        return "agent-desktop batch（launch --activate）", HINT_OTHER
    if cmd == "permissions" and (args.get("guide") or args.get("request")):
        return "agent-desktop batch（permissions）", HINT_OTHER
    if cmd == "press":
        if not (args.get("app") or args.get("window_id")):
            return "agent-desktop batch（宛先なしの press）", HINT_TARGET
        combo = args.get("combo")
        if not isinstance(combo, str) or MODIFIER.search(combo):
            return "agent-desktop batch（cmd／ctrl のキー）", HINT_MODIFIER
    return None


def tail_words(tail):
    """tail の agent-desktop の後から、最初の区切り（; && | ( など）までの語。

    tail は 1 命令の頭から命令文の終わりまで。引用符を守って区切るので、
    `--session "s;1"` の ; で切れず、後ろの命令の語も混ぜない。読めない時は None。
    """
    try:
        lex = shlex.shlex(tail, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        return None
    i = next((k for k, w in enumerate(words) if w.rsplit("/", 1)[-1] == "agent-desktop"), None)
    if i is None:
        return None
    out = []
    for w in words[i + 1:]:
        if OPERATOR.fullmatch(w):
            break
        out.append(w)
    return out


def batch_arg(words):
    """batch の JSON 引数（batch の後の最初の位置引数）。無い時は None。"""
    i = 0
    seen_batch = False
    while i < len(words):
        w = words[i]
        if w == "--":
            return words[i + 1] if seen_batch and i + 1 < len(words) else None
        if w in VALUE_OPTS or w in BATCH_VALUE_OPTS:
            i += 2
            continue
        if w.startswith("-"):
            i += 1
            continue
        if not seen_batch:
            if w != "batch":
                return None
            seen_batch = True
            i += 1
            continue
        return w
    return None


def batch_reason(words):
    arg = batch_arg(words)
    items = None
    # $ や ` を含む JSON は実行時に中身が変わるので読まない（中身を読めない batch として止める）。
    if arg is not None and not DYNAMIC.search(arg):
        try:
            items = json.loads(arg)
        except ValueError:
            items = None
    if isinstance(items, list):
        for it in items:
            r = item_reason(it)
            if r:
                return r
        return None
    # 読めない batch（変数・$(cat …)・引用符のエスケープ）は止める側。
    text = arg or ""
    q = QUOTED_DISRUPTIVE.search(text)
    if q:
        return f"agent-desktop batch（{q.group(1)}）", HINT_OTHER
    if re.search(r'"(?:activate|guide|request)"\s*:\s*true', text):
        return "agent-desktop batch（前面に出す・設定画面を開く）", HINT_OTHER
    return "agent-desktop batch（中身を読めない）", HINT_BATCH


def disruptive_reason(words):
    opts = words[:words.index("--")] if "--" in words else words
    if "--help" in opts or "-h" in opts:
        return None
    sub, args = first_subcommand(words)
    if sub and DYNAMIC.search(sub):
        return "agent-desktop（命令名を変数で渡している）", HINT_DYNAMIC
    if sub in DISRUPTIVE:
        return f"agent-desktop {sub}", HINT_OTHER
    if sub == "cursor-overlay" and press_combo(args) == "enable":
        return "agent-desktop cursor-overlay enable（画面に印を出す）", HINT_OTHER
    if sub == "launch" and "--activate" in args:
        return "agent-desktop launch --activate", HINT_OTHER
    if sub == "permissions" and ("--guide" in args or "--request" in args):
        return "agent-desktop permissions（設定画面・確認画面を開く）", HINT_OTHER
    if sub == "press":
        if not has_target(words):
            return "agent-desktop press（宛先なし）", HINT_TARGET
        combo = press_combo(args)
        if DYNAMIC.search(combo):
            return "agent-desktop press（キーを変数で渡している）", HINT_DYNAMIC
        if MODIFIER.search(combo):
            return "agent-desktop press（cmd／ctrl のキー）", HINT_MODIFIER
    return None


def segment_reason(segment, tail, depth):
    """segment = 1命令分。tail = その命令から命令文の終わりまで（引用符を守って読み直す用）。"""
    words = split_words(segment)
    i = 0
    while i < len(words) and ASSIGN.match(words[i]):
        i += 1
    words = words[i:]
    if words and words[0] in WRAPPERS:
        # sudo -u x / npx -y / env -u X など、包む命令のオプションは読み飛ばして実行先を探す。
        k = next((k for k, w in enumerate(words)
                  if w.rsplit("/", 1)[-1] == "agent-desktop" or w.rsplit("/", 1)[-1] in SHELLS), None)
        words = words[k:] if k is not None else []
    if not words:
        return None
    head = words[0].rsplit("/", 1)[-1]
    if head in SHELLS and depth < 2:
        for j, w in enumerate(words[1:], 1):
            if SHELL_C_FLAG.fullmatch(w):
                return command_reason(" ".join(words[j + 1:]), depth + 1)
        return None
    if head != "agent-desktop":
        return None
    ad_words = tail_words(tail)
    if ad_words is None:
        ad_words = words[1:]
    sub, _ = first_subcommand(ad_words)
    if sub == "batch":
        return batch_reason(ad_words)
    return disruptive_reason(ad_words)


def command_reason(command, depth=0):
    start = 0
    for m in list(SEGMENT_SPLIT.finditer(command)) + [None]:
        end = m.start() if m else len(command)
        r = segment_reason(command[start:end], command[start:], depth)
        if r:
            return r
        if m:
            start = m.end()
    return None


def pointer_tool_name(tool_name, command):
    """マウスを実際に動かしうる道具なら表示名を返す。対象外は None。"""
    if tool_name.startswith(COMPUTER_PREFIXES):
        return tool_name
    # [2026-11-02] Kimi の配布先は matcher に Shell を含むため、Bash と同じ判定に通す。
    if tool_name in ("Bash", "Shell") and command:
        if AGENT_DESKTOP.search(command) and HEADED.search(command):
            # echo / printf は引数に文字列を並べるだけで、区切り記号や $( ` が無ければ
            # 道具を実行しない。説明文の中の偶然一致を外すために例外にする。
            first_word = command.strip().split(None, 1)[0] if command.strip() else ""
            if first_word in ("echo", "printf") and not SEPARATOR_OR_SUBSHELL.search(command):
                return None
            return "agent-desktop --headed"
    return None


def disruptive_tool(tool_name, command):
    """--headed なしで本人の画面を変える agent-desktop 命令なら (表示名, 案内) を返す。"""
    if tool_name not in ("Bash", "Shell") or not command:
        return None
    if not AGENT_DESKTOP.search(command):
        return None
    try:
        return command_reason(command)
    except Exception:  # noqa: BLE001 — 読めない命令文は通常の許可の流れに任せる
        return None


def main():
    try:
        data = json.loads(os.environ.get("HOOK_INPUT", ""))
    except (ValueError, TypeError):
        return
    if not isinstance(data, dict):
        return

    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = data.get("toolInput")
    if not isinstance(tool_input, dict):
        tool_input = {}
    command = tool_input.get("command")
    if not isinstance(command, str):
        command = ""

    tool_name = data.get("tool_name")
    if not isinstance(tool_name, str):
        return

    permission_mode = data.get("permission_mode")
    force_deny = permission_mode in FORCE_MODES or os.environ.get(FORCE_ENV) == "1"

    label = pointer_tool_name(tool_name, command)
    if label is not None:
        if force_deny:
            decision = "deny"
            reason = (
                f"マウスを実際に動かす道具（{label}）は本人の許可制です。"
                "今の動かし方では確認画面を出せないので止めました。"
                "必要なら本人に頼んで、確認が出る動かし方（通常モード）で実行してもらってください。"
            )
        else:
            decision = "ask"
            reason = (
                f"マウスを実際に動かす道具（{label}）です。本人の許可が要ります"
                "（kimi-cu・agent-desktop の普段の動き・ブラウザ操作はマウスを動かしません）。"
            )
    else:
        found = disruptive_tool(tool_name, command)
        if found is None:
            return
        label, hint = found
        if force_deny:
            decision = "deny"
            reason = (
                f"{label} は、伸太郎さんの画面（前面の窓・キー入力・クリップボード）を変えるので本人の許可制です。"
                "今の動かし方では確認画面を出せないので止めました。" + hint
            )
        else:
            decision = "ask"
            reason = (
                f"{label} は、伸太郎さんの画面（前面の窓・キー入力・クリップボード）を変えます。"
                "本人の許可が要ります。" + hint
            )

    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=False))


main()
PY

exit 0
