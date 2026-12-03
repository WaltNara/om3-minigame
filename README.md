# OM-3 Minigames

Camera mods for the OM SYSTEM OM-3 (firmware 1.1, E147 build 1100), based on
[Caduceus for OM-3](https://github.com/androidfanman/caduceus-om3) v0.26.2:

- **Games** — five native games with paused live-view display.
- **ES sound** — selectable electronic-shutter sound on capture.
- **Enhance 2×** — neural super-resolution for a movable playback JPEG crop.

The combined Enhance 2× 1.0 updater `e1190bb8ac76` passed replay and a subsequent
camera test. The owner reported that the features worked and estimated a
boot-time increase of less than a second. The earlier Games + ES Sound package
is `8bf67c77473a`. [Enhance install and use](sr_crop/INSTALL_ENHANCE.md) · [Games and ES Sound test record](docs/STATUS.md)

## Install from a local SD package

Choose `om3-enhance-1.0-e1190bb8ac76.zip` for all three features, or
`om3-extras-8bf67c77473a.zip` for Games and ES Sound. These installer ZIPs are
generated locally and use the official E147 updater as a build input.

1. Extract the installer and copy the **contents of `card/`** to the SD root.
2. With the camera **off**, hold **OK** while powering on until the updater
   starts. Keep the battery and card in place until it finishes.
3. Power off, delete `DCOLYMP/E1479999.BIN` from the card, keep `OM3MOD/`,
   then boot normally.

To return to stock, copy `restore/DCOLYMP/E1479999.BIN` from the installer ZIP to
the same card path and repeat the updater. [Enhance install and restore](sr_crop/INSTALL_ENHANCE.md) · [Games and ES Sound install and restore](shutter_sound/INSTALL.md)

## Playback Enhance 2×

Open a landscape JPEG in playback and choose **OK → JPEG Edit → Enhance 2×**.
Move and resize the rectangle, then confirm. SESR-M5 doubles the crop width and
height, using DML for its five body layers with an A53 fallback. The native
Busy bar shows progress and the camera saves a separate JPEG.

On the instrumented predecessor, a 2560 × 1920 crop produced a 5120 × 3840
JPEG in about 2 min 45 s. That time includes the wait through playback.

## Games

Set the creative dial to **COLOR 1–4**, then open **Picture Mode → Games**
from the Super Control Panel. Live-view display updates pause while the
launcher or a game is open and resume on exit. MENU backs up one level.
A shutter half-press returns to shooting.

| Game | Controls |
| --- | --- |
| 2048 | Arrows/dials; INFO restarts |
| Minesweeper | Arrows/dials, OK to open, INFO to flag |
| Mini Mario | Left/right; Up/OK to jump; scrolling map |
| Breakout | Left/right paddle; OK launches |
| Flappy | Tap or Up/OK; slow pace, variable pipe spacing, live distance |

Flappy accepts touch and button controls. Lift your finger before pressing MENU.

## ES sound

Open **MENU → Setup → page 2, Information Record → ES sound**. Press OK,
use the arrows to pick **Silent**, **5D**, **D850**, **Ciallo**, **Man** or
**Custom**, and press OK again to select. Use Silent Single or Silent
Sequential for capture playback. **5D** and **D850** are built in. **Ciallo**,
**Man** and **Custom** load their matching WAV files from `OM3MOD` on the SD
card. **Silent** is the startup default. [Prepare SD sounds](shutter_sound/SOUND_FILES.md)

## Build and develop

- [Build and test Games and ES Sound](docs/DEVELOPMENT.md)
- [Enhance builder](sr_crop/build_m5_dml.py) · [Pinned Python dependencies](sr_crop/requirements.txt)
- [Touch development guide](docs/TOUCH_DEVELOPMENT_GUIDE.md)

For Games and ES Sound, set up the external inputs in the development guide
and run:

```powershell
py -3 shutter_sound/prepare_presets.py --fetch --public-only
py -3 build/extras.py all
```

The Enhance build also uses the Games + ES Sound image, an exported SESR-M5
graph and weights, and a captured stock DML request.

## Layout

```text
build/                 manifest, build/test driver, packager, verifier
native/                camera assembly, assets, low-level build/setup
shutter_sound/         native player, SD loader, format converter and audio replay
sr_crop/               super-resolution development, replay and integration guides
tests/                native/emulator scripts and source-only checks
docs/                 installation, development, status, touch guide
   architecture/       integration contracts
   history/            earlier installation and camera records
tools/
   diagnostics/        failure reproductions and probes
   legacy/             superseded standalone builders and packagers
   desktop-prototypes/ early desktop games
```

`vendor/`, `work/`, and `artifacts/` are ignored dependencies, generated outputs,
and packages. Private historical notes stay in ignored `docs/archive/` and
`docs/research/`. See [organization decisions](docs/REPOSITORY.md).

The Extras builder starts from the r5 game image and adds the live-view
display pause, native Setup row and SD sound loader.

## License

Apache-2.0; see [LICENSE](LICENSE) and [NOTICE](NOTICE). Caduceus is an external
Apache-2.0 dependency. Manufacturer firmware is not redistributed in this repository.
