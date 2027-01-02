"""設定の読み込みとルールの照合（FC-DD-001 の F-002・F-003、FC-DS-001 の 2.2.1〜2.2.2）。"""

from __future__ import annotations

import ntpath
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from focus_capture.storage import MAX_RULE_NAME, UNKNOWN_LABEL, sanitize, sanitize_label

TRIGGER_HOTKEY = "hotkey"
TRIGGER_BUTTON = "button"
TRIGGER_CLI = "cli"
# 利用者が明示的に撮影する手段。「手動のみ」でも使え、最短間隔の制限をかけない。
MANUAL_TRIGGERS = frozenset([TRIGGER_HOTKEY, TRIGGER_BUTTON, TRIGGER_CLI])
TRIGGER_FOCUS = "focus"
TRIGGER_ENTER = "enter"
TRIGGER_CLICK = "click"
TRIGGER_TITLE_CHANGE = "title_change"
TRIGGER_SAVE = "save"
AUTO_TRIGGERS = frozenset(
    [TRIGGER_FOCUS, TRIGGER_ENTER, TRIGGER_CLICK, TRIGGER_TITLE_CHANGE, TRIGGER_SAVE]
)
DELAYED_TRIGGERS = frozenset([TRIGGER_ENTER, TRIGGER_CLICK])

CAPTURE_PRINTWINDOW = "printwindow"
CAPTURE_SCREEN = "screen"
CAPTURE_AUTO = "auto"
CAPTURE_METHODS = frozenset([CAPTURE_PRINTWINDOW, CAPTURE_SCREEN, CAPTURE_AUTO])

CONFIG_FILE_NAME = "config.toml"
FALLBACK_RULE_NAME = "その他"
DEFAULT_HOTKEY = "Ctrl+Alt+S"
DEFAULT_MIN_INTERVAL_MS = 2000
MAX_MIN_INTERVAL_MS = 600_000
MAX_DELAY_MS = 60_000

# RegisterHotKey の修飾キー
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
_MODIFIERS = {"CTRL": MOD_CONTROL, "ALT": MOD_ALT, "SHIFT": MOD_SHIFT, "WIN": MOD_WIN}

_SETTINGS_KEYS = frozenset(["save_root", "hotkey_capture", "min_interval_ms", "burn_in"])
_TARGET_KEYS = frozenset(
    ["name", "process", "class", "label_regex", "triggers", "capture", "delay_ms"]
)


class ConfigError(Exception):
    """設定全体のエラー（FC-DD-001 の ERR-001）。"""


class _RuleError(Exception):
    """そのルールだけを無効にするエラー（FC-DD-001 の ERR-002）。"""


@dataclass(frozen=True)
class Hotkey:
    text: str
    modifiers: int
    vk: int


@dataclass(frozen=True)
class Settings:
    save_root: str
    hotkey: Hotkey
    min_interval_ms: int
    burn_in: bool = False


@dataclass(frozen=True)
class Rule:
    name: str
    process: str | None = None
    class_name: str | None = None
    label_regex: re.Pattern[str] | None = None
    triggers: frozenset[str] = field(default_factory=frozenset)
    capture: str = CAPTURE_AUTO
    delay_ms: int = 0


@dataclass(frozen=True)
class Config:
    settings: Settings
    rules: tuple[Rule, ...]
    warnings: tuple[str, ...] = ()

    @property
    def triggers_in_use(self) -> frozenset[str]:
        used: set[str] = set()
        for rule in self.rules:
            used |= rule.triggers
        return frozenset(used)


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    process_name: str
    class_name: str
    title: str


@dataclass(frozen=True)
class MatchResult:
    rule: Rule
    label: str


