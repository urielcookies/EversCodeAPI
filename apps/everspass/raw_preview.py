"""Takes the preview out of a RAW photo, as its own program: python -m apps.everspass.raw_preview <raw> <jpeg>

A damaged file can crash the library that reads it, which then only ends this program and not the whole server.
"""

import io
import sys

import rawpy
from PIL import Image, ImageOps

ORIENTATION_TAG = 0x0112
# Still more than the biggest thumbnail
SMALLEST_SIDE = 1200
# How LibRaw says a photo was turned, and what makes it upright
TURNS = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90, 6: Image.Transpose.ROTATE_270}


def read_preview(path: str) -> Image.Image:
    with rawpy.imread(path) as raw:
        turned = raw.sizes.flip
        preview = raw.extract_thumb()
    if preview.format == rawpy.ThumbFormat.JPEG:
        image = Image.open(io.BytesIO(preview.data))
        # Reads big previews at a smaller size, which takes far less memory
        image.draft("RGB", (SMALLEST_SIDE, SMALLEST_SIDE))
    else:
        image = Image.fromarray(preview.data)
    # Some cameras already save it upright, and LibRaw still adds a note to turn it
    if turned in (5, 6) and image.height > image.width:
        return image.convert("RGB")
    if image.getexif().get(ORIENTATION_TAG, 1) != 1:
        return ImageOps.exif_transpose(image).convert("RGB")
    return (image.transpose(TURNS[turned]) if turned in TURNS else image).convert("RGB")


if __name__ == "__main__":
    read_preview(sys.argv[1]).save(sys.argv[2], format="JPEG", quality=90, exif=b"")
