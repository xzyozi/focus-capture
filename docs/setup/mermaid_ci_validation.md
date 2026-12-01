---
title: "Mermaid CI 検証運用"
document_type: "environment_setup_procedure"
document_role: "procedure"
ssot_scope: "environment_setup"
status: "draft"
version: "1.2"
created_at: "2026-10-28"
updated_at: "2026-11-27"
author: "プロジェクトチーム"
owner: "プロジェクトチーム"
purpose: "docs/ 配下とルートREADME.mdに含まれる Markdown のMermaid図を CI で自動検証する仕様と手順を示すため"
related_documents:
  - "ドキュメントガバナンス（相対パス: ../README.md）"
  - "ドキュメント検証スクリプト運用（相対パス: ./doc_validation.md）"
---

# Mermaid CI 検証運用

## 目的

`docs/` 配下とルートの `README.md` に含まれるMermaid図を、GitHub Actions上でレンダリング検証する。AI Agent を含む変更で Mermaid 記法が壊れた場合、マージ前にCIを失敗させる。

## 対象

- 対象ファイル: `docs/**/*.md`、`README.md`
- 対象ブロック: ` ```mermaid ` または `~~~mermaid` で開始するフェンスドコードブロック
- 検証対象の変更種別: 追加・変更・コピー・リネーム
- 削除されたファイルは検証しない。

## 検証方法

検証スクリプト `.github/scripts/validateMermaidMarkdown.mjs` は、PRまたはpushの比較元コミットとHEADコミットの差分から対象Markdownを取得する。各Mermaidブロックを一時 `.mmd` ファイルへ抽出し、固定バージョンの Mermaid CLI でSVGにレンダリングする。

差分取得時は `git -c core.quotePath=false diff -z` を使用し、日本語ファイル名を含む Markdown ファイルも Git のクォート（エスケープ）の影響を受けずに正しく対象として抽出する。

構文不正、未対応の記法、括弧・引用符・矢印などの破損によりレンダリングに失敗した場合、CIは失敗する。エラーには元のMarkdownファイル、Mermaidブロック番号、開始行を表示する。

## 実行契機

Mermaid検証ワークフローは、次の場合に実行する。

- `main` または `develop` に対するPRで、`docs/**/*.md`、`README.md`、検証スクリプト（`.github/scripts/validateMermaidMarkdown.mjs`）、ワークフロー自体（`.github/workflows/validate-mermaid.yml`）のいずれかが変更された場合
- `main` または `develop` へのpushで、同じファイルのいずれかが変更された場合
- `workflow_dispatch` による手動実行

通常のPR・pushでは差分ファイルだけを検証する。比較元コミットが存在しない場合（force push など）は、警告を出して `docs/**/*.md` とルートの `README.md` を全件検証する。手動実行でも同じ範囲を全件検証し、導入時のベースライン確認や定期的な全件確認に使用する。

同一ブランチ・PRへの連続pushでは、古い実行をキャンセルする（`concurrency`）。ジョブは15分でタイムアウトする。

### 必須チェックにする場合の注意

`paths` フィルタによりワークフローがスキップされると、必須チェックとして設定したジョブは pending のままになる。必須チェックにする場合は、`paths` を外してジョブ内で変更有無を判定する構成に変更する。現状は必須チェックにしていない。

## 依存関係と再現性

Mermaid CLIはJavaScript実装であるため、GitHub Actionsのジョブ内でのみNode.jsを利用する。開発者のローカル環境にNode.jsの導入は必須ではない。

CI内で `npx --yes --package @mermaid-js/mermaid-cli@<version> mmdc` を実行し、Mermaid CLIの直接依存を完全固定する。`<version>` は検証スクリプトの定数 `MERMAID_CLI_VERSION` を正本とし、バージョン変更はスクリプトの1か所だけで済む。ワークフローのキャッシュキーはスクリプトのハッシュから作るため、バージョンを変更するとキャッシュも作り直される。

開発者のローカル環境に `package.json`、`package-lock.json`、npmの導入は不要とする。`@latest` のような都度の最新版取得は使用せず、npmのキャッシュ（`~/.npm`）とPuppeteerのブラウザキャッシュ（`~/.cache/puppeteer`）でCIの再実行を高速化する。

Mermaidブロックの検出は、CommonMarkに合わせて ` ``` ` と `~~~`、3個以上のフェンスに対応する。

検証用の一時 `.mmd` とSVGはOSの一時ディレクトリにのみ出力し、リポジトリへ保存しない。

## 制約

この検証は図をレンダリングできることを保証するが、図の内容が業務・設計として正しいことまでは判断しない。矢印の方向、遷移漏れ、用語の誤りなどは、通常どおりPRレビューで確認する。

共通テーマやMermaid設定を将来導入した場合は、その設定変更時に差分検証ではなく全件検証を行う。
