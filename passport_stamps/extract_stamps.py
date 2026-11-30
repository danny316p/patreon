#!/usr/bin/env python3
"""Extract passport stamps from scanned pages and name each crop with OCR text.

Requires OpenCV, pytesseract, and the Tesseract OCR executable. See README.md
in this directory for installation and usage.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

try:
    import cv2
    import numpy as np
    import pytesseract
except ImportError as exc:
    missing = exc.name or "a required package"
    raise SystemExit(
        f"Missing {missing}. Install the Python requirements with: "
        "python3 -m pip install -r passport_stamps/requirements.txt"
    ) from exc


IMAGE_EXTENSIONS = {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}


def safe_filename_text(text: str, limit: int = 64) -> str:
    """Make OCR text safe and reasonably short for use in a filename."""
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text)
    text = re.sub(r"[^\w.-]", "", text, flags=re.UNICODE)
    text = re.sub(r"-{2,}", "-", text).strip(" .-_")
    return text[:limit].rstrip(" .-_")


def detect_page_rotation(image) -> tuple[int, float]:
    """Return Tesseract's clockwise page correction and orientation confidence."""
    result = pytesseract.image_to_osd(
        image, output_type=pytesseract.Output.DICT
    )
    rotation = int(result["rotate"]) % 360
    if rotation not in (0, 90, 180, 270):
        raise RuntimeError(f"Tesseract returned unsupported page rotation: {rotation}")
    return rotation, float(result["orientation_conf"])


def rotate_page(image, clockwise_degrees: int):
    """Apply a right-angle page rotation without resampling."""
    rotations = {
        0: None,
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }
    if clockwise_degrees not in rotations:
        raise ValueError("Page rotation must be 0, 90, 180, or 270 degrees.")
    code = rotations[clockwise_degrees]
    return image if code is None else cv2.rotate(image, code)


def colored_ink_mask(image):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    saturation = hsv[:, :, 1]
    otsu_threshold, _ = cv2.threshold(
        saturation, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )
    threshold = max(10, min(35, round(otsu_threshold * 0.5)))
    return cv2.inRange(hsv, (0, threshold, 35), (180, 255, 255))


