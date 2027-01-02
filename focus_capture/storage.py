"""保存パスの生成、連番、画像の保存、CSV ログ（FC-DD-001 の F-009・F-010・F-014、FC-DS-001）。"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

# CSV の値（FC-DS-001 の 2.2.3）
MODE_STOP = "停止"
MODE_MANUAL = "手動のみ"
MODE_AUTO = "自動"
MODES = (MODE_STOP, MODE_MANUAL, MODE_AUTO)

KIND_CAPTURE = "撮影"
KIND_SKIP = "撮影スキップ"
KIND_FAIL = "失敗"
KIND_DELETE = "削除"
KIND_MODE = "モード変更"

LOG_COLUMNS = (
    "日時",
    "種別",
    "モード",
    "トリガー",
    "ルール名",
    "識別名",
    "手順名",
    "ファイルパス",
    "sha256",
    "備考",
)

# 文字の置き換え（FC-DS-001 の 2.2.4）
MAX_CASE_ID = 32
MAX_RULE_NAME = 32
MAX_LABEL = 64
MAX_STEP_NAME = 40
MIN_LABEL_ON_LONG_PATH = 8
MAX_PATH_LENGTH = 259
_TEMP_SUFFIX = ".tmp"
UNKNOWN_LABEL = "unknown"

_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)
_SEQ_PREFIX = re.compile(r"^(\d{4,})_")
_MAX_SEQ_RETRY = 10000


class StorageError(Exception):
    """保存・削除・ログの記録に失敗した。"""


def _trim(value: str) -> str:
    return value.strip().rstrip(". ")


def sanitize(value: str, max_length: int) -> str:
    """Windows のファイル名に使える文字列へ置き換える。空になる場合は空文字を返す。"""
    text = _trim(_INVALID_CHARS.sub("_", value))
    if text.split(".", 1)[0].upper() in _RESERVED_NAMES:
        text = "_" + text
    return _trim(text[:max_length])


def sanitize_label(value: str) -> str:
    """識別名を置き換える。空になる場合は `unknown` を返す。"""
    return sanitize(value, MAX_LABEL) or UNKNOWN_LABEL


def format_seq(seq: int) -> str:
    return f"{seq:04d}"


def image_file_name(seq: int, when: datetime, step_name: str) -> str:
    step = sanitize(step_name, MAX_STEP_NAME)
    base = f"{format_seq(seq)}_{when:%H%M%S}"
    return f"{base}_{step}.png" if step else f"{base}.png"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(path: Path, data: bytes, *, unique_tmp: bool = False) -> None:
    """一時ファイルに書いてから置き換える（FC-DS-001 の 3.1）。"""
    suffix = f".{os.getpid()}.{threading.get_ident()}{_TEMP_SUFFIX}" if unique_tmp else _TEMP_SUFFIX
    tmp = path.with_name(path.name + suffix)
    try:
        with open(tmp, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class LogRecord:
    """CSV の1行（FC-DS-001 の 2.2.3）。"""

    when: datetime
    kind: str
    mode: str
    trigger: str = ""
    rule_name: str = ""
    label: str = ""
    step_name: str = ""
    file_path: str = ""
    sha256: str = ""
    note: str = ""

    def to_row(self) -> list[str]:
        return [
            f"{self.when:%Y-%m-%d %H:%M:%S}",
            self.kind,
            self.mode,
            self.trigger,
            self.rule_name,
            self.label,
            self.step_name,
            self.file_path,
            self.sha256,
            self.note,
        ]


@dataclass(frozen=True)
class SavedImage:
    """保存した画像。"""

    path: Path
    rel_path: str
    sha256: str
    seq: int


def _csv_text(rows: Iterable[Iterable[str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow(list(row))
    return buffer.getvalue().encode("utf-8")


def append_log_file(path: Path, record: LogRecord) -> None:
    """CSV に1行追記する。必要ならヘッダー行と区切りの LF を先に書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = b""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        size = 0
    if size == 0:
        prefix = _csv_text([LOG_COLUMNS])
    else:
        with open(path, "rb") as stream:
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                prefix = b"\n"
    with open(path, "ab") as stream:
        stream.write(prefix + _csv_text([record.to_row()]))
        stream.flush()
        os.fsync(stream.fileno())


