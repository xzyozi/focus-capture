# 依存関係の管理フロー

このテンプレートのPythonプロジェクトは、`pyproject.toml` の PEP 621 メタデータで依存関係を管理します。実行時依存は `[project].dependencies`、開発・テスト依存は `[project.optional-dependencies].dev` に記載します。

## CIでの再現性

パッケージ管理を行う派生プロジェクトでは、使用するパッケージマネージャーのlockfileをGitで管理し、CIはlockfileを使うインストールコマンドだけを実行します。lockfileがない状態で依存関係を解決するCI処理は禁止します。

- npm: `package-lock.json` を必須とし、`npm ci` を使用する。
- uv: `uv.lock` を必須とし、`uv sync --locked` を使用する。
- Poetry: `poetry.lock` を必須とし、`poetry install` を使用する。

依存関係定義またはlockfileを変更した場合は、該当するCIが起動するようワークフローの `paths` に追加します。

## Python環境のセットアップ

環境構築とライブラリの追加・削除の手順は、[Python プロジェクト環境構築手順書 (uv版)](./python_setup.md) を正本とします。開発用依存を含めて同期する場合は、次を実行します。

```bash
uv sync --extra dev
```

ミューテーションテストを使う場合の追加の依存は、[ミューテーションテスト導入・運用ガイド](./mutation_testing_setup.md) を参照してください。

このリポジトリの文書検証は標準ライブラリだけで動作するため、依存関係のインストールなしで次を実行できます。

```bash
python .github/scripts/validate_docs.py docs README.md
```
