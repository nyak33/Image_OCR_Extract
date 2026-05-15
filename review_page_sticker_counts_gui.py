import json
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk

import cv2
import numpy as np

from crop_serials_review_gui import photo_from_bgr

try:
    import fitz
except ImportError:
    fitz = None


SCRIPT_DIR = Path(__file__).resolve().parent
COUNT_REVIEW_FILE = SCRIPT_DIR / "page_sticker_counts.json"
RENDERED_PDF_PAGE_KEYS = {"20260515120252743_p001"}


@dataclass(frozen=True)
class PageSource:
    key: str
    display_name: str
    path: Path
    kind: str
    page_index: int | None = None


def load_json(path: Path) -> dict:
    if not path.exists():
        return {"pages": {}, "last_key": ""}

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    data.setdefault("pages", {})
    data.setdefault("last_key", "")
    return data


def save_json(path: Path, data: dict) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def build_page_sources() -> list[PageSource]:
    pages = []

    for image_path in sorted(SCRIPT_DIR.glob("[0-9][0-9][0-9].jpg")):
        pages.append(
            PageSource(
                key=image_path.stem,
                display_name=image_path.name,
                path=image_path,
                kind="image",
            )
        )

    if fitz is None:
        return pages

    for pdf_path in sorted(SCRIPT_DIR.glob("*.pdf")):
        document = fitz.open(pdf_path)
        try:
            for page_index in range(document.page_count):
                page_number = page_index + 1
                key = f"{pdf_path.stem}_p{page_number:03d}"
                if key in RENDERED_PDF_PAGE_KEYS:
                    continue

                pages.append(
                    PageSource(
                        key=key,
                        display_name=f"{pdf_path.name} page {page_number}",
                        path=pdf_path,
                        kind="pdf",
                        page_index=page_index,
                    )
                )
        finally:
            document.close()

    return pages


def load_page_image(source: PageSource):
    if source.kind == "image":
        image = cv2.imread(str(source.path))
        if image is None:
            raise RuntimeError(f"Could not load image: {source.path}")
        return image

    if fitz is None:
        raise RuntimeError("PyMuPDF is not available, so PDF pages cannot be shown.")

    document = fitz.open(source.path)
    try:
        page = document[source.page_index]
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
        rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
            pixmap.height,
            pixmap.width,
            3,
        )
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    finally:
        document.close()


class StickerCountReviewApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Page Sticker Count Review")
        self.root.geometry("1200x820")
        self.root.minsize(900, 620)

        self.pages = build_page_sources()
        if not self.pages:
            messagebox.showerror("No Pages", "No numbered JPG or PDF pages found.")
            self.root.destroy()
            return

        self.data = load_json(COUNT_REVIEW_FILE)
        self.page_index_by_key = {page.key: index for index, page in enumerate(self.pages)}
        self.index = self.page_index_by_key.get(self.data.get("last_key"), 0)
        self.has_loaded_page = False
        self.current_image = None
        self.photo = None
        self.zoom = 1.0
        self.count_var = tk.StringVar()
        self.missing_cell_vars = {}
        self.status_var = tk.StringVar()

        self.build_ui()
        self.bind_keys()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.load_page(self.index)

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

        viewer = ttk.Frame(self.root, padding=(12, 0, 12, 10))
        viewer.grid(row=1, column=0, sticky="nsew")
        viewer.columnconfigure(0, weight=1)
        viewer.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(viewer, background="#202020", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")

        y_scroll = ttk.Scrollbar(viewer, orient="vertical", command=self.canvas.yview)
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll = ttk.Scrollbar(viewer, orient="horizontal", command=self.canvas.xview)
        x_scroll.grid(row=1, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=x_scroll.set, yscrollcommand=y_scroll.set)

        controls = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        controls.grid(row=2, column=0, sticky="ew")
        for col in range(10):
            controls.columnconfigure(col, weight=1)

        ttk.Label(controls, text="Sticker count").grid(row=0, column=0, sticky="w")
        count_entry = ttk.Entry(controls, textvariable=self.count_var, width=8, justify="center")
        count_entry.grid(row=0, column=1, sticky="ew", padx=(6, 12))

        self.missing_summary_label = ttk.Label(controls, text="Missing checked: 0")
        self.missing_summary_label.grid(row=0, column=2, columnspan=2, sticky="w")

        ttk.Button(controls, text="Use Grid Count", command=self.apply_grid_count).grid(
            row=0, column=4, sticky="ew", padx=4
        )
        ttk.Button(controls, text="Clear Missing", command=self.clear_missing_grid).grid(
            row=0, column=5, sticky="ew", padx=4
        )

        missing_grid = ttk.LabelFrame(controls, text="Tick Missing Sticker Positions")
        missing_grid.grid(row=1, column=0, columnspan=10, sticky="ew", pady=(8, 0))

        ttk.Label(missing_grid, text="").grid(row=0, column=0, padx=3, pady=2)
        for col in range(1, 10):
            ttk.Label(missing_grid, text=f"C{col:02d}", anchor="center").grid(
                row=0,
                column=col,
                padx=3,
                pady=2,
                sticky="ew",
            )

        for row in range(1, 7):
            ttk.Label(missing_grid, text=f"R{row:02d}", anchor="center").grid(
                row=row,
                column=0,
                padx=3,
                pady=2,
                sticky="ew",
            )
            for col in range(1, 10):
                var = tk.BooleanVar(value=False)
                self.missing_cell_vars[(row, col)] = var
                ttk.Checkbutton(
                    missing_grid,
                    variable=var,
                    command=self.update_missing_summary,
                ).grid(row=row, column=col, padx=3, pady=2, sticky="ew")

        for col in range(10):
            missing_grid.columnconfigure(col, weight=1)

        ttk.Button(controls, text="Previous", command=self.previous_page).grid(
            row=2, column=0, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Next", command=self.next_page).grid(
            row=2, column=1, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Confirm", command=self.confirm_page).grid(
            row=2, column=2, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Save", command=self.save_current_page).grid(
            row=2, column=3, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Fit", command=self.fit_to_window).grid(
            row=2, column=4, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Zoom -", command=lambda: self.adjust_zoom(0.8)).grid(
            row=2, column=5, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Zoom +", command=lambda: self.adjust_zoom(1.25)).grid(
            row=2, column=6, sticky="ew", padx=4, pady=(8, 0)
        )
        ttk.Button(controls, text="Save All", command=self.save_all).grid(
            row=2, column=7, sticky="ew", padx=4, pady=(8, 0)
        )

        self.message_label = ttk.Label(self.root, text="", padding=(12, 0, 12, 10))
        self.message_label.grid(row=3, column=0, sticky="ew")

    def bind_keys(self) -> None:
        self.root.bind("<Left>", lambda _event: self.previous_page())
        self.root.bind("<Right>", lambda _event: self.next_page())
        self.root.bind("<Return>", lambda _event: self.confirm_page())
        self.root.bind("<Control-s>", lambda _event: self.save_all())
        self.root.bind("+", lambda _event: self.adjust_zoom(1.25))
        self.root.bind("-", lambda _event: self.adjust_zoom(0.8))

    def page_data(self, page: PageSource) -> dict:
        return self.data["pages"].setdefault(
            page.key,
            {
                "source": page.path.name,
                "display_name": page.display_name,
                "sticker_count": "",
                "missing_cells": [],
                "status": "not_reviewed",
            },
        )

    def suggested_count(self, page: PageSource):
        if page.key == "012":
            return "4"
        return "54"

    def load_page(self, index: int) -> None:
        if self.has_loaded_page:
            self.save_current_page(silent=True)

        self.index = max(0, min(index, len(self.pages) - 1))
        page = self.pages[self.index]
        page_data = self.page_data(page)

        self.current_image = load_page_image(page)
        self.count_var.set(str(page_data.get("sticker_count") or self.suggested_count(page)))
        self.set_missing_cells(page_data.get("missing_cells", []))
        self.status_var.set(page_data.get("status", "not_reviewed"))
        self.data["last_key"] = page.key
        save_json(COUNT_REVIEW_FILE, self.data)

        self.fit_to_window()
        self.update_header()
        self.message_label.configure(text="")
        self.has_loaded_page = True

    def update_header(self) -> None:
        page = self.pages[self.index]
        page_keys = {source.key for source in self.pages}
        confirmed = sum(
            1
            for key, item in self.data["pages"].items()
            if key in page_keys and item.get("status") == "confirmed"
        )

        self.title_label.configure(text=page.display_name)
        self.progress_label.configure(
            text=f"Page {self.index + 1} of {len(self.pages)}  |  Confirmed {confirmed}/{len(self.pages)}"
        )
        self.status_label.configure(text=f"Status: {self.status_var.get()}")

    def render_image(self) -> None:
        if self.current_image is None:
            return

        height, width = self.current_image.shape[:2]
        scaled_width = max(1, int(width * self.zoom))
        scaled_height = max(1, int(height * self.zoom))
        preview = cv2.resize(
            self.current_image,
            (scaled_width, scaled_height),
            interpolation=cv2.INTER_AREA if self.zoom < 1 else cv2.INTER_CUBIC,
        )

        self.photo = photo_from_bgr(preview, 1.0)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        self.canvas.configure(scrollregion=(0, 0, scaled_width, scaled_height))

    def fit_to_window(self) -> None:
        if self.current_image is None:
            return

        self.root.update_idletasks()
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        image_height, image_width = self.current_image.shape[:2]
        self.zoom = min(canvas_width / image_width, canvas_height / image_height)
        self.zoom = max(0.05, min(self.zoom, 1.0))
        self.render_image()

    def adjust_zoom(self, factor: float) -> None:
        self.zoom = max(0.05, min(self.zoom * factor, 4.0))
        self.render_image()

    def get_count_value(self):
        try:
            value = int(self.count_var.get().strip())
        except ValueError:
            self.message_label.configure(text="Sticker count must be a whole number.")
            return None

        if value < 0:
            self.message_label.configure(text="Sticker count cannot be negative.")
            return None

        return value

    def get_missing_cells(self):
        cells = []

        for row in range(1, 7):
            for col in range(1, 10):
                if self.missing_cell_vars[(row, col)].get():
                    cells.append({"row": row, "col": col})

        return cells

    def set_missing_cells(self, cells) -> None:
        selected = set()

        for cell in cells:
            try:
                row = int(cell["row"])
                col = int(cell["col"])
            except (KeyError, TypeError, ValueError):
                continue

            if 1 <= row <= 6 and 1 <= col <= 9:
                selected.add((row, col))

        for position, var in self.missing_cell_vars.items():
            var.set(position in selected)

        self.update_missing_summary()

    def update_missing_summary(self) -> None:
        missing_count = len(self.get_missing_cells())
        self.missing_summary_label.configure(
            text=f"Missing checked: {missing_count}  |  Grid count: {54 - missing_count}"
        )

    def apply_grid_count(self) -> None:
        self.count_var.set(str(54 - len(self.get_missing_cells())))

    def clear_missing_grid(self) -> None:
        for var in self.missing_cell_vars.values():
            var.set(False)
        self.update_missing_summary()

    def save_current_page(self, silent: bool = False) -> None:
        if not hasattr(self, "pages") or not self.pages:
            return

        count = self.get_count_value()
        if count is None:
            return

        missing_cells = self.get_missing_cells()

        page = self.pages[self.index]
        page_data = self.page_data(page)
        page_data["source"] = page.path.name
        page_data["display_name"] = page.display_name
        page_data["sticker_count"] = count
        page_data["missing_cells"] = missing_cells
        page_data.setdefault("status", "saved")
        self.data["last_key"] = page.key
        save_json(COUNT_REVIEW_FILE, self.data)

        if not silent:
            self.message_label.configure(text=f"Saved {page.display_name}: {count} stickers.")
            self.update_header()

    def confirm_page(self) -> None:
        count = self.get_count_value()
        if count is None:
            return

        missing_cells = self.get_missing_cells()

        page = self.pages[self.index]
        page_data = self.page_data(page)
        page_data["source"] = page.path.name
        page_data["display_name"] = page.display_name
        page_data["sticker_count"] = count
        page_data["missing_cells"] = missing_cells
        page_data["status"] = "confirmed"
        self.status_var.set("confirmed")
        self.data["last_key"] = page.key
        save_json(COUNT_REVIEW_FILE, self.data)
        self.message_label.configure(text=f"Confirmed {page.display_name}: {count} stickers.")
        self.next_page()

    def previous_page(self) -> None:
        self.load_page(self.index - 1)

    def next_page(self) -> None:
        self.load_page(self.index + 1)

    def save_all(self) -> None:
        self.save_current_page(silent=True)
        save_json(COUNT_REVIEW_FILE, self.data)
        messagebox.showinfo("Saved", f"Saved page counts to:\n{COUNT_REVIEW_FILE}")

    def on_close(self) -> None:
        self.save_current_page(silent=True)
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    StickerCountReviewApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
