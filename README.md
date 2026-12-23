# wdt - What did I touch?

[![test](https://github.com/monou-jp/whatdiditouch/actions/workflows/test.yml/badge.svg)](https://github.com/monou-jp/whatdiditouch/actions/workflows/test.yml)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)
[![License: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-green)](LICENSE)

`wdt` は、指定した期間内に変更されたファイルをツリー形式で表示するCLIツールです。
「さっき編集したファイル、どれだったっけ？」「このプロジェクト、最近どこが動いてる？」といった疑問を素早く解決します。

![wdt の実行例](docs/images/demo-tree.svg)

📖 **ドキュメント: https://monou-jp.github.io/whatdiditouch/**

## 特徴

- 🕒 **時間指定**: `2h`・`1h30m`・`today`・`yesterday`・`2026-12-01` など自由な期間を指定。`--until` で終了時刻も指定可能。
- 🌳 **ツリー表示**: 変更があったファイルとそのディレクトリ構造を一目で把握。
- 🎨 **色付き出力**: 変更されたファイルをハイライト表示。パイプ時は自動で無効化し、`NO_COLOR` にも対応。
- 🚫 **除外設定**: `.wdtignore` / `.gitignore` (`.gitignore` 互換の文法、サブディレクトリにも対応) や `-e` で不要なファイルをスキップ。
- 📄 **詳細表示**: `-l` オプションでファイルサイズ・更新時刻・経過時間を表示。
- 🔗 **スクリプト連携**: `--flat` で 1 行 1 パス、`--json` で JSON 出力。
- 🛡️ **安全設計**: 大量ファイルでの誤実行を警告。ファイル名の制御文字による端末操作やシンボリックリンクのループも防止。
- 📦 **依存なし**: 標準ライブラリのみ。単一ファイルでも動作します。

## インストール

Python 3.8 以上が必要です。

```bash
# pipx (推奨)
pipx install git+https://github.com/monou-jp/whatdiditouch.git

# pip
pip install git+https://github.com/monou-jp/whatdiditouch.git
```

`wdt.py` は単一ファイルで完結しているので、パスの通った場所に配置するかエイリアスを設定して使うこともできます。

```bash
alias wdt='python /path/to/wdt.py'
```

## 使い方

```bash
wdt [ディレクトリ] [オプション]
```

```bash
wdt                          # 過去 24 時間の変更
wdt -s today                 # 今日 0:00 以降の変更
wdt -s 1h30m -t ascii        # 90 分以内の変更を罫線ツリーで
wdt -s yesterday -u today    # 昨日 1 日分の変更
wdt ~/project -g -l          # .gitignore を考慮し、サイズ・時刻つきで表示
wdt -s 1h -f --sort mtime    # 変更ファイルのパスを新しい順に 1 行ずつ
wdt -s today -f -j           # 変更ファイルを JSON 配列で
```

### オプション

| オプション | 説明 |
| --- | --- |
| `-s, --since` | この時刻以降の変更を対象にする。デフォルトは `24h`。 |
| `-u, --until` | この時刻より前の変更を対象にする。デフォルトは上限なし。 |
| `-t, --tree-style` | ツリーの見た目 (`simple`, `ascii`)。 |
| `-a, --show-all` | 変更されていないファイルもツリーに含めて表示。 |
| `-f, --flat` | 変更ファイルのパスを 1 行ずつ出力 (パイプ向け)。 |
| `-j, --json` | JSON 形式で出力。 |
| `-l, --long` | ファイルサイズ・更新時刻・経過時間を表示。 |
| `--sort` | 並び順 (`name`: 名前順, `mtime`: 新しい順)。 |
| `-i, --include-hidden` | 隠しファイル (`.` で始まるファイル) を含める。 |
| `-g, --gitignore` | `.gitignore` も除外設定として読み込む。 |
| `-e, --exclude` | 除外パターンを追加 (`.gitignore` 形式, 複数指定可)。 |
| `--no-default-ignores` | 既定の除外 (`.git/`, `.hg/`, `.svn/`) を無効化。 |
| `-L, --follow-symlinks` | シンボリックリンクのディレクトリもたどる (ループは自動検出)。 |
| `-y, --yes` | ファイル数が多い場合の確認プロンプトをスキップ。 |
| `--color` | 色付き出力 (`auto`, `always`, `never`)。 |
| `--no-color` | 色付き出力を無効化 (`--color never` と同じ)。 |
| `-V, --version` | バージョンを表示。 |

### 時刻の指定方法

`--since` と `--until` は同じ形式で指定でき、`since ≦ 更新時刻 < until` のファイルが対象になります。

| 形式 | 例 |
| --- | --- |
| 相対時間 (秒・分・時・日・週) | `30s`, `30m`, `2h`, `1d`, `2w` |
| 単位の組み合わせ | `1h30m`, `1d12h` |
| 数値のみ (時間として扱う) | `3` |
| キーワード | `today` (今日 0:00), `yesterday` (昨日 0:00), `now` |
| 日時 (ISO 8601) | `2026-12-01`, `"2026-12-01 09:30"`, `2026-12-01T09:30:00+09:00` |

### .wdtignore

ディレクトリに `.wdtignore` を置くことで、特定のファイルやディレクトリをスキャンから除外できます。形式は `.gitignore` と同じです (`#` で始まる行はコメント。行の途中からのコメントは書けません)。

```text
# 末尾 / はディレクトリのみにマッチ
node_modules/
# どの階層の .log にもマッチ
*.log
# 先頭 / はこのファイルのある場所からの相対パス
/build
# ** は任意の階層
docs/**/*.png
# ! で除外を取り消す
!important.log
```

除外ルールは次の順に評価され、最後にマッチしたルールが適用されます。

1. 既定の除外 (`.git/`, `.hg/`, `.svn/`)
2. 各ディレクトリの `.gitignore` (`-g` 指定時のみ)
3. 各ディレクトリの `.wdtignore`
4. コマンドラインの `-e / --exclude`

> [!NOTE]
> v0.2.0 から `*` はディレクトリ区切りをまたがなくなりました (`.gitignore` と同じ挙動)。詳しくは [CHANGELOG](CHANGELOG.md) を参照してください。

## 開発

```bash
python -m unittest discover -s tests -v   # テストの実行
python scripts/make_demo_images.py        # docs/images の実行例画像を再生成
```

変更履歴は [CHANGELOG.md](CHANGELOG.md) にまとめています。

## ライセンス

[BSD 3-Clause License](LICENSE)
