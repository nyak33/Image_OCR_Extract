# Phase 1: Serial Cropper

This phase only crops the serial-number area from each label image.

It does not do OCR, QR decoding, GUI work, or PDF handling.

## Setup

```powershell
python -m pip install -r requirements.txt
```

## Data Safety

Raw label scans, PDFs, serial-number spreadsheets, generated crops, OCR review JSON, and CSV exports are local working data. They are ignored by Git so private production serial numbers and customer files are not published accidentally.

## Usage

### Batch Crop

1. Put your label sheet JPG images in this folder.
2. Open `crop_serials_manual.py`.
3. Make sure the images are named with numbers only, such as:

```text
001.jpg
002.jpg
003.jpg
```

4. Adjust the grid values near the top of the script:
   - `ROWS`
   - `COLS`
   - `GRID_X`
   - `GRID_Y`
   - `LABEL_W`
   - `LABEL_H`
   - `GAP_X`
   - `GAP_Y`
5. Adjust skip or special page settings if needed:
   - `SKIP_CELLS_BY_IMAGE`
   - `MANUAL_LABEL_BOXES_BY_IMAGE`
6. Adjust the serial crop percentages:
   - `SERIAL_X1`
   - `SERIAL_Y1`
   - `SERIAL_X2`
   - `SERIAL_Y2`
   - `SERIAL_CROP_BY_IMAGE`
7. Run:

```powershell
python crop_serials_manual.py
```

The script creates a `serial_crops/` folder and saves files in this format:

```text
ImageNum_RowNum_ColNum.png
```

Examples:

```text
001_01_01.png
001_01_02.png
002_06_09.png
```

## Tuning Notes

Start by adjusting the full label grid first. Once each full label position is correct, tune the serial crop percentages.

The percentage values are measured inside each label:

- `0.0` means the left or top edge.
- `1.0` means the right or bottom edge.

For example, `SERIAL_Y1 = 0.32` starts the serial crop around 32% down from the top of the label.

Use `SKIP_CELLS_BY_IMAGE` for missing label positions on a mostly normal grid.

Use `MANUAL_LABEL_BOXES_BY_IMAGE` for pages that are not a normal grid.

## GUI Review

## Page Count Review GUI

Run:

```powershell
python review_page_sticker_counts_gui.py
```

This GUI shows each numbered JPG and PDF page so you can confirm how many stickers are on that page.

You can also tick missing sticker positions in a `6 x 9` row/column grid. For example, if row 6 column 9 is missing, tick `R06` / `C09`.

The page count review is saved here:

```text
page_sticker_counts.json
```

Use this before adjusting crop rules when the physical sticker count and crop count do not match.

## Crop Review GUI

Run:

```powershell
python crop_serials_review_gui.py
```

The GUI lets you review each crop one by one.

Buttons:

- `OK`: saves the current crop, marks it OK, and moves to the next crop.
- `Not OK`: marks the crop as not OK and stays on it so you can adjust it.
- `Save Crop`: saves the current adjusted crop without moving.
- `Apply To Image`: applies the current crop percentages to every crop from the same JPG.
- `Reset Crop`: resets the sliders back to the default crop for that image.
- `Save All`: saves every crop using the current reviewed settings.

The GUI saves review settings in:

```text
serial_crop_review.json
```

Crop images are still saved in:

```text
serial_crops/
```

## OCR Review GUI

Before manual review, you can OCR all crops and cross-reference them against the 120k serial list:

```powershell
python ocr_serial_review_gui.py --cross-ref
```

Exact matches from the 120k list are marked `high_confidence`. Items that do not exactly match the list are kept for manual review.

Run:

```powershell
python ocr_serial_review_gui.py
```

This GUI shows each serial crop image, runs OCR, and puts the generated serial number in an editable text box.

Workflow:

1. Check the crop preview.
2. Check the generated serial number below it.
3. If it is correct and exists in the 120k list, click `OK`.
4. If it is wrong, edit the serial number text, then click `OK`.
5. After reviewing everything, click `Save All CSV`.

Useful buttons:

- `Cross-Ref All`: OCRs every crop and checks each result against the 120k serial list.
- `OCR Again`: reruns OCR for the current crop.
- `OK`: accepts the current serial only if it matches the 120k list.
- `Not OK`: keeps the crop in the manual review list.
- `Save All CSV`: exports all results to CSV.

The CSV is saved here:

```text
Output/serial_numbers.csv
```

The OCR review progress is saved here:

```text
serial_ocr_review.json
```

If you close the OCR GUI mid-review, it saves your current item and resumes after the last crop you clicked `OK` on. `high_confidence` crops are skipped during manual review.
