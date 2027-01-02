# ezsign-cli

> `CLAUDE.md` はこのファイルへのsymlink。**編集するときは必ず `AGENTS.md` 側を触る。**
> `CLAUDE.md` に書き込むとsymlink越しにこのファイルを上書きしてしまう。

NFC電子ペーパー「EZ Sign」の表示画像を書き換えるCLI。
ACS ACR1251/1252系のPC/SCリーダー + pyscard で、[PROTOCOL.md](https://github.com/JUN-KOBAYASHI/ezsign-nfc-tools/blob/main/extras/PROTOCOL.md)
の手順(AUTH → IMAGE FRAGMENT×N → REFRESH → POLL STATUS)を叩く。
実装は `ezsign_cli.py` 1ファイル。

## 共通規約

人格・哲学・コーディング規約はグローバル指示（~/.claude/CLAUDE.md）に従う。
このファイルにはプロジェクト固有の情報だけを書く。

## 先に読むもの

- `README.md` : 仕様・使い方・トラブルシュートの正。**ツールの挙動を説明する前にここを見る**
- `.agents/rules/python.md` : Pythonファイルを触るときのルール（glob起動）

## 構成・実行

uvプロジェクト。`requires-python = ">=3.11"`（手元の .venv は Python 3.13）。

```bash
uv sync                 # 依存セットアップ
uv sync --extra lzo     # python-lzo も入れる（実機で踏むバグを避けられるので推奨）
uv run ezsign-cli ...   # 実行。サブコマンドは README.md 参照
```

Lint/Format（ruffはdev依存。`ruff` 単体ではPATHに無いので `uv run` 必須）:

```bash
uv run ruff check .
uv run ruff format .
```

## テスト

`tests/` に pytest のテストがある（画像の読み込み・量子化・回転・パッキング・LZO エンコード）。
NFC 送信は実機が要るので対象外。

```bash
uv run pytest            # python-lzo なしだと LZO のテストは skip
uv run --extra lzo pytest
```

PR と main への push で `.github/workflows/test.yml` が ruff と pytest を流す。

## このプロジェクト固有の注意

- **動作確認には実機が要る。** NFCリーダーと電子ペーパーが手元に無いと `write` は
  検証できない。コードを変えて「動作確認した」と言えるのは `--help` やimport、
  画像処理部分の単体確認までで、送信経路は人間の目視待ち。ここを曖昧にしない。
- **コード内の `§5.1` などはPROTOCOL.mdの章番号。** 消さない。仕様の根拠ポインタ。
- **2.9inchの座標回転は意図的に反時計回り90度にしている。** PROTOCOL.md §5.8 は
  時計回り90度だが、実機では純正スマホアプリと天地が180度逆になるため反時計回りに
  変更済み（4.2inchは回転なし・デフォルト左右反転で正立を確認済み）。§5.8に合わせて
  時計回りへ戻さないこと。2.9inchも反時計回り+デフォルト左右反転で正立、
  `--no-flip-h` だと鏡像になることを実機で確認済み（2026-12-19）。
- **NFC通信の例外は意図的に全捕捉している。** `except Exception` は4箇所。
  `poll` / `_try_reconnect`×2 の3箇所は `# noqa: BLE001` 付き、`main` の最終捕捉は
  `-v` 時に再送出するため ruff が BLE001 を出さず noqa 不要（付けると RUF100）。
  いずれもpyscardの例外型が環境依存で確定できないため型で絞らない判断。
  リトライ機構の堅牢性のほうが優先。詳細はコード内コメント参照。
- `.claude/settings.json` のStopフックで ruff が走る。違反は停止を止めない
  （exit 1 = 非ブロッキング）が、ログに出るので放置しない。
