# Listing Prep

Cuts out phone photos of clothes and puts them on a square white background, running locally on your GPU. It has no window: another program starts it and sends it photos. [Resell Agent](https://github.com/Context-Aware-LLC/resell-agent) is that program, and has the pages for picking and cropping.

## Setup

1. Install [ComfyUI Desktop](https://www.comfy.org/download), recent enough to include background removal models. The worker uses its Python environment.
2. Clone this repo.
3. Download `birefnet.safetensors` (and `lucida.safetensors` if you want it) from [Comfy-Org/BiRefNet](https://huggingface.co/Comfy-Org/BiRefNet/tree/main/background_removal) into the repo folder. To keep models elsewhere, put that folder's path in a `models-path.txt` file in the repo folder. For BEN2, run `git clone https://huggingface.co/PramaLLC/BEN2` in the models folder (needs Git LFS); only `BEN2/model.safetensors` is used. Each model has its own license.

## Protocol

```
<COMFY_HOME>\.venv\Scripts\python.exe -u prep_worker.py <COMFY_HOME>
```

`COMFY_HOME` is the folder that contains ComfyUI's `.venv`. The worker prints `{"ready": true}`, then reads one JSON request per line on stdin and writes one JSON answer per line on stdout. Everything else goes to stderr. Closing stdin stops it.

Request (every key is required):

| Key | Value |
| --- | --- |
| `id` | Returned with the answer |
| `photo` | Path of the photo. It is only read |
| `mask` | Path of the mask PNG. Reused if the file exists, otherwise written. Use a new path when the photo or model changes |
| `out` | Path for the finished 1280 × 1280 PNG |
| `model` | `BiRefNet`, `Lucida` or `BEN2` |
| `refine` | `true` takes background color out of soft edges. Meant for BEN2 |
| `manual` | `false` uses the suggested crop, `true` uses `crop` |
| `crop` | `[left, top, right, bottom]` in photo pixels, or `null` for the whole photo |

Answer: `{"id", "ok": true, "crop", "suggested", "note"}`, where `crop` is the one used, `suggested` is the worker's own, and `note` is a warning or remark that may be empty. A failure is `{"id", "ok": false, "error"}`, and the worker keeps running.

## Tests

With ComfyUI's Python, from the repo folder. No model is needed:

```
python -m unittest test_prep_worker -v
```

## License

[GPL-3.0](LICENSE), matching ComfyUI, whose modules the worker imports. `ben2_model.py` is Prama LLC's BEN2 code, MIT.
