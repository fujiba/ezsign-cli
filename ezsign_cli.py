#!/usr/bin/env python3
"""
ezsign_cli.py — EZ Sign (NFC e-Paper) 書き換えCLIツール (ACR1251/1252系 / PC-SC 用)

対象仕様: https://github.com/JUN-KOBAYASHI/ezsign-nfc-tools/blob/main/extras/PROTOCOL.md

ACR1251/1252系は標準的な PC/SC (CCID) リーダーなので、RC-S300/WebUSB 実装と違って
ISO14443-4 の I-Block チェイニングはリーダーのドライバ側が面倒を見てくれる。
そのため、このツールは PROTOCOL.md の APDU (§2) をそのまま pyscard 経由で
送るだけでよい。画像パッキング (§3) と送信手順 (§4) はこちらで実装する。

依存:
    pip install pyscard pillow
    pip install python-lzo   # 任意。無ければリテラルのみのLZOストリーム(§9.6)にフォールバック

使い方:
    python ezsign_cli.py list-readers
    python ezsign_cli.py write --image photo.jpg --device 4.2 --colors 4 --reader ACR125
    python ezsign_cli.py write --image photo.jpg --device 2.9 --colors 4
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass

from PIL import Image, ImageOps

try:
    from smartcard.System import readers as pcsc_readers
    from smartcard.util import toHexString

    HAVE_PYSCARD = True
except ImportError:
    HAVE_PYSCARD = False

try:
    import lzo as _pylzo

    HAVE_PYLZO = True
except ImportError:
    HAVE_PYLZO = False


# ---------------------------------------------------------------------------
# デバイス定義 (§1, §5.8)
# ---------------------------------------------------------------------------


@dataclass
class DeviceProfile:
    name: str
    transmit_width: int  # カードへ実際に送る画像の幅(px) = パッキング時の1行
    transmit_height: int  # 同 高さ
    logical_width: int  # 人が見る向きでの幅(px)
    logical_height: int  # 同 高さ
    needs_ccw_rotate: bool  # 論理画像を反時計回り90度回転してから送信するか (2.9inch)


DEVICES = {
    "2.9": DeviceProfile(
        name="2.9-inch",
        transmit_width=128,
        transmit_height=296,
        logical_width=296,
        logical_height=128,
        needs_ccw_rotate=True,
    ),
    "4.2": DeviceProfile(
        name="4.2-inch",
        transmit_width=400,
        transmit_height=300,
        logical_width=400,
        logical_height=300,
        needs_ccw_rotate=False,
    ),
}

PALETTE_4COLOR = [
    (20, 20, 20),
    (245, 245, 240),
    (225, 190, 40),
    (190, 30, 35),
]  # 黒/白/黄/赤
PALETTE_2COLOR = [(0, 0, 0), (255, 255, 255)]  # 黒/白

BLOCK_SIZE = 2000
FRAGMENT_MAX = 250  # §5.2: 仕様上の上限(圧縮後フラグメント本体の最大バイト数)。
# これを超える圧縮ブロックは複数フラグメントに分割して送る(§3.4)。


# ---------------------------------------------------------------------------
# 画像 → ピクセルインデックス配列
# ---------------------------------------------------------------------------


def load_and_index_image(
    path: str, dev: DeviceProfile, num_colors: int, fit: str, dither: bool, flip_h: bool
):
    """画像を読み込み、論理画面サイズに合わせてパレット量子化し、
    送信向き(transmit orientation)の2次元インデックス配列にして返す。
    戻り値: list[list[int]]  (行=transmit_height, 列=transmit_width)
    """
    img = Image.open(path).convert("RGB")

    lw, lh = dev.logical_width, dev.logical_height
    if fit == "cover":
        img = ImageOps.fit(img, (lw, lh), Image.LANCZOS)
    elif fit == "contain":
        canvas = Image.new("RGB", (lw, lh), (255, 255, 255))
        # thumbnail()は縮小しかしないので、パネルより小さい画像が小さいまま残る。
        # contain()は拡大・縮小どちらも縦横比を保って枠に収める。
        img = ImageOps.contain(img, (lw, lh), Image.LANCZOS)
        ox = (lw - img.width) // 2
        oy = (lh - img.height) // 2
        canvas.paste(img, (ox, oy))
        img = canvas
    else:  # stretch
        img = img.resize((lw, lh), Image.LANCZOS)

    colors = PALETTE_4COLOR if num_colors == 4 else PALETTE_2COLOR
    pal_img = Image.new("P", (1, 1))
    flat = []
    for c in colors:
        flat.extend(c)
    flat.extend((0, 0, 0) * (256 - len(colors)))
    pal_img.putpalette(flat)

    quantized = img.quantize(
        palette=pal_img,
        dither=Image.FLOYDSTEINBERG if dither else Image.NONE,
    )
    # len = lw*lh, row-major, top-left origin
    idx = list(quantized.get_flattened_data())
    logical = [idx[y * lw : (y + 1) * lw] for y in range(lh)]

    if flip_h:
        logical = [list(reversed(row)) for row in logical]

    if not dev.needs_ccw_rotate:
        return logical  # 論理==送信 (4.2inch)

    # 2.9inch: 論理(lw=296,lh=128) → 送信(tw=128,th=296), 反時計回り90度回転
    # PROTOCOL.md §5.8 の時計回り90度だと実機で純正アプリと天地が180度逆になるため、
    # 反時計回り90度 (tx = y ; ty = lw-1-x) にしている。
    tw, th = dev.transmit_width, dev.transmit_height
    transmit = [[0] * tw for _ in range(th)]
    for y in range(lh):
        for x in range(lw):
            tx = y
            ty = lw - 1 - x
            transmit[ty][tx] = logical[y][x]
    return transmit


def pack_pixels(pixel_rows, num_colors: int) -> bytes:
    """§3.1: 横方向に右から左にパック。行内バイト順は左→右。"""
    bpp = 2 if num_colors == 4 else 1
    group_size = 8 // bpp  # 2bpp->4px/byte, 1bpp->8px/byte
    mask = (1 << bpp) - 1
    out = bytearray()
    for row in pixel_rows:
        width = len(row)
        for i in range(0, width, group_size):
            group = row[i : i + group_size]
            byte = 0
            for j, val in enumerate(group):
                p_index = (
                    group_size - 1 - j
                )  # j=0(群の左端) -> p(group_size-1) = 群内で最左
                byte |= (val & mask) << (p_index * bpp)
            out.append(byte)
    return bytes(out)


# ---------------------------------------------------------------------------
# LZO1X-1 圧縮 (§3.3, フォールバックは §9.6 のリテラルのみストリーム)
# ---------------------------------------------------------------------------


def lzo_compress_block(data: bytes) -> bytes:
    if HAVE_PYLZO:
        # header=False で生のLZO1Xストリームを得る (先頭に長さプレフィックスを付けない)
        return _pylzo.compress(data, 1, False)
    return _lzo_literal_only_encode(data)


def _lzo_literal_only_encode(data: bytes) -> bytes:
    """圧縮率はゼロだが EZ Sign 側が受理するリテラルのみの LZO1X ストリーム (§9.6)。"""
    n = len(data)
    out = bytearray()
    if n <= 238:
        out.append(n + 17)
    else:
        out.append(0x00)
        rem = n - 18
        full, left = divmod(rem, 255)
        out.extend([0xFF] * full)
        out.append(left)
    out.extend(data)
    out.extend([0x11, 0x00, 0x00])  # end marker
    return bytes(out)


def split_blocks(data: bytes, block_size: int = BLOCK_SIZE):
    return [data[i : i + block_size] for i in range(0, len(data), block_size)]


# ---------------------------------------------------------------------------
# PC/SC 通信 (§2, §4)
# ---------------------------------------------------------------------------


class EzSignError(Exception):
    pass


class EzSignWriter:
    def __init__(self, reader_substr: str = "", verbose: bool = False):
        if not HAVE_PYSCARD:
            raise EzSignError(
                "pyscard が見つからないよ。`pip install pyscard` してから "
                "もう一回試してみてね（Linuxならpcscd/libpcsclite-devも必要）。"
            )
        self.verbose = verbose
        self.connection = None
        self.reader_substr = reader_substr

    def connect(self):
        all_readers = pcsc_readers()
        if not all_readers:
            raise EzSignError(
                "PC/SCリーダーが1つも見つからなかった。ACR1251/1252系の接続とドライバ確認して。"
            )
        target = None
        for r in all_readers:
            if self.reader_substr.lower() in str(r).lower():
                target = r
                break
        if target is None:
            names = "\n  ".join(str(r) for r in all_readers)
            raise EzSignError(
                f"'{self.reader_substr}' に一致するリーダーが見つからない。検出済み:\n  {names}"
            )
        self.connection = target.createConnection()
        self.connection.connect()
        if self.verbose:
            print(f"[reader] connected: {target}")

    def _apdu(self, data: list[int], label: str = "") -> tuple[list[int], int, int]:
        if self.verbose:
            print(f"[>>] {label} {toHexString(data)}")
        resp, sw1, sw2 = self.connection.transmit(data)
        if self.verbose:
            print(f"[<<] {label} resp={toHexString(resp)} SW={sw1:02X}{sw2:02X}")
        return resp, sw1, sw2

    def _require_ok(self, sw1: int, sw2: int, label: str):
        if (sw1, sw2) != (0x90, 0x00):
            raise EzSignError(f"{label} 失敗: SW={sw1:02X}{sw2:02X}")

    def auth(self):
        data = [0x00, 0x20, 0x00, 0x01, 0x04, 0x20, 0x09, 0x12, 0x10]
        _, sw1, sw2 = self._apdu(data, "AUTH")
        self._require_ok(sw1, sw2, "AUTH")

    def get_info(self) -> dict:
        data = [0x00, 0xD1, 0x00, 0x00, 0x00]
        resp, sw1, sw2 = self._apdu(data, "GET INFO")
        self._require_ok(sw1, sw2, "GET INFO")
        tlv = {}
        i = 0
        while i + 1 < len(resp):
            tag, length = resp[i], resp[i + 1]
            if i + 2 + length > len(resp):
                # 宣言長が残りバイトを超える=壊れたTLV。切り詰めた値を正常値として見せない。
                print(
                    f"[warn] GET INFO: tag=0x{tag:02X} の長さ({length})がレスポンス残り"
                    f"({len(resp) - i - 2}B)を超えている。以降のTLVは解析しない。",
                    file=sys.stderr,
                )
                break
            val = resp[i + 2 : i + 2 + length]
            tlv[tag] = bytes(val)
            i += 2 + length
        return tlv

    def send_image_fragment(
        self, block_num: int, fragment_num: int, fragment: bytes, is_last_fragment: bool
    ):
        payload_body = [block_num & 0xFF, fragment_num & 0xFF, *fragment]
        lc = len(payload_body)
        if lc > 255:
            raise EzSignError(
                f"block {block_num} frag {fragment_num}: Lc(1byte)に収まらない({lc}B)。"
                f"FRAGMENT_MAXの設定がおかしい可能性、コード側のバグかも。"
            )
        p2 = 0x01 if is_last_fragment else 0x00
        data = [0xF0, 0xD3, 0x00, p2, lc, *payload_body]
        _, sw1, sw2 = self._apdu(data, f"IMG blk={block_num} frag={fragment_num}")
        self._require_ok(
            sw1, sw2, f"IMAGE FRAGMENT block={block_num} frag={fragment_num}"
        )

    def refresh(self, blocking: bool = False):
        p2 = 0x00 if blocking else 0x80
        data = [0xF0, 0xD4, 0x85, p2, 0x00]
        _, sw1, sw2 = self._apdu(data, "REFRESH")
        self._require_ok(sw1, sw2, "REFRESH")

    def poll_status(self) -> int:
        data = [0xF0, 0xDE, 0x00, 0x00, 0x01]
        resp, sw1, sw2 = self._apdu(data, "POLL")
        self._require_ok(sw1, sw2, "POLL STATUS")
        return resp[0] if resp else 0x01

    def write_image(
        self,
        packed: bytes,
        blocking_refresh: bool = False,
        poll_interval: float = 1.0,
        poll_timeout: float = 90.0,
        allow_multi_fragment: bool = True,
    ):
        self.auth()
        blocks = split_blocks(packed)
        print(f"[send] {len(blocks)} ブロック送信開始 (計 {len(packed)} bytes)")
        for i, block in enumerate(blocks):
            compressed = lzo_compress_block(block)
            chunks = [
                compressed[j : j + FRAGMENT_MAX]
                for j in range(0, len(compressed), FRAGMENT_MAX)
            ] or [b""]
            if len(chunks) > 1:
                if not allow_multi_fragment:
                    raise EzSignError(
                        f"block {i}: 圧縮後 {len(compressed)}B で {len(chunks)}フラグメント必要だけど "
                        f"--no-multi-fragment 指定中だから止めた。§5.7参照でベタ塗り寄りの画像にするか、"
                        f"指定を外して試して。"
                    )
                print(
                    f"  [info] block {i}: 圧縮後 {len(compressed)}B → {len(chunks)}フラグメントに分割送信"
                    f"（実機の個体によっては§5.1のバグでSW=6992が出ることがある。出たら§5.7参照）"
                )
            try:
                for fi, chunk in enumerate(chunks):
                    is_last = fi == len(chunks) - 1
                    self.send_image_fragment(i, fi, chunk, is_last_fragment=is_last)
            except EzSignError as e:
                if "6992" in str(e) and len(chunks) > 1:
                    raise EzSignError(
                        f"{e}\n→ block {i} で複数フラグメント送信の既知バグ(§5.1)を踏んだっぽい。"
                        f"ディザ弱める/ベタ塗り増やす等で圧縮率を上げて1フラグメント(250B以下)に"
                        f"収めるのが確実（§5.7参照）。"
                    ) from e
                raise
        print("[send] 全ブロック送信完了。REFRESH送信中…")

        if blocking_refresh:
            self.refresh(blocking=True)
            print("[done] 画面更新完了 (ブロッキング応答受信)")
            return

        self.refresh(blocking=False)
        start = time.time()
        consecutive_failures = 0
        max_consecutive_failures = (
            4  # これを超えたら「確認手段が詰んだ」と判断して見切りをつける
        )
        poll_count = 0
        while time.time() - start < poll_timeout:
            time.sleep(poll_interval)
            try:
                status = self.poll_status()
            # pyscardが投げる例外の種別はリーダ/ドライバ依存で確定できない。
            # 種別で分岐せず全部リトライ判定に回すのが実機では一番堅い(§5.5)。
            except Exception as e:  # noqa: BLE001
                consecutive_failures += 1
                err_str = str(e)
                # 実機の仕様上、リフレッシュ完了時にカード側マイコンが自動スリープ/リセットして
                # NFC切断または認証セッション失効(SW=6985)になる個体がある。
                # 一定回数以上ポーリングが通った後のSW=6985は正常完了と判定する。
                is_auth_lost = "6985" in err_str
                if (poll_count >= 2 or (time.time() - start) >= 3.0) and is_auth_lost:
                    print(
                        "[done] 画面更新完了 (描画完了に伴うカードのスリープ/セッション終了を検知)"
                    )
                    return

                if consecutive_failures >= max_consecutive_failures:
                    if poll_count >= 2 or (time.time() - start) >= 3.0:
                        # 6985以外の失敗(カードが離れた等)とも区別できないので、完了は断定しない。
                        print(
                            "[done?] 画面更新はおそらく完了 (ポーリングが連続失敗。カードの"
                            "スリープ/電源断と推定)。実際の画面を目視確認して。"
                        )
                    else:
                        print(
                            "[warn] 再接続してもポーリングが通らない状態が続いてる。これは多くの場合"
                            "「再接続でカード側のAUTH状態がリセットされ、AUTHを送り直さない限り"
                            "POLL STATUS自体が受理されなくなった」ケース(§5.5)。AUTHの再送は進行中の"
                            "リフレッシュを壊す恐れがあるので送らない。画像送信とREFRESHは届いている"
                            "はずだから、ステータス確認は諦めて実際の画面を目視確認して。"
                        )
                    return

                if self.verbose:
                    print(
                        f"  [warn] ポーリング失敗({consecutive_failures}/{max_consecutive_failures}): {e}"
                        f" → NFC再接続してリトライ(§5.5, AUTHは送り直さない)"
                    )
                else:
                    print(
                        f"  [poll] 応答待機({consecutive_failures}/{max_consecutive_failures}): 再接続を試行中…"
                    )
                self._try_reconnect()
                continue

            consecutive_failures = 0
            poll_count += 1
            if status == 0x00:
                print("[done] 画面更新完了")
                return
            print("  [poll] 更新中…")
        print(
            "[warn] タイムアウトしたけど、画像送信とREFRESHは届いてるはずだから"
            "実際の画面を見て判断して(§5.5)。"
        )

    def _try_reconnect(self):
        """§5.5: ポーリング中の接続断からの復帰。AUTHは送り直さない
        (進行中のリフレッシュをリセットする可能性があるため)。"""
        try:
            self.connection.disconnect()
        except Exception as e:  # noqa: BLE001
            # 既に切断済み/カード抜去でも失敗する。直後のconnectで復帰を試みるので続行する。
            if self.verbose:
                print(f"    [info] 切断時エラー(無害): {e}")
        try:
            self.connection.connect()
            if self.verbose:
                print("    [info] 再接続成功")
        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(f"    [warn] 再接続失敗: {e}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def cmd_list_readers(_args):
    if not HAVE_PYSCARD:
        print("pyscard未インストール。`pip install pyscard` して。")
        return 1
    rs = pcsc_readers()
    if not rs:
        print("リーダーが見つからなかった。")
        return 1
    for r in rs:
        print(r)
    return 0


def cmd_write(args):
    dev = DEVICES[args.device]
    num_colors = args.colors
    flip_h = not args.no_flip_h
    print(
        f"[image] {dev.name} / {num_colors}色 / fit={args.fit} / dither={args.dither} "
        f"/ flip_h={flip_h}"
    )

    pixel_rows = load_and_index_image(
        args.image, dev, num_colors, args.fit, dither=args.dither, flip_h=flip_h
    )
    packed = pack_pixels(pixel_rows, num_colors)
    expected = (
        dev.transmit_width * dev.transmit_height * (2 if num_colors == 4 else 1)
    ) // 8
    if len(packed) != expected:
        print(
            f"[warn] パック後サイズ {len(packed)}B が期待値 {expected}B と不一致（要確認）"
        )

    writer = EzSignWriter(reader_substr=args.reader, verbose=args.verbose)
    writer.connect()

    if args.get_info:
        info = writer.get_info()
        print("[info] TLV:", {f"{k:02X}": v.hex() for k, v in info.items()})

    writer.write_image(
        packed,
        blocking_refresh=args.blocking_refresh,
        allow_multi_fragment=not args.no_multi_fragment,
    )
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        description="EZ Sign (NFC e-Paper) 書き換えCLI (ACR1251/1252系/PC-SC)"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list-readers", help="接続中のPC/SCリーダー一覧を表示")
    p_list.set_defaults(func=cmd_list_readers)

    p_write = sub.add_parser("write", help="画像をEZ Signへ書き込む")
    p_write.add_argument("--image", required=True, help="送信する画像ファイル")
    p_write.add_argument("--device", choices=["2.9", "4.2"], default="4.2")
    p_write.add_argument("--colors", type=int, choices=[2, 4], default=4)
    p_write.add_argument(
        "--fit", choices=["cover", "contain", "stretch"], default="cover"
    )
    p_write.add_argument(
        "--dither",
        action="store_true",
        help="誤差拡散ディザリングを有効化(写真等の階調表現用。デフォルトは無効)",
    )
    p_write.add_argument(
        "--no-flip-h",
        action="store_true",
        help="左右反転を無効化して送信(デフォルトは反転有効)",
    )
    p_write.add_argument(
        "--reader",
        default="ACR125",
        help="リーダー名の部分一致文字列(ACR1251/1252どちらも拾えるようデフォルトは'ACR125')",
    )
    p_write.add_argument(
        "--get-info", action="store_true", help="送信前にGET INFOを叩いて表示"
    )
    p_write.add_argument(
        "--blocking-refresh",
        action="store_true",
        help="ブロッキングREFRESH(§4)を使う。30〜60秒応答が返らないので非推奨",
    )
    p_write.add_argument(
        "--no-multi-fragment",
        action="store_true",
        help="複数フラグメント送信を禁止し、250B超えたら送らずエラーにする"
        "(§5.1の既知バグを踏んだ個体で使う保険用)",
    )
    p_write.add_argument("-v", "--verbose", action="store_true")
    p_write.set_defaults(func=cmd_write)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except EzSignError as e:
        print(f"[error] {e}", file=sys.stderr)
        return 1
    # NFC経路でpyscardが投げる生の例外は型がリーダ/ドライバ依存で確定できない。
    # トレースバックで落とさずメッセージだけ出して終わる(-vなら再送出して詳細を見せる)。
    except Exception as e:  # -vで再送出するのでBLE001は出ない(noqa不要)
        print(f"[error] 想定外のエラー: {e}", file=sys.stderr)
        if getattr(args, "verbose", False):
            raise
        return 1


if __name__ == "__main__":
    sys.exit(main())
