"""Board recognition using the canonical piece-template archive in assets/."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import chess
import cv2
import numpy as np
from PIL import Image


ASSET_DIR = Path(__file__).parent / "assets"
SOURCE_DIR = ASSET_DIR / "piece_source"
_TEMPLATE_CONTOURS: dict[str, list[np.ndarray | None]] = {}
_APPEARANCE_KERNEL = np.ones((3, 3), np.uint8)
_MORPH_KERNEL = np.ones((3, 3), np.uint8)
PIECE_KEYS = {
    "bP": (chess.BLACK, chess.PAWN),
    "bN": (chess.BLACK, chess.KNIGHT),
    "bB": (chess.BLACK, chess.BISHOP),
    "bR": (chess.BLACK, chess.ROOK),
    "bQ": (chess.BLACK, chess.QUEEN),
    "bK": (chess.BLACK, chess.KING),
    "wP": (chess.WHITE, chess.PAWN),
    "wN": (chess.WHITE, chess.KNIGHT),
    "wB": (chess.WHITE, chess.BISHOP),
    "wR": (chess.WHITE, chess.ROOK),
    "wQ": (chess.WHITE, chess.QUEEN),
    "wK": (chess.WHITE, chess.KING),
}


def _edge_background(tile: np.ndarray) -> np.ndarray:
    h, w = tile.shape[:2]
    edge = max(2, round(min(h, w) * 0.07))
    border = np.concatenate(
        (
            tile[:edge].reshape(-1, 3),
            tile[-edge:].reshape(-1, 3),
            tile[:, :edge].reshape(-1, 3),
            tile[:, -edge:].reshape(-1, 3),
        )
    )
    return np.median(border, axis=0)


def _normalize_mask(mask: np.ndarray) -> np.ndarray | None:
    ys, xs = np.where(mask > 0)
    if len(xs) < 30:
        return None
    x0, x1 = max(0, int(xs.min()) - 2), min(mask.shape[1], int(xs.max()) + 3)
    y0, y1 = max(0, int(ys.min()) - 2), min(mask.shape[0], int(ys.max()) + 3)
    crop = mask[y0:y1, x0:x1]
    scale = min(40 / crop.shape[1], 52 / crop.shape[0])
    width = max(1, round(crop.shape[1] * scale))
    height = max(1, round(crop.shape[0] * scale))
    resized = cv2.resize(crop, (width, height), interpolation=cv2.INTER_NEAREST)
    normalized = np.zeros((60, 48), dtype=np.uint8)
    left = (48 - width) // 2
    top = 4 + (52 - height) // 2
    normalized[top : top + height, left : left + width] = resized
    return normalized


def _piece_silhouette(tile: np.ndarray) -> tuple[np.ndarray | None, tuple[int, int, int, int] | None]:
    h, w = tile.shape[:2]
    margin = max(2, round(min(h, w) * 0.06))
    inner = tile[margin : h - margin, margin : w - margin]
    background = _edge_background(inner)
    distance = np.linalg.norm(inner.astype(np.float32) - background, axis=2)
    mask = (distance > 23).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _MORPH_KERNEL)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count <= 1:
        return None, None
    largest = max(range(1, count), key=lambda index: stats[index, cv2.CC_STAT_AREA])
    x, y, box_w, box_h, area = (int(value) for value in stats[largest])
    if area < max(55, inner.shape[0] * inner.shape[1] * 0.018):
        return None, None
    center_x = (x + box_w / 2) / mask.shape[1]
    center_y = (y + box_h / 2) / mask.shape[0]
    # Keep rank/file coordinate glyphs near square corners from becoming pieces.
    if not (0.20 <= center_x <= 0.80 and 0.16 <= center_y <= 0.84):
        return None, None
    # Tall back-rank sprites can fill almost the whole square. A solid square
    # highlight produces no foreground against its own border median, so do not
    # reject candidates only because their bounding box is large.
    if box_h < mask.shape[0] * 0.40 or box_w < mask.shape[1] * 0.20:
        return None, None

    # Keep detached details near the main body (crown points, cross, and shadows).
    x0, y0 = max(0, x - 7), max(0, y - 7)
    x1, y1 = min(mask.shape[1], x + box_w + 7), min(mask.shape[0], y + box_h + 7)
    selected = [
        index
        for index in range(1, count)
        if stats[index, cv2.CC_STAT_AREA] >= 5
        and x0 <= stats[index, cv2.CC_STAT_LEFT] <= x1
        and y0 <= stats[index, cv2.CC_STAT_TOP] <= y1
    ]
    combined = np.isin(labels, selected).astype(np.uint8)
    component_box = (x + margin, y + margin, box_w, box_h)
    return _normalize_mask(combined), component_box


def _sample_piece_color(tile: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """Return True for white, using the piece body against its local square color."""
    x, y, width, height = box
    inset_x = max(1, width // 3)
    inset_y = max(1, height // 3)
    patch = tile[y + inset_y : y + height - inset_y, x + inset_x : x + width - inset_x]
    if patch.size == 0:
        patch = tile[y : y + height, x : x + width]
    brightness = float(np.median(cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)))
    return brightness >= 145


def _rendered_sprite_masks(sprite: np.ndarray) -> list[np.ndarray]:
    """Make references that go through the same color-difference segmentation as live squares."""
    alpha = sprite[:, :, 3]
    ys, xs = np.where(alpha >= 128)
    if len(xs) < 30:
        return []
    sprite = sprite[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    sprite_h, sprite_w = sprite.shape[:2]
    scale = min(78 / sprite_h, 78 / sprite_w)
    width, height = max(1, round(sprite_w * scale)), max(1, round(sprite_h * scale))
    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    sprite = cv2.resize(sprite, (width, height), interpolation=interpolation)

    masks: list[np.ndarray] = []
    # Chess.com's common green and cream squares. The segmentation code estimates
    # the local square color, so these references model its output on both tones.
    for background in ((238, 238, 210), (118, 150, 86)):
        tile = np.empty((96, 96, 3), dtype=np.uint8)
        tile[:] = background
        x, y = (96 - width) // 2, (96 - height) // 2
        region = tile[y : y + height, x : x + width].astype(np.float32)
        opacity = sprite[:, :, 3:4].astype(np.float32) / 255.0
        foreground = sprite[:, :, :3].astype(np.float32)
        tile[y : y + height, x : x + width] = np.clip(
            foreground * opacity + region * (1.0 - opacity), 0, 255
        ).astype(np.uint8)
        mask, _ = _piece_silhouette(tile)
        if mask is not None and not any(np.array_equal(mask, current) for current in masks):
            masks.append(mask)
    return masks


def _sprite_template_masks(sprite: np.ndarray) -> list[np.ndarray]:
    """Keep the complete sprite silhouette and both rendered-background variants."""
    alpha_mask = _normalize_mask((sprite[:, :, 3] >= 128).astype(np.uint8))
    masks = [alpha_mask] if alpha_mask is not None else []
    for rendered in _rendered_sprite_masks(sprite):
        if not any(np.array_equal(rendered, current) for current in masks):
            masks.append(rendered)
    return masks


@lru_cache(maxsize=1)
def _load_piece_sprites() -> tuple[dict[str, np.ndarray], bool]:
    """Load the original RGBA references used for pixel appearance matching.

    Returns ``(sprites, uniform_canvas)``. Sprite sets such as chess.com's draw
    every piece on the same square canvas, so a pawn is physically smaller than
    a king. When the canvases match, they are kept whole so that relative size
    and position survive. Cropping each sprite to its own bounding box and
    stretching it to the same height (the old behavior) turned pawns into tall
    pieces and made them match knights/bishops.
    """
    sprites: dict[str, np.ndarray] = {}
    for key in PIECE_KEYS:
        source_path = SOURCE_DIR / f"{key}.png"
        if not source_path.is_file():
            continue
        with Image.open(source_path) as image:
            sprites[key] = np.asarray(image.convert("RGBA")).copy()
    if len(sprites) != len(PIECE_KEYS):
        missing = sorted(set(PIECE_KEYS) - set(sprites))
        raise ValueError(f"Missing source sprites required for recognition: {', '.join(missing)}")
    uniform = len({sprite.shape[:2] for sprite in sprites.values()}) == 1
    if not uniform:
        for key, sprite in list(sprites.items()):
            ys, xs = np.where(sprite[:, :, 3] > 8)
            if len(xs):
                sprites[key] = sprite[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1].copy()
    return sprites, uniform


@lru_cache(maxsize=32)
def _scaled_piece_sprites(
    tile_height: int, tile_width: int
) -> tuple[tuple[str, int, int, np.ndarray, bool], ...]:
    """Cache several natural-size sprite renderings for the current square size.

    Each entry is ``(key, width, height, rgba, bottom_aligned)``.
    """
    sprites, uniform = _load_piece_sprites()
    fractions = (0.94, 1.0, 1.06) if uniform else (0.76, 0.86, 0.96)
    rendered: list[tuple[str, int, int, np.ndarray, bool]] = []
    for key, source_sprite in sprites.items():
        source_h, source_w = source_sprite.shape[:2]
        for fraction in fractions:
            if uniform:
                scale = min(tile_height * fraction / source_h, tile_width * fraction / source_w)
            else:
                scale = min(tile_height * fraction / source_h, tile_width * 0.96 / source_w)
            width = max(1, round(source_w * scale))
            height = max(1, round(source_h * scale))
            interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
            resized = cv2.resize(source_sprite, (width, height), interpolation=interpolation)
            rendered.append((key, width, height, resized, not uniform))
    return tuple(rendered)


def _appearance_match(
    tile: np.ndarray,
    color: str,
) -> dict[str, float]:
    """Compare the live tile with rendered source sprites, including their details."""
    tile_height, tile_width = tile.shape[:2]
    background = _edge_background(tile).astype(np.float32)
    observed = tile.astype(np.float32)
    observed_delta = observed - background
    observed_active = np.linalg.norm(observed_delta, axis=2) > 5.0
    observed_active = cv2.dilate(
        observed_active.astype(np.uint8), _APPEARANCE_KERNEL, iterations=1
    ) > 0
    errors: dict[str, float] = {}
    shift_x = max(1, round(tile_width * 0.025))
    shift_y = max(1, round(tile_height * 0.025))
    offsets = ((0, 0), (-shift_x, 0), (shift_x, 0), (0, -shift_y), (0, shift_y))

    for key, sprite_width, sprite_height, sprite, bottom_aligned in _scaled_piece_sprites(
        tile_height, tile_width
    ):
        if key[0] != color:
            continue
        best = 1.0
        alpha = sprite[:, :, 3].astype(np.float32) / 255.0
        foreground = sprite[:, :, :3].astype(np.float32)
        for dx, dy in offsets:
            x = (tile_width - sprite_width) // 2 + dx
            x0, x1 = max(0, x), min(tile_width, x + sprite_width)
            if x0 >= x1:
                continue
            if bottom_aligned:
                y = tile_height - sprite_height + dy
            else:
                y = (tile_height - sprite_height) // 2 + dy
            y0, y1 = max(0, y), min(tile_height, y + sprite_height)
            if y0 >= y1:
                continue
            sx0, sx1 = x0 - x, x1 - x
            sy0, sy1 = y0 - y, y1 - y
            local_alpha = alpha[sy0:sy1, sx0:sx1]
            local_foreground = foreground[sy0:sy1, sx0:sx1]
            predicted = background + (local_foreground - background) * local_alpha[:, :, None]
            local_observed = observed[y0:y1, x0:x1]
            support = (local_alpha > 0.025) | observed_active[y0:y1, x0:x1]
            # Keep thin outlines and anti-aliased edges while reducing the
            # effect of browser compression and harmless one-pixel shifts.
            support = cv2.dilate(support.astype(np.uint8), _APPEARANCE_KERNEL) > 0
            if not support.any():
                continue
            error = np.abs(local_observed - predicted)
            score = float(np.minimum(error[support], 96.0).mean() / 96.0)
            best = min(best, score)
        errors[key] = best
    return errors


@lru_cache(maxsize=1)
def _load_templates() -> dict[str, list[np.ndarray]]:
    """Load the canonical archive, falling back to its source sprites if needed."""
    templates: dict[str, list[np.ndarray]] = {}
    archive_path = ASSET_DIR / "piece_templates.npz"
    try:
        archive = np.load(archive_path, allow_pickle=False) if archive_path.is_file() else None
    except (OSError, ValueError):
        archive = None
    try:
        for key in PIECE_KEYS:
            references: list[np.ndarray] = []
            if archive is not None and key in archive.files:
                samples = np.asarray(archive[key])
                if samples.ndim == 2:
                    samples = samples[None, :, :]
                if samples.ndim == 3 and samples.shape[1:] == (60, 48):
                    for sample in samples:
                        threshold = 0 if sample.max() <= 1 else 127
                        references.append((sample > threshold).astype(np.uint8))

            # Never mix in the older assets/pieces masks: they use a different
            # drawing set, and one of them is mislabeled as the white bishop.
            # The NPZ is generated from these exact source sprites.
            if not references:
                source_path = SOURCE_DIR / f"{key}.png"
                if source_path.is_file():
                    with Image.open(source_path) as sprite:
                        source_rgba = np.asarray(sprite.convert("RGBA"))
                    references = _sprite_template_masks(source_rgba)
            if not references:
                raise ValueError(f"No usable piece reference found for {key}.")

            templates[key] = references
            template_contours: list[np.ndarray | None] = []
            for reference in references:
                contours, _ = cv2.findContours(
                    reference.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
                )
                template_contours.append(max(contours, key=cv2.contourArea) if contours else None)
            _TEMPLATE_CONTOURS[key] = template_contours
    finally:
        if archive is not None:
            archive.close()
    return templates


def _filled_silhouette(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours(mask.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask, dtype=np.uint8)
    if contours:
        cv2.drawContours(filled, contours, -1, 1, thickness=cv2.FILLED)
    return filled


def _chamfer_error(first: np.ndarray, second: np.ndarray) -> float:
    first_points, second_points = first > 0, second > 0
    if not first_points.any() or not second_points.any():
        return 1.0
    to_second = cv2.distanceTransform((~second_points).astype(np.uint8), cv2.DIST_L2, 3)
    to_first = cv2.distanceTransform((~first_points).astype(np.uint8), cv2.DIST_L2, 3)
    distance = (float(to_second[first_points].mean()) + float(to_first[second_points].mean())) / 2
    return min(1.0, distance / 6.0)


def _match(
    mask: np.ndarray,
    templates: dict[str, list[np.ndarray]],
    color: str,
) -> tuple[str, float, float, dict[str, float]]:
    per_piece: dict[str, float] = {}
    candidate_shape = _filled_silhouette(mask) if color == "w" else mask
    cand_contours, _ = cv2.findContours(candidate_shape.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidate_contour = max(cand_contours, key=cv2.contourArea) if cand_contours else None
    for key, references in templates.items():
        if key[0] != color:
            continue
        reference_contours = _TEMPLATE_CONTOURS.get(key, [])
        for index, reference in enumerate(references):
            reference_shape = _filled_silhouette(reference) if color == "w" else reference
            intersection = int(np.logical_and(candidate_shape > 0, reference_shape > 0).sum())
            union = int(np.logical_or(candidate_shape > 0, reference_shape > 0).sum())
            iou_error = 1.0 - intersection / max(1, union)
            shape_error = 1.0
            reference_contour = reference_contours[index] if index < len(reference_contours) else None
            if candidate_contour is not None and reference_contour is not None:
                shape_error = min(
                    1.0,
                    cv2.matchShapes(
                        candidate_contour,
                        reference_contour,
                        cv2.CONTOURS_MATCH_I1,
                        0.0,
                    ),
                )
            if color == "w":
                chamfer_error = _chamfer_error(candidate_shape, reference_shape)
                score = 0.58 * iou_error + 0.27 * shape_error + 0.15 * chamfer_error
            else:
                score = 0.72 * iou_error + 0.28 * shape_error
            per_piece[key] = min(per_piece.get(key, 1.0), score)
    candidates = sorted(per_piece.items(), key=lambda item: item[1])
    best_key, best_score = candidates[0]
    next_score = candidates[1][1] if len(candidates) > 1 else 1.0
    confidence = max(0.0, min(1.0, (next_score - best_score) * 4 + (0.62 - best_score)))
    return best_key, best_score, confidence, per_piece


def _resolve_piece_counts(scores: dict[tuple[int, int], dict[str, float]]) -> dict[tuple[int, int], str]:
    """Use normal chess material counts to break close per-square shape matches."""
    limits = {"P": 8, "N": 2, "B": 2, "R": 2, "Q": 1, "K": 1}
    # Keep the rook count prior weak so it cannot turn a clear rook into a
    # knight. A stronger queen limit helps correct rooks mistaken for a second
    # queen, while a visually strong promoted queen can still exceed the limit.
    overflow_costs = {"P": 0.02, "N": 0.02, "B": 0.02, "R": 0.02, "Q": 0.08, "K": 0.02}
    selected = {square: min(options, key=options.get) for square, options in scores.items()}

    def excess_cost(key: str, count: int) -> float:
        limit = limits[key[1]]
        return max(0, count - limit) * overflow_costs[key[1]]

    # Reassign the least costly ambiguous detections while the material-count
    # penalty outweighs their local shape-score difference. Promotions can still
    # exceed the normal counts when the visual match is strong.
    for _ in range(max(1, len(selected) * 4)):
        counts: dict[str, int] = {}
        for key in selected.values():
            counts[key] = counts.get(key, 0) + 1
        best_change: tuple[tuple[int, int], str] | None = None
        best_delta = 0.0
        for square, current in selected.items():
            current_count = counts.get(current, 0)
            for alternative, alternative_score in scores[square].items():
                if alternative == current or alternative[0] != current[0]:
                    continue
                alternative_count = counts.get(alternative, 0)
                delta = alternative_score - scores[square][current]
                delta += excess_cost(current, current_count - 1) - excess_cost(current, current_count)
                delta += excess_cost(alternative, alternative_count + 1) - excess_cost(alternative, alternative_count)
                if delta < best_delta:
                    best_delta = delta
                    best_change = (square, alternative)
        if best_change is None:
            break
        selected[best_change[0]] = best_change[1]
    return selected


def locate_board(image: Image.Image) -> tuple[tuple[int, int, int, int], float] | None:
    """Find an 8×8 checkerboard inside a window screenshot without a manual crop."""
    rgb = np.asarray(image.convert("RGB"))
    height, width, _ = rgb.shape
    scale = min(1.0, 360 / max(width, height))
    if scale < 1.0:
        small = cv2.resize(
            rgb,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = rgb
    small_h, small_w, _ = small.shape
    limit = min(small_w, small_h)
    min_size = max(64, round(limit * 0.18))
    max_size = limit - 2
    size_step = max(3, round(limit / 60))
    rows, cols = np.indices((8, 8), dtype=np.float32)
    parity = ((rows + cols).astype(np.int8).ravel() & 1) == 0
    parity_other = ~parity
    corner_offsets = ((0.22, 0.22), (0.78, 0.22), (0.22, 0.78), (0.78, 0.78))
    best_score = -1.0
    best_contrast = 0.0
    best_bounds: tuple[int, int, int] | None = None

    for board_size in range(min_size, max_size + 1, size_step):
        cell = board_size / 8
        stride = max(2, round(cell * 0.28))
        x_values = np.arange(0, small_w - board_size + 1, stride, dtype=np.int32)
        y_values = np.arange(0, small_h - board_size + 1, stride, dtype=np.int32)
        if not len(x_values) or not len(y_values):
            continue
        grid_x, grid_y = np.meshgrid(x_values, y_values)
        starts_x, starts_y = grid_x.ravel(), grid_y.ravel()
        for offset in range(0, len(starts_x), 384):
            sx = starts_x[offset : offset + 384]
            sy = starts_y[offset : offset + 384]
            cell_colors = np.zeros((len(sx), 8, 8, 3), dtype=np.float32)
            for ox, oy in corner_offsets:
                x_indices = sx[:, None] + ((np.arange(8) + ox) * cell).astype(np.int32)[None, :]
                y_indices = sy[:, None] + ((np.arange(8) + oy) * cell).astype(np.int32)[None, :]
                cell_colors += small[y_indices[:, :, None], x_indices[:, None, :]].astype(np.float32) * 0.25
            flat = cell_colors.reshape(len(sx), 64, 3)
            light = flat[:, parity]
            dark = flat[:, parity_other]
            light_mean = light.mean(axis=1)
            dark_mean = dark.mean(axis=1)
            contrast = np.linalg.norm(light_mean - dark_mean, axis=1)
            scatter = (
                np.linalg.norm(light - light_mean[:, None, :], axis=2).mean(axis=1)
                + np.linalg.norm(dark - dark_mean[:, None, :], axis=2).mean(axis=1)
            ) * 0.5
            scores = contrast - scatter * 1.15
            index = int(np.argmax(scores))
            if scores[index] > best_score:
                best_score = float(scores[index])
                best_contrast = float(contrast[index])
                best_bounds = (int(sx[index]), int(sy[index]), board_size)

    if best_bounds is None or best_score < 14 or best_contrast < 24:
        return None

    # Refine the coarse location and size so the crop follows the board edge.
    coarse_x, coarse_y, coarse_size = best_bounds
    stride = max(2, round(coarse_size / 8 * 0.28))
    fine_best = (best_score, coarse_x, coarse_y, coarse_size)
    fine_sizes = range(max(min_size, coarse_size - size_step), min(max_size, coarse_size + size_step) + 1, 2)
    for board_size in fine_sizes:
        cell = board_size / 8
        x0, x1 = max(0, coarse_x - stride), min(small_w - board_size, coarse_x + stride)
        y0, y1 = max(0, coarse_y - stride), min(small_h - board_size, coarse_y + stride)
        xs = np.arange(x0, x1 + 1, 2, dtype=np.int32)
        ys = np.arange(y0, y1 + 1, 2, dtype=np.int32)
        grid_x, grid_y = np.meshgrid(xs, ys)
        sx_all, sy_all = grid_x.ravel(), grid_y.ravel()
        for offset in range(0, len(sx_all), 384):
            sx = sx_all[offset : offset + 384]
            sy = sy_all[offset : offset + 384]
            cell_colors = np.zeros((len(sx), 8, 8, 3), dtype=np.float32)
            for ox, oy in corner_offsets:
                x_indices = sx[:, None] + ((np.arange(8) + ox) * cell).astype(np.int32)[None, :]
                y_indices = sy[:, None] + ((np.arange(8) + oy) * cell).astype(np.int32)[None, :]
                cell_colors += small[y_indices[:, :, None], x_indices[:, None, :]].astype(np.float32) * 0.25
            flat = cell_colors.reshape(len(sx), 64, 3)
            light = flat[:, parity]
            dark = flat[:, parity_other]
            light_mean = light.mean(axis=1)
            dark_mean = dark.mean(axis=1)
            contrast = np.linalg.norm(light_mean - dark_mean, axis=1)
            scatter = (
                np.linalg.norm(light - light_mean[:, None, :], axis=2).mean(axis=1)
                + np.linalg.norm(dark - dark_mean[:, None, :], axis=2).mean(axis=1)
            ) * 0.5
            scores = contrast - scatter * 1.15
            index = int(np.argmax(scores))
            if scores[index] > fine_best[0]:
                fine_best = (float(scores[index]), int(sx[index]), int(sy[index]), board_size)

    _, x, y, board_size = fine_best
    scale_x, scale_y = width / small_w, height / small_h
    left, top = round(x * scale_x), round(y * scale_y)
    side = round(board_size * scale_x)
    side = min(side, width - left, height - top)
    if side < 120:
        return None
    left, top, side = _refine_board_edges(rgb, left, top, side, radius=int(round(scale_x * 3)) + 2)
    return (left, top, left + side, top + side), fine_best[0]


def _refine_board_edges(
    rgb: np.ndarray, left: int, top: int, side: int, radius: int
) -> tuple[int, int, int]:
    """Snap the coarse (downscaled) board box to the real grid lines at full resolution.

    The coarse search runs on a ~360px thumbnail, so its box can be several real
    pixels off, which clips tall pieces and shifts every square. Here the 9 vertical
    and 9 horizontal grid lines are matched against the image's edge profile.
    """
    height, width = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    pad = int(side * 0.05)
    y0, y1 = max(0, top + pad), min(height, top + side - pad)
    x0, x1 = max(0, left + pad), min(width, left + side - pad)
    if y1 - y0 < 16 or x1 - x0 < 16:
        return left, top, side
    col_profile = np.abs(np.diff(gray[y0:y1, :], axis=1)).sum(axis=0)  # vertical edges
    row_profile = np.abs(np.diff(gray[:, x0:x1], axis=0)).sum(axis=1)  # horizontal edges

    def line_score(profile: np.ndarray, start: int, size: int) -> float:
        total = 0.0
        for k in range(9):
            index = int(round(start + k * size / 8)) - 1
            if not 0 <= index < len(profile):
                return -1.0
            total += float(profile[index])
        return total

    best: tuple[float, int, int, int] | None = None
    for new_side in range(max(120, side - radius), side + radius + 1):
        if new_side > min(width, height):
            continue
        sx, bx = max(
            (line_score(col_profile, x, new_side), x)
            for x in range(max(0, left - radius), min(width - new_side, left + radius) + 1)
        ) if width - new_side >= max(0, left - radius) else (-1.0, left)
        sy, by = max(
            (line_score(row_profile, y, new_side), y)
            for y in range(max(0, top - radius), min(height - new_side, top + radius) + 1)
        ) if height - new_side >= max(0, top - radius) else (-1.0, top)
        if best is None or sx + sy > best[0]:
            best = (sx + sy, bx, by, new_side)
    if best is None:
        return left, top, side
    return best[1], best[2], best[3]


def recognize_board(image: Image.Image) -> tuple[chess.Board, bool, list[tuple[int, int]]]:
    """Recognize a selected square board region and return position, orientation, and uncertain cells."""
    rgb = np.asarray(image.convert("RGB"))
    height, width, _ = rgb.shape
    if abs(width - height) / max(width, height) > 0.08:
        raise ValueError("Select the 8×8 board area only; the selection should be square.")

    templates = _load_templates()

    found: dict[tuple[int, int], tuple[str, float]] = {}
    match_scores: dict[tuple[int, int], dict[str, float]] = {}
    uncertain: list[tuple[int, int]] = []
    white_top = black_top = white_bottom = black_bottom = 0
    color_rows: dict[str, list[int]] = {"w": [], "b": []}
    for row in range(8):
        for col in range(8):
            y0, y1 = round(row * height / 8), round((row + 1) * height / 8)
            x0, x1 = round(col * width / 8), round((col + 1) * width / 8)
            tile = rgb[y0:y1, x0:x1]
            silhouette, box = _piece_silhouette(tile)
            if silhouette is None or box is None:
                continue
            color = "w" if _sample_piece_color(tile, box) else "b"
            _shape_key, _shape_score, _shape_confidence, shape_scores = _match(
                silhouette, templates, color
            )
            appearance_scores = _appearance_match(tile, color)
            scores = {
                candidate: 0.72 * appearance_scores[candidate]
                + 0.28 * shape_scores[candidate]
                for candidate in shape_scores
                if candidate in appearance_scores
            }
            if row in (0, 7):
                non_pawn = {k: v for k, v in scores.items() if k[1] != "P"}
                scores = non_pawn or scores
            ordered = sorted(scores.items(), key=lambda item: item[1])
            if not ordered:
                continue
            key, score = ordered[0]
            next_score = ordered[1][1] if len(ordered) > 1 else 1.0
            confidence = max(
                0.0,
                min(1.0, (0.40 - score) * 1.2 + (next_score - score) * 5.0),
            )
            # Geometry decides whether a piece is present; rendered source
            # sprites and silhouette shape decide its side and type.
            found[(row, col)] = (key, confidence)
            match_scores[(row, col)] = scores
            color_rows[color].append(row)
            if score > 0.34 or next_score - score < 0.025 or confidence < 0.24:
                uncertain.append((row, col))
            if row <= 1:
                white_top += color == "w"
                black_top += color == "b"
            if row >= 6:
                white_bottom += color == "w"
                black_bottom += color == "b"

    resolved = _resolve_piece_counts(match_scores)
    for square, key in resolved.items():
        previous_key, confidence = found[square]
        if key != previous_key:
            score_gap = match_scores[square][key] - match_scores[square][previous_key]
            confidence = max(0.0, confidence - max(0.0, score_gap) * 2.0)
            if confidence < 0.24:
                uncertain.append(square)
        found[square] = (key, confidence)

    if color_rows["w"] and color_rows["b"]:
        white_center = float(np.mean(color_rows["w"]))
        black_center = float(np.mean(color_rows["b"]))
        if abs(white_center - black_center) >= 0.75:
            flipped = white_center < black_center
        else:
            flipped = white_top > black_top and black_bottom > white_bottom
    else:
        flipped = white_top > black_top and black_bottom > white_bottom
    board = chess.Board(None)
    for (row, col), (key, _confidence) in found.items():
        square = chess.square(7 - col if flipped else col, row if flipped else 7 - row)
        color, piece_type = PIECE_KEYS[key]
        board.set_piece_at(square, chess.Piece(piece_type, color))
    board.turn = chess.WHITE
    board.clear_stack()
    uncertain = list(dict.fromkeys(uncertain))
    return board, flipped, uncertain
