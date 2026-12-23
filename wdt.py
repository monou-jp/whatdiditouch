#!/usr/bin/env python3
"""wdt - What did I touch?

指定した期間内に変更されたファイルをツリー形式で表示する CLI ツール。
標準ライブラリのみで動作し、単一ファイルとしてもパッケージとしても利用できる。
"""

import argparse
import datetime
import itertools
import json
import os
import re
import sys
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

__version__ = "0.2.0"

# --- 定数 ---
FILE_COUNT_THRESHOLD = 10000
IGNORE_FILENAMES = (".gitignore", ".wdtignore")  # 後に読んだものが優先
DEFAULT_IGNORE_PATTERNS = (".git/", ".hg/", ".svn/")

_UNIT_SECONDS = {"w": 7 * 86400, "d": 86400, "h": 3600, "m": 60, "s": 1}
_DURATION_FULL_RE = re.compile(r"(?:\d+\s*[wdhms]\s*)+")
_DURATION_PART_RE = re.compile(r"(\d+)\s*([wdhms])")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


# ---------------------------------------------------------------------------
# 時刻指定のパース
# ---------------------------------------------------------------------------

class TimeSpecError(ValueError):
    """--since / --until の指定が不正"""


def parse_time_spec(spec: str, now: Optional[datetime.datetime] = None) -> datetime.datetime:
    """時刻指定をパースしてローカル時刻 (naive) の datetime を返す。

    受け付ける形式:
      - 相対指定: ``30m``, ``2h``, ``1d``, ``2w``, ``90s``, ``1h30m`` (組み合わせ可)
      - 単位なしの数値: 時間として扱う (``3`` == ``3h``)
      - キーワード: ``now``, ``today`` (今日 0:00), ``yesterday`` (昨日 0:00)
      - 絶対指定 (ISO 8601): ``2026-12-01``, ``2026-12-01 09:30``, ``2026-12-01T09:30:00+09:00``
    """
    if now is None:
        now = datetime.datetime.now()
    raw = spec.strip()
    s = raw.lower()
    if not s:
        raise TimeSpecError(spec) from None

    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if s == "now":
        return now
    if s == "today":
        return midnight
    if s == "yesterday":
        return midnight - datetime.timedelta(days=1)

    try:
        if s.isdigit():
            return now - datetime.timedelta(hours=int(s))
        if _DURATION_FULL_RE.fullmatch(s):
            seconds = sum(int(n) * _UNIT_SECONDS[u] for n, u in _DURATION_PART_RE.findall(s))
            return now - datetime.timedelta(seconds=seconds)
    except (OverflowError, ValueError):
        raise TimeSpecError(spec) from None

    # 絶対指定
    iso = raw[:-1] + "+00:00" if raw[-1:] in ("Z", "z") else raw
    try:
        dt = datetime.datetime.fromisoformat(iso)
    except ValueError:
        raise TimeSpecError(spec) from None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def to_timestamp(dt: datetime.datetime) -> float:
    """datetime を UNIX 時刻に変換する。表現できない範囲は ±inf に丸める。"""
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return float("-inf") if dt.year < 1970 else float("inf")


# ---------------------------------------------------------------------------
# 除外設定 (.gitignore 互換)
# ---------------------------------------------------------------------------

# glob のトークン:
#   ("lit", c) 1 文字 / ("any",) "?" / ("class", negate, ranges) "[...]"
#   ("star",) "*" (/ をまたがない) / ("dstar",) 末尾の "**" / ("dstar_slash",) "**/"
_WILDCARDS = ("star", "dstar", "dstar_slash")


