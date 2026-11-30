# BarleyEdge user guide

Use **Barley Edge** on a Raspberry Pi to capture trays and produce one segmented colour image and one binary mask per seed. Use **Barley Review** on a workstation to follow the same seed through time, record observations, and train or run compatible models from your own data.

## 1. Install Barley Review

Extract the repository or clone it from GitHub, then open the `Barley_Review` folder. Use 64-bit Python 3.11–3.13. Installation needs internet access to download the Python packages. The app opens at `http://127.0.0.1:8765` on the workstation.

**Windows**

Double-click `INSTALL_WINDOWS.bat`, then `START_WINDOWS.bat`. The same launchers work from a PowerShell terminal in VS Code.

```powershell
.\INSTALL_WINDOWS.bat
.\START_WINDOWS.bat
```

The app runs in the background. Use `STOP_WINDOWS.bat` after active jobs finish. For a foreground session, run `.\.venv\Scripts\python.exe run.py` and stop it with Ctrl+C.

**Linux or macOS**

```bash
bash install.sh
bash start.sh
```

Keep the terminal open while the app runs. Ctrl+C stops the server. To try the review workflow without connecting a Pi or Supabase, choose **Explore the supplied tray** on the Overview page. It contains 24 example RGB–mask pairs in a separate experiment.

## 2. Install Barley Edge on the Pi

The standard setup is a Raspberry Pi with 64-bit Raspberry Pi OS, an overhead USB webcam and a 4 × 6 tray. Place one seed on each separate dark panel. Keep the row and column labels, all panels and enough margin around the tray in the image. Use steady lighting and minimise glare. The supplied configuration requests 1920 × 1080 pixels from `/dev/video0`.

Copy or clone the repository onto the Pi. Run the following in its `barley_edge` directory from the Pi terminal or an SSH session connected to the Pi.

```bash
bash install_pi.sh
v4l2-ctl --list-devices
```

The installer creates `config.json` from the example on first use. Set `experiment_id` to a unique name for your run, and set `naming.time_zone` to the appropriate time zone. Keep the same experiment ID and tray numbering throughout the run. Set `camera.device` if the USB camera uses a different device path.

```bash
bash run_pi.sh
```

Open `http://PI_IP_ADDRESS:8080` in a browser on the same trusted network, replacing `PI_IP_ADDRESS` with the Pi’s address. Enter the local access code printed in the Pi terminal. Keep that terminal running during capture. Use **Test supplied tray photo** to try segmentation. The sample needs a 180° rotation. Use 0° for a live image already oriented with row 1 at the top and column 1 on the left.

## 3. Capture and check a tray

1. Enter the **Tray number**, **Experiment day**, **Capture date**, and **Hour**. Set the device time zone in the capture configuration before collecting data. Enter `07.27` or `07:27` for 07:27 in 24-hour time. The filename code is `072700`.
2. Choose **Capture from webcam** or **Import an existing tray image**. Repeat manually at each intended capture time. Set the experiment day for each capture.
3. Inspect the tray overlay for all 24 positions and verify the row and column order. Inspect the RGB and mask views, especially positions flagged **Check segmentation**. Possible reasons include an empty cell, retained pixels touching a panel edge, or rejected foreground. Improve the photo or use **Calibrate layout** and retry when a panel is missing. Automatic mode looks for separate dark panels. The fixed-grid box applies when you select the fixed-grid method.
4. Confirm the reviewed capture and select **Upload to Supabase** when using cloud storage. The app uploads the complete image set, verifies its bytes and publishes a completion record. The default RAM buffer releases the staged images only after verification. Retry failed uploads while the Pi is running because rebooting clears the RAM buffer.

## 4. Move observations into the reviewer

The same basename identifies a seed image and its mask. For example, `101_1x2_Day1_072700.png` identifies tray 101, row 1, column 2, Day 1 at 07:27. Keep the type folders separate.

```text
tray_101/
  Day1/
    072700/
      rgb/101_1x2_Day1_072700.png
      masks/101_1x2_Day1_072700.png
      crops/101_1x2_Day1_072700.png
      full_trays/101_Day1_072700.png
```

### Import a folder or ZIP

Select your experiment in **Barley Review → Import & sync**. Choose a ZIP, a downloaded dataset folder, or a folder path on the workstation. A downloaded Google Drive archive works as a local ZIP. Keep an experiment per biological run, and import multiple trays into the same experiment when they belong to the same run.

To process a stored tray photo without cloud storage, run `edge.py process` with an explicit output directory on the Pi. This example creates a new demonstration capture. Use the real tray number, date, time and orientation for a research photo.

```bash
.venv/bin/python edge.py process \
  --image examples/final_tray.png --tray-id 101 --day 1 \
  --capture-date 2026-01-01 --capture-time 07:27 --rotation 180 \
  --output "$HOME/barley-observations/tray_101/Day1/072700"
```

Inspect the generated overlay and masks, then copy the `barley-observations` folder to the workstation and import it. The optional `crops`, `full_trays`, `rectified` and `previews` folders provide capture context. Use six-digit `HHMMSS` timestamps for reviewer imports.

### Upload and sync through Supabase

