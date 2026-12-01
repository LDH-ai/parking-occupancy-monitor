"""설계 v4 실험 실행기.

  python scripts/run_experiment_v4.py cache --out results/runs/experiment-v4-2026-11-30/cache
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="stage", required=True)
    cache = sub.add_parser("cache")
    cache.add_argument("--out", required=True)
    cache.add_argument("--workers", type=int, default=4)
    cache.add_argument("--margin", type=float, default=0.05)
    cache.add_argument("--jitter", type=float, default=0.0)
    cache.add_argument("--seed", type=int, default=0)
    cache.add_argument("--views", nargs="*")
    tune = sub.add_parser("tune")
    tune.add_argument("--cache", required=True)
    tune.add_argument("--out", required=True)
    variants = sub.add_parser("variants")
    variants.add_argument("--out", required=True)
    variants.add_argument("--workers", type=int, default=5)
    variants.add_argument("--jitter-runs", type=int, default=10)
    trials = sub.add_parser("trials")
    trials.add_argument("--cache", required=True)
    trials.add_argument("--variants", required=True)
    trials.add_argument("--frozen", required=True)
    trials.add_argument("--out", required=True)
    trials.add_argument("--only", nargs="*")
    args = parser.parse_args()
    if args.stage == "trials":
        from experiment_v4 import trials as t
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        config = t.frozen_config(args.frozen)
        steps = {"robustness": lambda: t.roi_robustness(args.variants, config, out),
                 "absorption": lambda: t.absorption(config, args.cache, out),
                 "traffic": lambda: t.real_traffic(config, args.cache, out),
                 "synthetic": lambda: t.synthetic_contamination(config, args.cache, out),
                 "shadow": lambda: t.shadow_report(args.cache, out),
                 "start": lambda: t.start_period(config, args.cache, out),
                 "school": lambda: t.school_once(config, args.cache, out),
                 "speed": lambda: t.speed(config, out)}
        for name, step in steps.items():
            if args.only and name not in args.only:
                continue
            print(name, step(), flush=True)
    elif args.stage == "variants":
        from experiment_v4.evaluate import TUNING_VIEWS
        from experiment_v4.variants import run as variants_run
        variants_run(args.out, TUNING_VIEWS, args.workers, args.jitter_runs)
    elif args.stage == "tune":
        from experiment_v4.pipeline import run as tune_run
        tune_run(args.cache, args.out)
    elif args.stage == "cache":
        from experiment_v4.cache import run
        run(args.out, args.workers, args.margin, args.jitter, args.seed, args.views)


if __name__ == "__main__":
    main()
