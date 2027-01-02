"""CSV ログから HTML レポートを作る（FC-DD-001 の F-011、FC-DS-001 の 2.2.7）。"""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from focus_capture.pngwriter import read_png_size
from focus_capture.storage import KIND_CAPTURE, KIND_DELETE, Storage, atomic_write

MAX_IMAGE_WIDTH = 960


class ReportError(Exception):
    """レポートを出力できない（FC-DD-001 の ERR-012）。"""


@dataclass(frozen=True)
class ReportItem:
    when: str
    step_name: str
    rule_name: str
    label: str
    sha256: str
    file_path: str


def select_items(rows: list[dict[str, str]]) -> list[ReportItem]:
    """「撮影」の行を CSV の順に並べ、削除した画像を除く。"""
    deleted = {row["ファイルパス"] for row in rows if row["種別"] == KIND_DELETE}
    return [
        ReportItem(
            when=row["日時"],
            step_name=row["手順名"],
            rule_name=row["ルール名"],
            label=row["識別名"],
            sha256=row["sha256"],
            file_path=row["ファイルパス"],
        )
        for row in rows
        if row["種別"] == KIND_CAPTURE
        and row["ファイルパス"]
        and row["ファイルパス"] not in deleted
    ]


def _image_width(path: Path) -> int | None:
    try:
        with open(path, "rb") as stream:
            width, _height = read_png_size(stream.read(24))
    except (OSError, ValueError):
        return None
    return min(width, MAX_IMAGE_WIDTH)


def _relative_src(file_path: str) -> str:
    """保存先からの相対パスを、HTML（日付のフォルダ）からの相対パスにする。"""
    parts = file_path.split("/")[2:]
    return "/".join(quote(part) for part in parts)


def render_report(
    case_id: str,
    day: date,
    generated_at: datetime,
    items: list[ReportItem],
    widths: dict[str, int | None],
) -> str:
    e = html.escape
    lines = [
        "<!DOCTYPE html>",
        '<html lang="ja">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>証跡レポート {e(case_id)} {day:%Y-%m-%d}</title>",
        "</head>",
        "<body>",
        "<h1>証跡レポート</h1>",
        '<table border="1">',
        f"<tr><th>案件ID</th><td>{e(case_id)}</td></tr>",
        f"<tr><th>日付</th><td>{day:%Y-%m-%d}</td></tr>",
        f"<tr><th>出力日時</th><td>{generated_at:%Y-%m-%d %H:%M:%S}</td></tr>",
        f"<tr><th>枚数</th><td>{len(items)}</td></tr>",
        "</table>",
    ]
    for item in items:
        file_name = item.file_path.rsplit("/", 1)[-1]
        seq = file_name.split("_", 1)[0]
        heading = f"{seq} {item.step_name}".strip()
        lines += [
            f"<h2>{e(heading)}</h2>",
            '<table border="1">',
            f"<tr><th>日時</th><td>{e(item.when)}</td></tr>",
            f"<tr><th>ルール名</th><td>{e(item.rule_name)}</td></tr>",
            f"<tr><th>識別名</th><td>{e(item.label)}</td></tr>",
            f"<tr><th>sha256</th><td>{e(item.sha256)}</td></tr>",
            "</table>",
        ]
        width = widths.get(item.file_path)
        if width is None:
            lines.append(f"<p>ファイルが見つかりません: {e(file_name)}</p>")
        else:
            src = e(_relative_src(item.file_path), quote=True)
            lines.append(
                f'<p><img src="{src}" width="{width}" alt="{e(file_name, quote=True)}"></p>'
            )
    lines += ["</body>", "</html>", ""]
    return "\n".join(lines)


def export_report(
    storage: Storage, case_id: str, day: date, generated_at: datetime
) -> tuple[Path, int]:
    """指定した案件ID・日付の CSV から HTML を作り、そのパスと件数を返す。"""
    log_path = storage.log_path(case_id, day)
    if not log_path.exists():
        raise ReportError(f"{day:%Y-%m-%d} のログがありません")
    items = select_items(storage.read_log(case_id, day))
    widths = {item.file_path: _image_width(storage.save_root / item.file_path) for item in items}
    text = render_report(case_id, day, generated_at, items, widths)
    path = storage.report_path(case_id, day)
    try:
        atomic_write(path, text.encode("utf-8"), unique_tmp=True)
    except OSError as error:
        raise ReportError(f"HTML を書き込めません: {type(error).__name__}") from error
    return path, len(items)


def generate_report(storage: Storage, case_id: str, day: date, generated_at: datetime) -> Path:
    """指定した案件ID・日付の CSV から HTML を作り、そのパスを返す。"""
    path, _count = export_report(storage, case_id, day, generated_at)
    return path
