import os
import sys
import argparse
import datetime
import fnmatch
import json
from typing import List, Dict, Optional, Any, Iterator, Set

# --- 定数 ---
FILE_COUNT_THRESHOLD = 10000

# --- 関数定義 ---

def parse_args():
    """CLI引数をパースする"""
    parser = argparse.ArgumentParser(description="What did I touch? (wdt) - 最近変更されたファイルをツリー表示")
    parser.add_argument("path", nargs="?", default=".", help="対象ディレクトリ (デフォルト: .)")
    parser.add_argument("-s", "--since", default="24h", help="対象期間 (例: 2h, 1d, 30m, today) (デフォルト: 24h)")
    parser.add_argument("-t", "--tree-style", choices=["simple", "ascii"], default="simple", help="ツリー表示スタイル (デフォルト: simple)")
    parser.add_argument("-a", "--show-all", action="store_true", help="非変更ファイルも表示")
    parser.add_argument("-j", "--json", action="store_true", help="JSON形式で出力")
    parser.add_argument("-i", "--include-hidden", action="store_true", help="隠しファイルを含める")
    parser.add_argument("-y", "--yes", action="store_true", help="大量ファイル警告をスキップ")
    parser.add_argument("--no-color", action="store_true", help="色付き出力を無効化")
    parser.add_argument("-g", "--gitignore", action="store_true", help=".gitignore も読み込む")
    parser.add_argument("-l", "--long", action="store_true", help="ファイルサイズと更新時刻を表示")
    return parser.parse_args()

def parse_since(since_str: str) -> datetime.datetime:
    """--since 引数をパースして基準日時を返す"""
    now = datetime.datetime.now()
    if since_str.lower() == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    
    # 単位のパース
    try:
        if since_str.endswith("m"):
            minutes = int(since_str[:-1])
            return now - datetime.timedelta(minutes=minutes)
        elif since_str.endswith("h"):
            hours = int(since_str[:-1])
            return now - datetime.timedelta(hours=hours)
        elif since_str.endswith("d"):
            days = int(since_str[:-1])
            return now - datetime.timedelta(days=days)
        elif since_str.isdigit():
            # 単位なしの場合はデフォルトで時間
            hours = int(since_str)
            return now - datetime.timedelta(hours=hours)
        else:
            raise ValueError
    except ValueError:
        print(f"Error: 不正な --since 指定です (例: 2h, 1d, 30m, today): {since_str}", file=sys.stderr)
        sys.exit(1)