def read_log_file(path: Path) -> list[dict[str, str]]:
    """CSV を読む。列の数がヘッダー行と違う行は読み飛ばす。"""
    try:
        with open(path, encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames is None:
                return []
            if reader.fieldnames and reader.fieldnames[0].startswith("\ufeff"):
                raise StorageError("CSV は BOM なしの UTF-8 で保存してください")
            if not set(LOG_COLUMNS).issubset(reader.fieldnames):
                raise StorageError("CSV のヘッダーが正しくありません")
            rows: list[dict[str, str]] = []
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    continue
                rows.append({key: value for key, value in row.items() if key is not None})
            return rows
    except UnicodeDecodeError as error:
        raise StorageError("CSV の文字コードが正しくありません") from error


def _seq_of(name: str) -> int | None:
    match = _SEQ_PREFIX.match(name)
    return int(match.group(1)) if match else None


class Storage:
    """保存先フォルダ以下のパス生成と書き込みを担当する。撮影ワーカーだけが使う。"""

    def __init__(self, save_root: Path) -> None:
        self.save_root = Path(save_root)
        self._next_seq: dict[tuple[str, date], int] = {}

    # パス -----------------------------------------------------------------
    @staticmethod
    def case_folder(case_id: str) -> str:
        name = sanitize(case_id, MAX_CASE_ID)
        if not name:
            raise StorageError("案件IDが空です")
        return name

    def case_dir(self, case_id: str) -> Path:
        return self.save_root / self.case_folder(case_id)

    def day_dir(self, case_id: str, day: date) -> Path:
        return self.case_dir(case_id) / f"{day:%Y%m%d}"

    def log_path(self, case_id: str, day: date) -> Path:
        folder = self.case_folder(case_id)
        return self.day_dir(case_id, day) / f"{folder}_{day:%Y%m%d}_log.csv"

    def report_path(self, case_id: str, day: date) -> Path:
        folder = self.case_folder(case_id)
        return self.day_dir(case_id, day) / f"{folder}_{day:%Y%m%d}_report.html"

    def relative(self, path: Path) -> str:
        return path.relative_to(self.save_root).as_posix()

    def _check_inside(self, path: Path) -> None:
        if not path.resolve().is_relative_to(self.save_root.resolve()):
            raise StorageError("保存先の外を指すパスです")

    def image_path(
        self,
        case_id: str,
        when: datetime,
        rule_name: str,
        label: str,
        step_name: str,
        seq: int,
    ) -> Path:
        """保存パスを作る。長すぎる場合は識別名を短くする（FC-DS-001 の 2.2.4）。"""
        rule = sanitize(rule_name, MAX_RULE_NAME)
        if not rule:
            raise StorageError("ルール名が空です")
        label_text = sanitize_label(label)
        file_name = image_file_name(seq, when, step_name)
        day = self.day_dir(case_id, when.date())
        path = day / rule / label_text / file_name
        # atomic_write が作る一時ファイルも上限に収める。
        excess = len(str(path.absolute())) + len(_TEMP_SUFFIX) - MAX_PATH_LENGTH
        if excess > 0:
            label_text = _trim(label_text[:-excess])
            if len(label_text) < MIN_LABEL_ON_LONG_PATH:
                raise StorageError("保存パスが長すぎます")
            path = day / rule / label_text / file_name
        self._check_inside(path)
        return path

    # 連番 -----------------------------------------------------------------
    def _initial_seq(self, case_id: str, day: date) -> int:
        highest = 0
        log = self.log_path(case_id, day)
        if log.exists():
            for row in read_log_file(log):
                if row["種別"] in (KIND_CAPTURE, KIND_DELETE) and row["ファイルパス"]:
                    seq = _seq_of(row["ファイルパス"].rsplit("/", 1)[-1])
                    if seq is not None:
                        highest = max(highest, seq)
        folder = self.day_dir(case_id, day)
        if folder.exists():
            for png in folder.rglob("*.png"):
                seq = _seq_of(png.name)
                if seq is not None:
                    highest = max(highest, seq)
        return highest + 1

    def _take_seq(self, case_id: str, day: date) -> int:
        key = (self.case_folder(case_id), day)
        if key not in self._next_seq:
            self._next_seq[key] = self._initial_seq(case_id, day)
        seq = self._next_seq[key]
        self._next_seq[key] = seq + 1
        return seq

    # 書き込み ---------------------------------------------------------------
    def save_image(
        self,
        case_id: str,
        when: datetime,
        rule_name: str,
        label: str,
        step_name: str,
        png: bytes,
    ) -> SavedImage:
        """PNG を保存する。同じ名前のファイルがあれば連番を進める。"""
        for _ in range(_MAX_SEQ_RETRY):
            seq = self._take_seq(case_id, when.date())
            path = self.image_path(case_id, when, rule_name, label, step_name, seq)
            if path.exists():
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(path, png)
            except OSError as error:
                raise StorageError(f"保存エラー: {type(error).__name__}") from error
            return SavedImage(path, self.relative(path), sha256_hex(png), seq)
        raise StorageError("空いている連番が見つかりません")

    def append_log(self, case_id: str, record: LogRecord) -> None:
        append_log_file(self.log_path(case_id, record.when.date()), record)

    def delete_image(self, saved: SavedImage) -> None:
        self._check_inside(saved.path)
        try:
            saved.path.unlink()
        except FileNotFoundError:
            pass

    def read_log(self, case_id: str, day: date) -> list[dict[str, str]]:
        return read_log_file(self.log_path(case_id, day))
