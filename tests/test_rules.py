"""rules のテスト（FC-TEST-001 の TC-001〜TC-006）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from focus_capture.rules import (
    MOD_ALT,
    MOD_CONTROL,
    ConfigError,
    WindowInfo,
    fallback_match,
    load_config,
    match_rule,
    parse_config,
    parse_hotkey,
    prepare_work_dir,
)

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "focus_capture"
BUNDLED_CONFIG = PACKAGE_DIR / "config.toml"

SAMPLE = """
[settings]
save_root = "D:/evidence"
hotkey_capture = "Ctrl+Alt+S"
min_interval_ms = 2000

[[target]]
name = "TeraTerm"
process = "ttermpro.exe"
class = "VTWin32"
label_regex = '^(?P<label>[^ ]+) - Tera Term'
triggers = ["focus", "enter"]
capture = "printwindow"
delay_ms = 1000

[[target]]
name = "Excel"
process = "EXCEL.EXE"
label_regex = '^(?P<label>.+?) - Excel'
triggers = ["focus", "title_change", "save"]
capture = "auto"

[[target]]
name = "Edge"
process = "msedge.exe"
label_regex = '^(?P<label>.+?) - .*Microsoft.*Edge'
triggers = ["title_change", "click"]
capture = "screen"
delay_ms = 1500
"""

SETTINGS = '[settings]\nsave_root = "D:/evidence"\n'


def window(process: str = "", class_name: str = "", title: str = "") -> WindowInfo:
    return WindowInfo(hwnd=1, pid=2, process_name=process, class_name=class_name, title=title)


class ParseConfigTest(unittest.TestCase):
    def test_sample_config(self) -> None:  # TC-001
        config = parse_config(SAMPLE)
        self.assertEqual([rule.name for rule in config.rules], ["TeraTerm", "Excel", "Edge"])
        self.assertEqual(config.warnings, ())
        self.assertEqual(config.settings.min_interval_ms, 2000)
        excel = config.rules[1]
        self.assertEqual(excel.delay_ms, 0)
        self.assertEqual(excel.capture, "auto")
        self.assertEqual(excel.triggers, frozenset({"focus", "title_change", "save"}))

    def test_defaults(self) -> None:  # TC-001
        config = parse_config(SETTINGS + '[[target]]\nname = "A"\nprocess = "a.exe"\n')
        self.assertEqual(config.settings.hotkey.text, "Ctrl+Alt+S")
        self.assertEqual(config.settings.min_interval_ms, 2000)
        self.assertFalse(config.settings.burn_in)
        rule = config.rules[0]
        self.assertEqual((rule.capture, rule.delay_ms, rule.triggers), ("auto", 0, frozenset()))

    def test_burn_in(self) -> None:  # TC-027
        rule = '[[target]]\nname = "A"\nprocess = "a.exe"\n'
        self.assertTrue(parse_config(SETTINGS + "burn_in = true\n" + rule).settings.burn_in)
        self.assertFalse(parse_config(SETTINGS + "burn_in = false\n" + rule).settings.burn_in)
        with self.assertRaises(ConfigError):
            parse_config(SETTINGS + "burn_in = 1\n" + rule)

    def test_whole_config_errors(self) -> None:  # TC-002
        cases = [
            "[settings\n",
            "[settings]\nhotkey_capture = 'Ctrl+S'\n",
            SETTINGS + "hotkey_capture = 'S'\n",
            SETTINGS + "hotkey_capture = 'Ctrl+Ctrl+S'\n",
            SETTINGS + "hotkey_capture = 'Ctrl+Enter'\n",
            SETTINGS + "min_interval_ms = -1\n",
            SETTINGS + "min_interval_ms = true\n",
            SETTINGS + "unknown = 1\n",
            '[settings]\nsave_root = "relative/path"\n',
            SETTINGS + "[other]\n",
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(ConfigError):
                parse_config(text)

    def test_non_utf8_config(self) -> None:  # TC-002
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_bytes(b"[settings]\n# \xff\n")
            with self.assertRaisesRegex(ConfigError, "UTF-8"):
                load_config(path)

    def test_rule_errors_disable_only_that_rule(self) -> None:  # TC-003
        bad_rules = [
            'name = "Bad"\nlabel_regex = "("\n',
            'name = "Bad"\nprocess = "a.exe"\ntriggers = ["typing"]\n',
            'name = "Bad"\n',
            'name = "Bad"\nprocess = "a.exe"\ncolor = "red"\n',
            'name = "Bad"\nprocess = "a.exe"\ncapture = "camera"\n',
            'name = "Bad"\nprocess = "a.exe"\ncapture = []\n',
            'name = "Bad"\nprocess = "a.exe"\ncapture = {}\n',
            'name = "Bad"\nprocess = "a.exe"\ndelay_ms = 60001\n',
            'name = "good"\nprocess = "b.exe"\n',
            'name = "..."\nprocess = "a.exe"\n',
        ]
        for body in bad_rules:
            text = (
                SETTINGS + '[[target]]\nname = "Good"\nprocess = "a.exe"\n' + "[[target]]\n" + body
            )
            with self.subTest(body=body):
                config = parse_config(text)
                self.assertEqual([rule.name for rule in config.rules], ["Good"])
                self.assertEqual(len(config.warnings), 1)

    def test_duplicate_rule_or_folder_names(self) -> None:  # TC-003
        cases = [
            ("App:A", "app/a"),
            ("a" * 32 + "1", "a" * 32 + "2"),
            ("a" * 31 + "ß", "a" * 31 + "ss"),  # 切り詰める前の名前だけが一致する
        ]
        for first, second in cases:
            text = (
                SETTINGS
                + f'[[target]]\nname = "{first}"\nprocess = "a.exe"\n'
                + f'[[target]]\nname = "{second}"\nprocess = "b.exe"\n'
            )
            with self.subTest(second=second):
                config = parse_config(text)
                self.assertEqual([rule.name for rule in config.rules], [first])
                self.assertEqual(len(config.warnings), 1)
                self.assertIn("重複", config.warnings[0])

    def test_hotkey(self) -> None:
        hotkey = parse_hotkey("ctrl+alt+s")
        self.assertEqual((hotkey.modifiers, hotkey.vk), (MOD_CONTROL | MOD_ALT, ord("S")))
        self.assertEqual(parse_hotkey("Shift+F12").vk, 0x7B)


class SaveRootTest(unittest.TestCase):  # TC-023
    RULE = '[[target]]\nname = "A"\nprocess = "a.exe"\n'

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_omitted_save_root_is_config_dir(self) -> None:
        config = parse_config("[settings]\n" + self.RULE, self.base)
        self.assertEqual(Path(config.settings.save_root), self.base)

    def test_relative_save_root_is_resolved_from_config_dir(self) -> None:
        config = parse_config('[settings]\nsave_root = "images/sub"\n' + self.RULE, self.base)
        self.assertEqual(Path(config.settings.save_root), self.base / "images" / "sub")

    def test_absolute_save_root_is_kept(self) -> None:
        config = parse_config(SETTINGS + self.RULE, self.base)
        self.assertEqual(config.settings.save_root, "D:/evidence")

    def test_blank_save_root_is_error(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config('[settings]\nsave_root = " "\n', self.base)

    def test_load_config_uses_directory_of_file(self) -> None:
        path = self.base / "config.toml"
        path.write_text("[settings]\n" + self.RULE, encoding="utf-8")
        config = load_config(path)
        self.assertEqual(Path(config.settings.save_root), self.base.resolve())


class PrepareWorkDirTest(unittest.TestCase):  # TC-024
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.template = self.base / "template.toml"
        self.template.write_bytes(b'[settings]\nhotkey_capture = "Ctrl+Alt+S"\n')
        self.work_dir = self.base / "home" / ".focus-capture"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_creates_dir_and_copies_template(self) -> None:
        path, created = prepare_work_dir(self.work_dir, self.template)
        self.assertTrue(created)
        self.assertEqual(path, self.work_dir / "config.toml")
        self.assertEqual(path.read_bytes(), self.template.read_bytes())

    def test_existing_config_is_not_overwritten(self) -> None:
        self.work_dir.mkdir(parents=True)
        existing = self.work_dir / "config.toml"
        existing.write_bytes(b"# mine\n")
        path, created = prepare_work_dir(self.work_dir, self.template)
        self.assertFalse(created)
        self.assertEqual(path.read_bytes(), b"# mine\n")

    def test_bundled_template_loads_with_work_dir_as_save_root(self) -> None:
        path, _ = prepare_work_dir(self.work_dir, BUNDLED_CONFIG)
        config = load_config(path)
        self.assertEqual(Path(config.settings.save_root), self.work_dir.resolve())
        self.assertEqual(
            [rule.name for rule in config.rules], ["TeraTerm", "Excel", "Edge", "Word"]
        )
        self.assertEqual(config.warnings, ())

    def test_bundled_template_matches_real_titles(self) -> None:  # TC-025
        rules = load_config(BUNDLED_CONFIG).rules
        tera = window("ttermpro.exe", "VTWin32", "192.0.2.10 - user@host:~ VT")
        match = match_rule(rules, tera)
        assert match is not None
        self.assertEqual((match.rule.name, match.label), ("TeraTerm", "192.0.2.10"))
        self.assertIsNone(match_rule(rules, window("notepad.exe", "Notepad", tera.title)))
        edge = window("msedge.exe", "Chrome_WidgetWin_1", "調査 - 職場 - Microsoft Edge")
        edge_match = match_rule(rules, edge)
        assert edge_match is not None
        self.assertEqual(edge_match.rule.name, "Edge")
        excel = window("EXCEL.EXE", "XLMAIN", "Book1 - Excel")
        excel_match = match_rule(rules, excel)
        assert excel_match is not None
        self.assertEqual((excel_match.rule.name, excel_match.label), ("Excel", "Book1"))
        word = window("WINWORD.EXE", "OpusApp", "報告書 - Word")
        word_match = match_rule(rules, word)
        assert word_match is not None
        self.assertEqual((word_match.rule.name, word_match.label), ("Word", "報告書"))


class FallbackMatchTest(unittest.TestCase):  # TC-028
    def test_fallback_values(self) -> None:
        match = fallback_match(window("notepad.exe", "Notepad", "a:b - メモ帳"))
        self.assertEqual(match.rule.name, "その他")
        self.assertEqual(match.rule.capture, "auto")
        self.assertEqual(match.rule.triggers, frozenset())
        self.assertEqual(match.label, "a_b - メモ帳")

    def test_empty_title_is_unknown(self) -> None:
        self.assertEqual(fallback_match(window(title="")).label, "unknown")

    def test_long_title_is_truncated(self) -> None:
        self.assertLessEqual(len(fallback_match(window(title="x" * 500)).label), 64)


class MatchRuleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = parse_config(SAMPLE).rules

    def test_all_conditions_must_match(self) -> None:  # TC-004
        title = "host01 - Tera Term VT"
        match = match_rule(self.rules, window("TTERMPRO.EXE", "VTWin32", title))
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.rule.name, "TeraTerm")
        self.assertIsNone(match_rule(self.rules, window("ttermpro.exe", "vtwin32", title)))
        self.assertIsNone(match_rule(self.rules, window("ttermpro.exe", "VTWin32", "Tera Term")))
        self.assertIsNone(match_rule(self.rules, window("", "VTWin32", title)))
        self.assertIsNone(match_rule(self.rules, window("notepad.exe", "Notepad", "memo")))

    def test_first_match_wins(self) -> None:  # TC-005
        config = parse_config(
            SETTINGS
            + '[[target]]\nname = "First"\nprocess = "a.exe"\n'
            + '[[target]]\nname = "Second"\nprocess = "a.exe"\nclass = "C"\n'
        )
        match = match_rule(config.rules, window("a.exe", "C", "t"))
        assert match is not None
        self.assertEqual(match.rule.name, "First")

    def test_label(self) -> None:  # TC-006
        config = parse_config(
            SETTINGS
            + "[[target]]\nname = \"Group\"\nlabel_regex = '^(?P<label>.*) - App$'\n"
            + "[[target]]\nname = \"NoGroup\"\nlabel_regex = '^Other'\n"
            + '[[target]]\nname = "NoRegex"\nprocess = "x.exe"\n'
        )
        cases = [
            (window(title="book1.xlsx - App"), "book1.xlsx"),
            (window(title=" - App"), "unknown"),
            (window(title="a:b - App"), "a_b"),
            (window(title="Other window"), "unknown"),
            (window(process="x.exe", title="anything"), "unknown"),
        ]
        for info, expected in cases:
            with self.subTest(title=info.title):
                match = match_rule(config.rules, info)
                assert match is not None
                self.assertEqual(match.label, expected)


if __name__ == "__main__":
    unittest.main()
