import csv
import json
import re
import sys
import tkinter as tk
from collections import Counter
from itertools import product
from pathlib import Path
from tkinter import messagebox, ttk

import cv2

import crop_serials_manual as cropper
from crop_serials_review_gui import build_crop_items, photo_from_bgr

try:
    import pytesseract
except ImportError:
    pytesseract = None

try:
    from openpyxl import load_workbook
except ImportError:
    load_workbook = None


OCR_REVIEW_FILE = cropper.SCRIPT_DIR / "serial_ocr_review.json"
CROP_REVIEW_FILE = cropper.SCRIPT_DIR / "serial_crop_review.json"
MASTER_SERIAL_LIST_PATH = cropper.SCRIPT_DIR / "Serial_Number_List_120k Nos.xlsx"
OUTPUT_DIR = cropper.SCRIPT_DIR / "Output"
CSV_PATH = OUTPUT_DIR / "serial_numbers.csv"

CROP_PREVIEW_SCALE = 5.0
OCR_WHITELIST_CONFIG = "-c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
OCR_VARIANTS = [
    # Keep the original OCR path first so the manual review text stays familiar.
    (0.40, 6, "otsu", f"--psm 7 {OCR_WHITELIST_CONFIG}"),
    (0.30, 6, "otsu", f"--psm 7 {OCR_WHITELIST_CONFIG}"),
    (0.30, 6, "otsu", f"--psm 8 {OCR_WHITELIST_CONFIG}"),
    (0.40, 6, "adaptive", f"--psm 7 {OCR_WHITELIST_CONFIG}"),
    (0.40, 6, "otsu", f"--psm 8 {OCR_WHITELIST_CONFIG}"),
    (0.40, 6, "otsu", f"--psm 13 {OCR_WHITELIST_CONFIG}"),
    (0.00, 5, "otsu", f"--psm 7 {OCR_WHITELIST_CONFIG}"),
    (0.00, 5, "otsu", f"--psm 8 {OCR_WHITELIST_CONFIG}"),
]
AMBIGUOUS_CHAR_SWAPS = {
    "S": "5",
    "5": "S",
    "B": "8",
    "8": "B",
}
SERIAL_PATTERN = re.compile(r"^[A-Z0-9]{10}$")
ACCEPTED_STATUSES = {"ok", "high_confidence"}


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    for key, value in default.items():
        data.setdefault(key, value)

    return data


def save_json(path: Path, data: dict) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def is_valid_serial(serial: str) -> bool:
    return SERIAL_PATTERN.fullmatch(serial) is not None


