import base64
import json
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk

import cv2

import crop_serials_manual as cropper


REVIEW_FILE = cropper.SCRIPT_DIR / "serial_crop_review.json"
LABEL_PREVIEW_SCALE = 2.0
CROP_PREVIEW_SCALE = 5.0


@dataclass(frozen=True)
class CropItem:
    image_num: str
    image_path: Path
    row: int
    col: int
    box: tuple[int, int, int, int]

    @property
    def key(self) -> str:
        return f"{self.image_num}_{self.row:02d}_{self.col:02d}"

    @property
    def output_name(self) -> str:
        return f"{self.key}.png"


def build_crop_items() -> list[CropItem]:
    items = []

    for image_path in sorted(cropper.SCRIPT_DIR.glob(cropper.IMAGE_PATTERN)):
        image_num = image_path.stem

        if image_num in cropper.MANUAL_LABEL_BOXES_BY_IMAGE:
            for row, col, label_x, label_y, label_w, label_h in cropper.MANUAL_LABEL_BOXES_BY_IMAGE[image_num]:
                items.append(
                    CropItem(
                        image_num=image_num,
                        image_path=image_path,
                        row=row,
                        col=col,
                        box=(label_x, label_y, label_w, label_h),
                    )
                )
            continue

        skip_cells = cropper.SKIP_CELLS_BY_IMAGE.get(image_num, set())
        for row in range(1, cropper.ROWS + 1):
            for col in range(1, cropper.COLS + 1):
                if (row, col) in skip_cells:
                    continue

                label_x = cropper.GRID_X + (col - 1) * (cropper.LABEL_W + cropper.GAP_X)
                label_y = cropper.GRID_Y + (row - 1) * (cropper.LABEL_H + cropper.GAP_Y)
                items.append(
                    CropItem(
                        image_num=image_num,
                        image_path=image_path,
                        row=row,
                        col=col,
                        box=(label_x, label_y, cropper.LABEL_W, cropper.LABEL_H),
                    )
                )

    return items


def load_review_data() -> dict:
    if not REVIEW_FILE.exists():
        return {"items": {}, "image_defaults": {}}

    with REVIEW_FILE.open("r", encoding="utf-8") as file:
        data = json.load(file)

    data.setdefault("items", {})
    data.setdefault("image_defaults", {})
    return data


def save_review_data(data: dict) -> None:
    with REVIEW_FILE.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def prune_review_items_to_current(data: dict, items: list[CropItem]) -> int:
    current_keys = {item.key for item in items}
    saved_items = data.setdefault("items", {})
    stale_keys = [key for key in saved_items if key not in current_keys]

    for key in stale_keys:
        saved_items.pop(key, None)

    return len(stale_keys)


def photo_from_bgr(image, scale: float = 1.0) -> tk.PhotoImage:
    if scale != 1.0:
        height, width = image.shape[:2]
        image = cv2.resize(
            image,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_NEAREST if scale > 1 else cv2.INTER_AREA,
        )

    success, encoded = cv2.imencode(".png", image)
    if not success:
        raise RuntimeError("Could not encode preview image.")

    data = base64.b64encode(encoded.tobytes()).decode("ascii")
    return tk.PhotoImage(data=data, format="png")


