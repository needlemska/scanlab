"""Печать ChArUco-панели в точном масштабе: A4, PDF и PNG.

Печатать **100 %, без «вписать в страницу»**; после печати проверить линейкой
нарисованную контрольную линию 100 мм — это единственный способ гарантировать,
что 30 мм на бумаге действительно 30 мм.

    python pc/charuco_board.py --out dist/charuco-a4-8x6-30mm.pdf
"""

from __future__ import annotations

import argparse
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

DPI = 300
A4_LANDSCAPE_MM = (297.0, 210.0)
DEFAULT_DICT = "DICT_5X5_100"


def mm_to_px(mm: float, dpi: int = DPI) -> int:
    return int(round(mm / 25.4 * dpi))


def pick_font(size: int) -> ImageFont.ImageFont:
    for name in ("arial.ttf", "DejaVuSans.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(squares_x: int, squares_y: int, square_mm: float, marker_mm: float,
           dict_name: str, dpi: int = DPI) -> Image.Image:
    board = cv2.aruco.CharucoBoard((squares_x, squares_y), square_mm / 1000.0,
                                   marker_mm / 1000.0,
                                   cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, dict_name)))
    board_w_mm = squares_x * square_mm
    board_h_mm = squares_y * square_mm
    board_image = cv2.aruco.CharucoBoard.generateImage(
        board, (mm_to_px(board_w_mm, dpi), mm_to_px(board_h_mm, dpi)), marginSize=0)
    board_image = cv2.copyMakeBorder(board_image, 0, 0, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))

    page_w, page_h = (mm_to_px(value, dpi) for value in A4_LANDSCAPE_MM)
    page = Image.new("RGB", (page_w, page_h), "white")
    image = Image.fromarray(board_image)
    left = (page_w - image.width) // 2
    top = mm_to_px(6, dpi)
    page.paste(image, (left, top))

    draw = ImageDraw.Draw(page)
    small = pick_font(mm_to_px(3.2, dpi))
    tiny = pick_font(mm_to_px(2.6, dpi))
    caption = (f"ChArUco {squares_x}x{squares_y}  ·  квадрат {square_mm:.1f} мм  ·  "
               f"маркер {marker_mm:.1f} мм  ·  {dict_name}  ·  печать 100 %, без масштабирования")
    draw.text((left, top + image.height + mm_to_px(2, dpi)), caption, fill="black", font=small)
    draw.text((left, top + image.height + mm_to_px(6.5, dpi)),
              "Контроль: линия ниже должна быть ровно 100 мм и 30 мм в одном квадрате.",
              fill="black", font=tiny)

    ruler_y = top + image.height + mm_to_px(11.5, dpi)
    ruler_len = mm_to_px(100, dpi)
    draw.line([(left, ruler_y), (left + ruler_len, ruler_y)], fill="black", width=mm_to_px(0.6, dpi))
    for tick in range(0, 101, 10):
        x = left + mm_to_px(tick, dpi)
        draw.line([(x, ruler_y - mm_to_px(1.5, dpi)), (x, ruler_y + mm_to_px(1.5, dpi))],
                  fill="black", width=mm_to_px(0.3, dpi))
        draw.text((x - mm_to_px(1.2, dpi), ruler_y + mm_to_px(1.8, dpi)), str(tick),
                  fill="black", font=tiny)
    draw.text((left + ruler_len + mm_to_px(3, dpi), ruler_y - mm_to_px(1.4, dpi)),
              "контрольная линия 100 мм", fill="black", font=tiny)
    return page


def main() -> int:
    parser = argparse.ArgumentParser(description="A4-панель ChArUco в точном масштабе")
    parser.add_argument("--squares", default="8x6", help="сетка квадратов, по умолчанию 8x6")
    parser.add_argument("--square-mm", type=float, default=30.0, help="сторона квадрата, мм")
    parser.add_argument("--marker-mm", type=float, default=22.0, help="сторона маркера, мм")
    parser.add_argument("--dict", default=DEFAULT_DICT, help="словарь ArUco")
    parser.add_argument("--out", default="dist/charuco-a4-8x6-30mm.pdf", help="PDF или PNG")
    parser.add_argument("--dpi", type=int, default=DPI)
    args = parser.parse_args()

    try:
        squares_x, squares_y = (int(part) for part in args.squares.lower().split("x"))
    except ValueError:
        print("сетка задаётся как 8x6", file=sys.stderr)
        return 1
    if not hasattr(cv2.aruco, args.dict):
        print(f"нет словаря {args.dict}", file=sys.stderr)
        return 1
    if args.marker_mm >= args.square_mm or args.marker_mm <= 0:
        print("маркер должен быть меньше квадрата и больше нуля", file=sys.stderr)
        return 1

    page = render(squares_x, squares_y, args.square_mm, args.marker_mm, args.dict, args.dpi)
    out = args.out if args.out.lower().endswith((".pdf", ".png")) else args.out + ".pdf"
    if out.lower().endswith(".png"):
        page.save(out, dpi=(args.dpi, args.dpi))
    else:
        page.save(out, "PDF", resolution=args.dpi)
    print(f"ok   {out}: {page.width}x{page.height} px при {args.dpi} dpi "
          f"({page.width / args.dpi * 25.4:.0f}x{page.height / args.dpi * 25.4:.0f} мм)")
    print(f"     панель {squares_x}x{squares_y}, квадрат {args.square_mm} мм, "
          f"маркер {args.marker_mm} мм — печатать 100 %")
    return 0


if __name__ == "__main__":
    sys.exit(main())
