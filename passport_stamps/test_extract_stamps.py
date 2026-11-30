import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from extract_stamps import (
    expand_region,
    extract_page,
    find_circular_regions,
    find_continuous_mark_regions,
    find_stamp_regions,
    rotate_crop,
    rotate_page,
    safe_filename_text,
    select_regions,
    stamp_shape_mask,
)


class FilenameTests(unittest.TestCase):
    def test_sanitizes_ocr_text_for_filenames(self):
        self.assertEqual(
            safe_filename_text("  PARIS / 12:34\nFRANCE? "),
            "PARIS-1234-FRANCE",
        )

    def test_limits_ocr_text_length(self):
        self.assertEqual(safe_filename_text("A" * 100), "A" * 64)

    def test_empty_ocr_text_stays_empty(self):
        self.assertEqual(safe_filename_text(" \n "), "")


class CropTests(unittest.TestCase):
    def test_padding_is_clipped_to_image_boundaries(self):
        self.assertEqual(
            expand_region((2, 4, 20, 10), 100, 100, 0.1),
            (0, 3, 24, 15),
        )

    def test_padding_zero_preserves_region(self):
        self.assertEqual(
            expand_region((12, 14, 20, 10), 100, 100, 0),
            (12, 14, 32, 24),
        )

    def test_clockwise_rotation_preserves_full_crop(self):
        image = np.zeros((20, 40, 3), dtype=np.uint8)
        image[0, 39] = (255, 0, 0)
        rotated, _ = rotate_crop(image, 90)
        self.assertEqual(rotated.shape[:2], (40, 20))
        self.assertEqual(rotated[39, 19, 0], 255)

    def test_page_rotation_uses_pixel_preserving_right_angle_turn(self):
        image = np.zeros((20, 40, 3), dtype=np.uint8)
        image[0, 39] = (255, 0, 0)
        rotated = rotate_page(image, 90)
        self.assertEqual(rotated.shape[:2], (40, 20))
        self.assertEqual(rotated[39, 19, 0], 255)

    def test_detects_coherent_circular_stamp_border(self):
        image = np.full((600, 700, 3), 245, dtype=np.uint8)
        stamp_ink = (110, 110, 110)
        cv2.circle(image, (220, 200), 70, stamp_ink, 5)
        cv2.putText(
            image,
            "ENTRY",
            (180, 205),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            stamp_ink,
            2,
        )

        circles = find_circular_regions(image)
        regions = find_stamp_regions(image)

        self.assertTrue(
            any(
                x <= 220 <= x + width and y <= 200 <= y + height
                for x, y, width, height in circles
            ),
            f"No circular border detected: {circles}",
        )
        self.assertTrue(
            any(
                x <= 220 <= x + width and y <= 200 <= y + height
                for x, y, width, height in regions
            ),
            f"No stamp region covers the circular border: {regions}",
        )

    def test_groups_aligned_signature_strokes_into_one_region(self):
        image = np.full((800, 1100, 3), 245, dtype=np.uint8)
        ink = (65, 65, 65)
        strokes = [
            [[180, 370], [220, 290], [245, 405], [285, 305], [315, 365]],
            [[325, 360], [365, 290], [390, 400], [430, 305], [465, 360]],
            [[475, 355], [515, 285], [540, 395], [580, 300], [600, 355]],
        ]
        for stroke in strokes:
            cv2.polylines(
                image, [np.array(stroke, dtype=np.int32)], False, ink, 5
            )

        regions = find_continuous_mark_regions(image)

        matching = [
            (x, y, width, height)
            for x, y, width, height in regions
            if x <= 180 and x + width >= 590 and y <= 285 and y + height >= 400
        ]
        self.assertEqual(
            len(matching),
            1,
            f"Expected one region joining signature strokes: {regions}",
        )

    def test_circular_stamp_is_not_mistaken_for_a_continuous_signature(self):
        image = np.full((800, 1100, 3), 245, dtype=np.uint8)
        cv2.circle(image, (400, 350), 70, (65, 65, 65), 5)

        self.assertEqual(find_continuous_mark_regions(image), [])

    def test_selection_instructions_explain_mouse_and_keyboard_controls(self):
        image = np.full((100, 100, 3), 255, dtype=np.uint8)
        selected = np.array([[10, 15, 30, 40]], dtype=np.int32)
        output = StringIO()
        with (
            patch("extract_stamps.cv2.selectROIs", return_value=selected) as select,
            patch("extract_stamps.cv2.destroyAllWindows"),
            redirect_stdout(output),
        ):
            regions = select_regions(image)

        self.assertEqual(regions, [(10, 15, 30, 40)])
        self.assertIn("left mouse button", output.getvalue())
        self.assertIn("Enter or Space", output.getvalue())
        self.assertIn("Esc", output.getvalue())
        self.assertIs(select.call_args.kwargs["printNotice"], False)

    def test_review_explains_preview_boxes_are_not_preselected(self):
        image = np.full((100, 100, 3), 255, dtype=np.uint8)
        automatic = [(20, 20, 30, 30)]
        output = StringIO()
        with (
            patch("extract_stamps.cv2.imshow"),
            patch("extract_stamps.cv2.waitKey", return_value=0),
            patch("extract_stamps.cv2.selectROIs", return_value=np.empty((0, 4), dtype=np.int32)),
            patch("extract_stamps.cv2.destroyAllWindows"),
            redirect_stdout(output),
        ):
            select_regions(image, automatic)

        self.assertIn("only a preview", output.getvalue())
        self.assertIn("every region you want to keep", output.getvalue())

    def test_irregular_stamp_mask_follows_ink_silhouette(self):
        image = np.full((600, 700, 3), 255, dtype=np.uint8)
        color = (210, 220, 225)
        outline = np.array(
            [[250, 200], [370, 200], [370, 320], [340, 320],
             [340, 250], [280, 250], [280, 320], [250, 320]],
            dtype=np.int32,
        )
        cv2.fillPoly(image, [outline], color)
        region = find_stamp_regions(image)[0]
        _, _, width, height = region
        mask = stamp_shape_mask(image, region, 0)

        self.assertEqual(mask.shape, (height, width))
        self.assertEqual(mask[height // 4, width // 2], 255)
        self.assertEqual(mask[3 * height // 4, width // 2], 0)

    def test_groups_fragmented_ink_within_one_stamp(self):
        image = np.full((600, 700, 3), 255, dtype=np.uint8)
        color = (210, 220, 225)
        cv2.ellipse(image, (350, 300), (100, 70), 0, 0, 300, color, 8)
        cv2.putText(
            image, "ENTRY", (315, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2
        )

        regions = find_stamp_regions(image)

        self.assertEqual(len(regions), 1)

    def test_mask_includes_inside_of_an_incomplete_round_stamp(self):
        image = np.full((600, 700, 3), 255, dtype=np.uint8)
        color = (210, 220, 225)
        cv2.ellipse(image, (350, 300), (100, 70), 0, 0, 300, color, 8)
        region = find_stamp_regions(image)[0]
        _, _, width, height = region
        mask = stamp_shape_mask(image, region, 0)

        self.assertEqual(mask[height // 2, width // 2], 255)

    def test_detects_dark_grayscale_stamps_and_signatures(self):
        image = np.full((1000, 1200, 3), 245, dtype=np.uint8)
        stamp_color = (100, 100, 100)
        cv2.circle(image, (300, 300), 70, stamp_color, 5)
        cv2.circle(image, (700, 300), 70, stamp_color, 5)
        cv2.putText(
            image, "ARRIVAL", (255, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
            stamp_color, 2,
        )
        cv2.putText(
            image, "EXIT", (655, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
            stamp_color, 2,
        )
        signature_color = (110, 110, 110)
        cv2.polylines(
            image,
            [np.array([[200, 600], [235, 550], [245, 640], [285, 570],
                       [330, 620], [370, 580]], dtype=np.int32)],
            False,
            signature_color,
            4,
        )
        cv2.polylines(
            image,
            [np.array([[650, 600], [700, 550], [710, 640], [750, 570],
                       [800, 620], [840, 580]], dtype=np.int32)],
            False,
            signature_color,
            4,
        )

        regions = find_stamp_regions(image)

        for expected_center in ((300, 300), (700, 300), (285, 595), (735, 595)):
            self.assertTrue(
                any(
                    x <= expected_center[0] <= x + width
                    and y <= expected_center[1] <= y + height
                    for x, y, width, height in regions
                ),
                f"No detected region covers {expected_center}: {regions}",
            )

    def test_detects_faint_gray_stamp_and_signature_on_patterned_page(self):
        image = np.full((900, 1100, 3), 245, dtype=np.uint8)
        pale_pattern = (238, 238, 238)
        for y in range(40, 860, 35):
            cv2.circle(image, (45, y), 8, pale_pattern, 1)

        faint_ink = (205, 205, 205)
        cv2.circle(image, (350, 300), 55, faint_ink, 4)
        cv2.putText(
            image,
            "ENTRY",
            (318, 308),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            faint_ink,
            2,
        )
        cv2.polylines(
            image,
            [np.array([[600, 560], [650, 505], [665, 605], [720, 535],
                       [780, 585], [835, 520]], dtype=np.int32)],
            False,
            faint_ink,
            4,
        )

        regions = find_stamp_regions(image)

        self.assertTrue(
            any(x <= 350 <= x + width and y <= 300 <= y + height for x, y, width, height in regions),
            f"No region found for faint stamp: {regions}",
        )
        self.assertTrue(
            any(x <= 720 <= x + width and y <= 560 <= y + height for x, y, width, height in regions),
            f"No region found for faint signature: {regions}",
        )


class ExtractionTests(unittest.TestCase):
    def test_detects_colored_stamp_and_saves_ocr_named_jpg(self):
        image = np.full((800, 1000, 3), 255, dtype=np.uint8)
        cv2.rectangle(image, (200, 160), (400, 440), (180, 0, 0), 12)
        self.assertEqual(len(find_stamp_regions(image)), 1)

        with tempfile.TemporaryDirectory() as directory:
            page_path = Path(directory) / "page.jpg"
            output_dir = Path(directory) / "stamps"
            self.assertTrue(cv2.imwrite(str(page_path), image))
            with patch("extract_stamps.ocr_text", return_value="PARIS 2025"):
                count = extract_page(
                    page_path,
                    output_dir,
                    0.04,
                    False,
                    False,
                    "eng",
                    0,
                    False,
                    detect_orientation=False,
                )

            self.assertEqual(count, 1)
            output_path = output_dir / "page-mark-01-PARIS-2025.jpg"
            self.assertTrue(output_path.is_file())
            saved = cv2.imread(str(output_path))
            self.assertIsNotNone(saved)
            region = find_stamp_regions(cv2.imread(str(page_path)))[0]
            left, top, right, bottom = expand_region(region, 1000, 800, 0.04)
            self.assertEqual(saved.shape[:2], (bottom - top, right - left))

            reviewed_output = Path(directory) / "reviewed"
            with (
                patch(
                    "extract_stamps.select_regions",
                    return_value=[(210, 170, 190, 260)],
                ) as select,
                patch("extract_stamps.ocr_text", return_value="PARIS 2025"),
            ):
                reviewed_count = extract_page(
                    page_path,
                    reviewed_output,
                    0.04,
                    False,
                    True,
                    "eng",
                    0,
                    False,
                    detect_orientation=False,
                )

            self.assertEqual(reviewed_count, 1)
            select.assert_called_once()
            self.assertTrue(
                (reviewed_output / "page-mark-01-PARIS-2025.jpg").is_file()
            )

    def test_detected_page_orientation_is_applied_before_region_detection(self):
        image = np.full((800, 1000, 3), 255, dtype=np.uint8)
        cv2.rectangle(image, (200, 160), (400, 440), (180, 0, 0), 12)

        with tempfile.TemporaryDirectory() as directory:
            page_path = Path(directory) / "rotated-page.jpg"
            self.assertTrue(cv2.imwrite(str(page_path), image))
            with (
                patch("extract_stamps.detect_page_rotation", return_value=(90, 8)),
                patch(
                    "extract_stamps.find_stamp_regions",
                    wraps=find_stamp_regions,
                ) as detect_regions,
                patch("extract_stamps.ocr_text", return_value="PARIS"),
            ):
                count = extract_page(
                    page_path,
                    Path(directory) / "stamps",
                    0,
                    False,
                    False,
                    "eng",
                    0,
                    False,
                )

        self.assertEqual(count, 1)
        detected_image = detect_regions.call_args.args[0]
        self.assertEqual(detected_image.shape[:2], (1000, 800))


if __name__ == "__main__":
    unittest.main()
