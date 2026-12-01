---
title: "リポジトリ共通検査運用"
document_type: "environment_setup_procedure"
document_role: "procedure"
ssot_scope: "environment_setup"
status: "draft"
version: "1.0"
created_at: "2026-10-28"
updated_at: "2026-10-28"
author: "プロジェクトチーム"
owner: "プロジェクトチーム"
purpose: "言語に依存しないCI検査（actionlint・改行コード・Dependabot）の内容と運用を示すため"
related_documents:
  - "ドキュメント検証スクリプト運用（相対パス: ./doc_validation.md）"
  - "Mermaid CI 検証運用（相対パス: ./mermaid_ci_validation.md）"
  - "Git Flow 運用規約（相対パス: ./git_flow_and_branch_policy.md）"
---

# リポジトリ共通検査運用

## 目的

プロジェクトの言語に関係なく有効な検査を、専用ワークフローで常時実行する。言語別のチェックは `ci.yml` の契約（`.github/ci.sh` または Makefile の `ci` ターゲット）に任せる。

## 検査内容

| 検査           | 実行場所                               | 内容                                                                                   |
| :------------- | :------------------------------------- | :------------------------------------------------------------------------------------- |
| actionlint     | `.github/workflows/repo-hygiene.yml`   | `.github/workflows/` の構文・式・シェルスクリプトの静的検査。Docker イメージを固定バージョンで実行する |
| 改行コード     | `.github/workflows/repo-hygiene.yml`   | 追跡中のテキストファイルのうち、インデックス側が CRLF または混在のものがあれば失敗する |
| 依存の更新     | `.github/dependabot.yml`               | GitHub Actions の更新を週次で PR にする。公開から3日未満のバージョンは対象外とする    |

契機は `main` / `develop` 向けの PR と push、および手動実行（`workflow_dispatch`）である。

## ローカルでの確認

```bash
# 改行コードの確認（i/crlf または i/mixed が出なければ問題なし）
git ls-files --eol

# CRLF だけの差分を含まないかの確認
git diff --check
```

## 派生プロジェクトでの扱い

- 使用する言語のパッケージマネージャー（pip / npm / cargo など）の `package-ecosystem` を `dependabot.yml` に追加する。
- 改行コードの規約は `.gitattributes` の `eol=lf` を正本とする。

## 未対応(Issue #14 で継続)

- 利用アクションの SHA ピン
- 秘密情報スキャン
- Markdown 本文のリンク切れ検査