def parse_hotkey(text: str) -> Hotkey:
    """`Ctrl+Alt+S` 形式のホットキーを読む。"""
    parts = [part.strip().upper() for part in text.split("+")]
    modifiers = 0
    keys: list[str] = []
    for part in parts:
        if part in _MODIFIERS:
            if modifiers & _MODIFIERS[part]:
                raise ConfigError(f"hotkey_capture の修飾キーが重複しています: {text}")
            modifiers |= _MODIFIERS[part]
        else:
            keys.append(part)
    if not modifiers or len(keys) != 1:
        raise ConfigError(f"hotkey_capture の書式が正しくありません: {text}")
    key = keys[0]
    if len(key) == 1 and ("A" <= key <= "Z" or "0" <= key <= "9"):
        vk = ord(key)
    elif re.fullmatch(r"F([1-9]|1[0-2])", key):
        vk = 0x70 + int(key[1:]) - 1
    else:
        raise ConfigError(f"hotkey_capture のキーが使えません: {text}")
    return Hotkey(text, modifiers, vk)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _resolve_save_root(value: object, base_dir: Path | None) -> str:
    """省略時は設定ファイルのフォルダ、相対パスは設定ファイルのフォルダを起点にする。"""
    if value is None:
        if base_dir is None:
            raise ConfigError("settings.save_root を指定してください")
        return str(base_dir)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("settings.save_root は空でない文字列で指定してください")
    if ntpath.isabs(value) or os.path.isabs(value):
        return value
    if base_dir is None:
        raise ConfigError("settings.save_root は絶対パスで指定してください")
    return str(base_dir / value)


def _parse_settings(raw: object, base_dir: Path | None) -> Settings:
    if not isinstance(raw, dict):
        raise ConfigError("[settings] がありません")
    unknown = sorted(set(raw) - _SETTINGS_KEYS)
    if unknown:
        raise ConfigError(f"[settings] に未知のキーがあります: {', '.join(unknown)}")
    save_root = _resolve_save_root(raw.get("save_root"), base_dir)
    hotkey = raw.get("hotkey_capture", DEFAULT_HOTKEY)
    if not isinstance(hotkey, str):
        raise ConfigError("settings.hotkey_capture は文字列で指定してください")
    interval = raw.get("min_interval_ms", DEFAULT_MIN_INTERVAL_MS)
    if not _is_int(interval) or not 0 <= interval <= MAX_MIN_INTERVAL_MS:
        raise ConfigError(f"settings.min_interval_ms は 0〜{MAX_MIN_INTERVAL_MS} の整数です")
    burn_in = raw.get("burn_in", False)
    if not isinstance(burn_in, bool):
        raise ConfigError("settings.burn_in は true または false で指定してください")
    return Settings(save_root, parse_hotkey(hotkey), interval, burn_in)


