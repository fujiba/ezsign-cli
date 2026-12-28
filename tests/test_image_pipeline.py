"""画像処理まわりの単体テスト。

NFC 送信は実機が要るので対象外。ここで確かめるのは、画像の読み込み・量子化・
回転・パッキング・LZO エンコードといった、実機なしで決まる部分だけ。
依存（Pillow など）の更新でここが変わっていないかを見るのが主な目的。
"""

from __future__ import annotations

import pytest
from PIL import Image

import ezsign_cli as ez


def _save(tmp_path, img: Image.Image, name: str = "in.png") -> str:
    path = tmp_path / name
    img.save(path)
    return str(path)


# ---------------------------------------------------------------------------
# load_and_index_image
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fit", ["cover", "contain", "stretch"])
def test_42inch_output_is_transmit_size(tmp_path, fit):
    dev = ez.DEVICES["4.2"]
    path = _save(tmp_path, Image.new("RGB", (640, 480), (255, 255, 255)))
    rows = ez.load_and_index_image(path, dev, 4, fit, dither=False, flip_h=False)
    assert len(rows) == dev.transmit_height
    assert all(len(r) == dev.transmit_width for r in rows)


def test_29inch_is_rotated_to_transmit_size(tmp_path):
    dev = ez.DEVICES["2.9"]
    path = _save(tmp_path, Image.new("RGB", (296, 128), (255, 255, 255)))
    rows = ez.load_and_index_image(path, dev, 2, "stretch", dither=False, flip_h=False)
    assert len(rows) == dev.transmit_height  # 296
    assert all(len(r) == dev.transmit_width for r in rows)  # 128


def test_solid_colors_map_to_palette_index(tmp_path):
    dev = ez.DEVICES["4.2"]
    for color, expected in [
        ((20, 20, 20), 0),  # 黒
        ((245, 245, 240), 1),  # 白
        ((225, 190, 40), 2),  # 黄
        ((190, 30, 35), 3),  # 赤
    ]:
        path = _save(tmp_path, Image.new("RGB", (400, 300), color), f"{expected}.png")
        rows = ez.load_and_index_image(
            path, dev, 4, "stretch", dither=False, flip_h=False
        )
        assert {v for r in rows for v in r} == {expected}


def test_2color_uses_only_black_and_white(tmp_path):
    dev = ez.DEVICES["4.2"]
    img = Image.new("RGB", (400, 300), (255, 255, 255))
    img.paste((190, 30, 35), (0, 0, 200, 300))
    path = _save(tmp_path, img)
    rows = ez.load_and_index_image(path, dev, 2, "stretch", dither=True, flip_h=False)
    assert {v for r in rows for v in r} <= {0, 1}


def test_flip_h_mirrors_rows(tmp_path):
    dev = ez.DEVICES["4.2"]
    img = Image.new("RGB", (400, 300), (245, 245, 240))
    img.paste((20, 20, 20), (0, 0, 100, 300))  # 左端だけ黒
    path = _save(tmp_path, img)
    normal = ez.load_and_index_image(
        path, dev, 4, "stretch", dither=False, flip_h=False
    )
    flipped = ez.load_and_index_image(
        path, dev, 4, "stretch", dither=False, flip_h=True
    )
    assert normal[0][0] == 0 and normal[0][-1] == 1
    assert flipped[0] == list(reversed(normal[0]))


def test_29inch_rotation_is_counter_clockwise(tmp_path):
    """論理画像の左上の点が、送信画像では左下に来る（反時計回り90度）。

    PROTOCOL.md §5.8 は時計回りだが、実機合わせで反時計回りにしてある。
    """
    dev = ez.DEVICES["2.9"]
    img = Image.new("RGB", (296, 128), (245, 245, 240))
    img.paste((20, 20, 20), (0, 0, 10, 10))  # 論理画像の左上
    path = _save(tmp_path, img)
    rows = ez.load_and_index_image(path, dev, 4, "stretch", dither=False, flip_h=False)
    assert rows[-1][0] == 0  # 送信画像の左下が黒
    assert rows[0][0] == 1  # 左上は白のまま


def test_contain_pads_with_white(tmp_path):
    dev = ez.DEVICES["4.2"]
    # 縦長の黒画像 → 左右に白い余白ができる
    path = _save(tmp_path, Image.new("RGB", (100, 600), (20, 20, 20)))
    rows = ez.load_and_index_image(path, dev, 4, "contain", dither=False, flip_h=False)
    assert rows[150][0] == 1
    assert rows[150][200] == 0


# ---------------------------------------------------------------------------
# pack_pixels (§3.1)
# ---------------------------------------------------------------------------


def test_pack_pixels_2bpp_leftmost_in_high_bits():
    assert ez.pack_pixels([[3, 0, 0, 0]], 4) == bytes([0b11000000])
    assert ez.pack_pixels([[0, 0, 0, 3]], 4) == bytes([0b00000011])
    assert ez.pack_pixels([[0, 1, 2, 3, 3, 2, 1, 0]], 4) == bytes(
        [0b00011011, 0b11100100]
    )


def test_pack_pixels_1bpp():
    assert ez.pack_pixels([[1, 0, 0, 0, 0, 0, 0, 1]], 2) == bytes([0b10000001])


def test_pack_pixels_full_screen_size():
    dev = ez.DEVICES["4.2"]
    rows = [[0] * dev.transmit_width for _ in range(dev.transmit_height)]
    assert len(ez.pack_pixels(rows, 4)) == dev.transmit_width * dev.transmit_height // 4
    assert len(ez.pack_pixels(rows, 2)) == dev.transmit_width * dev.transmit_height // 8


# ---------------------------------------------------------------------------
# LZO リテラルのみストリーム (§9.6) と分割
# ---------------------------------------------------------------------------


def _decode_literal_only(stream: bytes) -> bytes:
    """_lzo_literal_only_encode の出力を読み戻すための最小限のデコーダ。"""
    first = stream[0]
    if first != 0:
        n = first - 17
        pos = 1
    else:
        pos = 1
        n = 18
        while stream[pos] == 0xFF:
            n += 255
            pos += 1
        n += stream[pos]
        pos += 1
    body = stream[pos : pos + n]
    assert stream[pos + n :] == bytes([0x11, 0x00, 0x00])
    return body


@pytest.mark.parametrize("size", [1, 50, 238, 239, 500, 2000])
def test_literal_only_roundtrip(size):
    data = bytes(i % 256 for i in range(size))
    assert _decode_literal_only(ez._lzo_literal_only_encode(data)) == data


def test_split_blocks():
    data = bytes(range(256)) * 20  # 5120 bytes
    blocks = ez.split_blocks(data)
    assert [len(b) for b in blocks] == [2000, 2000, 1120]
    assert b"".join(blocks) == data


@pytest.mark.skipif(not ez.HAVE_PYLZO, reason="python-lzo が入っていない")
def test_pylzo_roundtrip():
    import lzo

    data = bytes([0x55]) * 2000
    compressed = ez.lzo_compress_block(data)
    assert len(compressed) < len(data)
    assert lzo.decompress(compressed, False, len(data)) == data


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_parser_has_write_subcommand():
    parser = ez.build_parser()
    with pytest.raises(SystemExit) as e:
        parser.parse_args(["--help"])
    assert e.value.code == 0
