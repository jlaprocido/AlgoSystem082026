import time
import datetime as dt

import pandas as pd
import matplotlib.pyplot as plt
from tqdm import tqdm

from tests.bar_permute import get_permutation
from tests.orb.orb import (UNDERLYINGS, TRAIN_SESSIONS, STEP_SESSIONS, load_rth_bars, align_underlyings,
                           frames_from_aligned, first_bar_of_session, prepare, synthetic_etfs,
                           sweep_thresholds, walkforward, profit_factor, save_results)

# Walk-forward MCPT for the ORB strategy: the walk-forward profit factor (threshold re-picked on
# the previous 252 sessions every 21 sessions) on real data vs. on permuted data. Stricter than
# the in-sample test, because walk-forward already only trades unseen data.
#
# Same permutation design and the same time-of-day caveat as insample_orb_mcpt.py (read its
# header): the 4 underlyings are permuted jointly with their volume, and the ETFs are synthetic
# +-3x of the underlying in BOTH the real and the permuted runs. Here the first TRAIN_SESSIONS
# (252) sessions stay real -- that's the first training window -- and only the traded part is
# shuffled, like walkforward_sma_mcpt.py's start_index=train_window.

n_permutations = 200


def wf_profit_factor(und_frames: dict) -> float:
    prep = prepare(und_frames, synthetic_etfs(und_frames))
    wf = walkforward(sweep_thresholds(prep), len(prep["sessions"]), TRAIN_SESSIONS, STEP_SESSIONS)
    return profit_factor(wf["nets"])


if __name__ == "__main__":
    print("Loading 15m bars for the 4 underlyings...")
    und_rth = load_rth_bars(UNDERLYINGS)
    aligned, session, dropped = align_underlyings(und_rth)
    print(f"Inner join on timestamp: {len(session)} common bars; dropped per underlying: {dropped}")

    real_wf_pf = wf_profit_factor(frames_from_aligned(aligned, session))
    print(f"Walk-forward PF {real_wf_pf:.3f} (synthetic +-3x ETFs)")

    train_window = first_bar_of_session(session, TRAIN_SESSIONS)

    perm_better_count = 1
    permuted_pfs = []
    print("Walkforward MCPT")
    t0 = None
    for perm_i in tqdm(range(1, n_permutations)):
        perm = get_permutation([aligned[u] for u in UNDERLYINGS], start_index=train_window)
        perm_pf = wf_profit_factor(frames_from_aligned(perm, session))  # type: ignore[reportArgumentType]

        if perm_pf >= real_wf_pf:
            perm_better_count += 1
        permuted_pfs.append(perm_pf)

        if perm_i == 1:
            t0 = time.time()
        elif perm_i == 2 and t0 is not None:
            print(f"\n  ~{(time.time() - t0) * (n_permutations - 2) / 60:.1f} min to go")

    walkforward_mcpt_pval = perm_better_count / n_permutations

    # Psuedo-P-Value: the % chance that this strategy is based on data mining bias
    # a good P-Value is less than 1% (0.01) and a bad P-Value is greater than 5% (0.05)
    print(f"Walkforward MCPT P-Value: {walkforward_mcpt_pval} ({'passed' if walkforward_mcpt_pval < 0.05 else 'not passed'})")

    path = save_results("walkforward_mcpt", {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "p_value": walkforward_mcpt_pval, "n_permutations": n_permutations, "metric": "profit_factor",
    })
    print(f"Wrote 'walkforward_mcpt' to {path}")

    plt.style.use('dark_background')
    pd.Series(permuted_pfs).hist(color='blue', label='Permutations')
    plt.axvline(real_wf_pf, color='red', label='Real')
    plt.xlabel("Profit Factor")
    plt.title(f"ORB Walkforward MCPT. P-Value: {walkforward_mcpt_pval}")
    plt.grid(False)
    plt.legend()
    plt.show()
