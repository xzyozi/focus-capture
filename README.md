# focus-capture

Windows 上の手作業（Tera Term、Word、Excel、Web など）の証跡を、許可リストに一致するウィンドウだけ撮影して規則的なフォルダ構成で保存するツールです。操作は人が行い、ツールは撮影だけを担当します。要件は [Issue #6](https://github.com/xzyozi/focus-capture/issues/6)、設計は `docs/design/` を参照してください。

## 必要な環境

- Windows 10/11（64bit）
- Python 3.11 以上（標準モジュールのみ。`pip install` は不要）

## 使い方

1. `focus_capture/config.toml` の `save_root` を保存先のフォルダに書き換えます。撮影するウィンドウは `[[target]]` に追加します（項目は FC-DS-001 の 2.2）。
2. リポジトリのルートで起動します。

   ```powershell
   python -m focus_capture.app
   # 別の設定ファイルを使う場合
   python -m focus_capture.app --config D:\work\my_config.toml
   ```

3. バーに案件ID（必要なら手順名）を入れ、モードを選びます。
   - 停止（グレー）: 撮影しません。
   - 手動のみ（青）: ホットキー（既定は `Ctrl+Alt+S`）を押したときだけ撮影します。
   - 自動（赤）: ルールの `triggers` で撮影します。ホットキーも使えます。
4. 画像は `保存先/案件ID/YYYYMMDD/ルール名/識別名/連番_HHMMSS_手順名.png` に、ログは同じ日付のフォルダの `案件ID_YYYYMMDD_log.csv` に保存されます。
5. 「HTMLレポート出力」で、その日の画像を並べた HTML を作れます。Word で開いて docx として保存できます。

### 注意

- 低レベルのキーボード・マウスフック（自動モードの `enter`・`click`・`save`）は、セキュリティソフトに検知される可能性があります。導入前に社内のルールを確認してください。
- 管理者権限で動くアプリを撮影するには、ツールも管理者権限で起動してください。
- ログの CSV は BOM なしの UTF-8 です。Excel では「データの取り込み」で UTF-8 を指定して開いてください。

## 開発

開発用ツール（Ruff、Mypy、Pytest）は uv で管理します（FC-ENV-001）。

```powershell
uv sync --extra dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy .
uv run --no-sync pytest
# 標準モジュールだけで動くことの確認
python -m unittest discover -s tests -t .
```

## ドキュメント検証

ローカルでは次のコマンドで、`docs/` とルートREADMEを検証できます。

```powershell
python .github/scripts/validate_docs.py docs README.md
```

Mermaid図を検証する場合は、Node.jsが必要です。

```powershell
node .github/scripts/validateMermaidMarkdown.mjs --all
```
