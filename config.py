"""All tunable parameters for the BNF Big-Move Detector."""
from dataclasses import dataclass
from datetime import time as dtime


@dataclass
class Params:
    # structure
    swing_len: int = 5            # pivot left/right bars (5m)
    sweep_win: int = 25           # max bars between liquidity sweep and structure break
    # displacement
    atr_len: int = 14
    disp_mult: float = 1.3        # body >= disp_mult * ATR
    body_ratio: float = 0.6       # body / range
    disp_win: int = 3             # displacement / FVG must be within last N bars of the break
    need_fvg: bool = True
    # order flow
    use_cvd: bool = True
    cvd_len: int = 12
    # entry / risk
    ob_lookback: int = 15
    retest_win: int = 30
    rr: float = 3.0               # TP2 in R
    sl_buf: float = 0.1           # ATR multiple
    max_risk_atr: float = 2.5
    min_rr_liq: float = 2.0       # min R to nearest unswept opposite liquidity
    # higher timeframe bias
    htf_rule: str = "15min"
    htf_pivot: int = 2
    # session (IST, bar OPEN time)
    session_start: dtime = dtime(9, 30)
    session_end: dtime = dtime(15, 0)
    squareoff: dtime = dtime(15, 15)
    # discipline
    max_signals_per_day: int = 2
    max_consec_sl: int = 2
    # news blackout windows: tuple of (start, end) strings/timestamps, IST
    blackouts: tuple = ()
