import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import wdt  # noqa: E402

NOW = datetime.datetime(2026, 12, 23, 15, 30, 0)
OLD = time.time() - 10 * 86400  # 10 日前


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = wdt.main(list(argv))
        except SystemExit as e:  # argparse のエラー
            code = e.code
    return code, out.getvalue(), err.getvalue()


class TempTree(unittest.TestCase):
    """一時ディレクトリにファイルを作るテスト用の基底クラス"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self._tmp.name, "proj")
        os.mkdir(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, rel, content="", old=False):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        if old:
            os.utime(path, (OLD, OLD))
        return path

    def changed(self, *extra):
        code, out, err = run_cli(self.root, "-f", "-j", "-y", *extra)
        self.assertEqual(code, 0, err)
        return sorted(item["path"] for item in json.loads(out))


class TestParseTimeSpec(unittest.TestCase):
    def p(self, s):
        return wdt.parse_time_spec(s, NOW)

    def test_relative_units(self):
        self.assertEqual(self.p("30m"), NOW - datetime.timedelta(minutes=30))
        self.assertEqual(self.p("2h"), NOW - datetime.timedelta(hours=2))
        self.assertEqual(self.p("1d"), NOW - datetime.timedelta(days=1))
        self.assertEqual(self.p("2w"), NOW - datetime.timedelta(weeks=2))
        self.assertEqual(self.p("45s"), NOW - datetime.timedelta(seconds=45))

    def test_combined_and_case(self):
        self.assertEqual(self.p("1h30m"), NOW - datetime.timedelta(minutes=90))
        self.assertEqual(self.p("1D 2H"), NOW - datetime.timedelta(hours=26))

    def test_bare_number_is_hours(self):
        self.assertEqual(self.p("3"), NOW - datetime.timedelta(hours=3))

    def test_keywords(self):
        self.assertEqual(self.p("now"), NOW)
        self.assertEqual(self.p("today"), datetime.datetime(2026, 12, 23))
        self.assertEqual(self.p("Yesterday"), datetime.datetime(2026, 12, 22))

    def test_absolute(self):
        self.assertEqual(self.p("2026-12-01"), datetime.datetime(2026, 12, 1))
        self.assertEqual(self.p("2026-12-01 09:30"), datetime.datetime(2026, 12, 1, 9, 30))
        self.assertEqual(self.p("2026-12-01T09:30:15"), datetime.datetime(2026, 12, 1, 9, 30, 15))

    def test_absolute_with_timezone_is_converted_to_local(self):
        got = self.p("2026-12-01T00:00:00Z")
        expected = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(got, expected)

    def test_invalid(self):
        for bad in ("", "abc", "2x", "-2h", "h", "2026-13-01", "1.5h"):
            with self.subTest(bad=bad):
                with self.assertRaises(wdt.TimeSpecError):
                    self.p(bad)

    def test_overflow_is_reported_not_raised(self):
        with self.assertRaises(wdt.TimeSpecError):
            self.p("99999999999d")

    def test_to_timestamp_out_of_range(self):
        # OS によっては計算できず -inf に丸められるが、例外にはならないこと
        self.assertLess(wdt.to_timestamp(datetime.datetime(1, 1, 2)), 0)


class TestIgnoreRules(unittest.TestCase):
    def ignored(self, lines, path, is_dir=False):
        return wdt.is_ignored(wdt.parse_ignore_lines(lines), path, is_dir)

    def test_comments_and_blank_lines(self):
        self.assertEqual(wdt.parse_ignore_lines(["", "   ", "# comment"]), [])

    def test_basename_matches_at_any_depth(self):
        self.assertTrue(self.ignored(["*.log"], "a/b/c.log"))
        self.assertTrue(self.ignored(["node_modules"], "pkg/node_modules", is_dir=True))

    def test_star_does_not_cross_directories(self):
        self.assertTrue(self.ignored(["src/*.log"], "src/a.log"))
        self.assertFalse(self.ignored(["src/*.log"], "src/sub/a.log"))

    def test_leading_slash_anchors_to_root(self):
        self.assertTrue(self.ignored(["/build"], "build", is_dir=True))
        self.assertFalse(self.ignored(["/build"], "src/build", is_dir=True))

    def test_dir_only(self):
        self.assertTrue(self.ignored(["cache/"], "cache", is_dir=True))
        self.assertFalse(self.ignored(["cache/"], "cache", is_dir=False))

    def test_double_star(self):
        self.assertTrue(self.ignored(["**/tmp"], "a/b/tmp", is_dir=True))
        self.assertTrue(self.ignored(["**/tmp"], "tmp", is_dir=True))
        self.assertTrue(self.ignored(["a/**/z.txt"], "a/z.txt"))
        self.assertTrue(self.ignored(["a/**/z.txt"], "a/b/c/z.txt"))
        self.assertTrue(self.ignored(["logs/**"], "logs/x/y"))
        self.assertFalse(self.ignored(["logs/**"], "logs", is_dir=True))

    def test_negation_last_match_wins(self):
        rules = ["*.log", "!keep.log"]
        self.assertTrue(self.ignored(rules, "a.log"))
        self.assertFalse(self.ignored(rules, "keep.log"))
        self.assertTrue(self.ignored(rules + ["keep.log"], "keep.log"))

    def test_character_class_and_escape(self):
        self.assertTrue(self.ignored(["file[0-9].txt"], "file3.txt"))
        self.assertFalse(self.ignored(["file[!0-9].txt"], "file3.txt"))
        self.assertTrue(self.ignored(["\\#hash"], "#hash"))
        self.assertTrue(self.ignored(["\\!bang"], "!bang"))

    def test_regex_metacharacters_are_literal(self):
        self.assertTrue(self.ignored(["a+b(c).txt"], "a+b(c).txt"))
        self.assertFalse(self.ignored(["a.txt"], "abtxt"))

    def test_many_wildcards_do_not_cause_catastrophic_backtracking(self):
        rules = wdt.parse_ignore_lines(["*a" * 20 + "b", "/x/" + "*a" * 20 + "b", "**/" + "*a" * 20 + "b"])
        start = time.time()
        for path in ("a" * 250, "x/" + "a" * 250, "d/" * 50 + "a" * 200):
            self.assertFalse(wdt.is_ignored(rules, path, False))
        self.assertLess(time.time() - start, 2.0)

    def test_dp_matcher_agrees_with_regex(self):
        import re
        patterns = ["*.log", "a*b*c", "**/x/*.py", "a/**/b/**", "[a-c]?*z", "[!x]*", "*[]]*", "x/**",
                    "**", "a\\*b", "*/*", "**/*/c"]
        paths = ["a.log", "x.log", "abc", "aXbYc", "q/x/m.py", "x/m.py", "a/b/c", "a/q/b/r",
                 "bqz", "xyz", "a]b", "x/y/z", "a*b", "a/b", "a/c", "", "a/b/c/d"]
        for pat in patterns:
            tokens = wdt._tokenize_glob(pat)
            regex = re.compile(wdt._tokens_to_regex(tokens), re.DOTALL)
            for path in paths:
                with self.subTest(pattern=pat, path=path):
                    self.assertEqual(wdt._match_tokens(tokens, path), regex.fullmatch(path) is not None)

    def test_rule_base(self):
        rule = wdt.parse_ignore_line("*.tmp", base="sub")
        self.assertTrue(rule.matches("sub/x.tmp", False))
        self.assertFalse(rule.matches("x.tmp", False))
        self.assertFalse(rule.matches("subway/x.tmp", False))


class TestScan(TempTree):
    def test_only_recent_files(self):
        self.make("new.txt")
        self.make("old.txt", old=True)
        self.make("dir/new2.txt")
        self.make("olddir/old2.txt", old=True)
        self.assertEqual(self.changed(), ["dir/new2.txt", "new.txt"])

    def test_hidden_files(self):
        self.make(".secret")
        self.make(".hidden/a.txt")
        self.make("visible.txt")
        self.assertEqual(self.changed(), ["visible.txt"])
        self.assertEqual(self.changed("-i"), [".hidden/a.txt", ".secret", "visible.txt"])

    def test_default_ignores_vcs_dirs(self):
        self.make(".git/HEAD")
        self.make("a.txt")
        self.assertEqual(self.changed("-i"), ["a.txt"])
        self.assertIn(".git/HEAD", self.changed("-i", "--no-default-ignores"))

    def test_wdtignore_and_gitignore(self):
        self.make(".wdtignore", "*.log\n")
        self.make(".gitignore", "/build\n")
        self.make("app.log")
        self.make("build/out.o")
        self.make("src/build/keep.c")
        self.make("main.py")
        self.assertEqual(self.changed(), ["build/out.o", "main.py", "src/build/keep.c"])
        self.assertEqual(self.changed("-g"), ["main.py", "src/build/keep.c"])

    def test_nested_ignore_file(self):
        self.make("sub/.wdtignore", "*.tmp\n")
        self.make("a.tmp")
        self.make("sub/b.tmp")
        self.make("sub/deeper/c.tmp")
        self.assertEqual(self.changed(), ["a.tmp"])

    def test_wdtignore_can_override_gitignore(self):
        self.make(".gitignore", "*.log\n")
        self.make(".wdtignore", "!important.log\n")
        self.make("debug.log")
        self.make("important.log")
        self.assertEqual(self.changed("-g"), ["important.log"])

    def test_cli_exclude(self):
        self.make("a.py")
        self.make("b.txt")
        self.make("vendor/c.py")
        self.assertEqual(self.changed("-e", "*.txt", "-e", "vendor/"), ["a.py"])

    def test_until(self):
        recent = self.make("recent.txt")
        mid = self.make("mid.txt")
        os.utime(mid, (time.time() - 5 * 3600,) * 2)
        os.utime(recent, (time.time() - 60,) * 2)
        self.assertEqual(self.changed("-s", "1d", "-u", "1h"), ["mid.txt"])

    def test_symlink_loop_is_not_followed(self):
        self.make("a/file.txt")
        link = os.path.join(self.root, "a", "loop")
        try:
            os.symlink(self.root, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not supported here")
        self.assertEqual(self.changed(), ["a/file.txt"])
        # -L でもループ検出により無限に潜らない
        self.assertEqual(self.changed("-L"), ["a/file.txt"])

    def test_deep_nesting(self):
        rel = "/".join("d" for _ in range(60)) + "/f.txt"
        try:
            self.make(rel)
        except OSError:
            self.skipTest("path too long on this platform")
        self.assertEqual(self.changed(), [rel])


class TestOutput(TempTree):
    def test_tree_output(self):
        self.make("src/main.py")
        self.make("README.md", old=True)
        code, out, _ = run_cli(self.root, "-t", "ascii", "-y")
        self.assertEqual(code, 0)
        self.assertIn("proj/", out)
        self.assertIn("└── src/", out)
        self.assertIn("main.py *", out)
        self.assertNotIn("README.md", out)
        self.assertIn("1 file changed since", out)
        self.assertNotIn("\033[", out)  # TTY ではないので色なし

    def test_show_all(self):
        self.make("new.txt")
        self.make("old.txt", old=True)
        _, out, _ = run_cli(self.root, "-a", "-y")
        self.assertIn("new.txt *", out)
        self.assertIn("old.txt", out)
        self.assertNotIn("old.txt *", out)

    def test_no_changes(self):
        self.make("old.txt", old=True)
        _, out, _ = run_cli(self.root, "-y")
        self.assertIn("No changes detected", out)

    def test_color_always(self):
        self.make("a.txt")
        _, out, _ = run_cli(self.root, "--color", "always", "-y")
        self.assertIn("\033[92m", out)
        _, out, _ = run_cli(self.root, "--color", "always", "--no-color", "-y")
        self.assertNotIn("\033[", out)

    def test_no_color_env(self):
        tty = mock.Mock()
        tty.isatty.return_value = True
        self.assertTrue(wdt.should_use_color("auto", tty))
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(wdt.should_use_color("auto", tty))
            self.assertTrue(wdt.should_use_color("always", tty))

    def test_json_tree(self):
        self.make("src/main.py", "x" * 10)
        _, out, _ = run_cli(self.root, "-j", "-y")
        data = json.loads(out)
        self.assertEqual(data["name"], "proj")
        self.assertTrue(data["updated"])
        src = data["children"][0]
        self.assertEqual(src["path"], "src")
        f = src["children"][0]
        self.assertEqual(f["name"], "main.py")
        self.assertEqual(f["path"], "src/main.py")
        self.assertEqual(f["size"], 10)
        self.assertIsNotNone(datetime.datetime.fromisoformat(f["mtime"]))

    def test_flat_paths_relative_to_given_path(self):
        self.make("src/a.py")
        _, out, _ = run_cli(self.root, "-f", "-y")
        self.assertEqual(out.strip(), os.path.join(self.root, "src", "a.py"))

    def test_sort_by_mtime(self):
        a = self.make("a.txt")
        b = self.make("b.txt")
        os.utime(a, (time.time() - 100,) * 2)
        os.utime(b, (time.time() - 10,) * 2)
        _, out, _ = run_cli(self.root, "-f", "--sort", "mtime", "-y")
        self.assertEqual([os.path.basename(x) for x in out.split()], ["b.txt", "a.txt"])

    def test_long_details(self):
        self.make("a.txt", "x" * 2048)
        _, out, _ = run_cli(self.root, "-l", "-y")
        self.assertIn("2.0KB", out)
        self.assertIn("ago", out)

    def test_invalid_since_exits_2(self):
        code, _, err = run_cli(self.root, "-s", "abc")
        self.assertEqual(code, 2)
        self.assertIn("--since", err)

    def test_until_before_since(self):
        code, _, err = run_cli(self.root, "-s", "1h", "-u", "2h")
        self.assertEqual(code, 2)

    def test_not_a_directory(self):
        path = self.make("file.txt")
        code, _, err = run_cli(path)
        self.assertEqual(code, 1)

    def test_large_scan_non_interactive_aborts_cleanly(self):
        self.make("a.txt")
        self.make("b.txt")
        with mock.patch.object(wdt, "FILE_COUNT_THRESHOLD", 1), \
                mock.patch.object(sys, "stdin", io.StringIO("")):
            code, out, err = run_cli(self.root, "-j")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")  # JSON 出力を壊さない
        self.assertIn("-y", err)

    def test_large_scan_with_yes(self):
        self.make("a.txt")
        self.make("b.txt")
        with mock.patch.object(wdt, "FILE_COUNT_THRESHOLD", 1):
            self.assertEqual(self.changed(), ["a.txt", "b.txt"])


class TestHelpers(unittest.TestCase):
    def test_safe_text_escapes_control_characters(self):
        self.assertEqual(wdt.safe_text("evil\x1b[31mred"), "evil\\x1b[31mred")
        self.assertEqual(wdt.safe_text("a\nb\x9bc"), "a\\x0ab\\x9bc")
        self.assertEqual(wdt.safe_text("日本語.txt"), "日本語.txt")

    def test_safe_text_handles_undecodable_names(self):
        name = b"bad\xff.txt".decode("utf-8", "surrogateescape")
        self.assertEqual(wdt.safe_text(name), "bad\\udcff.txt")
        json.dumps(wdt._json_text(name), ensure_ascii=False).encode("utf-8")

    def test_format_size(self):
        self.assertEqual(wdt.format_size(0), "0B")
        self.assertEqual(wdt.format_size(1023), "1023B")
        self.assertEqual(wdt.format_size(1536), "1.5KB")
        self.assertEqual(wdt.format_size(5 * 1024 ** 3), "5.0GB")

    def test_format_age(self):
        self.assertEqual(wdt.format_age(5), "5s ago")
        self.assertEqual(wdt.format_age(125), "2m ago")
        self.assertEqual(wdt.format_age(7200), "2h ago")
        self.assertEqual(wdt.format_age(3 * 86400), "3d ago")
        self.assertEqual(wdt.format_age(-1), "0s ago")
        self.assertEqual(wdt.format_age(-3600), "in future")


@unittest.skipIf(os.name == "nt", "control characters are not allowed in Windows file names")
class TestTerminalInjection(TempTree):
    def test_escape_sequences_in_filenames_are_neutralized(self):
        self.make("evil\x1b[2Jname.txt")
        _, out, _ = run_cli(self.root, "-y")
        self.assertNotIn("\x1b", out)
        self.assertIn("evil\\x1b[2Jname.txt", out)


if __name__ == "__main__":
    unittest.main()
