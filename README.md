# ezsign_cli — EZ Sign NFC書き換えCLI (ACR1251/1252系版)

[PROTOCOL.md](https://github.com/JUN-KOBAYASHI/ezsign-nfc-tools/blob/main/extras/PROTOCOL.md)
の仕様を、ACS ACR1251/1252系 (PC/SC標準リーダー) + pyscard で叩くPython CLI。

## なぜACR1251/1252系だとシンプルにできるか

PROTOCOL.md の §5.1 / §9.4 にある「ISO14443-4 I-Blockチェイニングを手動で組む」
「PCBトグル」「S(WTX)エコーバック」は、**PC/SC標準ドライバ (CCID) が
すでに内部でやってくれる**。RC-S300をWebUSBの生プロトコルで叩く実装
(`ezsign-rcs300-writer.html`) や PN5180を直叩きするESP32実装は、この
レイヤーを自前で書く必要があったが、ACR1251/1252系はOS標準のPC/SCスタックに
乗るのでpyscardの`connection.transmit(apdu)`を呼ぶだけでよい。

ツールがこちらで面倒を見ているのは:

- 画像の読み込み・リサイズ・4色(黒/白/黄/赤)or2色量子化・ディザリング
- 2.9inch特有の座標回転 (論理296×128 → 送信128×296、反時計回り90度。PROTOCOL.md §5.8 は時計回り90度だが、実機で純正スマホアプリと天地を合わせるため反時計回りにしている)
- ピクセル→バイトパッキング (§3.1、右から左へ4px or 8px/byte)
- 2,000バイト固定ブロック分割 (§5.4: 可変サイズにすると画像がズレる)
- LZO1X-1圧縮（`python-lzo`があれば使用。無ければ§9.6のリテラルのみ
  ストリームにフォールバックするが、この場合ほぼ無圧縮になるので
  1ブロックが250Bを超えて複数フラグメント送信が必要になり、実機の
  既知バグ(SW=6992, §5.1)を踏みやすい。**`python-lzo`の導入を強く推奨**）
- AUTH → (GET INFO) → IMAGE FRAGMENT×N → REFRESH(ノンブロッキング) →
  POLL STATUSポーリング、という送信手順 (§4)

## セットアップ (uv)

```bash
# Linuxの場合、pyscardのビルドに事前準備が要る
#   sudo apt install pcscd libpcsclite-dev
uv sync

# python-lzoも入れる場合(強く推奨。Cビルドが要るのでbuild-essential/python3-devも)
uv sync --extra lzo
```

## 使い方

```bash
# 接続中のPC/SCリーダー確認
uv run ezsign-cli list-readers

# 付属のテスト用画像(4color.png: 296x128 4色)で動作確認・表示テスト
uv run ezsign-cli write --image 4color.png --device 2.9 --colors 4
uv run ezsign-cli write --image 4color.png --device 4.2 --colors 4

# 4.2inch 4色パネルへ書き込み (最頻ケース)
uv run ezsign-cli write --image photo.jpg --device 4.2 --colors 4

# 左右反転を無効化して送信したい場合 (デフォルトは左右反転有効)
uv run ezsign-cli write --image photo.jpg --device 4.2 --colors 4 --no-flip-h

# 写真等で中間階調を滑らかに表現したい場合はディザリングを有効化 (デフォルトは無効)
uv run ezsign-cli write --image photo.jpg --device 4.2 --colors 4 --dither

# 詳細ログを見たい・APDUのやり取りを確認したい
uv run ezsign-cli write --image photo.jpg -v --get-info
```

## トラブルシュート

PROTOCOL.md §8のチェックリストに準拠。特にこのツール絡みで多いのは:

| 症状                             | 原因                                     | 対処                                                                                                  |
| -------------------------------- | ---------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| `BLOCK X SW=6992`                | 複数フラグメント送信の実機既知バグ(§5.1) | ベタ塗り構図やディザなし(デフォルト)で圧縮率UP→1フラグメントに収める。または`--no-multi-fragment`で早期検知 |
| 画像が鏡像                       | パネル個体差                             | `--no-flip-h` を付ける (デフォルトは反転有効)                                                         |
| リーダーが見つからない           | 名前不一致 / 常駐ソフト干渉              | `list-readers`で実際の名前を確認し`--reader`に渡す                                                    |
| ポーリングがタイムアウトし続ける | 接続不安定 (§5.5)                        | 4回連続失敗で自動的に諦めて終了する設計。実際の画面を目視確認して。多くの場合、送信自体は完了している |

## 制限・注意

- 複数フラグメント送信（§3.4のチェイニング）は実装済み。ただし実機の一部
  個体では複数フラグメント送信時に`SW=6992`のバグを踏むことが報告されて
  いる（§5.1）。踏んだ場合はエラーメッセージに沿ってディザなし(デフォルト)や
  ベタ塗り中心の構図（§5.7）にして1フラグメント(250B以下)へ収めるのが
  確実。`--no-multi-fragment`を付けると250B超えの時点で送信せずエラーに
  できるので、バグを踏む個体だと分かったら保険として使うとよい。
- ブロックインデックスは8bit運用 (§5.6)。4.2inchは15ブロックなので余裕。
- 認証(AUTH)はREFRESH実行中の再送を避けること (§5.5)。このツールは
  1回の`write`実行内でAUTHを1回しか送らない設計になっている。

## ライセンス

MIT License (c) 2026 T.Fujiba
