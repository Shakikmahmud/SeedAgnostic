from __future__ import annotations

import csv
import io
import re
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


class VisionError(ValueError):
    pass


def read_image(path: Path) -> np.ndarray:
    with Image.open(path) as source:
        if source.width * source.height > 32_000_000:
            raise VisionError("Image exceeds 32 megapixels; reduce the camera resolution.")
        source = ImageOps.exif_transpose(source)
        rgba = source.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, "white")
        canvas.alpha_composite(rgba)
        return cv2.cvtColor(np.asarray(canvas.convert("RGB")), cv2.COLOR_RGB2BGR)


def save_image(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image):
        raise OSError(f"Could not write {path.name}.")


def rectangle(roi, shape) -> tuple[int, int, int, int]:
    h, w = shape[:2]
    if len(roi) != 4 or not all(0 <= float(v) <= 1 for v in roi):
        raise VisionError("A region must contain four normalized coordinates between 0 and 1.")
    x1, y1, x2, y2 = [float(v) for v in roi]
    if x1 >= x2 or y1 >= y2:
        raise VisionError("The region must have positive width and height.")
    return max(0, round(x1*w)), max(0, round(y1*h)), min(w, round(x2*w)), min(h, round(y2*h))


def rectify(image: np.ndarray, layout: dict) -> np.ndarray:
    rotation=int(layout.get('rotation_degrees',0))
    if rotation not in {0,90,180,270}:
        raise VisionError('Image rotation must be 0, 90, 180 or 270 degrees clockwise.')
    if rotation:
        image=cv2.rotate(image,{90:cv2.ROTATE_90_CLOCKWISE,180:cv2.ROTATE_180,270:cv2.ROTATE_90_COUNTERCLOCKWISE}[rotation])
    points = layout.get("perspective_points")
    if not points:
        return image.copy()
    points = np.asarray(points, dtype=np.float32)
    if points.shape != (4, 2) or np.any(points < 0) or np.any(points > 1):
        raise VisionError("perspective_points requires four normalized [x,y] pairs: TL, TR, BR, BL.")
    h, w = image.shape[:2]
    src = points * np.array([w-1, h-1], dtype=np.float32)
    if not cv2.isContourConvex(src.astype(np.int32)) or abs(cv2.contourArea(src)) < w*h*0.05:
        raise VisionError("The four board corners must form a convex quadrilateral in TL, TR, BR, BL order.")
    out_w, out_h = map(int, layout.get("rectified_size", [2048, 1448]))
    if not 300 <= out_w <= 6000 or not 300 <= out_h <= 6000:
        raise VisionError("Rectified dimensions must be 300–6000 pixels.")
    dst = np.array([[0,0], [out_w-1,0], [out_w-1,out_h-1], [0,out_h-1]], np.float32)
    return cv2.warpPerspective(image, cv2.getPerspectiveTransform(src, dst), (out_w, out_h))


