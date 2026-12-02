"""Full-frame 4/3 luma super-resolution network and tiled inference."""

import torch
from torch import nn
from torch.nn import functional as F

from geometry import detail_tiles
from sr43_int import VARIANTS


class ResidualBlock(nn.Module):
    def __init__(self, width):
        super().__init__()
        inner = width // 2
        self.correction = nn.Sequential(
            nn.Conv2d(width, inner, 1),
            nn.ReLU(),
            nn.Conv2d(inner, inner, 3, padding=1),
            nn.ReLU(),
            nn.Conv2d(inner, width, 1),
        )

    def forward(self, features):
        return features + self.correction(features)


class DetailNet(nn.Module):
    def __init__(self, variant):
        super().__init__()
        width, depth = VARIANTS[variant]
        self.halo = depth + 2
        self.layers = nn.Sequential(
            nn.Conv2d(9, width, 3, padding=1),
            *(ResidualBlock(width) for _ in range(depth)),
            nn.Conv2d(width, 16, 3, padding=1),
        )
        # Begin training at the bicubic baseline.
        nn.init.zeros_(self.layers[-1].weight)
        nn.init.zeros_(self.layers[-1].bias)

    def forward(self, luma):
        # Input and output channels use row-major phase order.
        packed = F.pixel_unshuffle(luma - 128 / 255, 3)
        return F.pixel_shuffle(self.layers(packed), 4)


def load_model(checkpoint, device):
    state = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if state["format"] != 1:
        raise ValueError("Unsupported super-resolution checkpoint format")
    model = DetailNet(state["variant"])
    model.load_state_dict(state["model"])
    return model.to(device=device, memory_format=torch.channels_last).eval()


@torch.inference_mode()
def tiles(model, luma, tile_width=128, tile_height=96, *, region=None):
    """Yield valid output rectangles and their luma residuals in scan order."""
    height, width = luma.shape[-2:]
    device = next(model.parameters()).device
    for inner, context in detail_tiles(width, height, model.halo, tile_width, tile_height,
                                       region=region):
        x, y, right, bottom = inner
        left_halo, top_halo, right_halo, bottom_halo = context
        src = luma[..., 3*top_halo:3*bottom_halo, 3*left_halo:3*right_halo]
        src = src.to(device=device, memory_format=torch.channels_last)
        result = model(src)
        top, left = 4*(y - top_halo), 4*(x - left_halo)
        valid = result[0, 0, top:top+4*(bottom-y), left:left+4*(right-x)]
        yield (4*x, 4*y, 4*right, 4*bottom), valid.cpu()
