# focus-capture

Windows 上の手作業（Tera Term、Word、Excel、Web など）の証跡を、自動撮影は許可リストに一致するウィンドウだけ、手動撮影は前面のウィンドウを撮影して、規則的なフォルダ構成で保存するツールです。操作は人が行い、ツールは撮影だけを担当します。要件は [Issue #6](https://github.com/xzyozi/focus-capture/issues/6)、設計は `docs/design/` を参照してください。

## 必要な環境

- Windows 10/11（64bit）
- Python 3.11 以上（標準モジュールのみ。`pip install` は不要）

## 配布

ソース（スクリプト）のまま配ります。`focus_capture/` フォルダを配布先にコピーし、その親フォルダで `python -m focus_capture.app` を実行します。Python の埋め込み版は同梱しないため、配布先の端末には Python 3.11 以上が必要です。`tests/` と `docs/` は配布しません。

## 使い方

1. リポジトリのルートで起動します。

   ```powershell
   python -m focus_capture.app
   # 別の設定ファイルを使う場合
   python -m focus_capture.app --config C:\work\my_config.toml
   ```

   `--config` を省略すると、作業ディレクトリ `~/.focus-capture/`（例: `C:\Users\<ユーザー>\.focus-capture\`）の `config.toml` を使います。初回はディレクトリと `config.toml` を同梱の雛形（`focus_capture/config.toml`）から作ります。既にある `config.toml` は上書きしません。

2. 既定の許可リストには Tera Term・Excel・Edge・Word のルールが入っています。自動モードで撮影するウィンドウを増やす場合は、作業ディレクトリの `config.toml` の `[[target]]` に追加します（項目は FC-DS-001 の 2.2）。ホットキーと「撮影」ボタンでは、許可リストにないウィンドウも撮影できます。その場合のルール名は `その他`、識別名はウィンドウタイトルになります。
   - `save_root` を省略すると、設定ファイルと同じフォルダに画像と CSV を保存します。設定と証跡を1つのフォルダで管理できます。
   - 別の場所に保存する場合は `save_root` を書きます。相対パスは設定ファイルのフォルダを起点にします。

3. バーに案件ID（必要なら手順名）を入れ、モードを選びます。
   - 停止（グレー）: 撮影しません。
   - 手動のみ（青）: ホットキー（既定は `Ctrl+Alt+S`）か「撮影」ボタンを押したときだけ撮影します。
   - 自動（赤）: ルールの `triggers` で撮影します。ホットキーと「撮影」ボタンも使えます。
   - 「撮影」ボタンは、押す直前に前面にあったウィンドウを撮影します（押すとバーが前面になるため、ツールが対象を前面に戻してから撮ります）。停止中は押せません。
4. 画像は `保存先/案件ID/YYYYMMDD/ルール名/識別名/連番_HHMMSS_手順名.png` に、ログは同じ日付のフォルダの `案件ID_YYYYMMDD_log.csv` に保存されます。
   - 既定では、画像に撮影日時・ルール名・識別名を焼き込みません。Tera Term などで接続先（ホスト名）を画像に残さないためです。日時・ルール名・識別名は CSV ログに残ります。画像の右下に焼き込みたい場合は、`[settings]` に `burn_in = true` を書きます。
5. 「HTMLレポート出力」で、その日の画像を並べた HTML を作れます。Word で開いて docx として保存できます。

### 注意

- 低レベルのキーボード・マウスフック（自動モードの `enter`・`click`・`save`）は、セキュリティソフトに検知される可能性があります。導入前に社内のルールを確認してください。
- 管理者権限で動くアプリを撮影するには、ツールも管理者権限で起動してください。
- ログの CSV は BOM なしの UTF-8 です。Excel では「データの取り込み」で UTF-8 を指定して開いてください。

## AI エージェントから使う（CLI）

AI エージェントがコマンドラインから撮影するための CLI があります（[Issue #31](https://github.com/xzyozi/focus-capture/issues/31)）。バーやホットキーは使わず、1 回の呼び出しで 1 件の処理をして終了します。標準出力に UTF-8 の JSON を 1 つ出します。

```powershell
# 撮影できるウィンドウを一覧する（--process、--title-regex で絞り込める）
python -m focus_capture.cli windows
# hwnd で指定して撮影する（または --process / --title-regex で 1 件に絞る）
python -m focus_capture.cli capture --case-id CASE001 --step 手順1 --hwnd 197882
# その日の HTML レポートを出力する（--date YYYYMMDD。省略時は当日）
python -m focus_capture.cli report --case-id CASE001
```

- 撮影は手動撮影と同じ動きです。許可リストにないウィンドウは `その他` で撮り、CSV のトリガー列は `cli` になります。`--config` を省略した場合の設定ファイルと保存先は、バーと同じです。
- 対象は `--hwnd` か `--process` / `--title-regex` で指定します。前面のウィンドウは既定にしません。複数のウィンドウに一致すると、撮影せずに `candidates` で候補を返すので、`--hwnd` で指定し直してください。
- JSON は、`status`（`ok`・`saved`・`skipped`・`failed`・`error`）、`reason`（理由の識別子）、`message`、`warnings` と、サブコマンドごとのキーを持ちます。キーは `status` が変わっても同じです。
- 終了コードは、`0`=成功、`1`=スキップ（最小化、対象なしなど）、`2`=失敗（黒画像など）、`3`=引数・設定・排他制御のエラーです。
- バーが起動中は `capture` を実行できません（`gui_running`）。書き込みを 1 つのプロセスに保つためです。CLI 同士は順番に実行されます。`windows` と `report` は、バーが起動中でも実行できます。
- `windows` の出力にはウィンドウタイトルが含まれます。Tera Term などでは接続先のホスト名が含まれる場合があります。`--redact-title` を付けると、タイトルを識別名（設定のルールで取り出した値。一致しなければ `unknown`）に置き換えます。`capture` の複数一致の候補にも使えます。`--title-regex` での絞り込みは、置き換える前の実際のタイトルに対して行います。`windows` は、`--redact-title` のときだけ設定ファイルを読みます（`--config`）。
- `capture` は、撮影の前に対象を前面に戻します。`--no-activate` を付けると、前面に戻しません。`printwindow` 方式はそのまま撮れ、`screen` 方式で対象が前面にないときは、撮影せずに `not_foreground`（終了コード 1）で返します。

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
