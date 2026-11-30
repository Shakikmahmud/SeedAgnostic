from __future__ import annotations

import hashlib
import io
from pathlib import Path
import warnings

import numpy as np
from PIL import Image,ImageOps


MAX_IMAGE_BYTES=64*1024*1024
MAX_PIXELS=32_000_000
FEATURE_VERSION=1
FEATURE_NAMES=('log_area','foreground_fraction','aspect_ratio','red','green','blue','brightness','saturation','whiteness','edge_density','extent')


def inspect_image(payload: bytes,kind: str) -> dict:
    if not payload or len(payload)>MAX_IMAGE_BYTES:raise ValueError('An image is empty or exceeds 64 MB.')
    with warnings.catch_warnings():
        warnings.simplefilter('error',Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(payload)) as source:
            if source.width*source.height>MAX_PIXELS:raise ValueError('An image exceeds 32 megapixels.')
            source.load()
            if source.format not in {'PNG','JPEG','WEBP'}:raise ValueError('Use PNG, JPEG or WebP images.')
            ext={'PNG':'.png','JPEG':'.jpg','WEBP':'.webp'}[source.format]
            image=ImageOps.exif_transpose(source)
            if kind=='unknown':
                arr=np.asarray(image)
                kind='mask' if image.mode in {'L','1'} and set(np.unique(arr)).issubset({0,1,255}) else 'rgb'
            if kind=='mask':
                arr=np.asarray(image.convert('L'))
                values=set(np.unique(arr))
                if not values.issubset({0,255}):raise ValueError('A mask must contain only 0 and 255; it was not silently thresholded.')
                normalized=image.convert('L')
            else:
                rgba=image.convert('RGBA');background=Image.new('RGBA',rgba.size,'black');background.alpha_composite(rgba)
                normalized=background.convert('RGB')
            pixels=hashlib.sha256(f'{normalized.mode}:{normalized.width}x{normalized.height}:'.encode()+normalized.tobytes()).hexdigest()
            return {'kind':kind,'width':normalized.width,'height':normalized.height,'ext':ext,'pixel_sha':pixels,
                    'sha256':hashlib.sha256(payload).hexdigest(),'bytes':len(payload)}


def image_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as source:
        image=ImageOps.exif_transpose(source).convert('RGBA')
        background=Image.new('RGBA',image.size,'black');background.alpha_composite(image)
        return np.asarray(background.convert('RGB'))


def measure(rgb_path: Path,mask_path: Path | None=None) -> dict:
    rgb=image_rgb(rgb_path)
    flags=[]
    if mask_path:
        with Image.open(mask_path) as source:mask=np.asarray(ImageOps.exif_transpose(source).convert('L'))
        if mask.shape!=rgb.shape[:2]:raise ValueError('The RGB and mask dimensions differ; inspect the image pair.')
        if not set(np.unique(mask)).issubset({0,255}):raise ValueError('The selected mask is not binary.')
        foreground=mask==255
        if np.any(rgb[~foreground]!=0):flags.append('RGB contains non-black pixels outside the mask.')
    else:
        foreground=np.max(rgb,axis=2)>8
        flags.append('Mask missing: foreground estimated from non-black RGB pixels.')
    area=int(foreground.sum());height,width=rgb.shape[:2]
    if area<8:
        return {'valid':False,'area_pixels':area,'width':width,'height':height,'flags':flags+['Empty or very small foreground.']}
    ys,xs=np.nonzero(foreground);bw=int(xs.max()-xs.min()+1);bh=int(ys.max()-ys.min()+1)
    pixels=rgb[foreground].astype(np.float64)/255
    mean=pixels.mean(axis=0);maximum=pixels.max(axis=1);minimum=pixels.min(axis=1)
    brightness=float((pixels@np.array([.2126,.7152,.0722])).mean())
    saturation=float(np.divide(maximum-minimum,maximum,out=np.zeros_like(maximum),where=maximum>0).mean())
    white=float(((minimum>.70)&((maximum-minimum)<.18)).mean())
    gray=rgb.astype(float)@np.array([.2126,.7152,.0722])/255
    gy,gx=np.gradient(gray)
    edge=float((np.hypot(gx,gy)[foreground]>.12).mean())
    coords=np.column_stack((xs,ys)).astype(float);cov=np.cov(coords,rowvar=False)
    eigen=np.maximum(np.linalg.eigvalsh(cov),1e-6)
    aspect=float(np.sqrt(eigen[-1]/eigen[0]))
    extent=float(area/(bw*bh));fraction=float(area/(width*height))
    vector=[float(np.log1p(area)),fraction,aspect,*map(float,mean),brightness,saturation,white,edge,extent]
    if xs.min()==0 or ys.min()==0 or xs.max()==width-1 or ys.max()==height-1:flags.append('Foreground reaches the crop edge; check for clipped growth.')
    if fraction>.80:flags.append('Foreground fills most of the crop; inspect segmentation.')
    return {'valid':True,'area_pixels':area,'foreground_fraction':round(fraction,6),'aspect_ratio':round(aspect,5),
            'mean_rgb':[round(float(x*255),2) for x in mean],'brightness':round(brightness*100,3),
            'saturation':round(saturation*100,3),'whiteness':round(white*100,3),'edge_density':round(edge*100,3),
            'extent':round(extent,6),'width':width,'height':height,'vector':vector,'flags':flags,
            'feature_version':FEATURE_VERSION,'size_unit':'native pixels (not centimetres)'}
