from pathlib import Path

import cv2


# ---------------------------------------------------------------------------
# Image and output settings
# ---------------------------------------------------------------------------
# Crop every numbered JPG in this folder. The source images are named 001.jpg,
# 002.jpg, 003.jpg, etc. The image number is used in the output crop filename.
IMAGE_PATTERN = "[0-9][0-9][0-9].jpg"

# Serial crops are saved here. Old PNG crops in this folder are removed before
# each run so old filenames do not mix with the current output format.
OUTPUT_DIR = Path("serial_crops")
CLEAR_OUTPUT_DIR = True


# ---------------------------------------------------------------------------
# Manual grid settings
# ---------------------------------------------------------------------------
# ROWS/COLS: number of labels to crop for normal full-sheet images.
ROWS = 6
COLS = 9

# GRID_X/GRID_Y: top-left pixel of the first label in the grid.
GRID_X = 679
GRID_Y = 67

# LABEL_W/LABEL_H: width and height of one full label in pixels.
LABEL_W = 184
LABEL_H = 307

# GAP_X/GAP_Y: empty space between labels in pixels.
GAP_X = 11
GAP_Y = 10


# Optional: skip known empty label positions.
# Use 1-based row and column numbers: (row, col).
SKIP_CELLS_BY_IMAGE = {
    "001": {(6, 9)},
    "003": {(1, 1)},
    "005": {(6, 9)},
    "006": {(1, 1), (6, 9)},
    "007": {(1, 1), (6, 1), (6, 2), (6, 3), (6, 4), (6, 5), (6, 9)},
    "008": {(1, 1)},
}


# Optional: use manual full-label boxes for images that are not a regular grid.
# Format: image number: [(row, col, x, y, width, height), ...]
MANUAL_LABEL_BOXES_BY_IMAGE = {
    "012": [
        (1, 1, 1076, 513, 184, 307),
        (1, 2, 1278, 494, 184, 307),
        (1, 3, 1501, 508, 184, 307),
        (1, 4, 1689, 489, 184, 307),
    ],
}


# ---------------------------------------------------------------------------
# Serial crop area inside each label
# ---------------------------------------------------------------------------
# These are percentages of one label, written as values from 0.0 to 1.0.
# The current values crop the "SERIAL NUMBER" header and the serial text,
# while staying above the QR code.
SERIAL_X1 = 0.18
SERIAL_Y1 = 0.32
SERIAL_X2 = 0.84
SERIAL_Y2 = 0.43


# Optional: serial crop percentages for images that need slightly different
# tuning. Format: image number: (x1, y1, x2, y2)
SERIAL_CROP_BY_IMAGE = {
    "012": (0.18, 0.30, 0.84, 0.405),
}


SCRIPT_DIR = Path(__file__).resolve().parent


def percent_to_pixel(value: float, size: int) -> int:
    return int(round(value * size))


def validate_percentages(name: str, percentages) -> None:
    x1, y1, x2, y2 = percentages
    values = {
        f"{name}_X1": x1,
        f"{name}_Y1": y1,
        f"{name}_X2": x2,
        f"{name}_Y2": y2,
    }

    for value_name, value in values.items():
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"{value_name} must be between 0.0 and 1.0. Got {value}.")

    if x2 <= x1:
        raise ValueError(f"{name}_X2 must be greater than {name}_X1.")

    if y2 <= y1:
        raise ValueError(f"{name}_Y2 must be greater than {name}_Y1.")


def validate_serial_percentages() -> None:
    validate_percentages("SERIAL", (SERIAL_X1, SERIAL_Y1, SERIAL_X2, SERIAL_Y2))

    for image_num, percentages in SERIAL_CROP_BY_IMAGE.items():
        validate_percentages(f"SERIAL_CROP_BY_IMAGE[{image_num}]", percentages)


