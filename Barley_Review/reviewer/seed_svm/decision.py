import numpy as np


def _inputs(table, settings):
    times = table.axis_seconds.to_numpy(float) / 3600
    groups = tuple(table.groupby('seed_group', sort=False).indices.values())
    return {
        'groups': [(positions, np.diff(times[positions]) <= settings.max_learned_gap_hours)
                   for positions in groups],
        'dry': table.is_pre_soak.to_numpy(bool),
        'usable': table.quality_ok.to_numpy(bool),
        'referenced': table.dry_available.to_numpy(bool),
        'clear': table.clear_root.to_numpy(bool),
    }


def _classify(inputs, evidence, threshold, rule):
    dry, usable, referenced = (inputs[k] for k in ('dry', 'usable', 'referenced'))
    can_score = ~dry & usable & referenced
    hit = can_score & (evidence >= threshold)
    confirmed = np.zeros(len(hit), dtype=bool)
    if rule == 'single':
        positive = hit.copy()
    else:
        positive = hit.copy() if rule != 'confirm2' else can_score & (evidence >= min(0.97, threshold + 0.15))
        for positions, contiguous in inputs['groups']:
            h = hit[positions]
            two = np.r_[False, h[:-1] & h[1:] & contiguous]
            if rule == 'retain3':
                enough = np.r_[False, two[:-1] & two[1:]]
            else:
                enough = two
            carried = np.maximum.accumulate(enough)
            positive[positions] |= carried
            confirmed[positions] = carried
    direct = ~dry & usable & ~referenced & inputs['clear']
    predicted = np.select([dry, positive | direct, can_score], [-2, 1, 0], default=-1).astype(np.int8)
    return predicted, hit, confirmed, direct


def _quality(truth, predicted):
    correct = truth == predicted
    positive = truth == 1
    tp = int(np.count_nonzero(correct & positive))
    tn = int(np.count_nonzero(correct & ~positive))
    fp = int(np.count_nonzero((predicted == 1) & ~positive))
    n_pos = int(np.count_nonzero(positive))
    n_neg = len(truth) - n_pos
    sensitivity = tp / n_pos if n_pos else 0.0
    specificity = tn / n_neg if n_neg else 0.0
    return {
        'accuracy': (tp + tn) / len(truth),
        'balanced_accuracy': (sensitivity + specificity) / 2,
        'precision': tp / (tp + fp) if tp + fp else 0.0,
        'recall': sensitivity,
        'specificity': specificity,
        'f1': 2 * tp / (n_pos + tp + fp) if n_pos + tp + fp else 0.0,
    }