def find_circular_regions(image) -> list[tuple[int, int, int, int]]:
    """Find stamp-sized circles with continuous visible borders."""
    height, width = image.shape[:2]
    minimum_dimension = min(height, width)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    enhanced = cv2.createCLAHE(
        clipLimit=2.0, tileGridSize=(8, 8)
    ).apply(gray)
    blurred = cv2.GaussianBlur(enhanced, (9, 9), 2)
    circles = cv2.HoughCircles(
        blurred,
        cv2.HOUGH_GRADIENT,
        dp=1.2,
        minDist=minimum_dimension * 0.09,
        param1=100,
        param2=40,
        minRadius=max(12, round(minimum_dimension * 0.055)),
        maxRadius=round(minimum_dimension * 0.16),
    )
    if circles is None:
        return []

    edges = cv2.Canny(enhanced, 40, 120)
    angles = np.linspace(0, 2 * math.pi, 72, endpoint=False)
    regions = []
    for center_x, center_y, radius in np.round(circles[0]).astype(int):
        supported_angles = 0
        for angle in angles:
            has_edge = False
            for radial_offset in (-2, -1, 0, 1, 2):
                x = round(center_x + (radius + radial_offset) * math.cos(angle))
                y = round(center_y + (radius + radial_offset) * math.sin(angle))
                if 0 <= x < width and 0 <= y < height and edges[y, x]:
                    has_edge = True
                    break
            supported_angles += has_edge
        if supported_angles / len(angles) < 0.78:
            continue

        diameter = 2 * (radius + 4)
        x = max(0, center_x - diameter // 2)
        y = max(0, center_y - diameter // 2)
        right = min(width, x + diameter)
        bottom = min(height, y + diameter)
        regions.append((int(x), int(y), int(right - x), int(bottom - y)))
    return regions


def find_continuous_mark_regions(image) -> list[tuple[int, int, int, int]]:
    """Group aligned ink strokes into larger signature-like regions."""
    height, width = image.shape[:2]
    minimum_dimension = min(height, width)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    block_size = max(15, round(minimum_dimension * 0.06))
    if block_size % 2 == 0:
        block_size += 1
    ink = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        block_size,
        10,
    )
    ink = cv2.morphologyEx(
        ink,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
    )

    line_size = max(9, round(minimum_dimension * 0.035))
    if line_size % 2 == 0:
        line_size += 1
    center = (line_size // 2, line_size // 2)
    radius = (line_size - 1) // 2
    minimum_area = width * height * 0.00012
    minimum_box_area = width * height * 0.0005
    maximum_box_area = width * height * 0.08
    border_margin = max(4, round(minimum_dimension * 0.01))
    candidates = []

    for angle in (0, 30, 60, 90, 120, 150):
        kernel = np.zeros((line_size, line_size), dtype=np.uint8)
        end = (
            round(center[0] + radius * math.cos(math.radians(angle))),
            round(center[1] + radius * math.sin(math.radians(angle))),
        )
        cv2.line(kernel, center, end, 1, 3)
        joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel)
        count, _, stats, _ = cv2.connectedComponentsWithStats(joined)
        for x, y, box_width, box_height, ink_area in stats[1:count]:
            box_area = box_width * box_height
            aspect_ratio = box_width / box_height
            is_signature_shaped = aspect_ratio >= 1.25 or aspect_ratio <= 0.8
            if (
                not is_signature_shaped
                or box_width < max(55, round(width * 0.06))
                or box_height < max(25, round(height * 0.025))
                or ink_area < minimum_area
                or not minimum_box_area <= box_area <= maximum_box_area
                or x < border_margin
                or y < border_margin
                or x + box_width > width - border_margin
                or y + box_height > height - border_margin
            ):
                continue
            candidates.append(
                (int(x), int(y), int(box_width), int(box_height))
            )

    regions = []
    for candidate in sorted(
        candidates, key=lambda box: box[2] * box[3], reverse=True
    ):
        x, y, box_width, box_height = candidate
        duplicate = False
        for old_x, old_y, old_width, old_height in regions:
            intersection_width = max(
                0, min(x + box_width, old_x + old_width) - max(x, old_x)
            )
            intersection_height = max(
                0, min(y + box_height, old_y + old_height) - max(y, old_y)
            )
            intersection = intersection_width * intersection_height
            if intersection / min(
                box_width * box_height, old_width * old_height
            ) >= 0.7:
                duplicate = True
                break
        if not duplicate:
            regions.append(candidate)
    return regions


def find_stamp_regions(image) -> list[tuple[int, int, int, int]]:
    """Find likely stamp and signature regions as (x, y, width, height)."""
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    page_area = width * height
    minimum_dimension = min(height, width)
    circular_regions = find_circular_regions(image)
    candidates = find_continuous_mark_regions(image)
    border_margin = max(4, round(minimum_dimension * 0.01))
    minimum_area = page_area * 0.00012
    minimum_box_area = page_area * 0.0005
    maximum_area = page_area * 0.08

    color_ink = colored_ink_mask(image)
    color_kernel_size = max(3, round(minimum_dimension * 0.01))
    if color_kernel_size % 2 == 0:
        color_kernel_size += 1
    color_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (color_kernel_size, color_kernel_size)
    )
    color_grouped = cv2.morphologyEx(
        color_ink, cv2.MORPH_CLOSE, color_kernel
    )
    color_contours, _ = cv2.findContours(
        color_grouped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    for contour in color_contours:
        x, y, box_width, box_height = cv2.boundingRect(contour)
        box_area = box_width * box_height
        if (
            box_width < 45
            or box_height < 25
            or not minimum_box_area <= box_area <= maximum_area
            or not 0.12 <= box_width / box_height <= 8.5
            or x < border_margin
            or y < border_margin
            or x + box_width > width - border_margin
            or y + box_height > height - border_margin
            or box_width > width * 0.4
            or box_height > height * 0.4
        ):
            continue
        candidates.append((x, y, box_width, box_height))

    for threshold in (65, 80, 95, 110, 125):
        dark_ink = cv2.threshold(
            gray, threshold, 255, cv2.THRESH_BINARY_INV
        )[1]
        for kernel_fraction in (0.004, 0.008):
            kernel_size = max(3, round(minimum_dimension * kernel_fraction))
            if kernel_size % 2 == 0:
                kernel_size += 1
            kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (kernel_size, kernel_size)
            )
            grouped = cv2.morphologyEx(dark_ink, cv2.MORPH_CLOSE, kernel)
            count, _, stats, _ = cv2.connectedComponentsWithStats(grouped)
            for x, y, box_width, box_height, ink_area in stats[1:count]:
                box_area = box_width * box_height
                aspect_ratio = box_width / box_height
                if (
                    box_width < 45
                    or box_height < 25
                    or ink_area < minimum_area
                    or not minimum_box_area <= box_area <= maximum_area
                    or x < border_margin
                    or y < border_margin
                    or x + box_width > width - border_margin
                    or y + box_height > height - border_margin
                    or box_width > width * 0.45
                    or box_height > height * 0.4
                    or not 0.12 <= aspect_ratio <= 8.5
                ):
                    continue
                candidates.append(
                    (int(x), int(y), int(box_width), int(box_height))
                )

    adaptive_size = max(15, round(minimum_dimension * 0.06))
    if adaptive_size % 2 == 0:
        adaptive_size += 1
    local_ink = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        adaptive_size,
        10,
    )
    local_ink = cv2.morphologyEx(
        local_ink,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
    )
    kernel_size = max(3, round(minimum_dimension * 0.008))
    if kernel_size % 2 == 0:
        kernel_size += 1
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (kernel_size, kernel_size)
    )
    grouped = cv2.morphologyEx(local_ink, cv2.MORPH_CLOSE, kernel)
    count, _, stats, _ = cv2.connectedComponentsWithStats(grouped)
    for x, y, box_width, box_height, ink_area in stats[1:count]:
        box_area = box_width * box_height
        aspect_ratio = box_width / box_height
        if (
            box_width < 45
            or box_height < 25
            or ink_area < minimum_area
            or not minimum_box_area <= box_area <= maximum_area
            or x < border_margin
            or y < border_margin
            or x + box_width > width - border_margin
            or y + box_height > height - border_margin
            or box_width > width * 0.4
            or box_height > height * 0.4
            or not 0.12 <= aspect_ratio <= 8.5
        ):
            continue
        candidates.append(
            (int(x), int(y), int(box_width), int(box_height))
        )

    # Keep one enclosing region per mark when different thresholds find it at
    # slightly different sizes, without joining neighboring stamps/signatures.
    regions = list(circular_regions)
    for candidate in sorted(
        candidates, key=lambda box: box[2] * box[3], reverse=True
    ):
        x, y, box_width, box_height = candidate
        duplicate = False
        for old_x, old_y, old_width, old_height in regions:
            intersection_width = max(
                0, min(x + box_width, old_x + old_width) - max(x, old_x)
            )
            intersection_height = max(
                0, min(y + box_height, old_y + old_height) - max(y, old_y)
            )
            intersection = intersection_width * intersection_height
            union = (
                box_width * box_height
                + old_width * old_height
                - intersection
            )
            smaller_overlap = intersection / min(
                box_width * box_height, old_width * old_height
            )
            if smaller_overlap >= 0.7 or (union and intersection / union >= 0.65):
                duplicate = True
                break
        if not duplicate:
            regions.append(candidate)
    return sorted(regions, key=lambda box: (box[1], box[0]))


