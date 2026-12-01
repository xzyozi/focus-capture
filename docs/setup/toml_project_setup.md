# Pythonプロジェクトセットアップガイド

このプロジェクトは `pyproject.toml` の PEP 621 メタデータと setuptools を使用します。依存関係は `project.dependencies` と `project.optional-dependencies.dev` に定義します。

## 初回セットアップ

環境構築の手順は [Python プロジェクト環境構築手順書 (uv版)](./python_setup.md) を正本とします。開発用依存を含めて同期する場合は、次を実行します。

```shell
uv sync --extra dev
```

依存関係の管理方針は [依存関係の管理フロー](./dependency_management.md) を参照してください。

## テスト・品質検査

プロジェクト固有の検証処理は、`.github/ci.sh` または `Makefile` の `ci` ターゲットに集約します。シェルスクリプトを使う場合は、失敗を後続コマンドで隠さないよう次で開始してください。

```bash
#!/usr/bin/env bash
set -euo pipefail
```

依存関係を使う派生プロジェクトではlockfileをGitに含め、CIではlockfileに基づくコマンドだけを実行します。lockfileなしの解決・インストールへフォールバックしてはいけません。

文書検証は標準ライブラリだけで動作するため、依存関係のインストールなしで次を実行できます。

```shell
python .github/scripts/validate_docs.py docs README.md
```
