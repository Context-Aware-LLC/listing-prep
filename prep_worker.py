"""Cut out photos for another program: one JSON request per line in, one JSON answer per line out.

    python -u prep_worker.py <COMFY_HOME>
"""

from pathlib import Path
import json
import os
import sys

from PIL import Image

from matte import DETAIL_RESOLUTION, MatteModel, contains, final_square, foreground_bounds, read_photo, suggest_crop


def save_png(image, path):
    """Appears under its own name only once it is complete."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        image.save(temporary, format="PNG")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def cut(request, engine):
    photo = read_photo(request["photo"])
    saved = Path(request["mask"])
    if saved.is_file():
        with Image.open(saved) as opened:
            mask = opened.copy()
    else:
        mask = engine.get_mask(request["model"], photo, DETAIL_RESOLUTION)
        save_png(mask, saved)

    bounds = foreground_bounds(mask, photo.size)
    suggested, note = suggest_crop(mask, photo.size)
    if bounds is None:
        raise ValueError(note)
    crop = suggested
    if request["manual"]:
        crop = tuple(request["crop"]) if request["crop"] else None
        crosses = crop is not None and not contains(crop, bounds)
        note = "Manual crop crosses detected foreground. Check the export." if crosses else ""
    save_png(final_square(photo, mask, crop, request["refine"]), Path(request["out"]))
    return {"crop": crop and list(crop), "suggested": suggested and list(suggested), "note": note}


def handle(request, engine):
    try:
        return {"id": request["id"], "ok": True, **cut(request, engine)}
    except Exception as exc:
        return {"id": request.get("id"), "ok": False, "error": str(exc) or type(exc).__name__}


def serve(engine):
    # Libraries print to stdout. Keep a private copy for the answers and send
    # everything else, native code and child processes included, to stderr.
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")

    def answer(message):
        protocol.write(json.dumps(message) + "\n")
        protocol.flush()

    answer({"ready": True})
    for line in sys.stdin:
        if line.strip():
            answer(handle(json.loads(line), engine))


if __name__ == "__main__":
    # ComfyUI reads sys.argv itself, so its folder must not stay there.
    model = MatteModel(Path(sys.argv.pop(1)))
    try:
        serve(model)
    finally:
        model.close()