def detect_cells(image: np.ndarray, config: dict) -> list[dict]:
    rows, columns = int(config["rows"]), int(config["columns"])
    layout = config["layout"]
    h, w = image.shape[:2]
    if layout["mode"] == "auto_dark_paper":
        return detect_paper_cells(image,config)
    if layout["mode"] == "fixed_grid":
        x1, y1, x2, y2 = rectangle(layout["fixed_grid_roi"], image.shape)
        # The outer ROI follows the outside edges of the first/last wells.
        # The gaps between wells occupy (1 - occupancy) of each pitch.
        fx, fy = map(float, layout["cell_occupancy"])
        if not (0.1 <= fx <= 1 and 0.1 <= fy <= 1):
            raise VisionError("Cell occupancy must be 0.1–1.0 in each direction.")
        pitch_x, pitch_y = (x2-x1)/(columns-1+fx), (y2-y1)/(rows-1+fy)
        boxes = []
        for r in range(rows):
            for c in range(columns):
                left, top = round(x1+c*pitch_x), round(y1+r*pitch_y)
                right, bottom = round(x1+(c+fx)*pitch_x), round(y1+(r+fy)*pitch_y)
                boxes.append((left, top, right-left, bottom-top))
        source = "calibrated_geometry"
    elif layout["mode"] == "auto_dark_cells":
        dark = (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < int(layout["dark_threshold"])).astype(np.uint8)*255
        contours, _ = cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for contour in contours:
            x, y, bw, bh = cv2.boundingRect(contour)
            fraction = bw*bh/(w*h)
            if (layout["min_cell_area_fraction"] <= fraction <= layout["max_cell_area_fraction"]
                    and 0.5 <= bw/bh <= 3 and cv2.contourArea(contour)/(bw*bh) >= 0.80):
                boxes.append((x,y,bw,bh))
        if len(boxes) != rows*columns:
            raise VisionError(
                f"Found {len(boxes)} dark cells; expected {rows*columns} ({rows} × {columns}). "
                "Nothing was renumbered. Include the whole tray, improve contrast, or calibrate a fixed grid."
            )
        boxes.sort(key=lambda b:b[1]+b[3]/2)
        median_h = float(np.median([b[3] for b in boxes]))
        median_w = float(np.median([b[2] for b in boxes]))
        ordered = []
        for r in range(rows):
            row = sorted(boxes[r*columns:(r+1)*columns], key=lambda b:b[0]+b[2]/2)
            centers_y = [b[1]+b[3]/2 for b in row]
            if max(centers_y)-min(centers_y) > median_h*0.45:
                raise VisionError("Grid rows are tilted or incomplete. Mount the camera overhead or rectify the image.")
            ordered.extend(row)
        boxes = ordered
        for c in range(columns):
            xs = [boxes[r*columns+c][0]+boxes[r*columns+c][2]/2 for r in range(rows)]
            if max(xs)-min(xs) > median_w*0.45:
                raise VisionError("Grid columns are not aligned. Correct the board perspective before processing.")
        source = "detected_dark_cell_geometry"
    else:
        raise VisionError("Unknown layout mode: choose auto_dark_cells or fixed_grid.")
    inset = int(layout.get("cell_border_inset",1))
    if not 0 <= inset <= 8:
        raise VisionError("Cell border inset must be between 0 and 8 pixels.")
    boxes = [(x+inset,y+inset,bw-2*inset,bh-2*inset) for x,y,bw,bh in boxes]
    if min(b[2] for b in boxes) < 16 or min(b[3] for b in boxes) < 16:
        raise VisionError("Cells are too small. Increase the resolution or correct the grid region.")
    return [dict(row=i//columns+1, column=i%columns+1, box=list(map(int,b)), position_source=source)
            for i,b in enumerate(boxes)]


def detect_paper_cells(image: np.ndarray,config: dict) -> list[dict]:
    """Find the separate, irregular black paper panels, not the seeds.

    Opening here removes thin connections from handwriting to a panel. It is
    never applied to the seed/root mask. Missing panels stop numbering.
    """
    h,w=image.shape[:2]
    rows,columns=int(config["rows"]),int(config["columns"])
    layout=config["layout"]
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    threshold,dark=cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV+cv2.THRESH_OTSU)
    kernel_size=max(3,min(9,round(min(h,w)/360))) | 1
    kernel=np.ones((kernel_size,kernel_size),np.uint8)
    dark=cv2.morphologyEx(dark,cv2.MORPH_OPEN,kernel)
    dark=cv2.morphologyEx(dark,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    contours,_=cv2.findContours(dark,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    found=[]
    for contour in contours:
        x,y,bw,bh=cv2.boundingRect(contour)
        fraction=bw*bh/(w*h)
        area=float(cv2.contourArea(contour))
        # A tilted rectangular paper can fill less than 70% of its horizontal
        # bounding box. Measure against its oriented rectangle so rotation
        # alone does not make a real panel fail the shape check.
        (_, _),(rotated_w,rotated_h),_ = cv2.minAreaRect(contour)
        oriented_area=float(rotated_w)*float(rotated_h)
        panel_fill=area/oriented_area if oriented_area>0 else 0.
        if (float(layout.get("min_cell_area_fraction",.004)) <= fraction <= float(layout.get("max_cell_area_fraction",.05))
                and .5 <= bw/bh <= 2.2 and panel_fill >= float(layout.get("min_panel_fill",.70))):
            plane=cv2.convexHull(contour) if layout.get('panel_convex_hull') else contour
            polygon=cv2.approxPolyDP(plane,max(1.,cv2.arcLength(plane,True)*.004),True).reshape(-1,2)
            found.append(dict(box=[x,y,bw,bh],cell_polygon_xy=polygon.astype(int).tolist(),
                              position_source="detected_dark_paper_geometry",detection_threshold=round(float(threshold),2),
                              panel_axis_fill=round(area/(bw*bh),6),panel_rotated_fill=round(panel_fill,6)))
    if len(found)!=rows*columns:
        raise VisionError(f"Found {len(found)} dark panels; expected {rows*columns} ({rows} × {columns}). "
                          "Nothing was renumbered. Include every panel, improve lighting and separate touching papers. "
                          "Automatic mode searches the whole image; the fixed-grid box is not used.")
    median_h=float(np.median([p["box"][3] for p in found]))
    median_w=float(np.median([p["box"][2] for p in found]))
    centers=np.asarray([[p['box'][0]+p['box'][2]/2,p['box'][1]+p['box'][3]/2] for p in found])
    slopes=[]
    for a in centers:
        for b in centers:
            dx,dy=b-a
            if median_w*.5<dx<median_w*2.5 and abs(dy)<median_h*.75:
                slopes.append(float(dy/dx))
    skew=float(np.median(slopes)) if slopes else 0.
    found.sort(key=lambda p:p['box'][1]+p['box'][3]/2-skew*(p['box'][0]+p['box'][2]/2))
    ordered=[]
    for r in range(rows):
        row=sorted(found[r*columns:(r+1)*columns],key=lambda p:p["box"][0]+p["box"][2]/2)
        row_x=np.asarray([p['box'][0]+p['box'][2]/2 for p in row])
        row_y=np.asarray([p['box'][1]+p['box'][3]/2 for p in row])
        row_slope=float(np.polyfit(row_x,row_y,1)[0]) if columns>1 else 0.
        residuals=row_y-row_slope*row_x
        if abs(row_slope)>.5 or float(np.ptp(residuals))>median_h*.45:
            raise VisionError("Panel rows are tilted or incomplete. Check orientation or calibrate the layout.")
        ordered.extend(row)
    vertical=[]
    for r in range(rows-1):
        for c in range(columns):
            a=ordered[r*columns+c]['box'];b=ordered[(r+1)*columns+c]['box']
            dy=b[1]+b[3]/2-a[1]-a[3]/2
            if dy>median_h*.5:vertical.append((b[0]+b[2]/2-a[0]-a[2]/2)/dy)
    shear=float(np.median(vertical)) if vertical else 0.
    for c in range(columns):
        xs=[ordered[r*columns+c]['box'][0]+ordered[r*columns+c]['box'][2]/2-
            shear*(ordered[r*columns+c]['box'][1]+ordered[r*columns+c]['box'][3]/2) for r in range(rows)]
        if max(xs)-min(xs)>median_w*.45:
            raise VisionError("Panel columns are not aligned. Keep the full tray in a consistent overhead view.")
    inset=int(layout.get("cell_border_inset",1))
    if not 0<=inset<=8:
        raise VisionError("Cell border inset must be between 0 and 8 pixels.")
    for i,cell in enumerate(ordered):
        x,y,bw,bh=cell["box"]
        margin=int(layout.get('panel_crop_margin_px',0))
        if not 0<=margin<=20:raise VisionError('Panel crop margin must be between 0 and 20 pixels.')
        if margin:
            x1,y1,x2,y2=max(0,x-margin),max(0,y-margin),min(w,x+bw+margin),min(h,y+bh+margin)
            box=[x1,y1,x2-x1,y2-y1]
        else:box=[x+inset,y+inset,bw-2*inset,bh-2*inset]
        cell.update(row=i//columns+1,column=i%columns+1,box=box,panel_bbox_xywh=[x,y,bw,bh],
                    support_erosion_pixels=int(layout.get('support_erosion_pixels',1)),row_skew_slope=round(skew,6))
        if min(cell["box"][2:])<16:
            raise VisionError("Panels are too small. Increase resolution or improve framing.")
    return ordered


def panel_support(cell: dict) -> np.ndarray | None:
    polygon=cell.get("cell_polygon_xy")
    if not polygon:
        return None
    x,y,w,h=cell["box"]
    support=np.zeros((h,w),np.uint8)
    points=np.asarray(polygon,np.int32)-np.array([x,y],np.int32)
    cv2.fillPoly(support,[points],255)
    erosion=int(cell.get('support_erosion_pixels',1))
    return cv2.erode(support,np.ones((2*erosion+1,2*erosion+1),np.uint8)) if erosion else support


def ocr_digits(image: np.ndarray, settings: dict, expected: str | None = None) -> dict:
    if image.size == 0 or min(image.shape[:2]) < 3:
        return dict(text="", confidence=0.0, expected=expected, matches_expected=False, error="Empty OCR region")
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Whitespace margins help Tesseract identify isolated digits.
    if settings.get("dark_ink_threshold") is not None:
        _,binary=cv2.threshold(gray,int(settings["dark_ink_threshold"]),255,cv2.THRESH_BINARY)
    else:
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    if settings.get("isolate_digit_component") and expected is not None:
        n,components,stats,centers=cv2.connectedComponentsWithStats(255-binary,connectivity=8)
        height,width=binary.shape
        target_x=.88*width if settings.get("digit_alignment")=="right" else .5*width
        candidates=[]
        for i in range(1,n):
            x,y,bw,bh,area=stats[i]
            if area>=6 and bh>=max(8,height*.12) and .08<=bw/bh<=1.5 and area/(bw*bh)>.10:
                dx=(centers[i][0]-target_x)/width
                dy=(centers[i][1]-.5*height)/height
                candidates.append((float(area)*float(np.exp(-4*dx*dx-2*dy*dy)),i))
        if candidates:
            _,chosen=max(candidates)
            binary=np.where(components==chosen,0,255).astype(np.uint8)
    ink = cv2.findNonZero(255-binary)
    if ink is not None:
        x,y,bw,bh = cv2.boundingRect(ink)
        binary = binary[y:y+bh,x:x+bw]
    scale = min(4.0, max(1.0, 80/binary.shape[0]))
    binary = cv2.resize(binary, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    binary = cv2.copyMakeBorder(binary, 15,15,15,15, cv2.BORDER_CONSTANT, value=255)
    best = dict(text="", confidence=0.0, expected=expected, matches_expected=False)
    with tempfile.TemporaryDirectory(prefix="barley-ocr-",dir=settings.get("temp_dir")) as temp:
        input_path = Path(temp)/"label.png"
        save_image(input_path, binary)
        for psm in (7, 8, 13, 10):
            command = [settings.get("command", "tesseract"), str(input_path), "stdout", "-l", "eng",
                       "--psm", str(psm), "-c", "tessedit_char_whitelist=0123456789", "tsv"]
            try:
                result = subprocess.run(command, capture_output=True, text=True, check=True,
                                        timeout=float(settings.get("timeout_seconds",8)))
            except (FileNotFoundError, subprocess.SubprocessError) as exc:
                best["error"] = f"OCR unavailable ({type(exc).__name__}); install tesseract-ocr and tesseract-ocr-eng."
                break
            words = []
            for item in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
                value = (item.get("text") or "").strip()
                if re.fullmatch(r"[0-9]+", value):
                    words.append((value, float(item["conf"])))
            if words:
                candidate = dict(text="".join(word[0] for word in words), confidence=round(min(word[1] for word in words),2),
                                 expected=expected, matches_expected=False, psm=psm)
                candidate["matches_expected"] = expected is not None and candidate["text"] == expected
                # Choose by confidence, not by the expected label: expected labels must not force the OCR result.
                if candidate["confidence"] > best["confidence"] or not best["text"]:
                    best = candidate
                if candidate["confidence"] >= 85:
                    break
    return best


def recognize_labels(image: np.ndarray, cells: list[dict], config: dict) -> dict:
    h, w = image.shape[:2]
    tray_roi=config["layout"].get("tray_id_roi")
    if tray_roi:
        x1,y1,x2,y2 = rectangle(tray_roi, image.shape)
        tray = ocr_digits(image[y1:y2,x1:x2], config["ocr"])
        tray["roi_xyxy"] = [x1,y1,x2,y2]
    else:
        y2=0
        tray=dict(text="",confidence=0.,expected=None,matches_expected=False,roi_xyxy=None,
                  error="No tray-number label region configured. Enter the tray number manually.")
    rows, columns = int(config["rows"]), int(config["columns"])
    first_y = min(cell["box"][1] for cell in cells)
    median_h = int(np.median([cell["box"][3] for cell in cells]))
    median_w = int(np.median([cell["box"][2] for cell in cells]))
    column_labels, row_labels = [], []
    for c in range(columns):
        x,y,bw,bh = cells[c]["box"]
        cx = x+bw//2
        left,right = max(0,cx-median_w//3), min(w,cx+median_w//3)
        label_y=y if config["layout"]["mode"]=="auto_dark_paper" else first_y
        if config["layout"]["mode"]=="auto_dark_paper" and cells[c].get("cell_polygon_xy"):
            polygon=cells[c]["cell_polygon_xy"]
            crossings=[]
            for p1,p2 in zip(polygon,polygon[1:]+polygon[:1]):
                if min(p1[0],p2[0])<=cx<=max(p1[0],p2[0]) and p1[0]!=p2[0]:
                    crossings.append(p1[1]+(cx-p1[0])*(p2[1]-p1[1])/(p2[0]-p1[0]))
            if crossings: label_y=round(min(crossings))
        top,bottom = max(y2,label_y-round(median_h*float(config['layout'].get('column_label_height_fraction',.65)))), max(0,label_y-3)
        info = ocr_digits(image[top:bottom,left:right], config["ocr"], str(c+1))
        info["roi_xyxy"] = [left,top,right,bottom]
        column_labels.append(info)
    first_x = min(cell["box"][0] for cell in cells)
    for r in range(rows):
        x,y,bw,bh = cells[r*columns]["box"]
        cy = y+bh//2
        label_x=x if config["layout"]["mode"]=="auto_dark_paper" else first_x
        left,right = max(0,label_x-round(median_w*float(config['layout'].get('row_label_width_fraction',.65)))), max(0,label_x-3)
        top,bottom = max(0,cy-median_h//2), min(h,cy+median_h//2)
        info = ocr_digits(image[top:bottom,left:right], {**config["ocr"],"digit_alignment":config['ocr'].get('row_digit_alignment','right')}, str(r+1))
        info["roi_xyxy"] = [left,top,right,bottom]
        row_labels.append(info)
    min_conf = float(config["ocr"]["min_confidence"])
    return dict(tray=tray, rows=row_labels, columns=column_labels,
                grid_labels_verified=all(item["matches_expected"] and item["confidence"] >= min_conf
                                         for item in row_labels+column_labels))


def segment_seed(crop: np.ndarray, settings: dict,support: np.ndarray | None=None) -> tuple[np.ndarray,np.ndarray,dict]:
    """Foreground extraction for one seed and its roots against a dark background.

    No learned model, no germination labels and no segmentation-confidence claim.
    Do not use an eroding opening: it can remove thin radicles.
    """
    if settings.get("method")=="dark_paper_grabcut_v2":
        return segment_on_paper(crop,settings,support)
    h,w = crop.shape[:2]
    border_width = max(1,min(h,w)//30)
    border = np.concatenate([crop[:border_width].reshape(-1,3),crop[-border_width:].reshape(-1,3),
                             crop[:,:border_width].reshape(-1,3),crop[:,-border_width:].reshape(-1,3)])
    background = np.median(border,axis=0)
    deviations = np.max(np.abs(border.astype(np.float32)-background),axis=1)
    threshold = max(float(settings["min_signal"]),float(np.median(deviations))*float(settings["noise_multiplier"]))
    difference = np.max(np.abs(crop.astype(np.float32)-background),axis=2)
    mask = (difference > threshold).astype(np.uint8)*255
    count,labels,stats,_ = cv2.connectedComponentsWithStats(mask,connectivity=8)
    keep = [i for i in range(1,count) if stats[i,cv2.CC_STAT_AREA] >= int(settings["min_component_pixels"])]
    mask = np.isin(labels,keep).astype(np.uint8)*255
    # Fill small internal gaps only; preserve larger spaces between roots.
    count,hole_labels,hole_stats,_ = cv2.connectedComponentsWithStats(255-mask,connectivity=8)
    for i in range(1,count):
        x,y,bw,bh,area = hole_stats[i]
        if x>0 and y>0 and x+bw<w and y+bh<h and area<=int(settings["fill_holes_up_to_pixels"]):
            mask[hole_labels==i] = 255
    masked = cv2.bitwise_and(crop,crop,mask=mask)
    area = int(np.count_nonzero(mask))
    fraction = area/(h*w)
    edge_contact = bool(np.any(mask[0]) or np.any(mask[-1]) or np.any(mask[:,0]) or np.any(mask[:,-1]))
    warnings = []
    if not area:
        warnings.append("empty_position_or_failed_segmentation")
    if fraction>float(settings["max_foreground_fraction"]):
        warnings.append("large_foreground_check_background_or_crop")
    if edge_contact:
        warnings.append("foreground_reaches_cell_edge_check_for_clipped_growth")
    if len(keep)>3:
        warnings.append("multiple_components_check_dust_or_detached_roots")
    if float(np.max(background))>95:
        warnings.append("background_is_not_dark_initial_method_may_be_unsuitable")
    return mask,masked,dict(status="review" if warnings else "ok", warnings=warnings,
                            foreground_pixels=area, foreground_fraction=round(fraction,6),
                            component_count=len(keep), touches_cell_edge=edge_contact,
                            background_bgr=[round(float(v),2) for v in background], threshold=round(threshold,2))


def segment_on_paper(crop: np.ndarray,settings: dict,support: np.ndarray | None=None):
    """One seed plus connected visible growth; native pixels on exact RGB black.

    Colour/brightness initialize GrabCut. Disconnected paper edges and dust are
    excluded; substantial detached interior foreground is flagged for review.
    This is classical segmentation, not a trained germination model.
    """
    h,w=crop.shape[:2]
    inside=np.ones((h,w),bool) if support is None else support>0
    lab=cv2.cvtColor(crop,cv2.COLOR_BGR2LAB).astype(np.float32)
    if np.count_nonzero(inside)<20:
        raise VisionError("The panel interior is empty; check the panel calibration.")
    pixels=lab[inside]
    bg=np.median(pixels,axis=0)
    mad=np.median(np.abs(pixels-bg),axis=0)
    dl=lab[:,:,0]-bg[0]
    db=lab[:,:,2]-bg[2]
    chroma=np.linalg.norm(lab[:,:,1:]-bg[1:],axis=2)
    extension=int(settings.get('foreground_extension_px',0))
    if extension:
        if not 0<=extension<=20:raise VisionError('Foreground extension must be between 0 and 20 pixels.')
        near=cv2.dilate(inside.astype(np.uint8),np.ones((2*extension+1,2*extension+1),np.uint8))>0
        # Recover visible golden kernel tips just outside a small paper panel.
        # Pale tissue outside the panel is not promoted to foreground.
        inside=inside | (near & (db>float(settings.get('seed_yellow_signal',16))) & (chroma>18) & (dl>15))
    strong_l=max(float(settings.get("strong_lightness",75)),float(mad[0])*8)
    weak_l=max(float(settings.get("weak_lightness",30)),float(mad[0])*4)
    colour_core=inside & (db>float(settings.get("seed_yellow_signal",16))) & (chroma>18) & (dl>15)
    core=inside & (colour_core | (dl>strong_l))
    possible=inside & (((db>8)&(chroma>12)&(dl>10)) | (dl>weak_l))
    guard=max(3,round(min(h,w)*.08))
    interior=inside.copy()
    interior[:guard]=False;interior[-guard:]=False
    interior[:,:guard]=False;interior[:,-guard:]=False
    anchor=colour_core & interior
    if np.count_nonzero(anchor)<3:
        anchor=core & interior
    mask=np.zeros((h,w),np.uint8)
    removed=[]
    if np.count_nonzero(anchor)>=3 and np.count_nonzero(~possible)>=5:
        gc=np.full((h,w),cv2.GC_BGD,np.uint8)
        gc[inside]=cv2.GC_PR_BGD
        gc[possible]=cv2.GC_PR_FGD
        gc[core]=cv2.GC_FGD
        # Ensure background samples even for an explicitly calibrated full cell.
        gc[0]=cv2.GC_BGD;gc[-1]=cv2.GC_BGD;gc[:,0]=cv2.GC_BGD;gc[:,-1]=cv2.GC_BGD
        cv2.setRNGSeed(2026)
        cv2.grabCut(crop,gc,None,np.zeros((1,65),np.float64),np.zeros((1,65),np.float64),
                    int(settings.get("grabcut_iterations",2)),cv2.GC_INIT_WITH_MASK)
        raw=(inside & ((gc==cv2.GC_FGD)|(gc==cv2.GC_PR_FGD))).astype(np.uint8)*255
        # Restore sure foreground at a crop edge so clipped connected growth is
        # retained and explicitly flagged, rather than silently shortened.
        raw[core]=255
        n,labels,stats,_=cv2.connectedComponentsWithStats(raw,connectivity=8)
        candidates=[i for i in range(1,n) if stats[i,cv2.CC_STAT_AREA]>=int(settings.get("min_component_pixels",6))
                    and np.any(anchor[labels==i])]
        if candidates:
            primary=max(candidates,key=lambda i:(int(np.count_nonzero(anchor[labels==i])),int(stats[i,cv2.CC_STAT_AREA])))
            mask[labels==primary]=255
            distance=cv2.distanceTransform(inside.astype(np.uint8),cv2.DIST_L2,3)
            for i in range(1,n):
                if i!=primary:
                    removed.append(dict(pixels=int(stats[i,cv2.CC_STAT_AREA]),
                                        interior=bool(float(np.median(distance[labels==i]))>guard)))
    n,holes,stats,_=cv2.connectedComponentsWithStats(255-mask,connectivity=8)
    for i in range(1,n):
        x,y,bw,bh,area=stats[i]
        if x>0 and y>0 and x+bw<w and y+bh<h and area<=int(settings.get("fill_holes_up_to_pixels",80)):
            mask[holes==i]=255
    mask[~inside]=0
    masked=np.zeros_like(crop)
    masked[mask>0]=crop[mask>0]
    area=int(np.count_nonzero(mask))
    fraction=area/(h*w)
    boundary=inside & (cv2.erode(inside.astype(np.uint8),np.ones((3,3),np.uint8),borderType=cv2.BORDER_CONSTANT,borderValue=0)==0)
    edge_contact=bool(np.any((mask>0)&boundary))
    warnings=[]
    if not area: warnings.append("empty_position_or_failed_segmentation")
    if fraction>float(settings.get("max_foreground_fraction",.55)):
        warnings.append("large_foreground_check_background_or_crop")
    if edge_contact: warnings.append("foreground_reaches_panel_edge_check_for_clipped_growth")
    if any(p["interior"] and p["pixels"]>=max(12,area*.1) for p in removed):
        warnings.append("detached_foreground_check_for_dust_or_detached_growth")
    points=cv2.findNonZero(mask)
    bbox=list(map(int,cv2.boundingRect(points))) if points is not None else None
    return mask,masked,dict(status="review" if warnings else "ok",warnings=warnings,
                           foreground_pixels=area,foreground_fraction=round(fraction,6),component_count=1 if area else 0,
                           touches_cell_edge=edge_contact,foreground_bbox_xywh=bbox,
                           discarded_components=len(removed),background_lab=[round(float(x),2) for x in bg],
                           method="dark_paper_grabcut_v2",background_rgb=[0,0,0])