def _tokenize_glob(pattern: str) -> List[tuple]:
    """gitignore 形式の glob をトークン列に変換する。"""
    tokens = []  # type: List[tuple]
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            j = i
            while j < n and pattern[j] == "*":
                j += 1
            at_start = i == 0 or pattern[i - 1] == "/"
            at_end = j == n or pattern[j] == "/"
            if j - i >= 2 and at_start and at_end:
                if j == n:
                    tokens.append(("dstar",))          # "foo/**" や "**"
                    i = j
                else:
                    tokens.append(("dstar_slash",))    # "**/foo" や "a/**/b"
                    i = j + 1
            else:
                tokens.append(("star",))               # 連続した * は 1 つにまとめる
                i = j
        elif c == "?":
            tokens.append(("any",))
            i += 1
        elif c == "[":
            j = i + 1
            negate = j < n and pattern[j] in "!^"
            if negate:
                j += 1
            ranges = []
            first = True
            while j < n and (pattern[j] != "]" or first):
                first = False
                lo = pattern[j]
                if lo == "\\" and j + 1 < n:
                    j += 1
                    lo = pattern[j]
                if j + 2 < n and pattern[j + 1] == "-" and pattern[j + 2] != "]":
                    ranges.append((lo, pattern[j + 2]))
                    j += 3
                else:
                    ranges.append((lo, lo))
                    j += 1
            if j >= n:  # 閉じ括弧がなければ "[" は普通の文字
                tokens.append(("lit", "["))
                i += 1
            else:
                tokens.append(("class", negate, tuple(ranges)))
                i = j + 1
        elif c == "\\" and i + 1 < n:
            tokens.append(("lit", pattern[i + 1]))
            i += 2
        else:
            tokens.append(("lit", c))
            i += 1
    return tokens


def _class_regex(negate: bool, ranges: Sequence[Tuple[str, str]]) -> str:
    def esc(ch: str) -> str:
        return "\\" + ch if ch in "\\]^-[" else ch
    body = "".join(esc(lo) if lo == hi else esc(lo) + "-" + esc(hi) for lo, hi in ranges)
    if negate:
        return "[^/" + body + "]"
    return "(?!/)[" + body + "]"


def _tokens_to_regex(tokens: Sequence[tuple]) -> str:
    out = []
    for tok in tokens:
        kind = tok[0]
        if kind == "lit":
            out.append(re.escape(tok[1]))
        elif kind == "any":
            out.append("[^/]")
        elif kind == "class":
            out.append(_class_regex(tok[1], tok[2]))
        elif kind == "star":
            out.append("[^/]*")
        elif kind == "dstar":
            out.append(".*")
        else:  # dstar_slash
            out.append("(?:.*/)?")
    return "".join(out)


def _char_matches(tok: tuple, ch: str) -> bool:
    kind = tok[0]
    if kind == "lit":
        return ch == tok[1]
    if ch == "/":
        return False
    if kind == "any":
        return True
    inside = any(lo <= ch <= hi for lo, hi in tok[2])
    return inside != tok[1]


def _match_tokens(tokens: Sequence[tuple], s: str) -> bool:
    """トークン列が文字列全体にマッチするかを動的計画法で判定する。

    計算量は O(トークン数 × 文字列長) で、正規表現のような指数的なバックトラックが起きない。
    """
    n = len(s)
    nxt = [False] * (n + 1)
    nxt[n] = True
    for tok in reversed(tokens):
        cur = [False] * (n + 1)
        kind = tok[0]
        if kind == "star":
            for i in range(n, -1, -1):
                cur[i] = nxt[i] or (i < n and s[i] != "/" and cur[i + 1])
        elif kind == "dstar":
            for i in range(n, -1, -1):
                cur[i] = nxt[i] or (i < n and cur[i + 1])
        elif kind == "dstar_slash":
            reachable = False  # i 以降のどこかの "/" の直後から残りがマッチするか
            for i in range(n, -1, -1):
                if i < n and s[i] == "/" and nxt[i + 1]:
                    reachable = True
                cur[i] = nxt[i] or reachable
        else:
            for i in range(n):
                cur[i] = nxt[i + 1] and _char_matches(tok, s[i])
        nxt = cur
    return nxt[0]


