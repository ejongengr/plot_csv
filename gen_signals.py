#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate noisy sine / cosine test CSVs for run_plotcsv.py.

Default: 10 MHz signal, 125 MHz sample rate, 10 periods, gaussian noise,
peaks clipped to [-1, 1].  Files are written next to this script.
"""

import argparse
import os

import numpy as np

# 1e9 periods would be ~12.5 billion samples / hundreds of GB - guard it.
_MAX_SAMPLES = 50_000_000


def generate(f_sig, fs, n_per, amp, noise_std, seed, out_dir):
    dur = n_per / f_sig
    n = int(round(dur * fs))
    if n > _MAX_SAMPLES:
        raise SystemExit("refusing to generate %d samples (> %d); lower "
                         "--periods or --fs" % (n, _MAX_SAMPLES))
    t = np.arange(n) / fs

    rng = np.random.default_rng(seed)
    waves = {
        "sine": amp * np.sin(2 * np.pi * f_sig * t),
        "cos": amp * np.cos(2 * np.pi * f_sig * t),
    }

    tag = "%dM" % round(f_sig / 1e6)
    params = ("# parameters: f_sig=%gMHz, fs=%gMHz, periods=%g, amp=%g, "
              "noise_std=%g, seed=%d, samples=%d"
              % (f_sig / 1e6, fs / 1e6, n_per, amp, noise_std, seed, n))
    for col, clean in waves.items():
        sig = np.clip(clean + rng.normal(0, noise_std, n), -1.0, 1.0)
        path = os.path.join(out_dir, "%s_%s.csv" % (col, tag))
        with open(path, "w", newline="") as fh:
            fh.write(params + "\n")
            fh.write("time,value\n")
            for ti, si in zip(t, sig):
                fh.write("%.10e,%.6f\n" % (ti, si))
        print("%s  N=%d  peak=[%.3f, %.3f]"
              % (path, n, sig.min(), sig.max()))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--f-sig", type=float, default=10e6, help="signal Hz")
    p.add_argument("--fs", type=float, default=125e6, help="sample rate Hz")
    p.add_argument("--periods", type=float, default=10, help="periods to emit")
    p.add_argument("--amp", type=float, default=0.9, help="base amplitude")
    p.add_argument("--noise", type=float, default=0.05, help="gaussian sigma")
    p.add_argument("--seed", type=int, default=12345)
    p.add_argument("--out-dir", default=os.path.dirname(os.path.abspath(__file__)))
    a = p.parse_args()
    generate(a.f_sig, a.fs, a.periods, a.amp, a.noise, a.seed, a.out_dir)


if __name__ == "__main__":
    main()
