"""Frame a folder of listing photos and export white-background squares."""

from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
import io
import json
import math
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageCms, ImageOps, ImageTk


SIZE = 1280
MARGIN = 24
MIN_ALPHA = 9
PREVIEW_RESOLUTION = 640
DETAIL_RESOLUTION = 1024
BEN2 = "BEN2"
MODELS = {"BiRefNet": "birefnet.safetensors", "Lucida": "lucida.safetensors", BEN2: "BEN2/model.safetensors"}
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
EXPORTS = "Listing Photos"
# models-path.txt, if present, names the folder that holds the checkpoints.
MODELS_PATH_FILE = Path(__file__).with_name("models-path.txt")
RESAMPLE = Image.Resampling.LANCZOS
WHITE = (255, 255, 255)
# Where the phone's photos land, and the record of the ones already handled.
WATCH_FOLDER = Path.home() / "Downloads" / "Mobile Devices"
SEEN_FILE = Path(__file__).with_name("watch-seen.json")
WATCH_MS = 3000
Rect = tuple[int, int, int, int]
FREE_CROP = "Free"
CROP_RATIOS = {FREE_CROP: None, "1:1 eBay / Depop / Mercari / Grailed": (1, 1), "3:4 Poshmark": (3, 4)}
CROP_CURSORS = {
    "draw": "crosshair", "move": "fleur", "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
    "w": "sb_h_double_arrow", "e": "sb_h_double_arrow", "nw": "size_nw_se", "se": "size_nw_se",
    "ne": "size_ne_sw", "sw": "size_ne_sw",
}


def read_photo(path):
    with Image.open(path) as opened:
        photo = ImageOps.exif_transpose(opened)
        transparent = "A" in photo.getbands() or "transparency" in photo.info
        alpha = photo.convert("RGBA").getchannel("A") if transparent else None
        rgb = photo.convert("RGB")
        if profile := photo.info.get("icc_profile"):
            try:
                color = photo if photo.mode in {"RGB", "CMYK", "LAB", "L"} else rgb
                rgb = ImageCms.profileToProfile(
                    color, io.BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGB"
                )
            except (ImageCms.PyCMSError, OSError, ValueError):
                pass
        if alpha is not None:
            rgb.putalpha(alpha)
        return rgb


def against_white(photo):
    if photo.mode == "RGB":
        return photo
    return Image.composite(photo.convert("RGB"), Image.new("RGB", photo.size, WHITE), photo.getchannel("A"))


def turn_image(image, turns):
    """Rotate by quarter turns clockwise."""
    method = {1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180, 3: Image.Transpose.ROTATE_90}.get(turns % 4)
    return image if method is None else image.transpose(method)


def turn_rect(rect, size, turns):
    """Move a crop box along with an image of this size that is turned."""
    width, height = size
    for _ in range(turns % 4):
        left, top, right, bottom = rect
        rect = (height - bottom, left, height - top, right)
        width, height = height, width
    return rect


