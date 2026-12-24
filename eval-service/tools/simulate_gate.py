"""Pure-stdlib Monte Carlo simulator for Stage 1 gate rules (E-17).

Estimates null auto-pass rate and false-reject rate for paired bootstrap (delta=5pp, K=3 trials)
so gate pages can display calibrated expectations before A/A history accumulates.
"""
import argparse
import json
import logging
import random
import sys


def _bootstrap_ci(diffs, rng, resamples=2000):
    n = len(diffs)
    means = []
    for _ in range(resamples):
        s = 0.0
        for _ in range(n):
            s += diffs[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    return means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1]


def simulate(*, n_cases=60, k_trials=3, base_pass_prob=0.85, unstable_frac=0.20,
             delta=0.05, true_shift=0.0, runs=300, seed=42, resamples=500):
    rng = random.Random(seed)
    n_unstable = int(n_cases * unstable_frac)
    auto_pass = 0
    regressed = 0
    inconclusive = 0

    for _ in range(runs):
        diffs = []
        for i in range(n_cases):
            p_base = 0.55 if i < n_unstable else base_pass_prob
            p_cand = max(0.0, min(1.0, p_base + true_shift))
            s_base = sum(1 for _ in range(k_trials) if rng.random() < p_base) / k_trials
            s_cand = sum(1 for _ in range(k_trials) if rng.random() < p_cand) / k_trials
            diffs.append(s_cand - s_base)
        lo, hi = _bootstrap_ci(diffs, rng, resamples=resamples)
        if hi < 0:
            regressed += 1
        elif lo >= -delta:
            auto_pass += 1
        else:
            inconclusive += 1

    return {
        'n_cases': n_cases,
        'k_trials': k_trials,
        'delta': delta,
        'true_shift': true_shift,
        'runs': runs,
        'auto_pass_rate': round(auto_pass / runs, 4),
        'false_reject_rate': round(regressed / runs, 4),
        'inconclusive_rate': round(inconclusive / runs, 4),
    }


def _emit_stdout(message):
    """Write CLI JSON output via an isolated logger to satisfy G.LOG.02 without touching root logging."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    output.addHandler(handler)
    try:
        output.info('%s', message)
    finally:
        output.removeHandler(handler)
        handler.close()


def main():
    parser = argparse.ArgumentParser(description='Simulate Stage 1 paired bootstrap gate rates (E-17).')
    parser.add_argument('--cases', type=int, default=60)
    parser.add_argument('--trials', type=int, default=3)
    parser.add_argument('--delta', type=float, default=0.05)
    parser.add_argument('--shift', type=float, default=0.0)
    parser.add_argument('--runs', type=int, default=300)
    parser.add_argument('--seed', type=int, default=42)
    args = parser.parse_args()
    _emit_stdout(json.dumps(simulate(n_cases=args.cases, k_trials=args.trials, delta=args.delta,
                                     true_shift=args.shift, runs=args.runs, seed=args.seed), indent=2))


if __name__ == '__main__':
    main()