class IgnoreRule:
    """1 行分の除外ルール。``base`` はルールを定義したファイルのディレクトリ (ルートからの相対, ``/`` 区切り)。"""

    __slots__ = ("pattern", "base", "negate", "dir_only", "anchored", "tokens", "regex")

    def __init__(self, pattern: str, base: str = "", negate: bool = False, dir_only: bool = False,
                 anchored: bool = False):
        self.pattern = pattern
        self.base = base
        self.negate = negate
        self.dir_only = dir_only
        # "/" を含まないパターンは任意の階層の名前 (basename) にマッチする
        self.anchored = anchored
        self.tokens = _tokenize_glob(pattern)
        # ワイルドカードが 1 つ以下なら正規表現でも計算量が爆発しないので高速な正規表現を使う。
        # 2 つ以上 (例: "*a*a*a*b") は細工された .gitignore で処理が終わらなくなる (ReDoS) のを防ぐため DP で判定する。
        wildcards = sum(1 for t in self.tokens if t[0] in _WILDCARDS)
        self.regex = re.compile(_tokens_to_regex(self.tokens), re.DOTALL) if wildcards <= 1 else None

    def matches(self, rel_path: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if self.base:
            prefix = self.base + "/"
            if not rel_path.startswith(prefix):
                return False
            rel_path = rel_path[len(prefix):]
        target = rel_path if self.anchored else rel_path.rsplit("/", 1)[-1]
        if self.regex is not None:
            return self.regex.fullmatch(target) is not None
        return _match_tokens(self.tokens, target)

    def __repr__(self) -> str:  # pragma: no cover - デバッグ用
        return "IgnoreRule({!r}, base={!r}, negate={})".format(self.pattern, self.base, self.negate)


def parse_ignore_line(line: str, base: str = "") -> Optional[IgnoreRule]:
    """``.gitignore`` 形式の 1 行をパースする。空行・コメントは None。"""
    line = line.rstrip("\r\n")
    line = re.sub(r"(?<!\\)\s+$", "", line).lstrip()
    if not line or line.startswith("#"):
        return None
    negate = False
    if line.startswith("!"):
        negate = True
        line = line[1:]
    elif line.startswith("\\!") or line.startswith("\\#"):
        line = line[1:]
    dir_only = line.endswith("/")
    line = line.rstrip("/")
    if not line:
        return None
    anchored = "/" in line
    line = line.lstrip("/")
    if not line:
        return None
    return IgnoreRule(line, base=base, negate=negate, dir_only=dir_only, anchored=anchored)


def parse_ignore_lines(lines: Iterable[str], base: str = "") -> List[IgnoreRule]:
    rules = []
    for line in lines:
        rule = parse_ignore_line(line, base)
        if rule is not None:
            rules.append(rule)
    return rules


def load_ignore_file(path: str, base: str = "") -> List[IgnoreRule]:
    """除外設定ファイルを読み込む。読めない場合は警告して空リストを返す。"""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            return parse_ignore_lines(f, base)
    except FileNotFoundError:
        return []
    except OSError as e:
        print("Warning: {} の読み込みに失敗しました: {}".format(path, e), file=sys.stderr)
        return []


def is_ignored(rules: Sequence[IgnoreRule], rel_path: str, is_dir: bool) -> bool:
    """ルール列を順に評価し、最後にマッチしたルールで除外可否を決める (gitignore と同じ)。"""
    ignored = False
    for rule in rules:
        # 状態を変えないルールは評価を省略する
        if rule.negate != ignored:
            continue
        if rule.matches(rel_path, is_dir):
            ignored = not rule.negate
    return ignored


# ---------------------------------------------------------------------------
# ファイル走査
# ---------------------------------------------------------------------------

def _dir_ignore_rules(dir_path: str, dir_rel: str, use_gitignore: bool) -> List[IgnoreRule]:
    rules = []  # type: List[IgnoreRule]
    for filename in IGNORE_FILENAMES:
        if filename == ".gitignore" and not use_gitignore:
            continue
        rules.extend(load_ignore_file(os.path.join(dir_path, filename), dir_rel))
    return rules


def _real_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def scan_files(root_path: str, since_ts: float, until_ts: Optional[float] = None,
               include_hidden: bool = False, use_gitignore: bool = False,
               exclude: Sequence[str] = (), default_ignores: bool = True,
               follow_symlinks: bool = False) -> Iterator[Dict[str, Any]]:
    """ファイルを走査し、各ファイルの情報を dict で順に返すジェネレータ。

    - ``.wdtignore`` (と ``use_gitignore`` 時は ``.gitignore``) を各ディレクトリから読み込む
    - ``exclude`` はコマンドラインから与えるパターンで、最も優先される
    - 既定ではシンボリックリンクのディレクトリはたどらない (ループ・ルート外への脱出を防止)
    """
    base_rules = []  # type: List[IgnoreRule]
    if default_ignores:
        base_rules.extend(parse_ignore_lines(DEFAULT_IGNORE_PATTERNS))
    cli_rules = parse_ignore_lines(exclude)

    visited = set()
    if follow_symlinks:
        visited.add(_real_key(root_path))

    stack = [(root_path, "", base_rules)]  # type: List[Tuple[str, str, List[IgnoreRule]]]
    while stack:
        dir_path, dir_rel, inherited = stack.pop()
        dir_rules = inherited + _dir_ignore_rules(dir_path, dir_rel, use_gitignore)
        rules = dir_rules + cli_rules
        try:
            with os.scandir(dir_path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue  # 権限なし・走査中に削除された等

        subdirs = []
        for entry in entries:
            name = entry.name
            if not include_hidden and name.startswith("."):
                continue
            rel = dir_rel + "/" + name if dir_rel else name
            try:
                is_dir = entry.is_dir(follow_symlinks=follow_symlinks)
            except OSError:
                continue
            if is_ignored(rules, rel, is_dir):
                continue

            if is_dir:
                if follow_symlinks:
                    key = _real_key(entry.path)
                    if key in visited:
                        continue
                    visited.add(key)
                subdirs.append((entry.path, rel, dir_rules))
                continue

            try:
                if not entry.is_file():  # リンク切れ・特殊ファイルは除外
                    continue
                st = entry.stat()
            except OSError:
                continue
            mtime = st.st_mtime
            is_updated = mtime >= since_ts and (until_ts is None or mtime < until_ts)
            yield {
                "path": entry.path,
                "rel": rel,
                "name": name,
                "mtime": mtime,
                "size": st.st_size,
                "is_updated": is_updated,
            }
        stack.extend(reversed(subdirs))


# ---------------------------------------------------------------------------
# ツリー構築
# ---------------------------------------------------------------------------

def build_tree(root_path: str, files_info: Iterable[Dict[str, Any]], show_all: bool) -> Dict[str, Any]:
    """ファイル情報をツリー構造に変換する。"""
    root_name = os.path.basename(os.path.abspath(root_path)) or root_path
    tree = {"name": root_name, "path": ".", "children": {}, "is_updated": False, "is_dir": True}

    for info in files_info:
        if not show_all and not info["is_updated"]:
            continue
        rel = info.get("rel") or os.path.relpath(info["path"], root_path).replace(os.sep, "/")
        parts = rel.split("/")
        current = tree
        for i, part in enumerate(parts[:-1]):
            child = current["children"].get(part)
            if child is None:
                child = {
                    "name": part,
                    "path": "/".join(parts[:i + 1]),
                    "children": {},
                    "is_updated": False,
                    "is_dir": True,
                }
                current["children"][part] = child
            current = child
        current["children"][parts[-1]] = {
            "name": parts[-1],
            "path": rel,
            "is_updated": info["is_updated"],
            "is_dir": False,
            "mtime": info.get("mtime"),
            "size": info.get("size"),
        }

    # 子に更新があれば親も更新扱いにし、ディレクトリの最新更新時刻を集計する
    def finalize(node: Dict[str, Any]) -> None:
        if not node["is_dir"]:
            return
        latest = None
        for child in node["children"].values():
            finalize(child)
            if child["is_updated"]:
                node["is_updated"] = True
            if child.get("mtime") is not None and (latest is None or child["mtime"] > latest):
                latest = child["mtime"]
        node["mtime"] = latest
        if not show_all:
            node["children"] = {k: v for k, v in node["children"].items() if v["is_updated"]}

    finalize(tree)
    return tree


def iter_files(node: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """ツリー内のファイルノードを列挙する。"""
    if not node["is_dir"]:
        yield node
        return
    for child in node["children"].values():
        yield from iter_files(child)


def count_updated(node: Dict[str, Any]) -> int:
    return sum(1 for f in iter_files(node) if f["is_updated"])


def sorted_children(node: Dict[str, Any], sort: str = "name") -> List[Dict[str, Any]]:
    children = list(node.get("children", {}).values())
    if sort == "mtime":
        # 新しいもの順。同時刻は名前順
        children.sort(key=lambda c: c["name"])
        children.sort(key=lambda c: c.get("mtime") or 0.0, reverse=True)
    else:
        children.sort(key=lambda c: c["name"])
    return children


# ---------------------------------------------------------------------------
# 表示
# ---------------------------------------------------------------------------

def safe_text(text: str) -> str:
    """端末へ出力する文字列を無害化する。

    ファイル名に含まれる制御文字 (ANSI エスケープ等) による端末操作を防ぎ、
    デコードできないバイト列 (サロゲート) もエスケープ表記にする。
    """
    text = text.encode("utf-8", "backslashreplace").decode("utf-8")
    return _CONTROL_CHARS_RE.sub(lambda m: "\\x{:02x}".format(ord(m.group())), text)


def _json_text(text: str) -> str:
    """JSON 出力用に、UTF-8 で表現できないサロゲートのみエスケープする。"""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def format_size(size: int) -> str:
    """バイト数を読みやすい形式に変換する。"""
    if size < 1024:
        return "{}B".format(size)
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        value /= 1024
        if value < 1024 or unit == "PB":
            return "{:.1f}{}".format(value, unit)
    return "{}B".format(size)  # pragma: no cover


def format_age(seconds: float) -> str:
    """経過秒数を ``5m ago`` のような短い表記にする。"""
    if seconds < -60:
        return "in future"
    # 時計の分解能やファイルサーバとの時刻ずれによる僅かな未来時刻は 0 秒扱い
    seconds = max(seconds, 0)
    if seconds < 60:
        return "{}s ago".format(int(seconds))
    if seconds < 3600:
        return "{}m ago".format(int(seconds // 60))
    if seconds < 86400:
        return "{}h ago".format(int(seconds // 3600))
    return "{}d ago".format(int(seconds // 86400))


def format_mtime(mtime: float, fmt: str = "%Y-%m-%d %H:%M") -> str:
    try:
        return datetime.datetime.fromtimestamp(mtime).strftime(fmt)
    except (OverflowError, OSError, ValueError):
        return "?"


def iso_mtime(mtime: float) -> Optional[str]:
    try:
        return datetime.datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


class Palette:
    def __init__(self, enabled: bool):
        self.green = "\033[92m" if enabled else ""
        self.cyan = "\033[96m" if enabled else ""
        self.gray = "\033[90m" if enabled else ""
        self.reset = "\033[0m" if enabled else ""


def _details(node: Dict[str, Any], pal: Palette, now_ts: float) -> str:
    size = format_size(node.get("size") or 0)
    mtime = node.get("mtime") or 0.0
    return " {}({}, {}, {}){}".format(pal.gray, size, format_mtime(mtime),
                                      format_age(now_ts - mtime), pal.reset)


def render_tree(tree: Dict[str, Any], style: str = "simple", use_color: bool = True,
                show_details: bool = False, sort: str = "name",
                now_ts: Optional[float] = None) -> List[str]:
    """ツリーを表示用の行リストに変換する。"""
    pal = Palette(use_color)
    if now_ts is None:
        now_ts = datetime.datetime.now().timestamp()
    lines = ["{}{}/{}".format(pal.cyan, safe_text(tree["name"]), pal.reset)]

    def walk(node: Dict[str, Any], indent: str) -> None:
        children = sorted_children(node, sort)
        for i, child in enumerate(children):
            last = i == len(children) - 1
            name = safe_text(child["name"])
            if child["is_dir"]:
                color = pal.cyan if child["is_updated"] else ""
                label = "{}{}/{}".format(color, name, pal.reset if color else "")
            elif child["is_updated"]:
                label = "{}{} *{}".format(pal.green, name, pal.reset)
            else:
                label = name
            if show_details and not child["is_dir"]:
                label += _details(child, pal, now_ts)

            if style == "ascii":
                lines.append(indent + ("└── " if last else "├── ") + label)
                next_indent = indent + ("    " if last else "│   ")
            else:
                lines.append(indent + "  " + label)
                next_indent = indent + "  "
            if child["is_dir"]:
                walk(child, next_indent)

    walk(tree, "")
    return lines


def print_tree(node: Dict[str, Any], style: str = "simple", use_color: bool = True,
               show_details: bool = False, sort: str = "name") -> None:
    """ツリーを標準出力に表示する (後方互換用)。"""
    for line in render_tree(node, style=style, use_color=use_color, show_details=show_details, sort=sort):
        print(line)


def to_json(node: Dict[str, Any], sort: str = "name") -> Dict[str, Any]:
    """ツリーを JSON 用の構造に変換する。"""
    result = {
        "name": _json_text(node["name"]),
        "path": _json_text(node["path"]),
        "updated": node["is_updated"],
    }  # type: Dict[str, Any]
    if node["is_dir"]:
        result["children"] = [to_json(child, sort) for child in sorted_children(node, sort)]
    else:
        result["size"] = node.get("size")
        result["mtime"] = iso_mtime(node.get("mtime") or 0.0)
    return result


def flat_entries(tree: Dict[str, Any], sort: str = "name") -> List[Dict[str, Any]]:
    """更新されたファイルのみをフラットなリストにする。"""
    files = [f for f in iter_files(tree) if f["is_updated"]]
    files.sort(key=lambda f: f["path"])
    if sort == "mtime":
        files.sort(key=lambda f: f.get("mtime") or 0.0, reverse=True)
    return files


# ---------------------------------------------------------------------------
# 端末まわり
# ---------------------------------------------------------------------------

def should_use_color(mode: str, stream: Any = None) -> bool:
    """--color の指定と環境 (NO_COLOR, TTY) から色付き出力の可否を決める。"""
    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    stream = stream or sys.stdout
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _enable_windows_ansi() -> None:
    """Windows コンソールで ANSI エスケープシーケンスを有効にする。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


def _configure_streams() -> None:
    """出力できない文字で落ちないように標準出力のエラーハンドラを設定する。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="backslashreplace")
            except Exception:
                pass


def confirm_large_scan(count: int) -> bool:
    """ファイル数が多い場合に続行するか確認する。対話できない場合は False。"""
    print("Warning: This directory contains many files ({}+ scanned).".format(count), file=sys.stderr)
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive:
        print("Aborted: 標準入力が端末ではないため確認できません。続行するには -y を指定してください。",
              file=sys.stderr)
        return False
    try:
        sys.stderr.write("Continue? [y/N] ")
        sys.stderr.flush()
        response = input().strip().lower()
    except EOFError:
        response = ""
    return response in ("y", "yes")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wdt",
        description="What did I touch? (wdt) - 最近変更されたファイルをツリー表示",
        epilog="時刻指定の例: 30m, 2h, 1d, 2w, 1h30m, today, yesterday, 2026-12-01, \"2026-12-01 09:30\"",
    )
    parser.add_argument("path", nargs="?", default=".", help="対象ディレクトリ (デフォルト: .)")
    parser.add_argument("-s", "--since", default="24h",
                        help="この時刻以降の変更を対象にする (デフォルト: 24h)")
    parser.add_argument("-u", "--until", default=None,
                        help="この時刻より前の変更を対象にする (デフォルト: 上限なし)")
    parser.add_argument("-t", "--tree-style", choices=["simple", "ascii"], default="simple",
                        help="ツリー表示スタイル (デフォルト: simple)")
    parser.add_argument("-a", "--show-all", action="store_true", help="非変更ファイルも表示")
    parser.add_argument("-f", "--flat", action="store_true",
                        help="ツリーではなく変更ファイルのパスを 1 行ずつ出力 (パイプ向け)")
    parser.add_argument("-j", "--json", action="store_true", help="JSON形式で出力")
    parser.add_argument("-l", "--long", action="store_true", help="ファイルサイズと更新時刻を表示")
    parser.add_argument("--sort", choices=["name", "mtime"], default="name",
                        help="並び順 (name: 名前順, mtime: 新しい順) (デフォルト: name)")
    parser.add_argument("-i", "--include-hidden", action="store_true", help="隠しファイルを含める")
    parser.add_argument("-g", "--gitignore", action="store_true", help=".gitignore も読み込む")
    parser.add_argument("-e", "--exclude", action="append", default=[], metavar="PATTERN",
                        help="除外パターンを追加 (.gitignore 形式, 複数指定可)")
    parser.add_argument("--no-default-ignores", action="store_true",
                        help="既定の除外 (.git/, .hg/, .svn/) を無効化")
    parser.add_argument("-L", "--follow-symlinks", action="store_true",
                        help="シンボリックリンクのディレクトリもたどる (ループは自動検出)")
    parser.add_argument("-y", "--yes", action="store_true", help="大量ファイル警告をスキップ")
    parser.add_argument("--color", choices=["auto", "always", "never"], default="auto",
                        help="色付き出力 (デフォルト: auto。NO_COLOR 環境変数にも対応)")
    parser.add_argument("--no-color", dest="color", action="store_const", const="never",
                        help="色付き出力を無効化 (--color never と同じ)")
    parser.add_argument("-V", "--version", action="version", version="%(prog)s " + __version__)
    return parser


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """CLI引数をパースする"""
    return build_parser().parse_args(argv)


def _describe_range(since: datetime.datetime, until: Optional[datetime.datetime]) -> str:
    fmt = "%Y-%m-%d %H:%M"
    if until is None:
        return "since {}".format(since.strftime(fmt))
    return "between {} and {}".format(since.strftime(fmt), until.strftime(fmt))


def _flat_display_path(base: str, rel: str) -> str:
    native = rel.replace("/", os.sep)
    if os.path.normpath(base) == ".":
        return native
    return os.path.join(base, native)


def run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    now = datetime.datetime.now()
    try:
        since_dt = parse_time_spec(args.since, now)
    except TimeSpecError:
        parser.error("不正な --since 指定です (例: 2h, 1d, 30m, today, 2026-12-01): {}".format(args.since))
    until_dt = None
    if args.until is not None:
        try:
            until_dt = parse_time_spec(args.until, now)
        except TimeSpecError:
            parser.error("不正な --until 指定です (例: 1h, yesterday, 2026-12-01): {}".format(args.until))
        if until_dt <= since_dt:
            parser.error("--until は --since より後の時刻を指定してください")

    root_path = os.path.abspath(args.path)
    if not os.path.isdir(root_path):
        print("Error: {} はディレクトリではありません。".format(root_path), file=sys.stderr)
        return 1

    files = scan_files(
        root_path,
        to_timestamp(since_dt),
        to_timestamp(until_dt) if until_dt is not None else None,
        include_hidden=args.include_hidden,
        use_gitignore=args.gitignore,
        exclude=args.exclude,
        default_ignores=not args.no_default_ignores,
        follow_symlinks=args.follow_symlinks,
    )  # type: Iterator[Dict[str, Any]]

    # 安全対策: 走査したファイル数が閾値を超えたら確認する (走査は 1 回だけ)
    if not args.yes:
        head = list(itertools.islice(files, FILE_COUNT_THRESHOLD))
        if len(head) >= FILE_COUNT_THRESHOLD:
            if not confirm_large_scan(len(head)):
                print("Aborted.", file=sys.stderr)
                return 1
        files = itertools.chain(head, files)

    tree = build_tree(root_path, files, args.show_all and not args.flat)

    if args.json:
        if args.flat:
            payload = [
                {
                    "path": _json_text(f["path"]),
                    "size": f.get("size"),
                    "mtime": iso_mtime(f.get("mtime") or 0.0),
                }
                for f in flat_entries(tree, args.sort)
            ]  # type: Any
        else:
            payload = to_json(tree, args.sort)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    use_color = should_use_color(args.color)
    if use_color:
        _enable_windows_ansi()
    pal = Palette(use_color)

    if args.flat:
        now_ts = now.timestamp()
        for f in flat_entries(tree, args.sort):
            line = safe_text(_flat_display_path(args.path, f["path"]))
            if args.long:
                line += _details(f, pal, now_ts)
            print(line)
        return 0

    changed = count_updated(tree)
    if changed == 0 and not args.show_all:
        print("{}/".format(safe_text(tree["name"])))
        print("  (No changes detected {})".format(_describe_range(since_dt, until_dt)))
        return 0

    for line in render_tree(tree, style=args.tree_style, use_color=use_color,
                            show_details=args.long, sort=args.sort, now_ts=now.timestamp()):
        print(line)
    print()
    print("{}{} file{} changed {}{}".format(pal.gray, changed, "" if changed == 1 else "s",
                                            _describe_range(since_dt, until_dt), pal.reset))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args, parser)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # `wdt | head` などで出力先が閉じられた場合
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