def load_ignore_patterns(root_path: str, use_gitignore: bool = False) -> List[str]:
    """ .wdtignore (および必要に応じて .gitignore) を読み込んで glob パターンのリストを返す """
    patterns = []
    
    files_to_read = [".wdtignore"]
    if use_gitignore:
        files_to_read.append(".gitignore")
        
    for filename in files_to_read:
        ignore_file = os.path.join(root_path, filename)
        if os.path.exists(ignore_file):
            try:
                with open(ignore_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#"):
                            patterns.append(line)
            except Exception as e:
                print(f"Warning: {filename} の読み込みに失敗しました: {e}", file=sys.stderr)
    return patterns

def is_ignored(path: str, root_path: str, patterns: List[str], include_hidden: bool) -> bool:
    """ファイル/ディレクトリが除外対象か判定する"""
    name = os.path.basename(path)
    
    # 隠しファイル（.wdtignore 自体は特別扱いせず、隠しファイルとして扱う）
    if not include_hidden and name.startswith("."):
        return True
    
    # 相対パスでのマッチング
    rel_path = os.path.relpath(path, root_path)
    if rel_path == ".":
        return False
        
    for pattern in patterns:
        # 空行やコメントは load_ignore_patterns で除外済み
        
        # パターンの末尾に / がある場合、ディレクトリのみにマッチさせる
        is_dir = os.path.isdir(path)
        if pattern.endswith("/"):
            if not is_dir:
                continue
            # 末尾のスラッシュを無視して比較
            p = pattern.rstrip("/")
            if fnmatch.fnmatch(rel_path, p) or fnmatch.fnmatch(name, p) or \
               fnmatch.fnmatch(rel_path.replace(os.sep, "/"), p):
                return True
        else:
            # glob パターンのマッチング (OS依存のセパレータを考慮)
            if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(name, pattern) or \
               fnmatch.fnmatch(rel_path.replace(os.sep, "/"), pattern):
                return True
            
    return False

def count_files_estimate(root_path: str, include_hidden: bool) -> int:
    """ファイル数を概算する（高速化のため簡易的に）"""
    count = 0
    try:
        for root, dirs, files in os.walk(root_path):
            if not include_hidden:
                dirs[:] = [d for d in dirs if not d.startswith('.')]
                files = [f for f in files if not f.startswith('.')]
            count += len(files)
            if count > FILE_COUNT_THRESHOLD:
                break
    except Exception:
        pass
    return count

def scan_files(root_path: str, since_dt: datetime.datetime, include_hidden: bool, ignore_patterns: List[str]):
    """ファイルを走査し、条件に合うファイルとその更新情報を取得する"""
    # ジェネレータとして実装
    since_ts = since_dt.timestamp()
    
    def _walk(path):
        try:
            with os.scandir(path) as it:
                for entry in it:
                    if is_ignored(entry.path, root_path, ignore_patterns, include_hidden):
                        continue
                        
                    if entry.is_dir():
                        yield from _walk(entry.path)
                    elif entry.is_file():
                        try:
                            mtime = entry.stat().st_mtime
                            size = entry.stat().st_size
                            is_updated = mtime >= since_ts
                            yield {
                                "path": entry.path,
                                "name": entry.name,
                                "mtime": mtime,
                                "size": size,
                                "is_updated": is_updated
                            }
                        except OSError:
                            pass
        except PermissionError:
            pass

    return _walk(root_path)

def build_tree(root_path: str, files_info: Iterator[Dict[str, Any]], show_all: bool) -> Dict[str, Any]:
    """ファイル情報をツリー構造に変換する"""
    root_name = os.path.basename(os.path.abspath(root_path)) or root_path
    tree = {"name": root_name, "children": {}, "is_updated": False, "is_dir": True}
    
    for info in files_info:
        # show_all が False の場合でも、更新されていないファイルも一度受け取る必要がある（scan_filesが全て出すため）
        # ただし、updated でないファイルは show_all が False なら無視する
        if not show_all and not info["is_updated"]:
            continue
            
        rel_path = os.path.relpath(info["path"], root_path)
        parts = rel_path.split(os.sep)
        
        current = tree
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                # ファイル
                current["children"][part] = {
                    "name": part,
                    "is_updated": info["is_updated"],
                    "is_dir": False,
                    "mtime": info.get("mtime"),
                    "size": info.get("size")
                }
            else:
                # ディレクトリ
                if part not in current["children"]:
                    current["children"][part] = {
                        "name": part,
                        "children": {},
                        "is_updated": False,
                        "is_dir": True
                    }
                current = current["children"][part]

    # 親ディレクトリの is_updated を再帰的に更新する（子供に一つでも更新があればTrue）
    def mark_updated(node):
        if not node["is_dir"]:
            return node["is_updated"]
        
        any_child_updated = False
        # 子供たちの updated 状態を確定させる
        for child in list(node["children"].values()):
            if mark_updated(child):
                any_child_updated = True
        
        if any_child_updated:
            node["is_updated"] = True
            
        # show_all が False の場合、更新がないディレクトリ自体を children から削除する
        if not show_all and node["is_dir"]:
            to_delete = [k for k, v in node["children"].items() if not v["is_updated"]]
            for k in to_delete:
                del node["children"][k]
                
        return node["is_updated"]

    mark_updated(tree)
    return tree

def format_size(size: int) -> str:
    """バイト数を読みやすい形式に変換する"""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size < 1024:
            return f"{size}{unit}"
        size //= 1024
    return f"{size}TB"

def print_tree(node: Dict[str, Any], indent: str = "", style: str = "simple", depth: int = 0, is_last: bool = True, use_color: bool = True, show_details: bool = False):
    """ツリーを表示する"""
    # ANSI color codes
    COLOR_GREEN = "\033[92m" if use_color else ""
    COLOR_CYAN = "\033[96m" if use_color else ""
    COLOR_GRAY = "\033[90m" if use_color else ""
    COLOR_RESET = "\033[0m" if use_color else ""

    if depth == 0:
        root_name = node['name']
        print(f"{COLOR_CYAN}{root_name}/{COLOR_RESET}")
    
    # children をソートして表示
    children_items = sorted(node.get("children", {}).items())
    
    for i, (name, child) in enumerate(children_items):
        last_child = (i == len(children_items) - 1)
        
        # 色の設定
        color = ""
        suffix = ""
        details = ""
        
        if child["is_updated"]:
            if not child["is_dir"]:
                color = COLOR_GREEN
                suffix = " *"
        
        if show_details and not child["is_dir"]:
            mtime_str = datetime.datetime.fromtimestamp(child["mtime"]).strftime("%Y-%m-%d %H:%M")
            size_str = format_size(child["size"])
            details = f" {COLOR_GRAY}({size_str}, {mtime_str}){COLOR_RESET}"

        dir_suffix = "/" if child["is_dir"] else ""
        
        display_name = f"{color}{name}{dir_suffix}{suffix}{COLOR_RESET}{details}"

        if style == "simple":
            new_indent = indent + "  "
            print(f"{new_indent}{display_name}")
            if child["is_dir"]:
                print_tree(child, new_indent, style, depth + 1, last_child, use_color, show_details)
        else: # ascii
            marker = "└── " if last_child else "├── "
            print(f"{indent}{marker}{display_name}")
            
            new_indent = indent + ("    " if last_child else "│   ")
            if child["is_dir"]:
                print_tree(child, new_indent, style, depth + 1, last_child, use_color, show_details)

def to_json(node: Dict[str, Any]) -> Dict[str, Any]:
    """ツリーを JSON 用の構造に変換する"""
    result = {
        "name": node["name"],
        "updated": node["is_updated"]
    }
    if node["is_dir"]:
        result["children"] = [
            to_json(child) for name, child in sorted(node["children"].items())
        ]
    return result

def main():
    args = parse_args()
    root_path = os.path.abspath(args.path)
    
    if not os.path.isdir(root_path):
        print(f"Error: {root_path} はディレクトリではありません。", file=sys.stderr)
        sys.exit(1)
        
    # 安全対策
    if not args.yes:
        count = count_files_estimate(root_path, args.include_hidden)
        if count >= FILE_COUNT_THRESHOLD:
            print(f"Warning: This directory contains many files (estimated {count}+).")
            response = input("Continue? [y/N] ").strip().lower()
            if response != 'y':
                print("Aborted.")
                sys.exit(0)
                
    since_dt = parse_since(args.since)
    ignore_patterns = load_ignore_patterns(root_path, args.gitignore)
    
    files_iter = scan_files(root_path, since_dt, args.include_hidden, ignore_patterns)
    tree = build_tree(root_path, files_iter, args.show_all)
    
    if args.json:
        print(json.dumps(to_json(tree), indent=2, ensure_ascii=False))
    else:
        # Windows の場合は色付き出力を有効にするために colorama 等が必要な場合があるが、
        # 最近の Windows 10/11 なら ANSI エスケープシーケンスが標準で通ることが多い。
        # 必要ならここで os.system("") で有効化するハックがある。
        if os.name == 'nt' and not args.no_color:
            os.system("")

        # tree['name'] をルートディレクトリ名として表示
        if not tree["is_updated"] and not args.show_all:
            print(f"{tree['name']}/")
            print("  (No changes detected)")
        else:
            print_tree(tree, style=args.tree_style, use_color=not args.no_color, show_details=args.long)

if __name__ == "__main__":
    main()