def clear_output_dir(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    if not CLEAR_OUTPUT_DIR:
        return

    for old_crop in output_dir.glob("*.png"):
        old_crop.unlink()


def crop_serial_from_label(label_crop, percentages):
    serial_x1_percent, serial_y1_percent, serial_x2_percent, serial_y2_percent = percentages
    label_h, label_w = label_crop.shape[:2]

    serial_x1 = percent_to_pixel(serial_x1_percent, label_w)
    serial_y1 = percent_to_pixel(serial_y1_percent, label_h)
    serial_x2 = percent_to_pixel(serial_x2_percent, label_w)
    serial_y2 = percent_to_pixel(serial_y2_percent, label_h)

    return label_crop[serial_y1:serial_y2, serial_x1:serial_x2]


def save_serial_crop(image, output_dir: Path, image_num: str, row: int, col: int, box):
    image_h, image_w = image.shape[:2]
    label_x1, label_y1, label_w, label_h = box
    label_x2 = label_x1 + label_w
    label_y2 = label_y1 + label_h

    if (
        label_x1 < 0
        or label_y1 < 0
        or label_x2 > image_w
        or label_y2 > image_h
    ):
        print(
            "WARNING: Skipping out-of-bounds label "
            f"{image_num}_{row:02d}_{col:02d} "
            f"({label_x1}, {label_y1}, {label_x2}, {label_y2})."
        )
        return 0

    # Crop the full label first, then crop the serial area inside it.
    label_crop = image[label_y1:label_y2, label_x1:label_x2]
    serial_percentages = SERIAL_CROP_BY_IMAGE.get(
        image_num,
        (SERIAL_X1, SERIAL_Y1, SERIAL_X2, SERIAL_Y2),
    )
    serial_crop = crop_serial_from_label(label_crop, serial_percentages)

    output_name = f"{image_num}_{row:02d}_{col:02d}.png"
    output_path = output_dir / output_name

    if not cv2.imwrite(str(output_path), serial_crop):
        raise RuntimeError(f"Failed to save crop: {output_path}")

    return 1


def crop_manual_boxes(image, output_dir: Path, image_num: str) -> int:
    crop_count = 0

    for row, col, label_x, label_y, label_w, label_h in MANUAL_LABEL_BOXES_BY_IMAGE[image_num]:
        crop_count += save_serial_crop(
            image,
            output_dir,
            image_num,
            row,
            col,
            (label_x, label_y, label_w, label_h),
        )

    return crop_count


def crop_grid(image, output_dir: Path, image_num: str) -> int:
    crop_count = 0
    skip_cells = SKIP_CELLS_BY_IMAGE.get(image_num, set())

    for row in range(1, ROWS + 1):
        for col in range(1, COLS + 1):
            if (row, col) in skip_cells:
                continue

            label_x = GRID_X + (col - 1) * (LABEL_W + GAP_X)
            label_y = GRID_Y + (row - 1) * (LABEL_H + GAP_Y)

            crop_count += save_serial_crop(
                image,
                output_dir,
                image_num,
                row,
                col,
                (label_x, label_y, LABEL_W, LABEL_H),
            )

    return crop_count


def main() -> int:
    validate_serial_percentages()

    output_dir = SCRIPT_DIR / OUTPUT_DIR
    clear_output_dir(output_dir)

    image_paths = sorted(SCRIPT_DIR.glob(IMAGE_PATTERN))
    if not image_paths:
        print(f"ERROR: No images found for pattern: {IMAGE_PATTERN}")
        return 1

    total_images = 0
    crop_count = 0

    for image_path in image_paths:
        image_num = image_path.stem
        image = cv2.imread(str(image_path))
        if image is None:
            print(f"ERROR: Could not load image: {image_path}")
            continue

        total_images += 1

        if image_num in MANUAL_LABEL_BOXES_BY_IMAGE:
            crop_count += crop_manual_boxes(image, output_dir, image_num)
        else:
            crop_count += crop_grid(image, output_dir, image_num)

    print(f"Done. Processed {total_images} images.")
    print(f"Saved {crop_count} serial crops to: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
