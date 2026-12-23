"""docs/images/demo-*.svg を再生成するスクリプト。

サンプルプロジェクトを一時ディレクトリに作成し、実際に wdt を実行した色付き出力を
ターミナル風の SVG 画像に変換する。

    python scripts/make_demo_images.py
"""
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "docs", "images")
WORK = tempfile.mkdtemp(prefix="wdt-demo-")
DEMO = os.path.join(WORK, "my-webapp")

NOW = time.time()
FILES = {
    # path: (minutes ago, size bytes)
    "README.md": (3 * 24 * 60, 2400),
    "package.json": (95, 1300),
    "src/App.tsx": (12, 4200),
    "src/components/Header.tsx": (7, 2100),
    "src/components/Footer.tsx": (5 * 24 * 60, 900),
    "src/components/LoginForm.tsx": (38, 5600),
    "src/api/client.ts": (52, 3100),
    "src/api/auth.ts": (4 * 24 * 60, 1800),
    "src/styles/theme.css": (140, 7300),
    "tests/LoginForm.test.tsx": (33, 2900),
    "docs/setup.md": (9 * 24 * 60, 1200),
    "node_modules/react/index.js": (20, 500),
    "dist/bundle.js": (6, 250000),
    ".gitignore": (30 * 24 * 60, 40),
}


def build_project():
    for rel, (mins, size) in FILES.items():
        path = os.path.join(DEMO, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        ts = NOW - mins * 60
        os.utime(path, (ts, ts))
    with open(os.path.join(DEMO, ".gitignore"), "w") as f:
        f.write("node_modules/\ndist/\n")
    ts = NOW - 30 * 86400
    os.utime(os.path.join(DEMO, ".gitignore"), (ts, ts))


def run(args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    res = subprocess.run([sys.executable, os.path.join(REPO, "wdt.py")] + args,
                         cwd=DEMO, capture_output=True, env=env)
    return res.stdout.decode("utf-8").rstrip("\n").replace("\r", "")


COLORS = {"92": "#3fb950", "96": "#58a6ff", "90": "#8b949e", "0": None}
FG = "#c9d1d9"
ANSI = re.compile(r"\x1b\[(\d+)m")
CHAR_W = 8.2
LINE_H = 20
FONT = 14


BOX = "│├└─"
TOKEN = re.compile(r"[│├└─]+|[^ │├└─]+(?: [^ │├└─]+)*")


def line_to_tspans(line, pad_x):
    """Place every non-space run at its exact column so spacing never depends on font metrics."""
    parts, color, pos = [], None, 0
    for m in ANSI.finditer(line):
        if m.start() > pos:
            parts.append((line[pos:m.start()], color))
        color = COLORS.get(m.group(1))
        pos = m.end()
    if pos < len(line):
        parts.append((line[pos:], color))
    out, col = [], 0
    for text, c in parts:
        for tok in TOKEN.finditer(text):
            fill = "#484f58" if tok.group()[0] in BOX else (c or FG)
            out.append('<tspan x="{:.1f}" textLength="{:.1f}" lengthAdjust="spacingAndGlyphs" fill="{}">{}</tspan>'.format(
                pad_x + (col + tok.start()) * CHAR_W, len(tok.group()) * CHAR_W, fill, html.escape(tok.group())))
        col += len(text)
    return "".join(out)


def to_svg(command, output, title, cols=None):
    lines = output.split("\n")
    plain = [ANSI.sub("", ln) for ln in lines]
    width_chars = max([len(command) + 2] + [len(ln) for ln in plain] + [cols or 0])
    pad_x, top = 22, 52
    width = int(pad_x * 2 + width_chars * CHAR_W) + 4
    height = top + (len(lines) + 2) * LINE_H + 12
    rows = ['<text x="{}" y="{}"><tspan fill="#58a6ff" font-weight="bold">$</tspan> '
            '<tspan fill="#3fb950">{}</tspan></text>'.format(pad_x, top, html.escape(command))]
    for i, line in enumerate(lines):
        rows.append('<text y="{}">{}</text>'.format(top + (i + 1) * LINE_H, line_to_tspans(line, pad_x)))
    return """<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{title}">
<title>{title}</title>
<rect width="{w}" height="{h}" rx="10" fill="#161b22" stroke="#30363d"/>
<circle cx="20" cy="18" r="6" fill="#ff5f56"/><circle cx="40" cy="18" r="6" fill="#ffbd2e"/><circle cx="60" cy="18" r="6" fill="#27c93f"/>
<g font-family="SFMono-Regular, Consolas, 'Liberation Mono', Menlo, monospace" font-size="{fs}" xml:space="preserve" style="white-space:pre">
{rows}
</g>
</svg>
""".format(w=width, h=height, title=html.escape(title), fs=FONT, rows="\n".join(rows))


DEMOS = [
    ("demo-tree.svg", "wdt -g -t ascii -l -s 3h", ["-g", "-t", "ascii", "-l", "-s", "3h", "--color", "always"],
     "wdt の ASCII ツリー表示 (-l で詳細付き)"),
    ("demo-simple.svg", "wdt -g -s 3h", ["-g", "-s", "3h", "--color", "always"], "wdt のデフォルト表示"),
    ("demo-flat.svg", "wdt -g -f --sort mtime -s 1h", ["-g", "-f", "--sort", "mtime", "-s", "1h", "--color", "always"],
     "wdt --flat による変更ファイル一覧"),
    ("demo-json.svg", "wdt -g -f -j -s 15m", ["-g", "-f", "-j", "-s", "15m"], "wdt の JSON 出力"),
    ("demo-all.svg", "wdt -g -a -s 1h", ["-g", "-a", "-s", "1h", "--color", "always"],
     "wdt -a による全ファイル表示"),
]

if __name__ == "__main__":
    build_project()
    os.makedirs(OUT, exist_ok=True)
    for name, shown, args, title in DEMOS:
        out = run(args)
        if "-f" in args and "-j" not in args:
            out = out.replace("\\", "/")  # show POSIX separators as on Linux/macOS
        print("=== " + shown)
        print(ANSI.sub("", out))
        with open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(to_svg(shown, out, title))
    shutil.rmtree(WORK, ignore_errors=True)
