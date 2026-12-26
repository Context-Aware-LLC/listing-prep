# Listing Prep

A Windows desktop app that turns phone photos of clothes into square, white-background listing photos, running locally on your GPU.

## Setup

1. Install [ComfyUI Desktop](https://www.comfy.org/download), recent enough to include background removal models. The app uses its Python environment.
2. Clone this repo.
3. Download `birefnet.safetensors` (and `lucida.safetensors` if you want it) from [Comfy-Org/BiRefNet](https://huggingface.co/Comfy-Org/BiRefNet/tree/main/background_removal) into the repo folder, beside `listing_prep.py`. To keep them elsewhere, put that folder's path in a `models-path.txt` file there. Each model has its own license. For BEN2, run `git clone https://huggingface.co/PramaLLC/BEN2` in the same folder (needs Git LFS); only `BEN2/model.safetensors` is used.
4. Double-click `listing-prep.cmd`. If ComfyUI is not found, set `COMFY_HOME` to the folder that contains its `.venv`.

The watched folder is `WATCH_FOLDER` near the top of `listing_prep.py`; change it to wherever your phone saves photos.

## Use

Double-click **listing-prep.cmd**. It opens watching `Downloads\Mobile Devices`: each new photo saved to the top level of that folder is cut out and exported on its own while the app is open, including photos that arrived while it was closed. The very first launch ignores what is already there. **⟲ Rotate** and **Rotate ⟳** turn a photo; export again to save it turned. To work on other photos, choose a folder of them. The batch includes its subfolders. The app runs locally using the Comfy Desktop Python environment and the checkpoints beside the launcher.

1. **Suggest crops** looks at the original photos and proposes framing for the whole batch. It uses a square crop when the detected item fits. For a wider or taller item, it trims excess background above, below, and beside the item, then fits the trimmed photo on white.
2. Review the outlines and square previews. Drag inside a crop box to move it, drag a handle or edge to resize it, or hold **Shift** while dragging to draw a new box. The square preview follows the crop as you drag. **Fit full photo** resets the crop, and **Skip photo** excludes an image from export. Check thin parts, accessories, and items close to an edge.
3. **Remove backgrounds & export** writes 1280 × 1280 RGB PNGs with a pure white background into a new `Listing Photos` batch folder inside the source folder. **Open exports** takes you there. Each export gets its own folder so you can compare runs. Original files stay in place.

Use **Crop ratio** to lock a photo's crop box to **1:1 eBay / Depop / Mercari / Grailed** or **3:4 Poshmark**. Square is a practical cover-photo default for Mercari and Grailed. Selecting a ratio adjusts an existing box. New boxes and resizes follow that ratio until you switch to **Free** or restore the crop suggestion. The app centers the crop on a 1280 × 1280 white export canvas. [eBay image ratio guide](https://playbook.ebay.com/foundations/layout-in-product/image-ratio), [Depop square framing guidance](https://docs.crosslist.com/knowledge-base/image-management/cropping-strategy), [Mercari square framing guidance](https://www.ppimage.com/blog/mercari-listing-photo-size), [Grailed square framing guidance](https://sellerkittools.com/tools/grailed-image-resizer), [Poshmark cover photo guide](https://blog.poshmark.com/2026/03/25/your-guide-to-portrait-photos/).

For **Vestiaire Collective**, upload original, unedited photos. The seller guide calls for a full front view of the item on a neutral background and says that Vestiaire crops the cover for its catalog. [Vestiaire Collective seller photo guide](https://faq.vestiairecollective.com/hc/en-us/articles/209240225-Seller-How-to-Take-Great-Photos-for-Your-Listing).

**BiRefNet** is the default. Choose **Lucida** to compare results on glass, translucent objects, or printed details. Choose **BEN2** to run [BEN2](https://huggingface.co/PramaLLC/BEN2), which always runs at 1024. Its **Refine edges** option, on by default, takes background color out of soft edges. **Fine detail** is on by default and runs the model at 1024 instead of 640. It takes longer and leaves much less background behind. Both settings export at 1280 × 1280. You can switch models and export again with the same framing. The app estimates a matte from the full original to suggest a crop. It applies the white background at export. Existing image transparency is carried through the workflow.

Supported inputs are JPEG, PNG, WebP, TIFF, and BMP. If the app flags a changing source file, choose its folder again to reload the batch.

## License

[GPL-3.0](LICENSE), matching ComfyUI, whose modules the app imports. `ben2_model.py` is Prama LLC's BEN2 code, MIT.
