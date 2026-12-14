"""Метрический масштаб реконструкции по ChArUco-панели.

Зачем: масштаб SfM произволен, а для печати нужны миллиметры. Эталон в кадре
(A4/карта/монета) даёт 0,3–1,2 % ошибки масштаба — на предмете 200 мм это уже
1–2 мм, то есть весь допуск. ChArUco-панель с проверенными штангенциркулем
размерами даёт десятки независимых пар «известное расстояние ↔ расстояние в
модели», и ошибка масштаба падает до 0,1–0,3 % при робастной оценке.

Как считаем:
1. Детектируем ChArUco-углы на каждом зарегистрированном кадре (opencv-contrib).
2. По позам COLMAP триангулируем каждый угол: лучи из всех кадров, где он виден,
   решение по наименьшим квадратам, отбраковка по ошибке репроекции.
3. Для всех пар углов сравниваем расстояние в модели с известным расстоянием на
   панели и берём самый населённый кластер отношений (в логарифмах), затем
   уточняем по инлайерам.

Результат — коэффициент, на который умножаются координаты модели, чтобы получить
метры; в отчёте — сколько пар и углов участвовало и медианная невязка в мм.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sfm_io  # noqa: E402

DEFAULT_DICT = "DICT_5X5_100"
MIN_VIEWS = 2
MIN_PAIRS = 15
SCALE_LIMITS = (0.01, 100.0)
MAX_REPROJECTION_PX = 2.5


def make_board(squares_x: int, squares_y: int, square_mm: float, marker_mm: float,
               dict_name: str = DEFAULT_DICT):
    """ChArUco-панель с размерами в миллиметрах."""
    if squares_x < 2 or squares_y < 2:
        raise ValueError("панель должна быть хотя бы 2×2 квадрата")
    if not 0.0 < marker_mm < square_mm:
        raise ValueError("маркер должен быть меньше квадрата и больше нуля")
    if not hasattr(__import__("cv2").aruco, dict_name):
        raise ValueError(f"нет такого словаря ArUco: {dict_name}")
    import cv2

    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, dict_name))
    return cv2.aruco.CharucoBoard((squares_x, squares_y), float(square_mm), float(marker_mm),
                                  dictionary)


def board_corners_mm(board) -> np.ndarray:
    """Углы панели в её собственной системе, мм (z = 0)."""
    return np.asarray(board.getChessboardCorners(), dtype=np.float64)


def detect_board(image_path: str, board, min_corners: int = 6):
    """Углы ChArUco на кадре: (ids, points_2d) или (None, None)."""
    import cv2

    image = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None, None
    detector = cv2.aruco.CharucoDetector(board)
    corners, ids, _, _ = detector.detectBoard(image)
    if ids is None or corners is None or len(ids) < min_corners:
        return None, None
    return np.asarray(ids).ravel().astype(int), np.asarray(corners, dtype=np.float64).reshape(-1, 2)


def _undistort(camera: sfm_io.Camera, points: np.ndarray) -> np.ndarray:
    """Пиксели -> нормализованные координаты камеры (дисторсия снимается)."""
    import cv2

    matrix = np.array([[camera.fx, 0.0, camera.cx],
                       [0.0, camera.fy, camera.cy],
                       [0.0, 0.0, 1.0]], dtype=np.float64)
    dist = np.array([camera.k1, camera.k2, camera.p1, camera.p2, 0.0, 0.0, 0.0, 0.0])
    if not np.any(dist[:4]):
        return np.column_stack([(points[:, 0] - camera.cx) / camera.fx,
                                (points[:, 1] - camera.cy) / camera.fy])
    normalised = cv2.undistortPoints(points.reshape(-1, 1, 2).astype(np.float64), matrix, dist)
    return normalised.reshape(-1, 2)


def triangulate(observations: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]):
    """Лучи из нескольких камер -> точка в системе модели.

    observations: список (R, t, центр камеры, нормализованный пиксель).
    Минимизируем сумму квадратов расстояний до лучей; возвращаем точку и ошибку.
    """
    if len(observations) < 2:
        return None
    a = np.zeros((3, 3))
    b = np.zeros(3)
    for rotation, _translation, center, pixel in observations:
        ray_camera = np.array([pixel[0], pixel[1], 1.0])
        ray_world = rotation.T @ ray_camera
        norm = np.linalg.norm(ray_world)
        if norm <= 1e-9:
            return None
        direction = ray_world / norm
        # Вклад луча: проекция на плоскость, перпендикулярную направлению.
        projector = np.eye(3) - np.outer(direction, direction)
        a += projector
        b += projector @ center
    try:
        point = np.linalg.solve(a, b)
    except np.linalg.LinAlgError:
        return None
    return point


def project_px(camera: sfm_io.Camera, rotation: np.ndarray, translation: np.ndarray,
               point: np.ndarray) -> tuple[float, float] | None:
    camera_point = rotation @ point + translation
    if camera_point[2] <= 1e-6:
        return None
    return camera.project(camera_point[0], camera_point[1], camera_point[2])


def robust_scale(ratios: np.ndarray, rounds: int = 4, tolerance: float = 0.02) -> dict:
    """Самый населённый кластер отношений расстояний (модель / эталон)."""
    ratios = np.asarray([r for r in ratios if np.isfinite(r) and r > 0], dtype=np.float64)
    if len(ratios) < 3:
        raise ValueError("мало пар для оценки масштаба")
    logs = np.log10(ratios)
    spread = float(np.percentile(logs, 90) - np.percentile(logs, 10))
    bins = int(max(8, min(400, len(ratios) / 3)))
    counts, edges = np.histogram(logs, bins=bins)
    peak = int(np.argmax(counts))
    low = edges[max(0, peak - 2)]
    high = edges[min(len(edges) - 1, peak + 3)]
    mask = (logs >= low) & (logs <= high)
    scale = float(np.median(ratios[mask]))
    for _ in range(rounds):
        keep = np.abs(ratios / scale - 1.0) <= tolerance
        if keep.sum() < 3:
            break
        updated = float(np.median(ratios[keep]))
        if abs(updated / scale - 1.0) < 1e-9:
            break
        scale = updated
    inliers = np.abs(ratios / scale - 1.0) <= tolerance
    if not SCALE_LIMITS[0] <= scale <= SCALE_LIMITS[1]:
        raise ValueError(f"неправдоподобный масштаб {scale:.4g}")
    return {
        "scale": scale,
        "inliers": int(inliers.sum()),
        "total": int(len(ratios)),
        "spread_ratio": round(float(10 ** spread), 4),
        "tolerance": tolerance,
    }


def collect(model_dir: str, images_dir: str, board, min_views: int = MIN_VIEWS,
            min_corners: int = 6) -> dict:
    """Триангулирует углы панели и возвращает 3D-точки в системе модели."""
    cameras = sfm_io.read_cameras_txt(os.path.join(model_dir, "cameras.txt"))
    images = sfm_io.read_images_txt(os.path.join(model_dir, "images.txt"))
    if not images:
        raise ValueError("в images.txt нет зарегистрированных кадров")

    observations: dict[int, list] = {}
    detected = 0
    skipped = 0
    for image in images.values():
        path = os.path.join(images_dir, image["name"])
        if not os.path.exists(path):
            skipped += 1
            continue
        ids, points = detect_board(path, board, min_corners=min_corners)
        if ids is None:
            skipped += 1
            continue
        camera = cameras.get(image["camera_id"])
        if camera is None:
            skipped += 1
            continue
        normalised = _undistort(camera, points)
        rotation = image["R"]
        translation = image["t"]
        center = -rotation.T @ translation
        for corner_id, norm_point, pixel in zip(ids.tolist(), normalised, points):
            observations.setdefault(int(corner_id), []).append({
                "R": rotation, "t": translation, "center": center,
                "norm": norm_point, "pixel": pixel, "camera": camera,
            })
        detected += 1

    points3d: dict[int, np.ndarray] = {}
    for corner_id, rays in observations.items():
        if len(rays) < min_views:
            continue
        point = triangulate([(ray["R"], ray["t"], ray["center"], ray["norm"]) for ray in rays])
        if point is None:
            continue
        # Отбраковка: угол должен проецироваться обратно в свой пиксель. Сравниваем
        # с исходным пикселем кадра, а не с нормализованными координатами.
        errors = []
        for ray in rays:
            projected = project_px(ray["camera"], ray["R"], ray["t"], point)
            if projected is None:
                errors.append(float("inf"))
                continue
            errors.append(math.hypot(projected[0] - ray["pixel"][0],
                                     projected[1] - ray["pixel"][1]))
        if errors and float(np.median(errors)) <= MAX_REPROJECTION_PX:
            points3d[int(corner_id)] = point
    return {"points": points3d, "images_detected": detected, "images_skipped": skipped,
            "images_registered": len(images)}


def scale_from_pairs(points: dict[int, np.ndarray], corners_mm: np.ndarray,
                     max_pairs: int = 40000) -> dict:
    """Отношения расстояний модель/эталон по парам углов."""
    ids = sorted(points.keys())
    if len(ids) < 3:
        raise ValueError("меньше трёх триангулированных углов — панель не видна как надо")
    pairs = list(itertools.combinations(ids, 2))
    if len(pairs) > max_pairs:
        rng = np.random.default_rng(20261214)
        pairs = [pairs[i] for i in rng.choice(len(pairs), max_pairs, replace=False)]
    ratios = []
    for first, second in pairs:
        known = float(np.linalg.norm(corners_mm[first] - corners_mm[second])) / 1000.0
        if known <= 1e-6:
            continue
        measured = float(np.linalg.norm(points[first] - points[second]))
        if measured <= 1e-9:
            continue
        # Отношение «эталон / модель»: результат сразу умножает координаты модели
        # и переводит их в метры, без второго переворота на стороне вызывающего.
        ratios.append(known / measured)
    stats = robust_scale(np.array(ratios))
    stats["angles"] = len(ids)
    return stats


def estimate(model_dir: str, images_dir: str, squares_x: int, squares_y: int, square_mm: float,
             marker_mm: float, dict_name: str = DEFAULT_DICT) -> dict:
    board = make_board(squares_x, squares_y, square_mm, marker_mm, dict_name)
    corners = board_corners_mm(board)
    collected = collect(model_dir, images_dir, board)
    if len(collected["points"]) < 3:
        raise ValueError(
            f"панель не собрана: триангулировано {len(collected['points'])} углов, "
            f"кадров с панелью {collected['images_detected']} из {collected['images_registered']}"
        )
    stats = scale_from_pairs(collected["points"], corners)
    stats.update({
        "board": f"{squares_x}x{squares_y}", "square_mm": square_mm, "marker_mm": marker_mm,
        "dictionary": dict_name, "images_detected": collected["images_detected"],
        "images_registered": collected["images_registered"],
        "images_skipped": collected["images_skipped"],
    })
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Масштаб реконструкции по ChArUco-панели")
    parser.add_argument("--model", required=True, help="каталог с cameras.txt/images.txt (TXT-модель COLMAP)")
    parser.add_argument("--images", required=True, help="каталог с кадрами, имена как в images.txt")
    parser.add_argument("--squares-x", type=int, default=8)
    parser.add_argument("--squares-y", type=int, default=6)
    parser.add_argument("--square-mm", type=float, default=30.0)
    parser.add_argument("--marker-mm", type=float, default=22.5)
    parser.add_argument("--dict", default=DEFAULT_DICT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        stats = estimate(args.model, args.images, args.squares_x, args.squares_y,
                         args.square_mm, args.marker_mm, args.dict)
    except (ValueError, FileNotFoundError) as error:
        print(f"[charuco] не удалось: {error}")
        return 2

    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    else:
        print(f"[charuco] панель {stats['board']} ({stats['square_mm']} мм, словарь {stats['dictionary']})")
        print(f"  кадров с панелью: {stats['images_detected']} из {stats['images_registered']}")
        print(f"  углов триангулировано: {stats['angles']}")
        print(f"  пар: {stats['inliers']} инлайеров из {stats['total']}")
        print(f"  масштаб: x{stats['scale']:.6f} (разброс отношений {stats['spread_ratio']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