def expand_region(
    region: tuple[int, int, int, int],
    image_width: int,
    image_height: int,
    padding: float,
) -> tuple[int, int, int, int]:
    x, y, width, height = region
    pad_x = round(width * padding)
    pad_y = round(height * padding)
    left = max(0, x - pad_x)
    top = max(0, y - pad_y)
    right = min(image_width, x + width + pad_x)
    bottom = min(image_height, y + height + pad_y)
    return left, top, right, bottom


def stamp_shape_mask(image, region, padding: float):
    """Build a filled silhouette around dark or colored stamp/signature ink."""
    height, width = image.shape[:2]
    left, top, right, bottom = expand_region(region, width, height, padding)
    crop = image[top:bottom, left:right]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    otsu_threshold, _ = cv2.threshold(
        gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )
    threshold = max(70, min(155, round(otsu_threshold * 0.75)))
    dark_ink = cv2.threshold(
        gray, threshold, 255, cv2.THRESH_BINARY_INV
    )[1]
    adaptive_size = max(15, round(min(gray.shape[:2]) * 0.2))
    if adaptive_size % 2 == 0:
        adaptive_size += 1
    local_ink = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        adaptive_size,
        10,
    )
    colored_ink = colored_ink_mask(crop)
    local_ink = cv2.bitwise_or(
        cv2.bitwise_or(dark_ink, local_ink), colored_ink
    )
    if cv2.countNonZero(local_ink) == 0:
        return None

    close_size = max(3, round(min(local_ink.shape[:2]) * 0.04))
    if close_size % 2 == 0:
        close_size += 1
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (close_size, close_size)
    )
    grouped = cv2.morphologyEx(local_ink, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(
        grouped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    if not contours:
        return None
    mask = cv2.drawContours(
        np.zeros_like(local_ink), contours, -1, 255, thickness=cv2.FILLED
    )
    points = cv2.findNonZero(local_ink)
    hull = cv2.convexHull(points)
    hull_mask = cv2.drawContours(
        np.zeros_like(local_ink), [hull], -1, 255, thickness=cv2.FILLED
    )
    if cv2.countNonZero(mask) < cv2.countNonZero(hull_mask) * 0.45:
        return hull_mask
    return mask


def rotate_crop(crop, clockwise_degrees: float, mask=None):
    """Rotate a crop clockwise without clipping its corners."""
    angle = clockwise_degrees % 360
    if angle == 0:
        return crop, mask
    if angle in (90, 180, 270):
        rotation_codes = {
            90: cv2.ROTATE_90_CLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_COUNTERCLOCKWISE,
        }
        code = rotation_codes[angle]
        rotated_crop = cv2.rotate(crop, code)
        rotated_mask = cv2.rotate(mask, code) if mask is not None else None
        return rotated_crop, rotated_mask

    height, width = crop.shape[:2]
    radians = math.radians(angle)
    cosine = abs(math.cos(radians))
    sine = abs(math.sin(radians))
    output_width = max(1, math.ceil(width * cosine + height * sine - 1e-9))
    output_height = max(1, math.ceil(height * cosine + width * sine - 1e-9))
    center = ((width - 1) / 2, (height - 1) / 2)
    matrix = cv2.getRotationMatrix2D(center, -angle, 1)
    matrix[0, 2] += (output_width - 1) / 2 - center[0]
    matrix[1, 2] += (output_height - 1) / 2 - center[1]
    rotated_crop = cv2.warpAffine(
        crop,
        matrix,
        (output_width, output_height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    rotated_mask = None
    if mask is not None:
        rotated_mask = cv2.warpAffine(
            mask,
            matrix,
            (output_width, output_height),
            flags=cv2.INTER_NEAREST,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        )
    return rotated_crop, rotated_mask


def read_stamp_rotation(index: int, total: int) -> float:
    while True:
        entered = input(
            f"Clockwise rotation in degrees for stamp {index}/{total} "
            "(Enter for 0): "
        ).strip()
        if not entered:
            return 0
        try:
            return float(entered)
        except ValueError:
            print("Enter a number of degrees, such as 90 or -15.")


def select_regions(image, automatic=None) -> list:
    if automatic:
        preview = image.copy()
        for index, (x, y, width, height) in enumerate(automatic, start=1):
            cv2.rectangle(
                preview, (x, y), (x + width, y + height), (0, 0, 255), 2
            )
            cv2.putText(
                preview,
                str(index),
                (x, max(20, y - 5)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 0, 255),
                2,
            )
        cv2.imshow("Automatic candidates - press any key to continue", preview)
        cv2.waitKey(0)
        cv2.destroyAllWindows()
        print(
            "The numbered boxes were only a preview. In the selection window, "
            "draw a box around every region you want to keep."
        )
    else:
        print("In the selection window, draw a box around each stamp or signature.")
    print(
        "For each region, hold the left mouse button and drag from one corner "
        "to the opposite corner, then release. Press Enter or Space to finish "
        "that box and start another. Press Esc when all regions are selected."
    )
    selected = cv2.selectROIs(
        "Draw regions: drag with left mouse; Enter/Space = next; Esc = done",
        image,
        showCrosshair=True,
        fromCenter=False,
        printNotice=False,
    )
    cv2.destroyAllWindows()
    return [tuple(map(int, region)) for region in selected if region[2] and region[3]]


def ocr_text(crop, language: str) -> str:
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    scale = max(1, round(1200 / max(gray.shape)))
    if scale > 1:
        gray = cv2.resize(
            gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
        )
    return pytesseract.image_to_string(
        gray, config="--psm 11", lang=language
    ).strip()


def unique_output_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.jpg"
    suffix = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{suffix}.jpg"
        suffix += 1
    return candidate


def extract_page(
    image_path: Path,
    output_dir: Path,
    padding: float,
    manual: bool,
    review: bool,
    language: str,
    rotation: float,
    rotate_each: bool,
    jpeg_quality: int = 100,
    page_rotation: int | None = None,
    detect_orientation: bool = True,
) -> int:
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"Could not read image: {image_path}")
    if page_rotation is None and detect_orientation:
        try:
            page_rotation, orientation_confidence = detect_page_rotation(image)
        except pytesseract.TesseractError as exc:
            print(
                f"Warning: page orientation could not be determined for "
                f"{image_path.name}; continuing without page rotation: {exc}",
                file=sys.stderr,
            )
            page_rotation = 0
        else:
            if orientation_confidence < 1:
                print(
                    f"Warning: page orientation confidence is low for "
                    f"{image_path.name} ({orientation_confidence:.1f}); "
                    "continuing without page rotation.",
                    file=sys.stderr,
                )
                page_rotation = 0
            elif page_rotation:
                print(
                    f"Detected page orientation: rotate {page_rotation} "
                    f"degrees clockwise ({image_path.name})."
                )
    if page_rotation is not None:
        image = rotate_page(image, page_rotation)
    height, width = image.shape[:2]
    if manual:
        regions = select_regions(image)
    else:
        regions = find_stamp_regions(image)
        if review:
            regions = select_regions(image, regions)
    if not regions:
        print(f"No stamp regions selected or detected in {image_path.name}.")
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    for index, region in enumerate(regions, start=1):
        left, top, right, bottom = expand_region(region, width, height, padding)
        crop = image[top:bottom, left:right]
        mask = stamp_shape_mask(image, region, padding)
        stamp_rotation = (
            read_stamp_rotation(index, len(regions)) if rotate_each else rotation
        )
        crop, mask = rotate_crop(crop, stamp_rotation, mask)
        if mask is not None:
            crop[mask == 0] = (255, 255, 255)
        text = safe_filename_text(ocr_text(crop, language))
        name_parts = [image_path.stem, f"mark-{index:02d}"]
        if text:
            name_parts.append(text)
        if stamp_rotation % 360:
            name_parts.append(f"rotated-{stamp_rotation:g}deg")
        output_path = unique_output_path(output_dir, "-".join(name_parts))
        if not cv2.imwrite(
            str(output_path),
            crop,
            [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality],
        ):
            raise RuntimeError(f"Could not save stamp image: {output_path}")
        print(f"Saved {output_path.name}")
        saved += 1
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input",
        type=Path,
        help="A scanned page image or a directory of scanned page images.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Directory for extracted JPGs (default: INPUT/passport_stamps).",
    )
    parser.add_argument(
        "--padding",
        type=float,
        default=0.04,
        help="Extra crop margin as a fraction of stamp size (default: 0.04).",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        default=100,
        help="JPEG output quality from 1 to 100 (default: 100).",
    )
    orientation_options = parser.add_mutually_exclusive_group()
    orientation_options.add_argument(
        "--page-rotation",
        type=int,
        choices=(0, 90, 180, 270),
        help="Set page rotation clockwise, overriding automatic orientation detection.",
    )
    orientation_options.add_argument(
        "--no-page-orientation",
        action="store_true",
        help="Skip automatic page orientation detection.",
    )
    selection_options = parser.add_mutually_exclusive_group()
    selection_options.add_argument(
        "--manual",
        action="store_true",
        help="Select stamp regions manually instead of using automatic detection.",
    )
    selection_options.add_argument(
        "--review",
        action="store_true",
        help="Preview automatic candidates, then select the regions to extract.",
    )
    parser.add_argument(
        "--rotation",
        type=float,
        default=0,
        help="Rotate every extracted stamp clockwise by this many degrees.",
    )
    parser.add_argument(
        "--rotate-each",
        action="store_true",
        help="Prompt for a clockwise rotation angle for each stamp.",
    )
    parser.add_argument(
        "--tesseract-cmd",
        help="Path to the Tesseract executable, if it is not on PATH.",
    )
    parser.add_argument(
        "--lang",
        default="eng",
        help="Tesseract language code(s), such as eng or eng+fra (default: eng).",
    )
    args = parser.parse_args()

    if not 0 <= args.padding <= 0.5:
        parser.error("--padding must be between 0 and 0.5")
    if not 1 <= args.jpeg_quality <= 100:
        parser.error("--jpeg-quality must be between 1 and 100")
    if args.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = args.tesseract_cmd
    if not args.input.exists():
        parser.error(f"Input does not exist: {args.input}")
    if args.input.is_file():
        images = [args.input]
        default_output = args.input.parent / "passport_stamps"
    elif args.input.is_dir():
        images = sorted(
            path
            for path in args.input.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
        )
        default_output = args.input / "passport_stamps"
    else:
        parser.error(f"Input is neither a file nor a directory: {args.input}")
    if not images:
        parser.error(f"No supported image files found in {args.input}")

    output_dir = args.output or default_output
    try:
        count = sum(
            extract_page(
                image,
                output_dir,
                args.padding,
                args.manual,
                args.review,
                args.lang,
                args.rotation,
                args.rotate_each,
                args.jpeg_quality,
                args.page_rotation,
                not args.no_page_orientation,
            )
            for image in images
        )
    except (OSError, RuntimeError, pytesseract.TesseractNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(
        f"Extracted {count} stamp/signature mark(s) from {len(images)} page(s) "
        f"into {output_dir}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
