from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .common import safe_id, sha256, utc_now, write_json
from .naming import hourly_frame_assets,seed_filename,validate_timepoint,validate_hourly_timepoint
from .timepoints import manual_datetime,from_aware_datetime
from .vision import VisionError, detect_cells, panel_support, read_image, recognize_labels, rectify, save_image, segment_seed


def process_image(source: Path, destination: Path, config: dict, *, capture_id: str,
                  tray_override: str | None = None, captured_at: str | None = None,
                  capture_source: str = "imported_image", day: int | None = None,
                  capture_number: int | None = None,capture_time: str | None=None,
                  capture_date: str | None=None,rotation_degrees: int | None=None,
                  device_acquired_at_utc: str | None=None) -> dict:
    safe_id(capture_id,"capture ID")
    safe_id(config["experiment_id"],"experiment ID")
    naming = config.get("naming",{"day":1,"capture_number":1})
    hourly=naming.get('mode')=='manual_time'
    clock=None;time_fields={}
    if hourly:
        if capture_number is not None:
            raise ValueError('This profile uses manually entered clock time, not capture-slot numbers.')
        if capture_date is not None or capture_time is not None:
            time_fields=manual_datetime(capture_date,capture_time,naming.get('time_zone','Europe/London'))
            if captured_at and from_aware_datetime(captured_at,naming.get('time_zone','Europe/London'))['captured_at_utc']!=time_fields['captured_at_utc']:
                raise ValueError('The complete timestamp conflicts with the manually entered capture date/time.')
        elif captured_at:
            time_fields=from_aware_datetime(captured_at,naming.get('time_zone','Europe/London'))
        else:
            raise ValueError('Enter the capture date and time manually.')
        day,clock=validate_hourly_timepoint(day if day is not None else naming['day'],time_fields['filename_time'])
        captured_at=time_fields['captured_at_utc']
        if not tray_override:
            raise VisionError('Enter the tray number manually for this profile.')
    else:
        day,capture_number = validate_timepoint(day if day is not None else naming["day"],
                                               capture_number if capture_number is not None else naming["capture_number"])
    if captured_at and not hourly:
        parsed = datetime.fromisoformat(captured_at.replace("Z","+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Capture time requires a timezone, e.g. 2026-11-12T12:00:00+00:00.")
        captured_at = parsed.astimezone(timezone.utc).isoformat()
    destination.mkdir(parents=True,exist_ok=True)
    layout=dict(config['layout'])
    if rotation_degrees is not None: layout['rotation_degrees']=int(rotation_degrees)
    config={**config,'layout':layout}
    frame_assets={'original':'original.png','rectified':'rectified.png','overlay':'overlay.jpg','contact_sheet':'contact_sheet.jpg'}
    if hourly:
        frame_assets=hourly_frame_assets(str(tray_override).strip(),day,clock)
    write_json(destination/'working_image.json',{'frame_assets':frame_assets,'layout':layout})
    image = read_image(source)
    save_image(destination/frame_assets['original'],image)
    frame = rectify(image,config["layout"])
    save_image(destination/frame_assets['rectified'],frame)
    cells = detect_cells(frame,config)
    # Keep the OCR's temporary label images in the same RAM workspace as the
    # acquisition, rather than the operating system's disk-backed /tmp.
    ocr_config = {**config,"ocr":{**config["ocr"],"temp_dir":str(destination)}}
    ocr = recognize_labels(frame,cells,ocr_config)
    raw_tray = ocr["tray"]["text"]
    tray_confidence = ocr["tray"]["confidence"]
    pattern = config["ocr"].get("tray_id_pattern","[0-9]{3,6}")
    if tray_override:
        tray = str(tray_override).strip()
        if not re.fullmatch(pattern,tray):
            raise VisionError("The manual tray ID must match the configured digit pattern (default: 3–6 digits).")
        identity_source = "manual_entry" if hourly else "manual_override"
    else:
        if not re.fullmatch(pattern,raw_tray) or tray_confidence<float(config["ocr"]["min_confidence"]):
            raise VisionError(f"Tray OCR needs review (read {raw_tray or 'nothing'}, score {tray_confidence}). "
                              "Enter the printed tray ID in the manual tray field and process again.")
        tray,identity_source = raw_tray,"ocr"
    safe_id(tray,"tray ID")
    overlay = frame.copy()
    seeds,tiles = [],[]
    for cell in cells:
        row,column = cell["row"],cell["column"]
        seed_id = f"{tray}-R{row:02d}-C{column:02d}"
        x,y,bw,bh = cell["box"]
        crop = frame[y:y+bh,x:x+bw].copy()
        mask,masked,qc = segment_seed(crop,config["segmentation"],panel_support(cell))
        filename = seed_filename(tray,row,column,day,capture_number,capture_time=clock)
        assets = {"crop":str(Path("crops")/filename),"masked_rgb":str(Path("rgb")/filename),
                  "binary_mask":str(Path("masks")/filename)}
        for key,array in [("crop",crop),("masked_rgb",masked),("binary_mask",mask)]:
            save_image(destination/assets[key],array)
        record = dict(seed_id=seed_id,experiment_id=config["experiment_id"],tray_id=tray,
                      row=row,column=column,position_source=cell["position_source"],
                      cell_bbox_xywh=cell["box"],cell_polygon_xy=cell.get("cell_polygon_xy"),assets=assets,segmentation_qc=qc,
                      panel_detection={key:cell[key] for key in ('panel_axis_fill','panel_rotated_fill','detection_threshold') if key in cell},
                      filename=filename,day=day,capture_number=capture_number,
                      capture_time=time_fields.get('capture_time'),filename_time=clock,
                      annotation=None,germination_prediction=None)
        seeds.append(record)
        colour = (0,190,110) if qc["status"]=="ok" else (0,140,255)
        cv2.rectangle(overlay,(x,y),(x+bw,y+bh),colour,2)
        cv2.putText(overlay,f"R{row:02d} C{column:02d}",(x+3,y+18),cv2.FONT_HERSHEY_SIMPLEX,0.48,colour,1,cv2.LINE_AA)
        tile = np.full((172,240,3),245,np.uint8)
        scale = min(224/bw,125/bh)
        scaled = cv2.resize(masked,(max(1,round(bw*scale)),max(1,round(bh*scale))))
        sh,sw = scaled.shape[:2]
        tile[8:8+sh,8:8+sw] = scaled
        cv2.putText(tile,seed_id,(8,158),cv2.FONT_HERSHEY_SIMPLEX,0.48,(40,50,40),1,cv2.LINE_AA)
        tiles.append(tile)
    contact = np.vstack([np.hstack(tiles[i:i+int(config["columns"])])
                         for i in range(0,len(tiles),int(config["columns"]))])
    save_image(destination/frame_assets['overlay'],overlay)
    save_image(destination/frame_assets['contact_sheet'],contact)
    warnings = []
    if not ocr["grid_labels_verified"]:
        warnings.append("Some printed row/column labels were not verified by OCR. Positions follow geometry; check orientation.")
    if tray_override and not config['layout'].get('tray_id_roi'):
        warnings.append("Tray number was entered manually because no tray-number label region is configured.")
    elif tray_override and tray_override != raw_tray:
        warnings.append("Manual tray ID differs from the OCR result; the manual value is recorded explicitly.")
    # Full config records segmentation settings/calibration, but excludes credentials.
    manifest = dict(schema_version="barley-edge/3" if hourly else "barley-edge/2",capture_id=capture_id,experiment_id=config["experiment_id"],
                    tray_id=tray,tray_id_source=identity_source,captured_at_utc=captured_at,
                    ingested_at_utc=utc_now(),capture_source=capture_source,day=day,capture_number=capture_number,
                    interval_hours=1 if hourly else 6,naming_mode='manual_time' if hourly else 'legacy_slot',
                    frame_assets=frame_assets,device_acquired_at_utc=device_acquired_at_utc,
                    reported_seed_spacing_cm=config.get('reported_seed_spacing_cm'),
                    rows=int(config["rows"]),columns=int(config["columns"]),seed_count=len(seeds),
                    original_size=[image.shape[1],image.shape[0]],rectified_size=[frame.shape[1],frame.shape[0]],
                    label_ocr=ocr,layout=config["layout"],segmentation_method=config["segmentation"].get("method","dark_background_difference_v1"),
                    segmentation_settings=config["segmentation"],warnings=warnings,
                    review_count=sum(s["segmentation_qc"]["status"]=="review" for s in seeds),seeds=seeds)
    manifest.update(time_fields)
    with (destination/"seed_index.csv").open("w",newline="",encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["experiment_id","tray_id","seed_id","row","column","capture_id","captured_at_utc",
                         "day","capture_time","capture_date","capture_time_zone","filename","crop","masked_rgb","binary_mask","segmentation_status","foreground_pixels"])
        for s in seeds:
            writer.writerow([s["experiment_id"],tray,s["seed_id"],s["row"],s["column"],capture_id,captured_at or "",
                             day,time_fields.get('capture_time',''),time_fields.get('capture_date',''),time_fields.get('capture_time_zone',''),s['filename'],
                             s["assets"]["crop"],s["assets"]["masked_rgb"],s["assets"]["binary_mask"],
                             s["segmentation_qc"]["status"],s["segmentation_qc"]["foreground_pixels"]])
    assets = [destination/value for value in frame_assets.values()]+[destination/'seed_index.csv']
    for directory in ("crops","rgb","masks"):
        assets += sorted((destination/directory).glob("*.png"))
    manifest["files"] = [dict(path=p.relative_to(destination).as_posix(),sha256=sha256(p),size_bytes=p.stat().st_size)
                         for p in assets]
    write_json(destination/"manifest.json",manifest)
    return manifest