def _optional_str(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise _RuleError(f"{key} は空でない文字列で指定してください")
    return value


def _parse_rule(raw: object) -> Rule:
    if not isinstance(raw, dict):
        raise _RuleError("[[target]] の形式が正しくありません")
    unknown = sorted(set(raw) - _TARGET_KEYS)
    if unknown:
        raise _RuleError(f"未知のキーがあります: {', '.join(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not sanitize(name, MAX_RULE_NAME):
        raise _RuleError("name を指定してください")
    process = _optional_str(raw, "process")
    class_name = _optional_str(raw, "class")
    pattern = _optional_str(raw, "label_regex")
    if process is None and class_name is None and pattern is None:
        raise _RuleError("process、class、label_regex のいずれかを指定してください")
    regex = None
    if pattern is not None:
        try:
            regex = re.compile(pattern)
        except re.error as error:
            raise _RuleError(f"label_regex が正しくありません: {error}") from error
    triggers_raw = raw.get("triggers", [])
    if not isinstance(triggers_raw, list) or not all(isinstance(t, str) for t in triggers_raw):
        raise _RuleError("triggers は文字列の配列で指定してください")
    unknown_triggers = sorted(set(triggers_raw) - AUTO_TRIGGERS - MANUAL_TRIGGERS)
    if unknown_triggers:
        raise _RuleError(f"未知のトリガーがあります: {', '.join(unknown_triggers)}")
    capture = raw.get("capture", CAPTURE_AUTO)
    if not isinstance(capture, str) or capture not in CAPTURE_METHODS:
        raise _RuleError(f"capture が正しくありません: {capture}")
    delay = raw.get("delay_ms", 0)
    if not _is_int(delay) or not 0 <= delay <= MAX_DELAY_MS:
        raise _RuleError(f"delay_ms は 0〜{MAX_DELAY_MS} の整数です")
    return Rule(
        name=name,
        process=process,
        class_name=class_name,
        label_regex=regex,
        triggers=frozenset(triggers_raw) - MANUAL_TRIGGERS,
        capture=capture,
        delay_ms=delay,
    )


def parse_config(text: str, base_dir: Path | None = None) -> Config:
    """TOML の文字列から設定を作る。

    `base_dir` は `save_root` の省略時と相対パスの起点にする（通常は設定ファイルのフォルダ）。
    `None` の場合、`save_root` は絶対パスで書かれている必要がある。
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"設定ファイルの構文が正しくありません: {error}") from error
    unknown = sorted(set(data) - {"settings", "target"})
    if unknown:
        raise ConfigError(f"設定ファイルに未知の項目があります: {', '.join(unknown)}")
    settings = _parse_settings(data.get("settings"), base_dir)
    targets = data.get("target", [])
    if not isinstance(targets, list):
        raise ConfigError("[[target]] の形式が正しくありません")
    rules: list[Rule] = []
    warnings: list[str] = []
    used_names: set[str] = set()
    used_folders: set[str] = set()
    for index, raw in enumerate(targets, start=1):
        try:
            rule = _parse_rule(raw)
            name = rule.name.casefold()
            folder = sanitize(rule.name, MAX_RULE_NAME).casefold()
            if name in used_names or folder in used_folders:
                raise _RuleError(f"name が重複しています: {rule.name}")
        except _RuleError as error:
            label = raw.get("name", "") if isinstance(raw, dict) else ""
            warnings.append(f"ルール {index}（{label}）を無効にしました: {error}")
            continue
        used_names.add(name)
        used_folders.add(folder)
        rules.append(rule)
    return Config(settings, tuple(rules), tuple(warnings))


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError("設定ファイルは BOM なしの UTF-8 で保存してください") from error
    except OSError as error:
        raise ConfigError(f"設定ファイルを読めません: {path.name}") from error
    if text.startswith("\ufeff"):
        raise ConfigError("設定ファイルは BOM なしの UTF-8 で保存してください")
    return parse_config(text, path.resolve().parent)


def prepare_work_dir(work_dir: Path, template: Path) -> tuple[Path, bool]:
    """作業ディレクトリに設定ファイルを用意し、そのパスと新しく作ったかを返す。

    既存の設定ファイルは上書きしない。
    """
    path = work_dir / CONFIG_FILE_NAME
    if path.exists():
        return path, False
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        data = template.read_bytes()
        with path.open("xb") as file:
            file.write(data)
    except FileExistsError:
        return path, False
    except OSError as error:
        raise ConfigError(f"作業ディレクトリを用意できません: {error}") from error
    return path, True


def _label_of(rule: Rule, title: str) -> str:
    if rule.label_regex is None:
        return UNKNOWN_LABEL
    match = rule.label_regex.search(title)
    if match is None or "label" not in rule.label_regex.groupindex:
        return UNKNOWN_LABEL
    return match.group("label") or UNKNOWN_LABEL


def _matches(rule: Rule, info: WindowInfo) -> bool:
    if rule.process is not None and rule.process.casefold() != info.process_name.casefold():
        return False
    if rule.class_name is not None and rule.class_name != info.class_name:
        return False
    if rule.label_regex is not None and rule.label_regex.search(info.title) is None:
        return False
    return True


def fallback_match(info: WindowInfo) -> MatchResult:
    """ルールに一致しないウィンドウを、手動撮影で撮るための結果を返す（FC-DD-001 の F-003）。

    ルール名は `その他`、撮影方式は `auto`、識別名はウィンドウタイトルを置き換えた値とする。
    """
    return MatchResult(
        Rule(name=FALLBACK_RULE_NAME, capture=CAPTURE_AUTO), sanitize_label(info.title)
    )


def match_rule(rules: tuple[Rule, ...], info: WindowInfo) -> MatchResult | None:
    """上から順に照合し、最初に一致したルールと置き換え済みの識別名を返す。"""
    for rule in rules:
        if _matches(rule, info):
            return MatchResult(rule, sanitize_label(_label_of(rule, info.title)))
    return None
