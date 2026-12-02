# OM-3 Enhance 2× 1.0

> **Camera confirmation.** This combined firmware (updater `e1190bb8ac76…`) has passed a real-camera test. The camera owner reports all features working well, with only a slight boot-time increase of under one second.

For the OM SYSTEM OM-3, firmware **1.1 / E147 build 1100**. This package combines playback Enhance, the five native Games and ES Sound. It includes the matched model and A53 worker, plus the stock updater for restoration.

## Install

1. Fully charge the battery and extract the ZIP. Copy the **contents of `card/`** to the root of the SD card. The updater goes at `DCOLYMP/E1479999.BIN`. Keep photos on the card and merge the supplied `OM3MOD` directory with any existing files.
2. Eject the card and insert it with the camera off. Hold **OK** while turning the camera on. Keep holding until the updater starts. Leave the camera powered and the card in place during writing. Wait for the completion lamp to blink.
3. Power off. On the computer, remove only `DCOLYMP/E1479999.BIN` from the card. Keep all supplied `OM3MOD` files, including the three files under `OM3MOD/SR`. Start the camera normally with the card inserted.

`SHA256SUMS` lists the expected hashes for the extracted files. On Windows, use `Get-FileHash .\card\DCOLYMP\E1479999.BIN` to check the updater before copying.

## Enhance a photo

1. In playback, open a landscape JPEG and press **OK**. Go to **JPEG Edit → Enhance 2×**.
2. Move the rectangle with the arrow buttons and change its size with a dial. Press **OK**, then choose **Yes**. The native Busy bar shows progress.
3. When Busy closes, playback shows a new JPEG. The original remains on the card. Use **JPEG Edit → Crop** for a conventional crop.

Enhance doubles each dimension of the selected crop, with presets limited so the output fits within the source dimensions. On a 5184 × 3888 JPEG, the tested presets run from 320 × 240 to 2560 × 1920, yielding 640 × 480 to 5120 × 3840. Start with a small, detailed area. Large crops take longer, and blur and noise can limit how much detail the model can recover.

On the preceding camera-tested build, the smallest crop took about 6 seconds in the worker plus JPEG saving. The largest took about 2 min 45 s from confirmation to result. Both used DML throughout. The release uses the same trained weights and inference layout, with fresh simulator checks for the shipped image.

The camera uses A53 if its initial DML quality or speed checks fail. If a transfer fails during rendering, the camera closes the edit with an error. The release generates no Enhance diagnostic files. Older `M5EVENT.TXT`, `M5SAVE.BIN` and `M5DMLSR.BIN` files can be removed from `OM3MOD/SR` if present.

## Games and ES Sound

- Select **COLOR 1–4 → Picture Mode → Games** in the Super Control Panel. Choose a game with the arrows and **OK**. A shutter half-press returns to shooting.
- Open **MENU → Setup → Information Record → ES sound** to select a sound. Use a silent shutter mode marked with a heart. **Silent** disables the added sound.

## Restore stock firmware

Copy `restore/DCOLYMP/E1479999.BIN` to the SD card in place of the modified updater and repeat the installation procedure. Once the stock update completes, remove the updater from the card again. Removing files from the card alone leaves the installed firmware in place.
