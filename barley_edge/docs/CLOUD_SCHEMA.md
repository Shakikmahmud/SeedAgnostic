# Capture Storage format

The default bucket name is `barley-seed`. Use a private Storage bucket.
New observation manifests use schema_version barley-edge/3 and naming_mode
manual_time. The completion envelope remains barley-storage/1, state complete.

## Identifiers and paths

Example: tray 101, Day 1, 14:00:00, row 1, column 1. Every key below starts with
EXPERIMENT/. Demo uploads add -demo to the experiment name.

| Kind | Object key after the experiment prefix |
| --- | --- |
| RGB | `tray_101/Day1/140000/rgb/101_1x1_Day1_140000.png` |
| Mask | `tray_101/Day1/140000/masks/101_1x1_Day1_140000.png` |
| Crop | `tray_101/Day1/140000/crops/101_1x1_Day1_140000.png` |
| Original whole frame | `tray_101/Day1/140000/full_trays/101_Day1_140000.png` |
| Aligned whole frame | `tray_101/Day1/140000/rectified/101_Day1_140000.png` |
| Overview | `tray_101/Day1/140000/previews/101_Day1_140000_overlay.jpg` |
| Contact sheet | `tray_101/Day1/140000/previews/101_Day1_140000_contact_sheet.jpg` |
| Completion | `_complete/101_Day1_140000.json` |

The seed basename is TRAY_ROWxCOLUMN_DayDAY_HHMMSS.png. The whole frame omits
seed position. Stable seed ID is 101-R01-C01; row/column follow the aligned tray.
RGB and mask share a basename in different folders. The completion folder stays
at the experiment root for polling compatibility.

Experiment Day is manual, not calculated from clock time. capture_date,
capture_time, capture_time_zone, capture_datetime_local and captured_at_utc
describe the entered observation time. time_input_source is manual.
filename_time is HHMMSS. The UI accepts HH.MM, so 07.27 normalizes to capture_time
07:27:00 and filename_time 072700. This changes input notation, not the schema.
Optional device_acquired_at_utc independently audits
webcam acquisition; imports may have no device time. ingested_at_utc records
processing. Date and zone cannot be recovered from the basename alone; read the
manifest. Use a new experiment ID for each biological run.

For 24 seeds there are 76 images: 24 crops, 24 RGB, 24 masks and four
whole-frame/diagnostic images. The completion makes 77 cloud objects.
frame_assets identifies the source, aligned frame and previews. The local CSV
is an optional export index and is not separately uploaded.

## Publication and receiving

Completion JSON contains the capture manifest, its original SHA-256 and the
image keys, relative paths, sizes and hashes. Writes are create-only.
Every image is downloaded and verified before publication. The completion
record is itself read back before local image cleanup. Receivers wait for a
completion record, then verify all listed bytes.

Retrying the same pending record reuses matching objects. A matching completion
record can be verified after local cleanup. A different observation with the
same tray/day/HHMMSS is refused. Partial uploads have no complete marker.
Losing the pending RAM record before completion may require operator recovery
of private partial objects; the app does not delete them automatically.

receiver.py paginates _complete, polls at a chosen interval and downloads new
observations under EXPERIMENT/tray_TRAY/DayDAY/HHMMSS/ on the receiving computer.
Numeric filename sorting puts Day 2 before Day 10 and preserves clock order.

Legacy barley-edge/2 manifests and four-slot filenames retain their original
keys and receiving layout. New acquisitions use schema 3. Privileged Storage
operations remain in the trusted Python backend. Browser previews require the
local session; the cloud key is never returned to browser code.
