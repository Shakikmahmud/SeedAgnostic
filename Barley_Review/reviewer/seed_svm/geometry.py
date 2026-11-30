from dataclasses import dataclass
from io import BytesIO
import re

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage as ndi
from scipy.spatial import ConvexHull, QhullError
from skimage.morphology import skeletonize



NATIVE = ('log_area', 'log_major', 'log_minor', 'brightness_mean', 'saturation_mean', 'touches_edge')


ROOT_FEATURES = (
    'tail_depth', 'tail_length', 'tail_area_fraction', 'tail_thickness', 'tail_pale_fraction',
    'tail_saturation_drop', 'tail_brightness_gain', 'pale_tail_depth', 'skeleton_length',
    'tip_count', 'component_fraction', 'pale_tip_area', 'pale_tip_patch', 'pale_tip_fraction',
)


MEASURES = ('log_area', 'log_major', 'log_minor', 'brightness_mean', 'saturation_mean', 'tail_depth')


ROOT_CHANGES = ('tail_depth', 'tail_length', 'pale_tail_depth', 'pale_tip_area', 'pale_tip_patch')


METADATA = ('filename', 'tray_id', 'seed_id', 'seed_group', 'day', 'time', 'axis_seconds')


def clock_seconds(value):
    parts = str(value).split(':')
    if len(parts) not in (2, 3) or any(not re.fullmatch(r'\d{2}', part) for part in parts):
        raise ValueError(f'Expected HH:MM or HH:MM:SS, got {value!r}.')
    hours, minutes, seconds = (list(map(int, parts)) + [0])[:3]
    if hours >= 24 or max(minutes, seconds) >= 60:
        raise ValueError(f'Invalid 24-hour clock time {value!r}.')
    return hours * 3600 + minutes * 60 + seconds


def rgb_from_bytes(content):
    with Image.open(BytesIO(content)) as source:
        source = ImageOps.exif_transpose(source).convert('RGBA')
        background = Image.new('RGBA', source.size, (0, 0, 0, 255))
        background.alpha_composite(source)
        return np.asarray(background.convert('RGB'))


def colour_channels(pixels):
    pixels = pixels.astype(np.float32) / 255.0
    value = pixels.max(axis=1)
    saturation = (value - pixels.min(axis=1)) / (value + 1e-6)
    brightness = pixels @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    return value, saturation, brightness


def native_measurements(rgb, mask):
    y, x = np.nonzero(mask)
    if len(x) < 8:
        raise ValueError('Foreground mask is empty or too small to measure.')
    variances = np.maximum(np.linalg.eigvalsh(np.cov(np.column_stack((x, y)), rowvar=False)), 1e-6)
    minor, major = 4 * np.sqrt(variances)
    _, saturation, brightness = colour_channels(rgb[mask])
    edge = mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any()
    return dict(zip(NATIVE, map(float, (np.log1p(len(x)), np.log1p(major), np.log1p(minor), brightness.mean(), saturation.mean(), edge))))


def crop_pair(rgb, mask, size, margin):

    y, x = np.nonzero(mask)
    if not len(x):
        raise ValueError('Empty mask.')
    side = max(8, int(np.ceil(max(x.max() - x.min() + 1, y.max() - y.min() + 1) * (1 + 2 * margin))))
    left = int(np.floor((x.min() + x.max()) / 2 - side / 2))
    top = int(np.floor((y.min() + y.max()) / 2 - side / 2))
    box = (left, top, left + side, top + side)
    image = Image.fromarray(np.where(mask[:, :, None], rgb, 0).astype(np.uint8))
    binary = Image.fromarray(mask.astype(np.uint8) * 255)
    rgb_crop = image.crop(box).resize((size, size), Image.Resampling.BILINEAR)
    mask_crop = binary.crop(box).resize((size, size), Image.Resampling.NEAREST)
    return np.asarray(rgb_crop), np.asarray(mask_crop) == 255


