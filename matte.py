"""Read, frame and cut out listing photos. No window: listing_prep.py and prep_worker.py share this."""

from pathlib import Path
import io
import math
import sys

from PIL import Image, ImageCms, ImageOps


SIZE = 1280
MARGIN = 24
MIN_ALPHA = 9
PREVIEW_RESOLUTION = 640
DETAIL_RESOLUTION = 1024
BEN2 = "BEN2"
MODELS = {"BiRefNet": "birefnet.safetensors", "Lucida": "lucida.safetensors", BEN2: "BEN2/model.safetensors"}
# models-path.txt, if present, names the folder that holds the checkpoints.
MODELS_PATH_FILE = Path(__file__).with_name("models-path.txt")
RESAMPLE = Image.Resampling.LANCZOS
WHITE = (255, 255, 255)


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
