import time
import datetime as dt

import pandas as pd
import matplotlib.pyplot as plt
from tqdm import tqdm

from tests.bar_permute import get_permutation
from tests.orb.orb import (UNDERLYINGS, RVOL_GRID, load_rth_bars, align_underlyings, frames_from_aligned,
                           first_bar_of_session, prepare, synthetic_etfs, optimize_threshold, save_results)
from src.strategy import orb

# In-sample MCPT for the ORB strategy: is the best RVOL threshold's profit factor (combined legs)
# better than what the same optimizer finds on permuted -- i.e. structureless -- data?
#
# How the permutation works here (approved by James):
#   - The 4 underlyings (QQQ, XLK, XLF, SOXX) are permuted JOINTLY with one shared shuffle, so
#     their cross-correlation survives (the strategy picks between them by RVOL). get_permutation
#     needs identical indexes, so they're inner-joined on timestamp first (dropped bars printed).
#   - Volume is shuffled along with each bar (RVOL reads it -- see bar_permute.py's header).
#   - The 8 leveraged ETFs can't be permuted separately (that would break their link to the
#     underlying), so every ETF is rebuilt as +3x / -3x of its (permuted) underlying -- and the
#     REAL run below uses the same synthetic ETFs, so real vs. permuted is apples to apples.
#     `python -m tests.orb.orb` prints how closely the synthetic ETFs track the real ones.
#
# Limitation: shuffling 15-minute bars also scrambles time-of-day structure. In the permuted
# data the "opening range" bars are random bars from any time of day, so the open's volume
# surge and the 09:30 gap are no longer at 09:30. The test therefore asks "does the ORB edge
# survive vs. data with no time-of-day or day-to-day structure at all", which is a weaker null
# than "vs. a market with the same intraday rhythm but no breakout follow-through". A low
# p-value is still meaningful; a high one says the real-data edge isn't distinguishable from
# what the optimizer can find in noise.

n_permutations = 200

if __name__ == "__main__":
    print("Loading 15m bars for the 4 underlyings...")
    und_rth = load_rth_bars(UNDERLYINGS)
    aligned, session, dropped = align_underlyings(und_rth)
    print(f"Inner join on timestamp: {len(session)} common bars; dropped per underlying: {dropped}")

    real_und = frames_from_aligned(aligned, session)
    real_prep = prepare(real_und, synthetic_etfs(real_und))
    best_thr, best_real_pf = optimize_threshold(real_prep, RVOL_GRID)
    print(f"In-sample PF {best_real_pf:.3f}, best RVOL threshold {best_thr} (synthetic +-3x ETFs)")

    # the first RVOL_LOOKBACK_DAYS sessions stay real: they're the warm-up RVOL needs
    start_index = first_bar_of_session(session, orb.RVOL_LOOKBACK_DAYS)

    perm_better_count = 1
    permuted_pfs = []
    print("In-Sample MCPT")
    t0 = None
    for perm_i in tqdm(range(1, n_permutations)):
        perm = get_permutation([aligned[u] for u in UNDERLYINGS], start_index=start_index)
        perm_und = frames_from_aligned(perm, session)  # type: ignore[reportArgumentType]
        _, best_perm_pf = optimize_threshold(prepare(perm_und, synthetic_etfs(perm_und)), RVOL_GRID)

        if best_perm_pf >= best_real_pf:
            perm_better_count += 1
        permuted_pfs.append(best_perm_pf)

        if perm_i == 1:
            t0 = time.time()
        elif perm_i == 2 and t0 is not None:
            print(f"\n  ~{(time.time() - t0) * (n_permutations - 2) / 60:.1f} min to go")

    # Psuedo-P-Value: the % chance that this strategy is based on data mining bias
    # a good P-Value is less than 1% (0.01) and a bad P-Value is greater than 5% (0.05)
    insample_mcpt_pval = perm_better_count / n_permutations
    print(f"In-sample MCPT P-Value: {insample_mcpt_pval} ({'passed' if insample_mcpt_pval < 0.05 else 'not passed'})")

    path = save_results("insample_mcpt", {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "p_value": insample_mcpt_pval, "n_permutations": n_permutations, "metric": "profit_factor",
    })
    print(f"Wrote 'insample_mcpt' to {path}")

    plt.style.use('dark_background')
    pd.Series(permuted_pfs).hist(color='blue', label='Permutations')
    plt.axvline(best_real_pf, color='red', label='Real')
    plt.xlabel("Profit Factor")
    plt.title(f"ORB In-sample MCPT. P-Value: {insample_mcpt_pval}")
    plt.grid(False)
    plt.legend()
    plt.show()
