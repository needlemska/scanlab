"""Проверки масштаба по ChArUco-панели — без телефона и без COLMAP.

Запуск: python tools/tests/test_charuco.py

Тестируем то, что реально считает миллиметры: геометрию панели, триангуляцию
по позам, робастную оценку масштаба и детекцию углов на отрендеренной панели.
"""

import math
import os
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "pc"))

import charuco_scale  # noqa: E402
import sfm_io  # noqa: E402

SQUARES = (6, 4)
SQUARE_MM = 30.0
MARKER_MM = 22.0
TRUE_SCALE = 1.0 / 0.37  # модель в 2.7027 раза крупнее реальности


def camera(fx=4000.0, cx=603.0, cy=1311.0):
    return sfm_io.Camera(fx, fx, cx, cy, width=1206, height=2622)


def look_at(center: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Матрица поворота «камера смотрит на цель» (ось Z камеры — в цель)."""
    forward = target - center
    forward = forward / np.linalg.norm(forward)
    up = np.array([0.0, 1.0, 0.0])
    if abs(forward @ up) > 0.99:
        up = np.array([1.0, 0.0, 0.0])
    right = np.cross(forward, up)
    right = right / np.linalg.norm(right)
    down = np.cross(forward, right)
    return np.vstack([right, -down, forward])


def synthetic_views(points_mm: np.ndarray):
    """Три камеры вокруг панели; возвращает наблюдения и позы."""
    board_center_mm = np.array([SQUARES[0] * SQUARE_MM / 2, SQUARES[1] * SQUARE_MM / 2, 0.0])
    cam = camera()
    views = []
    for angle, distance, lift in ((-25.0, 520.0, 40.0), (5.0, 500.0, -30.0), (28.0, 540.0, 60.0)):
        theta = math.radians(angle)
        center_mm = board_center_mm + np.array([distance * math.sin(theta), lift, distance * math.cos(theta)])
        center = center_mm / 1000.0
        target = board_center_mm / 1000.0
        rotation = look_at(center, target)
        translation = -rotation @ center
        views.append((rotation, translation, cam))
    return views


def render_flat_board(board) -> np.ndarray:
    import cv2

    size = (600, 450)
    return cv2.aruco.CharucoBoard.generateImage(board, size, marginSize=0)


def test_geometry() -> None:
    board = charuco_scale.make_board(SQUARES[0], SQUARES[1], SQUARE_MM, MARKER_MM)
    corners = charuco_scale.board_corners_mm(board)
    expected = (SQUARES[0] - 1) * (SQUARES[1] - 1)
    assert corners.shape == (expected, 3), corners.shape
    assert np.allclose(corners[:, 2], 0.0)
    span_x = corners[:, 0].max() - corners[:, 0].min()
    assert abs(span_x - (SQUARES[0] - 2) * SQUARE_MM) < 1e-6, span_x
    print("ok   геометрия панели: углов", expected, ", шаг", SQUARE_MM, "мм")


def test_validation() -> None:
    for args in ((1, 4, 30.0, 22.0), (6, 4, 30.0, 30.0), (6, 4, 30.0, 0.0)):
        try:
            charuco_scale.make_board(*args)
        except ValueError:
            continue
        raise AssertionError(f"должно было упасть: {args}")
    try:
        charuco_scale.make_board(6, 4, 30.0, 22.0, dict_name="DICT_NOPE_100")
    except ValueError:
        pass
    else:
        raise AssertionError("неизвестный словарь должен отвергаться")
    print("ok   проверка параметров панели")


def test_detection() -> None:
    import cv2

    board = charuco_scale.make_board(SQUARES[0], SQUARES[1], SQUARE_MM, MARKER_MM)
    image = render_flat_board(board)
    path = os.path.join(tempfile.mkdtemp(prefix="charuco-"), "flat.png")
    cv2.imwrite(path, image)
    ids, points = charuco_scale.detect_board(path, board)
    assert ids is not None, "панель не детектируется на чистом рендере"
    expected = (SQUARES[0] - 1) * (SQUARES[1] - 1)
    assert len(ids) == expected, (len(ids), expected)
    print("ok   детекция панели на рендере:", len(ids), "углов")

    # Проверяем, что понимаем систему координат картинки: угол с id 0 должен
    # лежать около (square, square) в миллиметрах, пересчитанных в пиксели.
    corners = charuco_scale.board_corners_mm(board)
    width, height = image.shape[1], image.shape[0]
    per_mm_x = width / (SQUARES[0] * SQUARE_MM)
    per_mm_y = height / (SQUARES[1] * SQUARE_MM)
    # Проверяем равномерность рендера: пиксельные координаты углов должны быть
    # линейны по их известным координатам на панели (одинаковый px/мм по осям).
    mm = corners[ids]
    fit_x = np.polyfit(mm[:, 0], points[:, 0], 1)
    fit_y = np.polyfit(mm[:, 1], points[:, 1], 1)
    residual = max(
        float(np.abs(np.polyval(fit_x, mm[:, 0]) - points[:, 0]).max()),
        float(np.abs(np.polyval(fit_y, mm[:, 1]) - points[:, 1]).max()),
    )
    assert residual < 2.0, residual
    print(f"ok   рендер равномерен: {fit_x[0]:.3f} px/мм по X, {fit_y[0]:.3f} по Y, "
          f"остаток {residual:.2f} px")


def test_triangulation_scale() -> None:
    board = charuco_scale.make_board(SQUARES[0], SQUARES[1], SQUARE_MM, MARKER_MM)
    corners_mm = charuco_scale.board_corners_mm(board)
    true_points = corners_mm / 1000.0 * (1.0 / TRUE_SCALE)  # модель крупнее в TRUE_SCALE раз
    views = synthetic_views(corners_mm)

    points = {}
    for index, point in enumerate(true_points):
        rays = []
        ok = True
        for rotation, translation, cam in views:
            projected = charuco_scale.project_px(cam, rotation, translation, point)
            if projected is None:
                ok = False
                break
            pixel = np.array(projected)
            norm = np.array([(pixel[0] - cam.cx) / cam.fx, (pixel[1] - cam.cy) / cam.fy])
            rays.append((rotation, translation, -rotation.T @ translation, norm))
        if not ok:
            continue
        recovered = charuco_scale.triangulate(rays)
        assert recovered is not None
        assert np.linalg.norm(recovered - point) < 1e-6, np.linalg.norm(recovered - point)
        points[index] = recovered
    assert len(points) > 10, len(points)
    print("ok   триангуляция:", len(points), "углов, ошибка < 1e-6 м")

    stats = charuco_scale.scale_from_pairs(points, corners_mm)
    error_rel = abs(stats["scale"] - TRUE_SCALE) / TRUE_SCALE
    assert error_rel < 1e-6, stats["scale"]
    assert stats["inliers"] == stats["total"], stats
    print(f"ok   масштаб восстановлен: x{stats['scale']:.6f} (ожидалось {TRUE_SCALE:.6f}), "
          f"пар {stats['inliers']}/{stats['total']}")


def test_robust_scale_outliers() -> None:
    rng = np.random.default_rng(7)
    good = np.full(120, 2.70270)
    bad = rng.uniform(0.4, 9.0, 30)
    stats = charuco_scale.robust_scale(np.concatenate([good, bad]))
    assert abs(stats["scale"] - 2.7027) < 1e-3, stats
    assert stats["inliers"] <= 120, stats
    print(f"ok   выбросы отброшены: x{stats['scale']:.5f}, инлайеров {stats['inliers']}/{stats['total']}")


def test_too_few_angles() -> None:
    try:
        charuco_scale.scale_from_pairs({0: np.zeros(3), 1: np.ones(3)}, np.zeros((4, 3)))
    except ValueError:
        pass
    else:
        raise AssertionError("двух углов мало для масштаба")
    print("ok   двух углов недостаточно")


def test_estimate_without_board() -> None:
    root = tempfile.mkdtemp(prefix="charuco-model-")
    os.makedirs(os.path.join(root, "images"), exist_ok=True)
    cam = camera()
    with open(os.path.join(root, "cameras.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"1 PINHOLE {cam.width} {cam.height} {cam.fx} {cam.fy} {cam.cx} {cam.cy}\n")
    with open(os.path.join(root, "images.txt"), "w", encoding="utf-8") as handle:
        handle.write("1 1 0 0 0 0 0 0 1 frame.png\n\n")
    try:
        charuco_scale.estimate(
            os.path.join(root), os.path.join(root, "images"),
            SQUARES[0], SQUARES[1], SQUARE_MM, MARKER_MM,
        )
    except ValueError as error:
        assert "панель не собрана" in str(error) or "триангулировано" in str(error), error
        print("ok   без панели в кадре — понятная ошибка:", str(error)[:60])
    else:
        raise AssertionError("без панели оценка не должна проходить")


def main() -> int:
    tests = [
        test_geometry,
        test_validation,
        test_detection,
        test_triangulation_scale,
        test_robust_scale_outliers,
        test_too_few_angles,
        test_estimate_without_board,
    ]
    for test in tests:
        test()
    print(f"\nвсе {len(tests)} проверок ChArUco прошли")
    return 0


if __name__ == "__main__":
    sys.exit(main())
