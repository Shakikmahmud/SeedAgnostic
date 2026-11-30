# Barley Edge

Barley Edge 0.5.2 is the Raspberry Pi capture application. It numbers tray positions, extracts RGB foreground images and binary masks, and lets the operator check each observation before uploading it to private Supabase Storage.

## Install and start

On the Pi, open this directory and run:

```bash
bash install_pi.sh
bash run_pi.sh
```

Use 64-bit Raspberry Pi OS and a working camera. The default profile is a 4 × 6 dark-panel tray and a USB webcam at `/dev/video0`. The installer creates `config.json` from `config.example.json`. Set a unique `experiment_id` and the appropriate `naming.time_zone` before collecting data. Open the console on the Pi’s network address at port 8080 and use the access code printed on the Pi.

The [user guide](../USER_GUIDE.md#2-install-barley-edge-on-the-pi) covers camera alignment, segmentation checks, and local and cloud transfer. For a trial, select **Test supplied tray photo** and check the overlay. The supplied example uses a 180° rotation. Start each capture manually and enter its tray number, experiment day, date and 24-hour clock time.

## Outputs

For tray 101, row 1, column 2 on Day 1 at 07:27, expect `rgb/101_1x2_Day1_072700.png` and `masks/101_1x2_Day1_072700.png`. The mask stores foreground as 255 and background as 0. The masked RGB retains the source crop’s foreground pixels and sets the background to black. Source crops and whole-tray previews are also available. The [Storage format](docs/CLOUD_SCHEMA.md) defines object paths and verification records.

Use `configure_supabase.py` to connect the Pi to your private bucket. Enter the key through the local prompt. In the default RAM-buffer configuration, finish uploading pending observations before shutdown. To keep processed files on disk, use `edge.py process --output` as shown in the [user guide](../USER_GUIDE.md#import-a-folder-or-zip).

## Development

| Path | Responsibility |
| --- | --- |
| `edge.py`, `barley/web.py` | Command-line entry point and capture console |
| `barley/vision.py`, `barley/pipeline.py` | Grid detection, orientation, foreground extraction and manifests |
| `barley/cloud.py`, `receiver.py` | Verified cloud uploads and retrieval |
| `validation/` | Regression tests |

See [capture tests](docs/VALIDATION.md) for reproducible checks.
