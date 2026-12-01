"""rules のテスト（FC-TEST-001 の TC-001〜TC-006）。"""

from __future__ import annotations

import unittest

from focus_capture.rules import (
    MOD_ALT,
    MOD_CONTROL,
    ConfigError,
    WindowInfo,
    match_rule,
    parse_config,
    parse_hotkey,
)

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
        rule = config.rules[0]
        self.assertEqual((rule.capture, rule.delay_ms, rule.triggers), ("auto", 0, frozenset()))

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

    def test_rule_errors_disable_only_that_rule(self) -> None:  # TC-003
        bad_rules = [
            'name = "Bad"\nlabel_regex = "("\n',
            'name = "Bad"\nprocess = "a.exe"\ntriggers = ["typing"]\n',
            'name = "Bad"\n',
            'name = "Bad"\nprocess = "a.exe"\ncolor = "red"\n',
            'name = "Bad"\nprocess = "a.exe"\ncapture = "camera"\n',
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

    def test_hotkey(self) -> None:
        hotkey = parse_hotkey("ctrl+alt+s")
        self.assertEqual((hotkey.modifiers, hotkey.vk), (MOD_CONTROL | MOD_ALT, ord("S")))
        self.assertEqual(parse_hotkey("Shift+F12").vk, 0x7B)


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
