---
activation:
  type: glob
  pattern: "**/*.py"
---

# Python ルール

uvプロジェクト。`requires-python = ">=3.10"`。実装は `ezsign_cli.py` 1ファイル。

## Lint / Format

ruffはdev依存なので `uv run` 経由で叩く（素の `ruff` はPATHに無い）。

```bash
uv run ruff check .     # 違反ゼロが前提
uv run ruff format .
```

ルールは `pyproject.toml` の `[tool.ruff.lint]` で **明示的に固定済み**。
ノーコンフィグだとruffの更新で有効ルールが勝手に増えるため。
増やすときは `select` に自分で足す。

`ignore` にしてある理由:

- `E501` : 行長はフォーマッタに任せる。日本語のメッセージ文字列は分割できない
- `RUF001/002/003` : 日本語文中の全角括弧を誤検出するだけ

## このリポジトリでの書き方

- コメント・docstringは日本語。「何を」より「なぜ」を残す
- 仕様由来の定数・手順には `§5.4` のようにPROTOCOL.mdの章番号を添える
- `except Exception` を使うのはNFC通信まわりだけ。使うなら `# noqa: BLE001` と
  「なぜ型で絞らないか」のコメントを必ずセットにする。それ以外の場所では型で絞る
- 抑制コメントが不要になったら `RUF100` が検出する。放置しない

## テスト

`tests/` に pytest（dev 依存）。`uv run pytest` で流す。
対象は画像処理と LZO エンコードまでで、NFC 送信は実機でしか確かめられない。