def clean_serial_text(text: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", text.upper())
    cleaned = cleaned.replace("SERIALNUMBER", "")
    cleaned = cleaned.replace("SERIAL", "")
    cleaned = cleaned.replace("NUMBER", "")
    return cleaned


def load_master_serials(path: Path = MASTER_SERIAL_LIST_PATH) -> set[str]:
    if not path.exists() or load_workbook is None:
        return set()

    workbook = load_workbook(path, read_only=True, data_only=True)
    worksheet = workbook.active
    serials = set()

    try:
        for row in worksheet.iter_rows(values_only=True):
            for value in row:
                if value is None:
                    continue

                serial = clean_serial_text(str(value))
                if is_valid_serial(serial):
                    serials.add(serial)
    finally:
        workbook.close()

    return serials


def reference_match_status(serial: str, master_serials: set[str]) -> str:
    if not is_valid_serial(serial):
        return "invalid_format"

    if not master_serials:
        return "no_reference_list"

    if serial in master_serials:
        return "match"

    return "not_in_list"


def ambiguous_master_matches(serial: str, master_serials: set[str]) -> list[str]:
    if not master_serials or not is_valid_serial(serial):
        return []

    choices = [
        (character, AMBIGUOUS_CHAR_SWAPS[character])
        if character in AMBIGUOUS_CHAR_SWAPS
        else (character,)
        for character in serial
    ]

    matches = {
        "".join(candidate)
        for candidate in product(*choices)
        if "".join(candidate) in master_serials
    }
    return sorted(matches)


def update_reference_fields(item_data: dict, serial: str, master_serials: set[str]) -> tuple[str, list[str]]:
    reference_status = reference_match_status(serial, master_serials)
    ambiguous_matches = ambiguous_master_matches(serial, master_serials)

    item_data["reference_status"] = (
        "ambiguous_master_matches"
        if len(ambiguous_matches) > 1
        else reference_status
    )
    item_data["ambiguous_matches"] = ambiguous_matches if len(ambiguous_matches) > 1 else []
    return reference_status, ambiguous_matches


def prune_ocr_items_to_current(ocr_data: dict, items) -> int:
    """Remove saved OCR records for crop positions that no longer exist."""
    current_keys = {item.key for item in items}
    saved_items = ocr_data.setdefault("items", {})
    stale_keys = [key for key in saved_items if key not in current_keys]

    for key in stale_keys:
        saved_items.pop(key, None)

    if ocr_data.get("last_key") not in current_keys:
        ocr_data["last_key"] = ""

    if ocr_data.get("last_ok_key") not in current_keys:
        ocr_data["last_ok_key"] = ""

    return len(stale_keys)


def get_crop_percentages(item, crop_review_data: dict) -> list[float]:
    item_data = crop_review_data.get("items", {}).get(item.key, {})
    if "percentages" in item_data:
        return [float(value) for value in item_data["percentages"]]

    image_defaults = crop_review_data.get("image_defaults", {})
    if item.image_num in image_defaults:
        return [float(value) for value in image_defaults[item.image_num]]

    if item.image_num in cropper.SERIAL_CROP_BY_IMAGE:
        return [float(value) for value in cropper.SERIAL_CROP_BY_IMAGE[item.image_num]]

    return [
        cropper.SERIAL_X1,
        cropper.SERIAL_Y1,
        cropper.SERIAL_X2,
        cropper.SERIAL_Y2,
    ]


def crop_serial_for_item(item, image, percentages: list[float]):
    label_x, label_y, label_w, label_h = item.box
    label_crop = image[label_y : label_y + label_h, label_x : label_x + label_w]
    return cropper.crop_serial_from_label(label_crop, percentages)


def prepare_ocr_image(gray, y_start_percent: float, scale: int, mode: str):
    roi = gray[int(gray.shape[0] * y_start_percent) :, :]
    enlarged = cv2.resize(
        roi,
        None,
        fx=scale,
        fy=scale,
        interpolation=cv2.INTER_CUBIC,
    )

    if mode == "adaptive":
        return cv2.adaptiveThreshold(
            enlarged,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            9,
        )

    enlarged = cv2.GaussianBlur(enlarged, (3, 3), 0)
    _, thresholded = cv2.threshold(
        enlarged,
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU,
    )
    return thresholded


def iter_ocr_candidates(serial_crop):
    if pytesseract is None:
        return

    gray = cv2.cvtColor(serial_crop, cv2.COLOR_BGR2GRAY)
    seen = set()

    for y_start_percent, scale, mode, config in OCR_VARIANTS:
        processed = prepare_ocr_image(gray, y_start_percent, scale, mode)
        serial = clean_serial_text(pytesseract.image_to_string(processed, config=config))
        if serial and serial not in seen:
            seen.add(serial)
            yield serial

    fallback_config = "--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    fallback_text = pytesseract.image_to_string(gray, config=fallback_config)
    candidates = []
    for line in fallback_text.splitlines():
        serial = clean_serial_text(line)
        if serial and serial not in seen:
            seen.add(serial)
            candidates.append(serial)

    for serial in sorted(candidates, key=len, reverse=True):
        yield serial


def ocr_serial_crop(serial_crop, master_serials: set[str] | None = None) -> str:
    candidates = []

    for serial in iter_ocr_candidates(serial_crop):
        candidates.append(serial)
        if master_serials:
            matches = ambiguous_master_matches(serial, master_serials)
            if len(matches) == 1:
                return matches[0]
        elif is_valid_serial(serial):
            return serial

    if not candidates:
        return ""

    return candidates[0]


def run_cross_reference_pass(
    items,
    crop_review_data: dict,
    ocr_data: dict,
    master_serials: set[str],
    progress_callback=None,
) -> Counter:
    summary = Counter()
    image_cache = {}
    ocr_results = {}
    preserve_ok_keys = set()
    prune_ocr_items_to_current(ocr_data, items)

    for index, item in enumerate(items, start=1):
        if progress_callback:
            progress_callback(index, len(items), item.key)

        data = ocr_data["items"].setdefault(item.key, {})
        existing_serial = data.get("serial_number", "")
        existing_reference_status = reference_match_status(existing_serial, master_serials)
        if data.get("status") == "ok" and existing_reference_status == "match":
            data["reference_status"] = existing_reference_status
            ocr_results[item.key] = existing_serial
            preserve_ok_keys.add(item.key)
            continue

        image = image_cache.get(item.image_path)
        if image is None:
            image = cv2.imread(str(item.image_path))
            if image is None:
                data["status"] = "needs_review"
                data["reference_status"] = "image_load_error"
                summary["image_load_error"] += 1
                continue
            image_cache[item.image_path] = image

        percentages = get_crop_percentages(item, crop_review_data)
        serial_crop = crop_serial_for_item(item, image, percentages)
        serial = ocr_serial_crop(serial_crop, master_serials)
        ocr_results[item.key] = serial

    matched_serial_counts = Counter(
        serial
        for serial in ocr_results.values()
        if master_serials and serial in master_serials
    )

    for item in items:
        data = ocr_data["items"].setdefault(item.key, {})
        serial = ocr_results.get(item.key, data.get("serial_number", ""))

        data["serial_number"] = serial
        reference_status, ambiguous_matches = update_reference_fields(data, serial, master_serials)

        if item.key in preserve_ok_keys:
            data["status"] = "ok"
            summary["ok"] += 1
        elif len(ambiguous_matches) > 1:
            data["status"] = "needs_review_ambiguous"
            summary["ambiguous_master_matches"] += 1
        elif reference_status == "match" and matched_serial_counts[serial] == 1:
            data["status"] = "high_confidence"
            summary["high_confidence"] += 1
        elif reference_status == "match":
            data["status"] = "needs_review_duplicate"
            summary["needs_review_duplicate"] += 1
        else:
            data["status"] = "needs_review"
            summary[reference_status] += 1

    ocr_data["cross_reference_done"] = True
    ocr_data["master_serial_count"] = len(master_serials)
    save_json(OCR_REVIEW_FILE, ocr_data)
    return summary


class SerialOCRReviewApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Serial OCR Review")
        self.root.geometry("900x620")
        self.root.minsize(760, 560)

        self.items = build_crop_items()
        if not self.items:
            messagebox.showerror("No Crops", "No crop positions found.")
            self.root.destroy()
            return

        self.crop_review_data = load_json(CROP_REVIEW_FILE, {"items": {}, "image_defaults": {}})
        self.ocr_data = load_json(
            OCR_REVIEW_FILE,
            {
                "items": {},
                "last_key": "",
                "last_ok_key": "",
                "cross_reference_done": False,
            },
        )
        self.item_index_by_key = {
            item.key: index for index, item in enumerate(self.items)
        }
        if prune_ocr_items_to_current(self.ocr_data, self.items):
            save_json(OCR_REVIEW_FILE, self.ocr_data)
        self.master_serials = load_master_serials()
        self.index = 0
        self.has_loaded_item = False
        self.image_cache_path = None
        self.image_cache = None
        self.crop_photo = None
        self.serial_var = tk.StringVar()

        self.build_ui()
        self.bind_keys()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.load_item(self.find_resume_index())

        if pytesseract is None:
            messagebox.showwarning(
                "OCR Unavailable",
                "pytesseract is not installed. You can still type serial numbers manually.",
            )

    def build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        top = ttk.Frame(self.root, padding=(12, 10))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)

        self.title_label = ttk.Label(top, text="", font=("Segoe UI", 14, "bold"))
        self.title_label.grid(row=0, column=0, sticky="w")

        self.progress_label = ttk.Label(top, text="")
        self.progress_label.grid(row=1, column=0, sticky="w", pady=(4, 0))

        self.status_label = ttk.Label(top, text="")
        self.status_label.grid(row=0, column=1, rowspan=2, sticky="e")

        preview_frame = ttk.LabelFrame(self.root, text="Crop Preview", padding=12)
        preview_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
        preview_frame.columnconfigure(0, weight=1)
        preview_frame.rowconfigure(0, weight=1)

        self.crop_preview = ttk.Label(preview_frame, anchor="center")
        self.crop_preview.grid(row=0, column=0, sticky="nsew")

        entry_frame = ttk.LabelFrame(self.root, text="Serial Number", padding=12)
        entry_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        entry_frame.columnconfigure(0, weight=1)

        self.serial_entry = ttk.Entry(
            entry_frame,
            textvariable=self.serial_var,
            font=("Consolas", 18),
            justify="center",
        )
        self.serial_entry.grid(row=0, column=0, sticky="ew")

        buttons = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        buttons.grid(row=3, column=0, sticky="ew")
        for col in range(8):
            buttons.columnconfigure(col, weight=1)

        ttk.Button(buttons, text="Previous", command=self.previous_item).grid(
            row=0, column=0, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="Next", command=self.next_item).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="OCR Again", command=self.ocr_again).grid(
            row=0, column=2, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="Cross-Ref All", command=self.cross_ref_all).grid(
            row=0, column=3, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="Not OK", command=self.mark_not_ok).grid(
            row=0, column=4, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="OK", command=self.mark_ok).grid(
            row=0, column=5, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="Save Progress", command=self.save_current).grid(
            row=0, column=6, sticky="ew", padx=4
        )
        ttk.Button(buttons, text="Save All CSV", command=self.save_all_csv).grid(
            row=0, column=7, sticky="ew", padx=4
        )

        self.message_label = ttk.Label(self.root, text="", padding=(12, 0, 12, 10))
        self.message_label.grid(row=4, column=0, sticky="ew")

    def bind_keys(self) -> None:
        self.root.bind("<Left>", lambda _event: self.previous_item())
        self.root.bind("<Right>", lambda _event: self.next_item())
        self.root.bind("<Return>", lambda _event: self.mark_ok())
        self.root.bind("<Control-s>", lambda _event: self.save_all_csv())

    def find_resume_index(self) -> int:
        last_ok_key = self.ocr_data.get("last_ok_key", "")
        last_ok_status = self.ocr_data["items"].get(last_ok_key, {}).get("status")
        if last_ok_status != "ok":
            last_ok_key = ""
            self.ocr_data["last_ok_key"] = ""

        if not last_ok_key:
            ok_indexes = [
                self.item_index_by_key[key]
                for key, data in self.ocr_data["items"].items()
                if data.get("status") == "ok" and key in self.item_index_by_key
            ]
            if ok_indexes:
                last_ok_key = self.items[max(ok_indexes)].key
                self.ocr_data["last_ok_key"] = last_ok_key
                save_json(OCR_REVIEW_FILE, self.ocr_data)

        if not last_ok_key:
            return self.find_next_review_index(-1)

        start_index = self.item_index_by_key.get(last_ok_key, -1) + 1
        if start_index >= len(self.items):
            return len(self.items) - 1

        for index in range(start_index, len(self.items)):
            item = self.items[index]
            status = self.ocr_data["items"].get(item.key, {}).get("status")
            if status not in ACCEPTED_STATUSES:
                return index

        return min(start_index, len(self.items) - 1)

    def find_next_review_index(self, start_index: int) -> int:
        for index in range(start_index + 1, len(self.items)):
            item = self.items[index]
            status = self.ocr_data["items"].get(item.key, {}).get("status")
            if status not in ACCEPTED_STATUSES:
                return index

        return min(max(start_index, 0), len(self.items) - 1)

    def find_previous_review_index(self, start_index: int) -> int:
        for index in range(start_index - 1, -1, -1):
            item = self.items[index]
            status = self.ocr_data["items"].get(item.key, {}).get("status")
            if status not in ACCEPTED_STATUSES:
                return index

        return max(min(start_index, len(self.items) - 1), 0)

    def load_image(self, image_path: Path):
        if self.image_cache_path == image_path and self.image_cache is not None:
            return self.image_cache

        image = cv2.imread(str(image_path))
        if image is None:
            raise RuntimeError(f"Could not load image: {image_path}")

        self.image_cache_path = image_path
        self.image_cache = image
        return image

    def get_serial_crop(self, item):
        image = self.load_image(item.image_path)
        percentages = get_crop_percentages(item, self.crop_review_data)
        return crop_serial_for_item(item, image, percentages)

    def get_item_data(self, item) -> dict:
        return self.ocr_data["items"].setdefault(item.key, {})

    def load_item(self, index: int) -> None:
        if self.has_loaded_item:
            self.save_current(silent=True)

        self.index = max(0, min(index, len(self.items) - 1))

        item = self.items[self.index]
        item_data = self.get_item_data(item)
        serial_crop = self.get_serial_crop(item)
        self.ocr_data["last_key"] = item.key

        if "serial_number" not in item_data:
            serial = ocr_serial_crop(serial_crop, self.master_serials)
            item_data["serial_number"] = serial
            item_data["reference_status"] = reference_match_status(serial, self.master_serials)
            item_data["status"] = (
                "high_confidence"
                if item_data["reference_status"] == "match"
                else "needs_review"
            )

        save_json(OCR_REVIEW_FILE, self.ocr_data)

        self.serial_var.set(item_data.get("serial_number", ""))
        self.update_preview(serial_crop)
        self.update_header()
        self.serial_entry.focus_set()
        self.serial_entry.selection_range(0, tk.END)
        self.has_loaded_item = True

    def update_preview(self, serial_crop) -> None:
        if serial_crop.size == 0:
            self.message_label.configure(text="Current crop is empty.")
            return

        self.crop_photo = photo_from_bgr(serial_crop, CROP_PREVIEW_SCALE)
        self.crop_preview.configure(image=self.crop_photo)

    def update_header(self) -> None:
        item = self.items[self.index]
        item_data = self.get_item_data(item)
        ok_count = sum(
            1
            for saved_item in self.items
            if self.ocr_data["items"].get(saved_item.key, {}).get("status")
            in ACCEPTED_STATUSES
        )
        review_count = sum(
            1
            for saved_item in self.items
            if self.ocr_data["items"].get(saved_item.key, {}).get("status")
            not in ACCEPTED_STATUSES
        )

        self.title_label.configure(text=f"{item.key}.png")
        self.progress_label.configure(
            text=(
                f"Item {self.index + 1} of {len(self.items)}  |  "
                f"Accepted {ok_count}/{len(self.items)}  |  "
                f"Needs review {review_count}"
            )
        )
        self.status_label.configure(
            text=self.item_status_text(item_data)
        )

    def item_status_text(self, item_data: dict) -> str:
        text = (
            f"Status: {item_data.get('status', 'new')}  |  "
            f"Reference: {item_data.get('reference_status', 'unchecked')}"
        )
        ambiguous_matches = item_data.get("ambiguous_matches") or []
        if ambiguous_matches:
            text += f"  |  Options: {', '.join(ambiguous_matches[:4])}"
        return text

    def current_serial(self) -> str:
        return clean_serial_text(self.serial_var.get())

    def save_current(self, silent: bool = False) -> None:
        if not hasattr(self, "items") or not self.items:
            return

        item = self.items[self.index]
        item_data = self.get_item_data(item)
        item_data["serial_number"] = self.current_serial()
        update_reference_fields(item_data, item_data["serial_number"], self.master_serials)
        item_data.setdefault("status", "edited")
        self.ocr_data["last_key"] = item.key
        save_json(OCR_REVIEW_FILE, self.ocr_data)

        if not silent:
            self.message_label.configure(text=f"Saved progress for {item.key}.")
            self.update_header()

    def mark_ok(self) -> None:
        item = self.items[self.index]
        item_data = self.get_item_data(item)
        serial = self.current_serial()
        reference_status, ambiguous_matches = update_reference_fields(
            item_data,
            serial,
            self.master_serials,
        )

        if self.master_serials and reference_status != "match":
            item_data["serial_number"] = serial
            item_data["status"] = "needs_review"
            self.ocr_data["last_key"] = item.key
            save_json(OCR_REVIEW_FILE, self.ocr_data)
            self.message_label.configure(
                text=(
                    "This serial is not a valid match in the 120k list. "
                    "Please amend it before clicking OK."
                )
            )
            self.update_header()
            self.serial_entry.focus_set()
            self.serial_entry.selection_range(0, tk.END)
            return

        item_data["serial_number"] = serial
        item_data["reference_status"] = reference_status
        item_data["status"] = "ok"
        self.ocr_data["last_key"] = item.key
        self.ocr_data["last_ok_key"] = item.key
        save_json(OCR_REVIEW_FILE, self.ocr_data)
        self.message_label.configure(text=f"OK: {item.key} = {item_data['serial_number']}")
        self.next_item()

    def mark_not_ok(self) -> None:
        item = self.items[self.index]
        item_data = self.get_item_data(item)
        item_data["serial_number"] = self.current_serial()
        update_reference_fields(item_data, item_data["serial_number"], self.master_serials)
        item_data["status"] = "not_ok"
        self.ocr_data["last_key"] = item.key
        save_json(OCR_REVIEW_FILE, self.ocr_data)
        self.message_label.configure(text="Marked Not OK. Edit the serial number, then click OK.")
        self.update_header()
        self.serial_entry.focus_set()
        self.serial_entry.selection_range(0, tk.END)

    def ocr_again(self) -> None:
        item = self.items[self.index]
        serial_crop = self.get_serial_crop(item)
        serial = ocr_serial_crop(serial_crop, self.master_serials)
        self.serial_var.set(serial)
        item_data = self.get_item_data(item)
        item_data["serial_number"] = serial
        reference_status, ambiguous_matches = update_reference_fields(
            item_data,
            serial,
            self.master_serials,
        )
        item_data["status"] = (
            "high_confidence"
            if reference_status == "match" and len(ambiguous_matches) <= 1
            else "needs_review_ambiguous"
            if len(ambiguous_matches) > 1
            else "needs_review"
        )
        self.ocr_data["last_key"] = item.key
        save_json(OCR_REVIEW_FILE, self.ocr_data)
        self.message_label.configure(text=f"OCR result refreshed for {item.key}.")
        self.update_header()
        self.serial_entry.focus_set()
        self.serial_entry.selection_range(0, tk.END)

    def cross_ref_all(self) -> None:
        if not self.master_serials:
            messagebox.showwarning(
                "Reference List Missing",
                "Could not load the 120k serial list, so cross-reference cannot run.",
            )
            return

        self.save_current(silent=True)
        self.message_label.configure(text="Running OCR cross-reference. Please wait...")
        self.root.update_idletasks()

        summary = run_cross_reference_pass(
            self.items,
            self.crop_review_data,
            self.ocr_data,
            self.master_serials,
        )

        self.message_label.configure(
            text=(
                f"Cross-ref done. High confidence: {summary['high_confidence']}; "
                f"manual OK kept: {summary['ok']}; "
                f"needs review: {sum(value for key, value in summary.items() if key not in ACCEPTED_STATUSES)}."
            )
        )
        self.load_item(self.find_resume_index())

    def on_close(self) -> None:
        self.save_current(silent=True)
        self.root.destroy()

    def previous_item(self) -> None:
        self.load_item(self.find_previous_review_index(self.index))

    def next_item(self) -> None:
        self.load_item(self.find_next_review_index(self.index))

    def csv_rows(self) -> list[dict]:
        rows = []

        for item in self.items:
            item_data = self.get_item_data(item)

            if "serial_number" not in item_data:
                serial_crop = self.get_serial_crop(item)
                item_data["serial_number"] = ocr_serial_crop(serial_crop, self.master_serials)
                reference_status, ambiguous_matches = update_reference_fields(
                    item_data,
                    item_data["serial_number"],
                    self.master_serials,
                )
                item_data["status"] = (
                    "high_confidence"
                    if reference_status == "match" and len(ambiguous_matches) <= 1
                    else "needs_review_ambiguous"
                    if len(ambiguous_matches) > 1
                    else "needs_review"
                )

            rows.append(
                {
                    "image_num": item.image_num,
                    "row_num": f"{item.row:02d}",
                    "col_num": f"{item.col:02d}",
                    "crop_file": item.output_name,
                    "serial_number": item_data.get("serial_number", ""),
                    "status": item_data.get("status", ""),
                    "reference_status": item_data.get("reference_status", ""),
                }
            )

        save_json(OCR_REVIEW_FILE, self.ocr_data)
        return rows

    def save_all_csv(self) -> None:
        self.save_current(silent=True)
        rows = self.csv_rows()
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        with CSV_PATH.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(
                file,
                fieldnames=[
                    "image_num",
                    "row_num",
                    "col_num",
                    "crop_file",
                    "serial_number",
                    "status",
                    "reference_status",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)

        self.message_label.configure(text=f"Saved CSV: {CSV_PATH}")
        messagebox.showinfo("CSV Saved", f"Saved {len(rows)} serial numbers to:\n{CSV_PATH}")
        self.update_header()


def run_cross_reference_cli() -> int:
    items = build_crop_items()
    crop_review_data = load_json(CROP_REVIEW_FILE, {"items": {}, "image_defaults": {}})
    ocr_data = load_json(
        OCR_REVIEW_FILE,
        {
            "items": {},
            "last_key": "",
            "last_ok_key": "",
            "cross_reference_done": False,
        },
    )
    master_serials = load_master_serials()

    if not master_serials:
        print(f"ERROR: Could not load master serial list: {MASTER_SERIAL_LIST_PATH}")
        return 1

    print(f"Loaded {len(master_serials)} master serials.")
    print(f"OCR/cross-referencing {len(items)} crop images...")

    def progress(index: int, total: int, key: str) -> None:
        if index == 1 or index == total or index % 50 == 0:
            print(f"{index}/{total}: {key}")

    summary = run_cross_reference_pass(
        items,
        crop_review_data,
        ocr_data,
        master_serials,
        progress_callback=progress,
    )

    needs_review = sum(
        value for key, value in summary.items() if key not in ACCEPTED_STATUSES
    )
    print("Done.")
    print(f"High confidence: {summary['high_confidence']}")
    print(f"Manual OK kept: {summary['ok']}")
    print(f"Needs review: {needs_review}")
    for key in sorted(summary):
        if key not in ACCEPTED_STATUSES:
            print(f"{key}: {summary[key]}")

    return 0


def main() -> int:
    if "--cross-ref" in sys.argv or "--precheck" in sys.argv:
        return run_cross_reference_cli()

    root = tk.Tk()
    SerialOCRReviewApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
