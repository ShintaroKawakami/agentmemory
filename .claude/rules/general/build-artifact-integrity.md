---
name: build-artifact-integrity
description: exports を持つパッケージのビルドは、成功宣言前に各エクスポートの .js と .d.ts が揃っていることを生成した本人が確認する
paths:
  - '**/package.json'
  - '**/tsconfig.json'
  - '**/tsconfig.*.json'
  - '**/tsup.config.*'
  - '**/rollup.config.*'
  - '**/vite.config.*'
  - '**/webpack.config.*'
  - '**/scripts/build*'
  - '**/scripts/verify-dist*'
---

<!-- [2026-11-06][feat] Issue #1410（nightly-assigned・comment 6683101993）。
背景:
  - ユーザー依頼意図: jtt-system 本番デプロイ（wanko-v1.8.0）で、共有パッケージの .d.ts が
    生成されたのに最終 dist から欠落し、ビルドは「成功」でも成果物が不完全だった
    （tsup parallel config の clean: true 競合）。jtt-system PR #474 で packages/ui/scripts/verify-dist.mjs
    を足した。Issue は「ビルド成果物の完全性検査」を dev-guardrails の共通型にするかを問うた。
    nightly reservation（comment 6683101993）は「既存の成果物検査と帳簿に反する広い新環境を作らず、
    生成した本人が確認する既存の規範とテストの範囲で扱う」。
  - 守るべき業務ルール: 既存の規範・テストを調べ、無ければ thin なルールを dev-guardrails に紐づけて
    追加する。ポータブルなライブラリ・過剰な抽象化は作らない。参照用スクリプトは「コピーして使う」
    例であり、依存として import させるものではない。exports の無いパッケージに任意の filescan を
    要求しない。`..` や絶対パスなどパッケージルート外を読む経路は拒否する（root-external read 禁止）。
    顧客の JS・本番アプリは触らない。AGENT-HUB のコードと指示だけを変える。
  - 他案不採用理由:
    1) 既存の規範・テストで足りるなら追加しない → 調べた結果、dev-guardrails 配下に
       「exports の .js/.d.ts 揃いを検査する」規範・テストは無く（gap）、追加が必要。
    2) ポータブルな検査ライブラリを作る案は、過剰実装で保守負担が増えるため不採用
       （参照用スクリプト1本に留める）。
    3) 常時ロード（paths 無し）にする案は、ビルド設定を触る時だけ必要な知識のため不採用
       （条件付きロード）。
対応: exports を持つパッケージのビルドで、成功宣言前に各エクスポートの .js と .d.ts の存在を
  生成した本人が確認する thin な条件付きルールを dev 型へ登録。参照用スクリプトと契約テストを添える。 -->

# ビルド成果物の完全性は生成した本人が確認する

- `exports` を持つパッケージ（library-like）のビルドは、**ビルドが「成功」でも成果物が揃ったと
  言えない**ことがある（並列 clean 競合・出力先の取りこぼし・型だけ生成されて JS が無い等）。
  成功を宣言する前に、各エクスポートの `.js` と `.d.ts` が最終成果物に揃っていることを
  **生成した本人（ビルドスクリプト）が機械的に確認する**。
- 手順の正本は `~/business/AGENT-HUB/skills/dev-guardrails/SKILL.md`（実装と検証）。
  参照用スクリプト（コピーして使う例）は
  `~/business/AGENT-HUB/skills/dev-guardrails/assets/verify-dist/verify-dist.mjs`。
  これを依存として import させるのではなく、自パッケージへコピー・改変して使う。
- 守ること:
  - `exports` の無いパッケージには**任意の filescan を要求しない**（確認不要なら確認しない）。
  - `exports` の各ターゲットについて `.js` と `.d.ts` の両方を確認する。片方でも欠ければ失敗。
  - `..` によるディレクトリ脱出・絶対パスなど、**パッケージルート外を読む経路は拒否する**
    （root-external read 禁止）。malformed path は読まずに失敗にする。
- このルールは dev 型（laravel-dev / hub / mcp-server へ継承）だけに届く。経営・お店 PJ には出さない。