def root_measurements(rgb, mask):

    components, count = ndi.label(mask, structure=np.ones((3, 3)))
    if not count:
        raise ValueError('Cannot measure a blank foreground mask.')
    sizes = np.bincount(components.ravel())[1:]
    seed = components == (sizes.argmax() + 1)
    if seed.sum() < 8:
        raise ValueError('Mask does not contain a connected seed foreground.')

    width = ndi.distance_transform_edt(np.pad(seed, 1))[1:-1, 1:-1]
    body_radius = max(1.0, float(width.max()))
    opening_radius = max(1, int(round(0.35 * body_radius)))
    body_core = width > opening_radius
    if body_core.any():
        body = seed & (ndi.distance_transform_edt(~body_core) <= opening_radius)
    else:
        body = seed.copy()
    distance = ndi.distance_transform_edt(~body)
    far = seed & (distance > max(2, 0.18 * body_radius))
    skeleton = skeletonize(seed.copy())
    narrow = far & (width < 0.6 * body_radius)
    thin_skeleton = skeleton & narrow
    tail_distance = distance[thin_skeleton]
    tail_depth = tail_distance.max(initial=0.0) / body_radius
    value, saturation, brightness = colour_channels(rgb[narrow])
    _, body_saturation, body_brightness = colour_channels(rgb[body])
    pale = (value >= 0.50) & (saturation <= 0.35)
    pale_tail_depth = distance[narrow][pale].max(initial=0.0) / body_radius


    core_points = np.column_stack(np.nonzero(body))
    center = core_points.mean(axis=0)
    _, vectors = np.linalg.eigh(np.cov(core_points, rowvar=False))
    axis = vectors[:, -1]
    low, high = np.quantile((core_points - center) @ axis, (0.18, 0.82))
    seed_points = np.column_stack(np.nonzero(seed))
    along = (seed_points - center) @ axis
    is_tip = (along <= low) | (along >= high)
    _, seed_saturation, seed_brightness = colour_channels(rgb[seed])
    tip_pale = is_tip & (seed_saturation <= min(0.38, np.median(body_saturation) - 0.12))
    tip_pale &= seed_brightness >= max(0.35, 0.85 * np.median(body_brightness))
    patches = np.zeros_like(seed)
    patches[seed] = tip_pale
    patch_labels, _ = ndi.label(patches, structure=np.ones((3, 3)))
    largest_patch = np.bincount(patch_labels.ravel())[1:].max(initial=0)
    neighbours = ndi.convolve(skeleton.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) - skeleton
    return {
        'tail_depth': float(tail_depth), 'tail_length': float(thin_skeleton.sum() / body_radius),
        'tail_area_fraction': float(narrow.sum() / seed.sum()),
        'tail_thickness': float(np.median(width[thin_skeleton]) / body_radius) if thin_skeleton.any() else 0.0,
        'tail_pale_fraction': float(pale.mean()) if len(pale) else 0.0,
        'tail_saturation_drop': float(np.median(body_saturation) - np.median(saturation)) if len(saturation) else 0.0,
        'tail_brightness_gain': float(np.median(brightness) - np.median(body_brightness)) if len(brightness) else 0.0,
        'pale_tail_depth': float(pale_tail_depth), 'skeleton_length': float(skeleton.sum() / body_radius),
        'tip_count': float(np.count_nonzero(thin_skeleton & (neighbours == 1))),
        'component_fraction': float(sizes.max() / sizes.sum()),
        'pale_tip_area': float(tip_pale.sum() / seed.sum()),
        'pale_tip_patch': float(largest_patch / seed.sum()),
        'pale_tip_fraction': float(tip_pale.sum() / max(is_tip.sum(), 1)),
    }


def strong_root(table, settings):
    shallow_pale = (table.tail_depth >= settings.min_root_depth) & (table.tail_pale_fraction >= settings.min_pale_fraction)
    shallow_pale &= table.pale_tail_depth >= 0.40
    long_thin = (table.tail_depth >= 1.25) & (table.tail_thickness <= 0.40)
    plausible_width = table.tail_thickness >= settings.min_tail_thickness

    brightness_matches_root = table.tail_brightness_gain >= -0.025
    return ((shallow_pale | long_thin) & plausible_width & brightness_matches_root
            & (table.tail_length >= 0.35) & (table.component_fraction >= 0.80)).to_numpy()


SHAPE = (
    'log_area', 'log_major', 'log_minor', 'solidity', 'elongation', 'brightness_mean', 'saturation_mean',
    'white_fraction', 'pale_fraction', 'boundary_per_area', 'width_q10', 'skeleton_per_sqrt_area',
    'skeleton_endpoints', 'skeleton_branchpoints', 'brightness_std', 'saturation_std',
)


@dataclass(frozen=True)
class Settings:
    min_root_depth: float = 0.55
    min_pale_fraction: float = 0.22
    min_tail_thickness: float = 0.065

    @property
    def tolerances(self):
        return np.array([np.log1p(0.06), np.log1p(0.04), np.log1p(0.05), 0.05, 0.05, 0.35])



def seed_spatial(rgb, mask):
    components, _ = ndi.label(mask, structure=np.ones((3,3)))
    largest = np.bincount(components.ravel())[1:].argmax() + 1
    mask = components == largest
    width = ndi.distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
    radius = width.max()
    points = np.column_stack(np.nonzero(mask))
    core = np.column_stack(np.nonzero(width > 0.47 * radius))
    if len(core) < 3:
        core = points
    center = core.mean(axis=0)
    _, axes = np.linalg.eigh(np.cov(core.T))
    ys, xs = points.T
    across, along = ((points - center) @ axes / radius).T
    local_width = width[ys,xs]/radius
    value, saturation, brightness = colour_channels(rgb[ys,xs])
    tip = abs(along) > np.quantile(abs(along[local_width>.32]), .90)
    thin = local_width < .38
    local = {}

    far_sign = 1 if along.max() >= -along.min() else -1
    for end in (1,-1):
        facing = along * end * far_sign
        v = facing > 0
        body = v & (local_width > .32)
        far = v & tip & thin
        sat_gap = np.median(saturation[body]) if body.any() else np.median(saturation)
        relative_pale = (saturation < min(.5, sat_gap-.06)) & (value >= .46)
        dense_bins = np.linspace(0, 6, 17)
        for j in range(len(dense_bins) - 1):
            band = (facing >= dense_bins[j]) & (facing < dense_bins[j+1])
            values = local_width[band]
            local[f'width_profile_{end}_{j:02}'] = values.max(initial=0.0)
        for key, xs_ in {
                'radial': facing[v],
                'pale_radial': facing[far & relative_pale],
                'far_radial': facing[far],
                'pale_across': abs(across[far & relative_pale]),
                'far_across': abs(across[far]),
                'farthest_depth': local_width[v & (facing > max(facing)-.7)],
                'tip_saturation': saturation[far],
                'tip_value': value[far],
                'tip_brightness': brightness[far],
        }.items():
            local[f'{key}_{end}_max'] = xs_.max(initial=0.0)
            local[f'{key}_{end}_mean'] = xs_.mean() if len(xs_) else 0.0
        local[f'pale_tip_area_{end}'] = (far & relative_pale).sum() / radius**2
        local[f'far_tip_area_{end}'] = far.sum()/radius**2
    return local