class SerialCropReviewApp:
    def __init__(self, root: tk.Tk):
        cropper.validate_serial_percentages()

        self.root = root
        self.root.title("Serial Crop Review")
        self.root.geometry("1180x760")
        self.root.minsize(980, 680)

        self.items = build_crop_items()
        if not self.items:
            messagebox.showerror("No Images", "No JPG images found to review.")
            self.root.destroy()
            return

        self.review_data = load_review_data()
        if prune_review_items_to_current(self.review_data, self.items):
            save_review_data(self.review_data)
        self.index = 0
        self.image_cache_path = None
        self.image_cache = None
        self.is_loading_sliders = False
        self.is_dirty = False

        self.slider_vars = {
            "x1": tk.DoubleVar(),
            "y1": tk.DoubleVar(),
            "x2": tk.DoubleVar(),
            "y2": tk.DoubleVar(),
        }
        self.value_labels = {}
        self.label_photo = None
        self.crop_photo = None

        self.build_ui()
        self.bind_keys()
        self.load_item(0)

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

        body = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left_panel = ttk.LabelFrame(body, text="Full Label Preview")
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left_panel.columnconfigure(0, weight=1)
        left_panel.rowconfigure(0, weight=1)

        self.label_preview = ttk.Label(left_panel, anchor="center")
        self.label_preview.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        right_panel = ttk.LabelFrame(body, text="Serial Crop Preview")
        right_panel.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right_panel.columnconfigure(0, weight=1)
        right_panel.rowconfigure(0, weight=1)

        self.crop_preview = ttk.Label(right_panel, anchor="center")
        self.crop_preview.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        controls = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        controls.grid(row=2, column=0, sticky="ew")
        controls.columnconfigure(0, weight=1)
        controls.columnconfigure(1, weight=1)

        slider_frame = ttk.LabelFrame(controls, text="Crop Percentages")
        slider_frame.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        slider_frame.columnconfigure(1, weight=1)

        self.add_slider(slider_frame, 0, "X1", "x1")
        self.add_slider(slider_frame, 1, "Y1", "y1")
        self.add_slider(slider_frame, 2, "X2", "x2")
        self.add_slider(slider_frame, 3, "Y2", "y2")

        button_frame = ttk.LabelFrame(controls, text="Review")
        button_frame.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        for col in range(4):
            button_frame.columnconfigure(col, weight=1)

        ttk.Button(button_frame, text="Previous", command=self.previous_item).grid(
            row=0, column=0, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="Next", command=self.next_item).grid(
            row=0, column=1, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="OK", command=self.mark_ok).grid(
            row=0, column=2, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="Not OK", command=self.mark_not_ok).grid(
            row=0, column=3, sticky="ew", padx=5, pady=5
        )

        ttk.Button(button_frame, text="Save Crop", command=self.save_current_crop).grid(
            row=1, column=0, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="Apply To Image", command=self.apply_to_image).grid(
            row=1, column=1, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="Reset Crop", command=self.reset_crop).grid(
            row=1, column=2, sticky="ew", padx=5, pady=5
        )
        ttk.Button(button_frame, text="Save All", command=self.save_all_crops).grid(
            row=1, column=3, sticky="ew", padx=5, pady=5
        )

        self.message_label = ttk.Label(button_frame, text="")
        self.message_label.grid(row=2, column=0, columnspan=4, sticky="w", padx=5, pady=(8, 5))

    def add_slider(self, parent, row: int, label: str, key: str) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=4)

        slider = tk.Scale(
            parent,
            from_=0.0,
            to=1.0,
            resolution=0.001,
            orient="horizontal",
            variable=self.slider_vars[key],
            command=lambda _value: self.on_slider_change(),
            length=360,
            showvalue=False,
        )
        slider.grid(row=row, column=1, sticky="ew", padx=8, pady=4)

        value_label = ttk.Label(parent, text="0.000", width=7)
        value_label.grid(row=row, column=2, sticky="e", padx=8, pady=4)
        self.value_labels[key] = value_label

    def bind_keys(self) -> None:
        self.root.bind("<Left>", lambda _event: self.previous_item())
        self.root.bind("<Right>", lambda _event: self.next_item())
        self.root.bind("<Return>", lambda _event: self.mark_ok())
        self.root.bind("n", lambda _event: self.mark_not_ok())
        self.root.bind("s", lambda _event: self.save_current_crop())

    def get_default_percentages(self, item: CropItem) -> list[float]:
        image_default = self.review_data["image_defaults"].get(item.image_num)
        if image_default:
            return [float(value) for value in image_default]

        if item.image_num in cropper.SERIAL_CROP_BY_IMAGE:
            return [float(value) for value in cropper.SERIAL_CROP_BY_IMAGE[item.image_num]]

        return [
            cropper.SERIAL_X1,
            cropper.SERIAL_Y1,
            cropper.SERIAL_X2,
            cropper.SERIAL_Y2,
        ]

    def get_item_percentages(self, item: CropItem) -> list[float]:
        item_data = self.review_data["items"].get(item.key, {})
        if "percentages" in item_data:
            return [float(value) for value in item_data["percentages"]]

        return self.get_default_percentages(item)

    def get_current_percentages(self) -> list[float]:
        return [
            self.slider_vars["x1"].get(),
            self.slider_vars["y1"].get(),
            self.slider_vars["x2"].get(),
            self.slider_vars["y2"].get(),
        ]

    def set_sliders(self, percentages: list[float]) -> None:
        self.is_loading_sliders = True
        for key, value in zip(("x1", "y1", "x2", "y2"), percentages):
            self.slider_vars[key].set(value)
        self.is_loading_sliders = False
        self.update_value_labels()

    def update_value_labels(self) -> None:
        for key, value_label in self.value_labels.items():
            value_label.configure(text=f"{self.slider_vars[key].get():.3f}")

    def load_image(self, image_path: Path):
        if self.image_cache_path == image_path and self.image_cache is not None:
            return self.image_cache

        image = cv2.imread(str(image_path))
        if image is None:
            raise RuntimeError(f"Could not load image: {image_path}")

        self.image_cache_path = image_path
        self.image_cache = image
        return image

    def get_current_label_crop(self):
        item = self.items[self.index]
        image = self.load_image(item.image_path)
        label_x, label_y, label_w, label_h = item.box
        return image[label_y : label_y + label_h, label_x : label_x + label_w]

    def get_valid_percentages(self):
        percentages = self.get_current_percentages()
        x1, y1, x2, y2 = percentages

        if x2 <= x1:
            self.message_label.configure(text="X2 must be greater than X1.")
            return None

        if y2 <= y1:
            self.message_label.configure(text="Y2 must be greater than Y1.")
            return None

        return percentages

    def load_item(self, index: int) -> None:
        self.remember_current_percentages()
        self.index = max(0, min(index, len(self.items) - 1))

        item = self.items[self.index]
        self.set_sliders(self.get_item_percentages(item))
        self.is_dirty = False
        self.message_label.configure(text="")
        self.update_preview()

    def on_slider_change(self) -> None:
        if self.is_loading_sliders:
            return

        self.is_dirty = True
        self.update_value_labels()
        self.update_preview()

    def update_preview(self) -> None:
        item = self.items[self.index]
        item_data = self.review_data["items"].get(item.key, {})
        status = item_data.get("status", "not reviewed")

        self.title_label.configure(text=f"{item.key}.png")
        self.progress_label.configure(
            text=(
                f"Item {self.index + 1} of {len(self.items)}  |  "
                f"Source: {item.image_path.name}  |  Row {item.row:02d}, Col {item.col:02d}"
            )
        )
        self.status_label.configure(text=f"Status: {status}")

        percentages = self.get_valid_percentages()
        if percentages is None:
            return

        label_crop = self.get_current_label_crop()
        serial_crop = cropper.crop_serial_from_label(label_crop, percentages)

        if serial_crop.size == 0:
            self.message_label.configure(text="Current crop is empty. Adjust the sliders.")
            return

        preview_label = label_crop.copy()
        label_h, label_w = preview_label.shape[:2]
        x1 = cropper.percent_to_pixel(percentages[0], label_w)
        y1 = cropper.percent_to_pixel(percentages[1], label_h)
        x2 = cropper.percent_to_pixel(percentages[2], label_w)
        y2 = cropper.percent_to_pixel(percentages[3], label_h)
        cv2.rectangle(preview_label, (x1, y1), (x2, y2), (0, 0, 255), 2)

        self.label_photo = photo_from_bgr(preview_label, LABEL_PREVIEW_SCALE)
        self.crop_photo = photo_from_bgr(serial_crop, CROP_PREVIEW_SCALE)
        self.label_preview.configure(image=self.label_photo)
        self.crop_preview.configure(image=self.crop_photo)

        if self.message_label.cget("text").startswith(("X2", "Y2", "Current crop")):
            self.message_label.configure(text="")

    def remember_current_percentages(self, status: str | None = None) -> None:
        if not hasattr(self, "items") or not self.items:
            return

        if self.index < 0 or self.index >= len(self.items):
            return

        percentages = self.get_valid_percentages()
        if percentages is None:
            return

        item = self.items[self.index]
        item_data = self.review_data["items"].setdefault(item.key, {})
        item_data["percentages"] = [round(value, 4) for value in percentages]
        if status is not None:
            item_data["status"] = status

        save_review_data(self.review_data)
        self.is_dirty = False

    def write_crop(self, item: CropItem, percentages: list[float]) -> None:
        image = self.load_image(item.image_path)
        label_x, label_y, label_w, label_h = item.box
        label_crop = image[label_y : label_y + label_h, label_x : label_x + label_w]
        serial_crop = cropper.crop_serial_from_label(label_crop, percentages)

        output_dir = cropper.SCRIPT_DIR / cropper.OUTPUT_DIR
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / item.output_name

        if not cv2.imwrite(str(output_path), serial_crop):
            raise RuntimeError(f"Failed to save crop: {output_path}")

    def save_current_crop(self) -> None:
        percentages = self.get_valid_percentages()
        if percentages is None:
            return

        item = self.items[self.index]
        self.write_crop(item, percentages)
        self.remember_current_percentages(status="saved")
        self.message_label.configure(text=f"Saved {item.output_name}")
        self.update_preview()

    def mark_ok(self) -> None:
        percentages = self.get_valid_percentages()
        if percentages is None:
            return

        item = self.items[self.index]
        self.write_crop(item, percentages)
        self.remember_current_percentages(status="ok")
        self.message_label.configure(text=f"OK: saved {item.output_name}")
        self.next_item()

    def mark_not_ok(self) -> None:
        self.remember_current_percentages(status="not_ok")
        self.message_label.configure(text="Marked Not OK. Adjust sliders live, then Save Crop or OK.")
        self.update_preview()

    def previous_item(self) -> None:
        self.load_item(self.index - 1)

    def next_item(self) -> None:
        self.load_item(self.index + 1)

    def reset_crop(self) -> None:
        item = self.items[self.index]
        self.set_sliders(self.get_default_percentages(item))
        self.is_dirty = True
        self.update_preview()

    def apply_to_image(self) -> None:
        percentages = self.get_valid_percentages()
        if percentages is None:
            return

        item = self.items[self.index]
        rounded_percentages = [round(value, 4) for value in percentages]
        self.review_data["image_defaults"][item.image_num] = rounded_percentages

        for crop_item in self.items:
            if crop_item.image_num != item.image_num:
                continue

            item_data = self.review_data["items"].setdefault(crop_item.key, {})
            item_data["percentages"] = rounded_percentages

        save_review_data(self.review_data)
        self.message_label.configure(text=f"Applied current crop to image {item.image_num}.")
        self.update_preview()

    def save_all_crops(self) -> None:
        self.remember_current_percentages()
        saved_count = 0

        for item in self.items:
            percentages = self.get_item_percentages(item)
            self.write_crop(item, percentages)
            saved_count += 1

        self.message_label.configure(text=f"Saved all {saved_count} crops.")
        messagebox.showinfo("Save All", f"Saved {saved_count} crops to serial_crops.")


def main() -> int:
    root = tk.Tk()
    SerialCropReviewApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