def fit_square(photo, size=SIZE):
    available = size - 2 * round(size * MARGIN / SIZE)
    scale = available / max(photo.size)
    target = tuple(max(1, round(dimension * scale)) for dimension in photo.size)
    resized = photo.resize(target, RESAMPLE)
    square = Image.new("RGB", (size, size), WHITE)
    alpha = resized.getchannel("A") if resized.mode == "RGBA" else None
    square.paste(resized, ((size - target[0]) // 2, (size - target[1]) // 2), alpha)
    return square


def foreground_bounds(mask, size):
    width, height = size
    bounds = mask.point([0] * MIN_ALPHA + [255] * (256 - MIN_ALPHA)).getbbox()
    if bounds is None:
        return None
    x0, y0, x1, y1 = bounds
    left = math.floor(x0 * width / mask.width)
    top = math.floor(y0 * height / mask.height)
    right = math.ceil(x1 * width / mask.width)
    bottom = math.ceil(y1 * height / mask.height)
    return left, top, right, bottom


def suggest_crop(mask, size):
    """Center a square on the detected item, or keep a padded rectangle."""
    width, height = size
    bounds = foreground_bounds(mask, size)
    if bounds is None:
        return None, "No subject detected. Check this photo."
    left, top, right, bottom = bounds
    edge_x, edge_y = 2 * width / mask.width, 2 * height / mask.height
    edge_left, edge_top = left <= edge_x, top <= edge_y
    edge_right, edge_bottom = width - right <= edge_x, height - bottom <= edge_y
    touches_edge = edge_left or edge_top or edge_right or edge_bottom
    item_width, item_height = right - left, bottom - top
    padding = max(1, round(max(item_width, item_height) * 0.08))

    if touches_edge or max(item_width, item_height) + 2 * padding > min(size):
        # Use the short dimension to set its own breathing room. Padding by the
        # long dimension on every side leaves excess space above a wide item.
        pad_x = max(1, round(item_width * 0.06))
        pad_y = max(1, round(item_height * 0.06))
        crop = (0 if edge_left else max(0, left - pad_x),
                0 if edge_top else max(0, top - pad_y),
                width if edge_right else min(width, right + pad_x),
                height if edge_bottom else min(height, bottom + pad_y))
        note = ("Subject reaches a photo edge. Check the original." if touches_edge
                else "Trimmed around the item before fitting it on white.")
        return (None if crop == (0, 0, width, height) else crop), note

    left, top = max(0, left - padding), max(0, top - padding)
    right, bottom = min(width, right + padding), min(height, bottom + padding)

    side = max(right - left, bottom - top)
    x = min(width - side, max(0, (left + right - side) // 2))
    y = min(height - side, max(0, (top + bottom - side) // 2))
    return (x, y, x + side, y + side), "Square crop."


def contains(crop, bounds):
    return (crop[0] <= bounds[0] and crop[1] <= bounds[1]
            and crop[2] >= bounds[2] and crop[3] >= bounds[3])


def final_square(photo, mask, crop, refine=False):
    # Crop the source and matte together, then put the retained pixels on white.
    alpha = mask.resize(photo.size, Image.Resampling.BILINEAR)
    if crop is not None:
        photo = photo.crop(crop)
        alpha = alpha.crop(crop)
    # Clear faint matte noise while retaining soft edges. Existing opacity is
    # already represented in the matte for photos that arrived with transparency.
    alpha = alpha.point([0] * MIN_ALPHA + list(range(MIN_ALPHA, 251)) + [255] * 5)
    if alpha.getbbox() is None:
        raise ValueError("The selected crop has no detected item. Try a wider crop or the other model.")
    cutout = photo.convert("RGB")
    if refine:
        # BEN2's refine_foreground step: take the old background's color out of
        # soft edges. It changes color only, so the matte stays as it is.
        from ben2_model import refine_foreground_process

        cutout = refine_foreground_process(cutout, alpha)
    cutout.putalpha(alpha)
    # Resize premultiplied alpha before compositing. Round-off near soft edges
    # stays local, and all pixels with zero alpha end up exactly white.
    return fit_square(cutout)


def models_dir():
    if MODELS_PATH_FILE.is_file():
        return Path(MODELS_PATH_FILE.read_text(encoding="utf-8-sig").strip())
    return Path(__file__).parent


class MatteModel:
    def __init__(self, comfy_home):
        self.comfy_home = comfy_home
        self.name = None
        self.model = None

    def close(self):
        if self.model is not None:
            from comfy import model_management

            model_management.unload_all_models()
            self.model, self.name = None, None
            model_management.soft_empty_cache()

    def load(self, name):
        path = models_dir() / MODELS[name]
        if name == BEN2:
            from safetensors.torch import load_file
            from comfy import model_management
            import ben2_model

            model = ben2_model.BEN_Base()
            model.load_state_dict(load_file(str(path)))
            return model.eval().to(model_management.get_torch_device())

        from comfy import bg_removal_model

        model = bg_removal_model.load(str(path))
        if model is None:
            raise ValueError(f"ComfyUI could not load {MODELS[name]}.")
        return model

    def ben2_mask(self, photo):
        import torch
        import ben2_model

        # BEN2 runs at 1024 only.
        proxy = against_white(photo).resize((1024, 1024), RESAMPLE)
        device = next(self.model.parameters()).device
        transform = ben2_model.img_transform if torch.cuda.is_available() else ben2_model.img_transform32
        mask = self.model(transform(proxy).unsqueeze(0).to(device))[0, 0]
        return Image.fromarray(mask.float().mul(255).round().clamp(0, 255).to(torch.uint8).cpu().numpy())

    def get_mask(self, name, photo, resolution):
        if photo.mode == "RGBA":
            alpha = photo.getchannel("A")
            if alpha.getextrema()[0] < 255:
                alpha.thumbnail((SIZE, SIZE), RESAMPLE)
                return alpha

        if str(self.comfy_home) not in sys.path:
            sys.path.insert(0, str(self.comfy_home))
        import numpy as np
        import torch

        with torch.inference_mode():
            if self.name != name:
                self.close()
                self.model = self.load(name)
                self.name = name
            if name == BEN2:
                return self.ben2_mask(photo)
            # thumbnail() is in-place. Keep both the framing coordinates and
            # the final compositing source at the original resolution.
            proxy = against_white(photo).copy()
            proxy.thumbnail((SIZE, SIZE), RESAMPLE)
            tensor = torch.from_numpy(np.array(proxy, dtype=np.float32) / 255).unsqueeze(0)
            with torch.autocast("cuda", dtype=torch.float16, enabled=self.model.load_device.type == "cuda"):
                mask = self.model.encode_image(tensor, image_size=resolution)[0]
            if not torch.isfinite(mask).all():
                mask = self.model.encode_image(tensor, image_size=resolution)[0]
            return Image.fromarray(mask.mul(255).round().clamp(0, 255).to(torch.uint8).cpu().numpy())


@dataclass
class Photo:
    path: Path
    label: str
    stamp: tuple[int, int]
    crop: Rect | None = None
    crop_ratio: str = FREE_CROP
    suggested: Rect | None = None
    framing: str = "Full photo. Drag on the original to draw a crop."
    manual: bool = False
    skip: bool = False
    result: Path | None = None
    result_note: str = ""
    error: str = ""
    turns: int = 0
    watched: bool = False


def file_stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def load_batch(folder):
    photos = []
    for directory, children, filenames in os.walk(folder):
        children[:] = sorted(name for name in children if name.casefold() != EXPORTS.casefold())
        for filename in sorted(filenames, key=str.casefold):
            path = Path(directory, filename)
            if path.suffix.lower() in EXTENSIONS:
                photos.append(Photo(path, str(path.relative_to(folder)), file_stamp(path)))
    return photos


def top_level_photos(folder):
    return [path for path in folder.iterdir() if path.suffix.lower() in EXTENSIONS and path.is_file()]


def arrivals(folder, seen, pending):
    """New photos whose size and time held still since the previous look."""
    ready, current = [], {}
    for path in sorted(top_level_photos(folder), key=lambda item: item.name.casefold()):
        if path.name in seen:
            continue
        try:
            stamp = file_stamp(path)
        except OSError:
            continue
        current[path.name] = stamp
        if stamp[1] and pending.get(path.name) == stamp:
            ready.append(Photo(path, path.name, stamp, watched=True))
    pending.clear()
    pending.update(current)
    return ready


def load_seen(folder):
    """The first watch treats everything already there as handled."""
    if SEEN_FILE.is_file():
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    seen = {path.name for path in top_level_photos(folder)}
    save_seen(seen)
    return seen


def save_seen(seen):
    SEEN_FILE.write_text(json.dumps(sorted(seen)), encoding="utf-8")


def make_export_folder(folder, model):
    base = folder / EXPORTS
    base.mkdir(exist_ok=True)
    for index in range(1, 10000):
        path = base / (model if index == 1 else f"{model} {index}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise OSError(f"No available batch folder in {base}.")


def export_path(folder, label):
    relative = Path(label)
    path = folder / relative.with_suffix(".png")
    path.parent.mkdir(parents=True, exist_ok=True)
    number = 2
    while path.exists():
        path = folder / relative.with_name(f"{relative.stem} ({number}).png")
        number += 1
    return path


def clamp(value, lower, upper):
    return max(lower, min(value, upper))


def fit_crop_ratio(crop, size, ratio):
    """Fit a ratio around the current crop, expanding it when the photo allows."""
    left, top, right, bottom = crop
    width, height = size
    a, b = ratio
    requested = max(math.ceil((right - left) / a), math.ceil((bottom - top) / b))
    units = min(requested, width // a, height // b)
    if units == 0:
        return None
    crop_width, crop_height = a * units, b * units
    x = clamp((left + right - crop_width) // 2, 0, width - crop_width)
    y = clamp((top + bottom - crop_height) // 2, 0, height - crop_height)
    return x, y, x + crop_width, y + crop_height


def anchored_start(anchor, direction, span, limit):
    if direction > 0:
        return anchor
    if direction < 0:
        return anchor - span
    return clamp(anchor - span // 2, 0, limit - span)


@dataclass(frozen=True)
class CropDrag:
    mode: str
    start: tuple[int, int]
    original: Rect | None
    ratio: tuple[int, int] | None = None

    def rectangle(self, point, size):
        if self.ratio is not None and self.mode != "move":
            return self.locked_rectangle(point, size)
        width, height = size
        x, y = point
        x0, y0 = self.start
        if self.mode == "draw":
            left, right = sorted((x0, clamp(x, 0, width)))
            top, bottom = sorted((y0, clamp(y, 0, height)))
            if right - left < 5 or bottom - top < 5:
                return None
            return left, top, right, bottom

        left, top, right, bottom = self.original
        dx, dy = x - x0, y - y0
        if self.mode == "move":
            dx = clamp(dx, -left, width - right)
            dy = clamp(dy, -top, height - bottom)
            return left + dx, top + dy, right + dx, bottom + dy

        if "w" in self.mode:
            left = clamp(left + dx, 0, right - min(5, right - left))
        if "e" in self.mode:
            right = clamp(right + dx, left + min(5, right - left), width)
        if "n" in self.mode:
            top = clamp(top + dy, 0, bottom - min(5, bottom - top))
        if "s" in self.mode:
            bottom = clamp(bottom + dy, top + min(5, bottom - top), height)
        return left, top, right, bottom

    def locked_rectangle(self, point, size):
        width, height = size
        a, b = self.ratio
        dx, dy = point[0] - self.start[0], point[1] - self.start[1]
        drawing = self.mode == "draw"
        if drawing:
            anchor_x, anchor_y = self.start
            horizontal = 1 if dx > 0 or (dx == 0 and anchor_x <= width // 2) else -1
            vertical = 1 if dy > 0 or (dy == 0 and anchor_y <= height // 2) else -1
            desired_width, desired_height = abs(dx), abs(dy)
        else:
            left, top, right, bottom = self.original
            horizontal = int("e" in self.mode) - int("w" in self.mode)
            vertical = int("s" in self.mode) - int("n" in self.mode)
            anchor_x = left if horizontal > 0 else right if horizontal < 0 else (left + right) // 2
            anchor_y = top if vertical > 0 else bottom if vertical < 0 else (top + bottom) // 2
            desired_width = right - left + horizontal * dx
            desired_height = bottom - top + vertical * dy

        available_width = width - anchor_x if horizontal > 0 else anchor_x if horizontal < 0 else width
        available_height = height - anchor_y if vertical > 0 else anchor_y if vertical < 0 else height
        maximum = min(available_width // a, available_height // b)
        # Use both axes at a corner and only the dragged axis at an edge.
        x_weight, y_weight = a * abs(horizontal), b * abs(vertical)
        requested = round((desired_width * x_weight + desired_height * y_weight) / (x_weight**2 + y_weight**2))
        minimum = max(math.ceil(5 / a), math.ceil(5 / b))
        if maximum < 1 or (drawing and min(requested, maximum) < minimum):
            return None
        units = clamp(requested, min(minimum, maximum), maximum)
        crop_width, crop_height = units * a, units * b
        x = anchored_start(anchor_x, horizontal, crop_width, width)
        y = anchored_start(anchor_y, vertical, crop_height, height)
        return x, y, x + crop_width, y + crop_height


class ListingPrep:
    def __init__(self, root, comfy_home):
        self.root = root
        self.engine = MatteModel(comfy_home)
        self.scratch = TemporaryDirectory(prefix="listing-prep-")
        self.events = Queue()
        self.folder = self.output = None
        self.photos = []
        self.index = None
        self.source_view = self.framing_source = self.square_view = None
        self.display_box = self.drag = None
        self.live_crop = None
        self.busy = False
        self.model = tk.StringVar(value="BiRefNet")
        self.detail = tk.BooleanVar(value=True)
        self.refine = tk.BooleanVar(value=True)
        self.watching = tk.BooleanVar(value=False)
        self.watch_output = None
        self.seen, self.pending = set(), {}
        self.status = tk.StringVar(value="Choose the folder with your item photos.")
        self.details = tk.StringVar()
        self.preview_title = tk.StringVar(value="Square framing")
        root.title("Listing Prep")
        root.geometry("1170x710")
        root.minsize(840, 550)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", padding=(12, 7))
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("Photo.TLabel", font=("Segoe UI", 11, "bold"))
        shell = ttk.Frame(root, padding=16)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="Listing Prep", style="Title.TLabel").pack(anchor="w", pady=(0, 10))

        tools = ttk.Frame(shell)
        tools.pack(fill="x", pady=(0, 12))
        self.browse = ttk.Button(tools, text="Choose folder…", command=self.choose_folder)
        self.browse.pack(side="left")
        ttk.Label(tools, text="Model").pack(side="left", padx=(17, 5))
        self.model_picker = ttk.Combobox(tools, textvariable=self.model, values=list(MODELS), state="readonly", width=15)
        self.model_picker.pack(side="left")
        self.model_picker.bind("<<ComboboxSelected>>", lambda event: self.refresh_controls())
        self.detail_picker = ttk.Checkbutton(tools, text="Fine detail", variable=self.detail)
        self.detail_picker.pack(side="left", padx=(9, 0))
        self.refine_picker = ttk.Checkbutton(tools, text="Refine edges", variable=self.refine)
        self.refine_picker.pack(side="left", padx=(9, 0))
        self.frame_batch = ttk.Button(tools, text="1  Suggest crops", command=lambda: self.run_batch(False))
        self.frame_batch.pack(side="left", padx=(15, 5))
        self.export = ttk.Button(tools, text="2  Remove backgrounds & export", command=lambda: self.run_batch(True))
        self.export.pack(side="left")
        self.open_outputs = ttk.Button(tools, text="Open exports", command=self.open_exports)
        self.open_outputs.pack(side="right")

        previews = ttk.Frame(shell)
        previews.pack(fill="both", expand=True)
        sidebar = ttk.Frame(previews, width=235)
        sidebar.pack(side="left", fill="y", padx=(0, 12))
        sidebar.pack_propagate(False)
        ttk.Label(sidebar, text="Batch", style="Photo.TLabel").pack(anchor="w", pady=(0, 7))
        scroll = ttk.Scrollbar(sidebar, orient="vertical")
        scroll.pack(side="right", fill="y")
        self.listbox = tk.Listbox(sidebar, font=("Segoe UI", 10), yscrollcommand=scroll.set, exportselection=False,
                                  borderwidth=0, highlightthickness=1, highlightbackground="#bbc6d0",
                                  selectbackground="#225b7c", activestyle="none")
        self.listbox.pack(fill="both", expand=True)
        scroll.configure(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self.select_photo)

        images = ttk.Frame(previews)
        images.pack(side="left", fill="both", expand=True)
        images.columnconfigure((0, 1), weight=1, uniform="photo")
        images.rowconfigure(1, weight=1)
        ttk.Label(images, text="Original · drag to move or resize crop", style="Photo.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 7))
        ttk.Label(images, textvariable=self.preview_title, style="Photo.TLabel").grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 7))
        self.original = tk.Canvas(images, background="#e5ebf0", highlightthickness=0, cursor="crosshair", width=300, height=350)
        self.original.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.preview = tk.Canvas(images, background="#e5ebf0", highlightthickness=0, width=300, height=350)
        self.preview.grid(row=1, column=1, sticky="nsew", padx=(8, 0))
        for canvas in (self.original, self.preview):
            canvas.bind("<Configure>", lambda event: self.draw_previews())
        self.original.bind("<ButtonPress-1>", self.begin_crop)
        self.original.bind("<Motion>", self.crop_hover)
        self.original.bind("<B1-Motion>", self.draw_crop)
        self.original.bind("<ButtonRelease-1>", self.finish_crop)
        self.original.bind("<Escape>", self.cancel_crop)

        edits = ttk.Frame(shell)
        edits.pack(fill="x", pady=(9, 6))
        ttk.Label(edits, text="Crop ratio").pack(side="left", padx=(0, 5))
        self.ratio_picker = ttk.Combobox(edits, values=list(CROP_RATIOS), width=35, state="readonly")
        self.ratio_picker.pack(side="left", padx=(0, 12))
        self.ratio_picker.bind("<<ComboboxSelected>>", self.change_crop_ratio)
        self.full = ttk.Button(edits, text="Fit full photo", command=self.use_full)
        self.full.pack(side="left")
        self.suggestion = ttk.Button(edits, text="Use suggestion", command=self.use_suggestion)
        self.suggestion.pack(side="left", padx=5)
        self.skip = ttk.Button(edits, text="Skip photo", command=self.toggle_skip)
        self.skip.pack(side="left")
        self.turn_left = ttk.Button(edits, text="⟲ Rotate", command=lambda: self.rotate(-1))
        self.turn_left.pack(side="left", padx=(12, 5))
        self.turn_right = ttk.Button(edits, text="Rotate ⟳", command=lambda: self.rotate(1))
        self.turn_right.pack(side="left")
        ttk.Label(shell, textvariable=self.details, wraplength=780).pack(fill="x")
        ttk.Separator(shell).pack(fill="x", pady=(2, 8))
        self.watch_picker = ttk.Checkbutton(shell, text=f"Watch {WATCH_FOLDER.name} and export new photos",
                                            variable=self.watching, command=self.toggle_watch)
        self.watch_picker.pack(anchor="w", pady=(0, 4))
        ttk.Label(shell, textvariable=self.status, wraplength=800).pack(fill="x")
        self.refresh_controls()
        root.after(70, self.receive_events)
        root.after(WATCH_MS, self.poll_watch)

    def start_watch(self):
        if not WATCH_FOLDER.is_dir():
            self.watching.set(False)
            self.status.set(f"Cannot watch: {WATCH_FOLDER} was not found.")
            return
        self.folder, self.photos, self.output, self.index = WATCH_FOLDER, [], None, None
        self.watch_output, self.pending = None, {}
        self.seen = load_seen(WATCH_FOLDER)
        self.scratch.cleanup()
        self.scratch = TemporaryDirectory(prefix="listing-prep-")
        self.watching.set(True)
        self.status.set(f"Watching {WATCH_FOLDER} for new photos.")
        self.refresh_list()
        self.show_photo()

    def toggle_watch(self):
        if self.watching.get():
            self.start_watch()
        else:
            self.status.set("Stopped watching.")

    def poll_watch(self):
        try:
            if self.watching.get() and not self.busy and not self.drag:
                queued = {photo.label for photo in self.photos}
                ready = arrivals(WATCH_FOLDER, self.seen | queued, self.pending)
                if ready:
                    start = len(self.photos)
                    self.photos.extend(ready)
                    if self.index is None:
                        self.index = 0
                        self.show_photo()
                    self.refresh_list()
                    self.run_batch(True, range(start, len(self.photos)), self.watch_output)
        except OSError as exc:
            self.status.set(f"Could not read {WATCH_FOLDER}. {exc}")
        finally:
            self.root.after(WATCH_MS, self.poll_watch)

    @property
    def current(self):
        return None if self.index is None else self.photos[self.index]

    def choose_folder(self):
        folder = filedialog.askdirectory(initialdir=self.folder)
        if folder:
            self.load_folder(Path(folder))

    def load_folder(self, folder):
        try:
            photos = load_batch(folder)
        except OSError as exc:
            messagebox.showerror("Could not open folder", str(exc))
            return
        self.folder, self.photos, self.output = folder, photos, None
        self.watching.set(False)
        # Each load gets a fresh matte cache, including when reopening the folder.
        self.scratch.cleanup()
        self.scratch = TemporaryDirectory(prefix="listing-prep-")
        self.index = 0 if photos else None
        self.status.set(f"{len(photos)} photos · {folder}" if photos else f"No supported photos in {folder}")
        self.refresh_list()
        self.show_photo()

    def refresh_list(self):
        first = self.listbox.yview()[0]
        self.listbox.delete(0, "end")
        for photo in self.photos:
            prefix = "Skip · " if photo.skip else "Check · " if photo.error else "Done · " if photo.result else ""
            self.listbox.insert("end", prefix + photo.label)
        if self.index is not None:
            self.listbox.selection_set(self.index)
            self.listbox.yview_moveto(first)

    def select_photo(self, _event=None):
        selection = self.listbox.curselection()
        if selection and self.index != selection[0]:
            self.index = selection[0]
            self.show_photo()

    def show_photo(self):
        self.source_view = self.framing_source = self.square_view = None
        self.drag = self.live_crop = None
        photo = self.current
        if photo is None:
            self.details.set("")
        else:
            try:
                self.source_view = turn_image(read_photo(photo.path), photo.turns)
                self.framing_source = self.source_view.copy()
                self.framing_source.thumbnail((1024, 1024), RESAMPLE)
                if photo.result:
                    with Image.open(photo.result) as result:
                        self.square_view = result.convert("RGB")
                else:
                    self.square_view = self.framing_preview(photo.crop)
                self.details.set(photo.error or (photo.result_note if photo.result else "") or photo.framing)
            except (OSError, ValueError) as exc:
                self.details.set(str(exc))
        self.preview_title.set("Exported · 1280 × 1280" if photo and photo.result else "Square framing")
        self.draw_previews()
        self.refresh_controls()

    def draw_previews(self):
        source_size = self.source_view.size if self.source_view else None
        self.display_box = self.paint_canvas(self.original, self.framing_source, source_size)
        crop = self.live_crop or (self.current.crop if self.current else None)
        self.draw_handles(crop)
        square = self.framing_preview(self.live_crop) if self.live_crop else self.square_view
        self.paint_canvas(self.preview, square)

    def paint_canvas(self, canvas, photo, source_size=None):
        canvas.delete("all")
        canvas.photo = None
        if photo is None:
            return None
        width, height = source_size or photo.size
        w, h = max(1, canvas.winfo_width() - 18), max(1, canvas.winfo_height() - 18)
        scale = min(w / width, h / height)
        size = max(1, round(width * scale)), max(1, round(height * scale))
        thumbnail = against_white(photo.resize(size, RESAMPLE))
        canvas.photo = ImageTk.PhotoImage(thumbnail)
        left, top = (canvas.winfo_width() - size[0]) // 2, (canvas.winfo_height() - size[1]) // 2
        canvas.create_image(left, top, anchor="nw", image=canvas.photo)
        return left, top, size[0] / width, size[1] / height

    def framing_preview(self, crop):
        source = self.framing_source
        if crop:
            left, top, right, bottom = crop
            scale_x = source.width / self.source_view.width
            scale_y = source.height / self.source_view.height
            source = source.crop((math.floor(left * scale_x), math.floor(top * scale_y),
                                  math.ceil(right * scale_x), math.ceil(bottom * scale_y)))
        size = clamp(min(self.preview.winfo_width(), self.preview.winfo_height()), 300, 800)
        return fit_square(source, size)

    def canvas_crop(self, crop):
        left, top, scale_x, scale_y = self.display_box
        x0, y0, x1, y1 = crop
        return left + x0 * scale_x, top + y0 * scale_y, left + x1 * scale_x, top + y1 * scale_y

    def draw_handles(self, crop):
        canvas = self.original
        canvas.delete("crop")
        if not self.display_box or not crop:
            return
        left, top, right, bottom = self.canvas_crop(crop)
        canvas.create_rectangle(left, top, right, bottom, outline="#007d9d", width=2, tags="crop")
        center_x, center_y = (left + right) / 2, (top + bottom) / 2
        radius = min(4, (right - left) / 6, (bottom - top) / 6)
        for x, y in ((left, top), (center_x, top), (right, top), (right, center_y),
                     (right, bottom), (center_x, bottom), (left, bottom), (left, center_y)):
            canvas.create_rectangle(x - radius, y - radius, x + radius, y + radius,
                                    fill="white", outline="#007d9d", tags="crop")

    def crop_mode(self, event):
        if not self.display_box or not self.current.crop or event.state & 1:
            return "draw"
        left, top, right, bottom = self.canvas_crop(self.current.crop)
        hit_x, hit_y = min(9, (right - left) / 3), min(9, (bottom - top) / 3)
        x, y = event.x, event.y
        if not (left - hit_x <= x <= right + hit_x and top - hit_y <= y <= bottom + hit_y):
            return "draw"
        horizontal = "w" if abs(x - left) <= hit_x else "e" if abs(x - right) <= hit_x else ""
        vertical = "n" if abs(y - top) <= hit_y else "s" if abs(y - bottom) <= hit_y else ""
        return vertical + horizontal or "move"

    def crop_hover(self, event):
        if not self.busy and not self.drag:
            self.original.configure(cursor=CROP_CURSORS[self.crop_mode(event)])

    def image_point(self, event):
        left, top, scale_x, scale_y = self.display_box
        return round((event.x - left) / scale_x), round((event.y - top) / scale_y)

    def begin_crop(self, event):
        if not self.busy and self.display_box:
            mode = self.crop_mode(event)
            x, y = self.image_point(event)
            if mode == "draw" and not (0 <= x <= self.source_view.width and 0 <= y <= self.source_view.height):
                return
            self.original.focus_set()
            self.original.configure(cursor=CROP_CURSORS[mode])
            self.drag = CropDrag(mode, (x, y), self.current.crop, CROP_RATIOS[self.current.crop_ratio])

    def draw_crop(self, event):
        if not self.drag or not self.display_box:
            return
        crop = self.drag.rectangle(self.image_point(event), self.source_view.size)
        if crop != self.live_crop:
            self.live_crop = crop
            self.draw_handles(crop or self.current.crop)
            preview = self.framing_preview(crop) if crop else self.square_view
            self.paint_canvas(self.preview, preview)
            self.preview_title.set("Square framing")

    def finish_crop(self, event):
        if self.drag and self.display_box:
            crop = self.drag.rectangle(self.image_point(event), self.source_view.size)
            if crop and crop != self.current.crop:
                self.drag = self.live_crop = None
                self.set_crop(crop, "Manual crop. Shift+drag to draw a new box.", manual=True)
            else:
                self.cancel_crop()
            self.crop_hover(event)

    def cancel_crop(self, _event=None):
        if self.drag:
            self.drag = self.live_crop = None
            self.preview_title.set("Exported · 1280 × 1280" if self.current.result else "Square framing")
            self.draw_previews()

    def set_crop(self, crop, note, manual):
        self.current.crop, self.current.framing, self.current.manual = crop, note, manual
        self.current.result = None
        self.current.error = ""
        self.refresh_list()
        if self.framing_source:
            self.square_view = self.framing_preview(crop)
            self.preview_title.set("Square framing")
            self.details.set(note)
            self.draw_previews()
            self.refresh_controls()

    def change_crop_ratio(self, _event=None):
        photo = self.current
        choice = self.ratio_picker.get()
        ratio = CROP_RATIOS[choice]
        size = self.source_view.size
        if ratio and (size[0] < ratio[0] or size[1] < ratio[1]):
            self.ratio_picker.set(photo.crop_ratio)
            self.details.set("This photo is too small for that crop ratio.")
            return
        photo.crop_ratio = choice
        if ratio is None or photo.crop is None:
            return
        crop = fit_crop_ratio(photo.crop, size, ratio)
        if crop == photo.crop:
            photo.manual = True
            self.refresh_controls()
            return
        note = f"{choice} crop locked."
        if not contains(crop, photo.crop):
            note += " Review the new edges before export."
        self.set_crop(crop, note, manual=True)

    def use_full(self):
        self.set_crop(None, "Full photo fitted inside the square.", manual=True)

    def use_suggestion(self):
        crop = self.current.suggested
        self.current.crop_ratio = FREE_CROP
        self.set_crop(crop, "Suggested framing." if crop else "Full photo fitted inside the square.", manual=False)

    def rotate(self, step):
        photo, size = self.current, self.source_view.size
        photo.turns = (photo.turns + step) % 4
        if photo.crop:
            photo.crop = turn_rect(photo.crop, size, step)
        if photo.suggested:
            photo.suggested = turn_rect(photo.suggested, size, step)
        ratio = CROP_RATIOS[photo.crop_ratio]
        if photo.crop and ratio:
            photo.crop = fit_crop_ratio(photo.crop, size[::-1], ratio)
        photo.result, photo.error = None, ""
        self.refresh_list()
        self.show_photo()

    def toggle_skip(self):
        self.current.skip = not self.current.skip
        self.refresh_list()
        self.refresh_controls()

    def refresh_controls(self):
        active = not self.busy
        selected = active and self.current is not None
        editable = selected and self.framing_source is not None
        included = active and any(not photo.skip for photo in self.photos)
        for button, enabled in ((self.browse, active), (self.frame_batch, included), (self.export, included),
                                (self.full, editable), (self.suggestion, editable and self.current.manual),
                                (self.turn_left, editable), (self.turn_right, editable),
                                (self.watch_picker, active),
                                (self.skip, selected), (self.open_outputs, self.output is not None)):
            button.configure(state="normal" if enabled else "disabled")
        self.model_picker.configure(state="readonly" if active else "disabled")
        self.detail_picker.configure(state="normal" if active and self.model.get() != BEN2 else "disabled")
        self.refine_picker.configure(state="normal" if active and self.model.get() == BEN2 else "disabled")
        self.ratio_picker.set(self.current.crop_ratio if self.current else FREE_CROP)
        self.ratio_picker.configure(state="readonly" if editable else "disabled")
        self.skip.configure(text="Include photo" if self.current and self.current.skip else "Skip photo")

    def open_exports(self):
        os.startfile(self.output)

    def run_batch(self, exporting, indices=None, output=None):
        wanted = range(len(self.photos)) if indices is None else indices
        batch = [(index, self.photos[index]) for index in wanted if not self.photos[index].skip]
        self.busy = True
        self.refresh_controls()
        resolution = DETAIL_RESOLUTION if self.detail.get() else PREVIEW_RESOLUTION
        refine = self.model.get() == BEN2 and self.refine.get()
        Thread(target=self.process_batch, args=(batch, self.model.get(), resolution, exporting, output, refine),
               daemon=True).start()

    def process_batch(self, batch, model, resolution, exporting, output=None, refine=False):
        errors = 0
        try:
            if exporting and output is None:
                output = make_export_folder(self.folder, f"{model} + refiner" if refine else model)
            for number, (index, item) in enumerate(batch, 1):
                action = "Exporting" if exporting else "Framing"
                self.events.put(("status", f"{action} {number}/{len(batch)} · {item.label}"))
                try:
                    if file_stamp(item.path) != item.stamp:
                        raise ValueError("Source changed. Reopen its folder to refresh this photo.")
                    photo = read_photo(item.path)
                    cached = Path(self.scratch.name) / f"{index}-{model}-{resolution}.png"
                    if cached.is_file():
                        with Image.open(cached) as saved:
                            mask = saved.copy()
                    else:
                        mask = self.engine.get_mask(model, photo, resolution)
                        mask.save(cached)
                    photo, mask = turn_image(photo, item.turns), turn_image(mask, item.turns)
                    if exporting:
                        crop, note = item.crop, ""
                        bounds = foreground_bounds(mask, photo.size)
                        crosses_item = crop is not None and bounds is not None and not contains(crop, bounds)
                        if item.manual and crosses_item:
                            note = "Manual crop crosses detected foreground. Check the export."
                        elif not item.manual and (crop is None or crosses_item):
                            crop, note = suggest_crop(mask, photo.size)
                        result = final_square(photo, mask, crop, refine)
                        destination = export_path(output, item.label)
                        temporary = destination.with_suffix(".tmp")
                        try:
                            result.save(temporary, format="PNG")
                            temporary.replace(destination)
                        finally:
                            temporary.unlink(missing_ok=True)
                        self.events.put(("result", index, destination, note))
                    else:
                        crop, note = suggest_crop(mask, photo.size)
                        self.events.put(("frame", index, crop, note))
                except Exception as exc:
                    self.events.put(("error", index, f"{type(exc).__name__}: {exc}"))
                    errors += 1
            done = len(batch) - errors
            summary = f"{done} {'exported' if exporting else 'framed'} · {errors} errors"
            if output:
                summary += f" · {output}"
            self.events.put(("done", summary, output))
        except OSError as exc:
            self.events.put(("done", f"Could not create export folder. {exc}", None))

    def receive_events(self):
        refresh_list = refresh_preview = False
        try:
            while True:
                event, *data = self.events.get_nowait()
                if event == "status":
                    self.status.set(data[0])
                elif event == "done":
                    self.status.set(data[0])
                    self.output = data[1] or self.output
                    self.busy = False
                    if self.watching.get():
                        self.watch_output = self.output
                    refresh_list = refresh_preview = True
                else:
                    index, *payload = data
                    photo = self.photos[index]
                    photo.error = ""
                    if event == "frame":
                        photo.suggested, note = payload
                        if not photo.manual:
                            photo.crop, photo.framing, photo.result = photo.suggested, note, None
                            if photo.suggested is not None:
                                photo.crop_ratio = FREE_CROP
                    elif event == "result":
                        photo.result, photo.result_note = payload
                        if photo.watched:
                            self.seen.add(photo.label)
                            save_seen(self.seen)
                    else:
                        photo.error, photo.result = payload[0], None
                    refresh_list = True
                    refresh_preview |= index == self.index
        except Empty:
            pass
        if refresh_list:
            self.refresh_list()
        if refresh_preview:
            self.show_photo()
        self.root.after(70, self.receive_events)


if __name__ == "__main__":
    root = tk.Tk()
    app = None
    try:
        comfy_home = Path(sys.argv.pop(1))
        app = ListingPrep(root, comfy_home)
        if len(sys.argv) > 1:
            app.load_folder(Path(sys.argv[1]))
        elif WATCH_FOLDER.is_dir():
            app.start_watch()
        root.mainloop()
    except Exception as exc:
        messagebox.showerror("Listing Prep", str(exc))
    finally:
        if app is not None and not app.busy:
            app.engine.close()
