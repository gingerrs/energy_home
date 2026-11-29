"""Compare exact Python/NumPy engines on identical seeded hourly calendar years."""

import argparse
import hashlib
import json
import platform
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from energyhome.core import calculate_cost, calculate_cost_numpy
from energyhome.domain import LoadProfile, Tariff, tariff_from_config


def benchmark(profile: LoadProfile, tariff: Tariff, repeats: int) -> dict[str, object]:
    """Include array/API conversion costs; alternate order after one untimed warm-up."""
    if type(repeats) is not int or repeats < 1:
        raise ValueError('Repeats must be a positive integer')
    engines = {'python': calculate_cost, 'numpy': calculate_cost_numpy}
    expected = calculate_cost(profile, tariff)
    samples = {name: [] for name in engines}
    for repeat in range(repeats + 1):
        for name in (tuple(engines) if repeat % 2 == 0 else tuple(reversed(engines))):
            start = perf_counter()
            actual = engines[name](profile, tariff)
            elapsed = perf_counter() - start
            if (actual != expected or actual._raw_energy != expected._raw_energy
                    or actual._raw_cost != expected._raw_cost):
                raise AssertionError(f'{name}: result differs from the Python reference')
            if repeat:
                samples[name].append(elapsed)
    medians = {name: median(values) for name, values in samples.items()}
    return {'tariff_id': tariff.tariff_id, 'energy_kwh': expected.energy_kwh,
            'total_cost_uah': expected.total_cost, 'exact_totals_equal': True,
            'absolute_energy_error_kwh': 0.0, 'absolute_cost_error_uah': 0.0,
            'samples_seconds': samples, 'median_seconds': medians,
            'speedup_python_over_numpy': medians['python'] / medians['numpy']}


def main() -> None:
    """Print a JSON report; input generation and correctness checks are outside timing."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--years', nargs='+', type=int, default=[1, 3])
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--seed', type=int, default=42)
    args = parser.parse_args()
    if args.repeats < 1 or any(not 1 <= years <= 7975 for years in args.years):
        parser.error('years must be 1..7975 and repeats must be positive')
    registry = json.loads((Path(__file__).resolve().parents[1] / 'config/tariffs.json')
                          .read_text(encoding='utf-8'))['tariffs']
    cases = []
    for years in args.years:
        start, end = datetime(2024, 1, 1, tzinfo=UTC), datetime(2024 + years, 1, 1, tzinfo=UTC)
        rows = (end - start) // timedelta(hours=1)
        rng = random.Random(args.seed)
        powers = [round(rng.uniform(0, 5), 6) for _ in range(rows)]
        profile = LoadProfile((start + timedelta(hours=i) for i in range(rows)), powers, 60)
        cases.append({'years': years, 'rows': rows, 'start': start.isoformat(),
                      'end_exclusive': end.isoformat(),
                      'powers_sha256': hashlib.sha256(json.dumps(powers).encode()).hexdigest(),
                      'results': [benchmark(profile, tariff_from_config(key, registry),
                                            args.repeats)
                                  for key in ('single', 'two_zone', 'three_zone')]})
    print(json.dumps({'environment': {'python': sys.version, 'numpy': np.__version__,
                                     'platform': platform.platform(), 'machine': platform.machine(),
                                     'processor': platform.processor()},
                      'seed': args.seed, 'step_minutes': 60, 'repeats': args.repeats,
                      'warmups': 1, 'arithmetic': 'exact Fraction object arrays',
                      'timing': 'end-to-end perf_counter, alternating engine order',
                      'cases': cases}, indent=2))


if __name__ == '__main__':
    main()
