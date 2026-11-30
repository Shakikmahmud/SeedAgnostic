from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import geometry as images


MEASURES = images.MEASURES


MEASURE_WEIGHTS = np.array([0.24, 0.19, 0.18, 0.10, 0.09, 0.20])


ROOT_DELTAS = tuple(f'dry_root_delta_{name}' for name in images.ROOT_CHANGES)


ROOT_FEATURES = images.ROOT_FEATURES + ROOT_DELTAS + ('dry_available', 'recent_root_depth', 'recent_pale_tip')


@dataclass(frozen=True)
class Settings:
    pre_soak_time: str = '04:15:00'
    max_learned_gap_hours: float = 3.0
    root_confirmation_frames: int = 2
    minimum_change: float = 0.05
    random_seed: int = 2026

    def __post_init__(self):
        images.clock_seconds(self.pre_soak_time)
        if not np.isfinite(self.max_learned_gap_hours) or self.max_learned_gap_hours <= 0:
            raise ValueError('The learned comparison gap must be positive.')
        if self.root_confirmation_frames < 1 or not np.isfinite(self.minimum_change) or self.minimum_change < 0:
            raise ValueError('Invalid root confirmation or minimum-change setting.')

    @property
    def pre_soak_seconds(self):
        return images.clock_seconds(self.pre_soak_time)


def _distance(delta):
    return float(np.sqrt(np.dot(MEASURE_WEIGHTS, np.square(delta))))


def prepare_sequences(frame, settings=Settings()):

    if frame.empty:
        raise ValueError('No observations supplied.')
    table = frame.sort_values(['seed_group', 'axis_seconds'], kind='stable').reset_index(drop=True).copy()
    if table.duplicated(['seed_group', 'axis_seconds']).any():
        raise ValueError('More than one observation has the same seed and capture time.')
    table['is_pre_soak'] = (table.day == 1) & (table.axis_seconds == settings.pre_soak_seconds)
    table['quality_ok'] = (table.component_fraction >= 0.85) & (table.touches_edge == 0)
    table['clear_root'] = images.strong_root(table, images.Settings()) & table.quality_ok & ~table.is_pre_soak
    tolerances = images.Settings().tolerances
    measured = table[list(MEASURES)].to_numpy(dtype=float)
    if not np.isfinite(measured).all():
        raise ValueError('Invalid seed measurements.')
    records = []
    for _, sequence in table.groupby('seed_group', sort=False):
        values = measured[sequence.index] / tolerances
        roots = sequence[list(images.ROOT_CHANGES)].to_numpy(dtype=float)
        hours = sequence.axis_seconds.to_numpy(dtype=float) / 3600.0
        usable = sequence.quality_ok.to_numpy()
        baseline = sequence.is_pre_soak.to_numpy()
        files = sequence.filename.to_numpy()
        previous = None
        dry = None
        first_usable = None
        pair_history = []
        for i, hour in enumerate(hours):
            if usable[i] and first_usable is None:
                first_usable = i
            if baseline[i] and usable[i]:
                dry = i
            gap = hour - hours[previous] if previous is not None else np.nan
            has_pair = bool(usable[i] and not baseline[i] and previous is not None and gap > 0)
            pair_delta = values[i] - values[previous] if has_pair else np.zeros(len(MEASURES))
            dry_delta = values[i] - values[dry] if dry is not None else np.zeros(len(MEASURES))
            root_delta = roots[i] - roots[dry] if dry is not None else np.zeros(len(images.ROOT_CHANGES))
            change = _distance(pair_delta) if has_pair else np.nan
            short_pair = has_pair and gap <= settings.max_learned_gap_hours
            if short_pair:
                pair_history.append((hour, change))
            recent_changes = [x for captured, x in pair_history if captured >= hour - 4.0]
            past = np.flatnonzero(usable[:i] & (hours[:i] <= hour - 4.0 + 1e-8))
            long_reference = int(past[-1]) if len(past) and hour - hours[past[-1]] <= 6.0 else None
            four_delta = values[i] - values[long_reference] if long_reference is not None else np.zeros(len(MEASURES))
            recent_roots = roots[:i + 1][usable[:i + 1] & (hours[:i + 1] >= hour - 3.0)]
            first = dry if dry is not None else first_usable
            row = {
                'pair_available': has_pair,
                'learned_pair_available': short_pair and dry is not None,
                'previous_filename': files[previous] if previous is not None else '',
                'reference_gap_h': float(gap) if np.isfinite(gap) else 0.0,
                'dry_available': dry is not None,
                'dry_filename': files[dry] if dry is not None else '',
                'change_index': change,
                'dry_change_index': _distance(dry_delta),
                'elapsed_days': (hour - hours[first]) / 24.0 if first is not None else 0.0,
                'recent_change_median': float(np.median(recent_changes)) if recent_changes else 0.0,
                'recent_change_count': len(recent_changes),
                'four_hour_index': _distance(four_delta),
                'four_hour_span_h': float(hour - hours[long_reference]) if long_reference is not None else 0.0,
                'four_hour_available': long_reference is not None,
                'recent_root_depth': float(np.median(recent_roots[:, 0])) if len(recent_roots) else 0.0,
                'recent_pale_tip': float(np.median(recent_roots[:, 3])) if len(recent_roots) else 0.0,
            }
            for name, delta in (('previous', pair_delta), ('dry', dry_delta), ('four_hour', four_delta)):
                row.update({f'{name}_{measure}': float(value) for measure, value in zip(MEASURES, delta)})
            row.update({column: float(value) for column, value in zip(ROOT_DELTAS, root_delta)})
            records.append(row)
            if usable[i]:
                previous = i
    return pd.concat([table, pd.DataFrame(records)], axis=1)