1. Create a **private** Supabase Storage bucket, for example `barley-seed`. On the Pi, use the commands below to enter your Supabase HTTPS project URL, bucket name and server-side `sb_secret_` key. The helper prompts for the key and stores it outside the source directory.

   ```bash
   .venv/bin/python configure_supabase.py
   .venv/bin/python edge.py cloud-check
   ```

2. Start the capture console with `bash run_pi.sh`. If it was already running, stop it with Ctrl+C and start it again to load the connection settings. Upload a reviewed observation. In **Barley Review → Settings → Supabase connection**, enter your project URL, bucket name and a compatible server-side key. Save the connection and select **Test & list experiment folders**. Keep the key and local workspace private.
3. In **Import & sync**, select the relevant experiment folder. Use **Check cloud inventory**, then **Fill gaps & merge locally**. The reviewer downloads missing RGB and mask assets and can also keep source crops and whole-tray images. The review app’s sync operation lists and downloads cloud files.

Matching images from different sources are stored once for the same observation. Images at distinct capture times remain distinct observations. If the same seed, capture time and image kind have different pixels, open **Dataset → Resolve image conflicts** and select the correct version. Selecting a different RGB version requires renewed review of the previous annotation. Missing hours remain gaps until their images are imported.

## 5. Review seeds and export annotations

1. In **Settings → Reviewer & label protocol**, record your reviewer name and agreed germination criterion. Define and confirm the three review states before preparing a training set.
2. In **Review seeds**, select a tray and position, such as **1×2**. Use the timeline to compare the current capture with the previous available observation and the closest capture on the previous day. Check the displayed times, which reflect available images.
3. Compare RGB and mask views and the measurement charts. The charts cover foreground area, colour, brightness and other image measurements. Area remains in pixels unless independently calibrated.
4. Choose **Germinated**, **In progress** or **Not germinated** for the current image and select **Save review** or **Save & next**. A review records the reviewer, state, optional note and RGB image version. Interpret **Not germinated** at the observed time using your recorded criterion.
5. Use **Seed CSV** to export one seed’s reviewed captures. Use **Dataset → Export annotations CSV** for the experiment. The Overview shows overall charts for completed trays. If a spreadsheet has locked an export file, close it and export again.

## 6. Train a model or run predictions

### Train the included classifier

Review observations across all three states and resolve image conflicts. The built-in trainer requires at least eight eligible, distinct images per state and six independent seed/content groups. A usable grouped split may need more data.

1. Select **Models → Prepare balanced dataset** and review the class counts and exclusions. All observations from the same seed are assigned to the same side of the split. The training subset is balanced and the held-out set retains its observed distribution.
2. Select **Review training request**, check the prepared dataset and choose **Approve & train**. An image or annotation change requires a fresh plan and approval.
3. Inspect the held-out metrics, then select **Activate for predictions** on the fitted model. In **Review seeds**, select an observation and click **Predict this observation**. Save a prediction as a review only after confirming it yourself.

### Use a compatible model trained elsewhere

Use **Export dataset for your architecture** to obtain images and a grouped split. Train externally, then upload a compatible fitted artifact under **Models → Upload own model**. See the [model integration contract](Barley_Review/MODEL_CONTRACT.md) for ONNX and baseline bundles and the [RBF SVM adapter](Barley_Review/docs/RBF_SVM.md) for the binary sequence format. A blank SVM framework can be registered for external training. A fitted bundle is required for activation.

For a sequence SVM, import the Day 1 dry-reference image and any earlier captures for that seed. Set the actual dry-reference time under **Settings → Tray settings → Edit** when it differs from the model’s setting. The app shows the binary decision and any review suggestion separately. Scores come from the model. The held-out results describe its observed performance.

## 7. Back up and manage local data

Find the workstation’s data folder at **Settings → Local workspace**. The Windows default is `%LOCALAPPDATA%\BarleyReview`. `BARLEY_REVIEW_HOME` or the server’s `--data-dir` option selects a different folder. Stop the app before backing up the full workspace. Keep the database and images outside the source folder. The workspace can contain `cloud.key`, so keep the backup private or omit that key before sharing.

To remove a tray, use **Settings → Tray settings → Delete tray** and enter the requested confirmation. This permanently removes the tray’s app-managed local records and dependent artifacts. Cloud originals and the original import folder are preserved. If you later want the tray back from a backup, choose **Allow importing again** before importing it.

## Troubleshooting

| Issue | What to check |
| --- | --- |
| Pi console stops when a terminal closes | Reconnect to the Pi, run `bash run_pi.sh` from `barley_edge`, and reopen its address. Keep the foreground process running. |
| Panels are missing or misnumbered | Include the whole grid, separate the dark panels, and check rotation against the row and column labels. For a fixed grid, calibrate the full grid region. |
| Reviewer page does not open | Start Barley Review on the workstation and open `http://127.0.0.1:8765`. The Windows launcher writes errors under `logs/launcher-error.log` in the local workspace. |
| Supabase access fails | Check the project URL, private bucket, key and experiment folder. Save and test the connection before trying sync. |
| An expected mask or hour is missing | Check the source folder or cloud inventory for its correct filename. Import available missing files and confirm any conflicts. |
| Training stays disabled | Confirm the protocol, review more seeds across all three states, and resolve conflicts. Prepare a fresh plan after making changes. |
| A model will not activate | Check the bundle format and whether it contains fitted weights. ONNX needs the optional runtime. |