TIP_SHAPES = (
    'radial', 'pale_radial', 'far_radial', 'pale_across', 'far_across', 'farthest_depth',
    'tip_saturation', 'tip_value', 'tip_brightness',
)
TIP_COLUMNS = tuple(
    name
    for end in (1, -1)
    for name in (
        *(f'width_profile_{end}_{band:02}' for band in range(16)),
        *(f'{shape}_{end}_{stat}' for shape in TIP_SHAPES for stat in ('max', 'mean')),
        f'pale_tip_area_{end}', f'far_tip_area_{end}',
    )
)
EXTRACTOR_VERSION = 'seed-tip-geometry/1'


def native_shape(rgb, mask):
    points = np.column_stack(np.nonzero(mask))
    area = len(points)
    eigen = np.maximum(np.linalg.eigvalsh(np.cov(points, rowvar=False)), 1e-6)
    elongation = np.sqrt(eigen[-1] / eigen[0])
    boundary = mask & ~ndi.binary_erosion(mask)
    try:
        hull_area = ConvexHull(points.astype(float)).volume
    except QhullError:
        hull_area = area
    radius = ndi.distance_transform_edt(mask)
    skeleton = skeletonize(mask.copy())
    widths = radius[skeleton] if skeleton.any() else np.array([0.0])
    neighbours = ndi.convolve(skeleton.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) - skeleton
    values = rgb[mask].astype(np.float32) / 255
    maximum, minimum = values.max(1), values.min(1)
    saturation = (maximum - minimum) / (maximum + 1e-6)
    grey = values @ np.array([0.299, 0.587, 0.114])
    return {
        'elongation': float(elongation),
        'solidity': float(area / max(hull_area, area)),
        'boundary_per_area': float(boundary.sum() / area),
        'skeleton_per_sqrt_area': float(skeleton.sum() / np.sqrt(area)),
        'skeleton_endpoints': float(np.count_nonzero(skeleton & (neighbours == 1))),
        'skeleton_branchpoints': float(np.count_nonzero(skeleton & (neighbours >= 3))),
        'width_q10': float(np.quantile(widths, 0.1) / np.sqrt(area)),
        'white_fraction': float(((maximum > 0.60) & (saturation < 0.28)).mean()),
        'pale_fraction': float(((maximum > 0.50) & (saturation < 0.35)).mean()),
        'brightness_std': float(grey.std()),
        'saturation_std': float(saturation.std()),
    }


def measure_pair(rgb_bytes, mask_bytes, size=224, margin=0.2):
    rgb = rgb_from_bytes(rgb_bytes)
    foreground = np.any(rgb > 0, axis=2)
    if mask_bytes is None:
        border = np.concatenate((foreground[0], foreground[-1], foreground[:, 0], foreground[:, -1]))
        if border.mean() > 0.20 or foreground.mean() > 0.80:
            raise ValueError('Use a segmented RGB crop on black or supply its matching mask.')
        mask = foreground
    else:
        mask_rgb = rgb_from_bytes(mask_bytes)
        if mask_rgb.shape != rgb.shape:
            raise ValueError('RGB and mask sizes differ.')
        if not np.array_equal(mask_rgb[:, :, 0], mask_rgb[:, :, 1]) or not np.array_equal(mask_rgb[:, :, 0], mask_rgb[:, :, 2]):
            raise ValueError('The matching mask must be grayscale.')
        mask = mask_rgb[:, :, 0] >= 128
        visible = rgb.max(axis=2) > 6
        overlap = (mask & visible).sum() / max((mask | visible).sum(), 1)
        if overlap < 0.80:
            raise ValueError('RGB and mask foregrounds do not align.')
    native = native_measurements(rgb, mask)
    crop_rgb, crop_mask = crop_pair(rgb, mask, size, margin)
    return {
        **native,
        **native_shape(rgb, mask),
        **root_measurements(crop_rgb, crop_mask),
        **seed_spatial(crop_rgb, crop_mask),
    }
