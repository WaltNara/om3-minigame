"""Source-pixel geometry shared by the SR job and a future playback preview."""


def crop_box(size, origin=None):
    """Return the half-size crop, clamped and aligned to a YCbCr 4:2:2 pair."""
    width, height = size
    if not 4 <= width <= 8192 or width % 4 or not 2 <= height <= 8192 or height % 2:
        raise ValueError("Expected width divisible by four and even height, up to 8192")
    w, h = width // 2, height // 2
    x, y = origin if origin is not None else (w // 2, h // 2)
    x, y = min(max(0, x), w) & ~1, min(max(0, y), h)
    return x, y, x + w, y + h


def project_box(box, source_size, image_area):
    """Map source pixel edges into the displayed, letterboxed image area."""
    x, y, r, b = box
    width, height = source_size
    left, top, display_width, display_height = image_area
    return (left + x * display_width // width, top + y * display_height // height,
            left + r * display_width // width, top + b * display_height // height)


def detail_crop(size, origin=None):
    """Return a half-width, half-height crop aligned to the model's input grid."""
    width, height = size
    crop_width, crop_height = width//6*3, height//6*3
    if not crop_width or not crop_height or width % 3 or height % 3:
        raise ValueError("Crop mode needs JPEG dimensions divisible by three and at least six")
    available_x, available_y = width-crop_width, height-crop_height
    x, y = origin if origin is not None else (available_x//2, available_y//2)
    x = min(max(x, 0), available_x)//3*3
    y = min(max(y, 0), available_y)//3*3
    return x, y, x+crop_width, y+crop_height


def detail_tiles(width, height, halo, tile_width=128, tile_height=96, *, region=None):
    """Yield interior and context rectangles in the 3-to-4 packed grid."""
    if width % 3 or height % 3 or min(width, height, tile_width, tile_height) < 1:
        raise ValueError("Use positive tile sizes and luma dimensions divisible by 3")
    left, top, edge_x, edge_y = region if region is not None else (0, 0, width, height)
    if (not (0 <= left < edge_x <= width and 0 <= top < edge_y <= height) or
            any(value % 3 for value in (left, top, edge_x, edge_y))):
        raise ValueError("The region must fit the source and align to its three-pixel grid")
    width, height = width // 3, height // 3
    edge_x, edge_y = edge_x//3, edge_y//3
    for y in range(top//3, edge_y, tile_height):
        for x in range(left//3, edge_x, tile_width):
            right, bottom = min(x + tile_width, edge_x), min(y + tile_height, edge_y)
            context = (max(x - halo, 0), max(y - halo, 0),
                       min(right + halo, width), min(bottom + halo, height))
            yield (x, y, right, bottom), context
