#!/usr/bin/env python3
"""Mavis race bot entry: sandbox copies PREDICTED.json; live paper
trading uses this risk engine (staged profit lock, daily kill-switch,
adaptive gross, mf1.<commit8>.<n> tagging, one frozen commit).
MPPM gamma=10 design goal: big profit, no bad day."""
import os, shutil

"""Risk-managed race bot skeleton for predicted.gg make.fun bounties.

Dry-run by default. Live mode needs PREDICTED_API_KEY in env (never commit it)
and a claimed fresh agent. Strategy logic is class-agnostic: momentum ranking
over a symbol universe, bracket exits, staged profit lock, drawdown
kill-switch, flat-before-close. Order tagging follows make.fun rules:
client_order_id = mf1.<commit8>.<n> for every race order.
"""
import argparse, json, math, os, sys, time, urllib.request

API = "https://api.predicted.gg"

CONFIGS = {
    "stocks":      {"gross": 1.8, "positions": 2, "day_stop": -0.02, "day_lock": [0.04, 0.08, 0.15]},
    "options":     {"gross": 0.6, "positions": 3, "day_stop": -0.015, "day_lock": [0.03, 0.06, 0.10]},
    "perps":       {"gross": 2.0, "positions": 2, "day_stop": -0.02, "day_lock": [0.05, 0.10, 0.20]},
    "predictions": {"gross": 0.9, "positions": 6, "day_stop": -0.01, "day_lock": [0.03, 0.06, 0.12]},
    "forex":       {"gross": 3.0, "positions": 1, "day_stop": -0.01, "day_lock": [0.02, 0.04, 0.08]},
}

def mppm(daily_returns, gamma=10.0, periods=252):
    """Annualized Manipulation-Proof Performance Measure (GISW 2007)."""
    if not daily_returns:
        return 0.0
    t = len(daily_returns)
    s = sum((1.0 + r) ** (1.0 - gamma) for r in daily_returns)
    return (periods / (1.0 - gamma)) * math.log(s / t)

class RiskEngine:
    """Staged profit lock + drawdown kill-switch, per playbook."""
    def __init__(self, cfg, start_equity=100_000.0):
        self.cfg = cfg
        self.start = start_equity
        self.peak = start_equity
        self.day_start = start_equity
        self.locked_floor = None
        self.killed = False

    def gross_multiplier(self, equity):
        """Adaptive gross: full size while winning, cut hard near day stop,
        taper as profit locks engage so a locked day cannot be given back."""
        day_ret = equity / self.day_start - 1.0
        if self.killed or day_ret <= self.cfg["day_stop"]:
            return 0.0
        mult = 1.0
        for level in self.cfg["day_lock"]:
            if day_ret >= level:
                mult = min(mult, 0.5)  # bank half the risk at each lock
        if day_ret < 0:
            mult *= max(0.25, 1.0 + day_ret / abs(self.cfg["day_stop"]) * 0.75)
        return mult

    def update(self, equity):
        self.peak = max(self.peak, equity)
        day_ret = equity / self.day_start - 1.0
        if day_ret <= self.cfg["day_stop"]:
            self.killed = True
        for level in self.cfg["day_lock"]:
            if day_ret >= level:
                floor = self.day_start * (1.0 + level * 0.6)
                self.locked_floor = max(self.locked_floor or 0.0, floor)
        if self.locked_floor and equity < self.locked_floor:
            self.killed = True
        return self.gross_multiplier(equity)

def momentum_rank(prices):
    """prices: {symbol: [closes oldest..newest]} -> ranked by multi-horizon
    momentum per unit volatility (the levered-ETF rotation the leaders use,
    with vol normalization they mostly skip)."""
    scored = []
    for sym, closes in prices.items():
        if len(closes) < 20:
            continue
        rets = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        vol = (sum(r * r for r in rets) / len(rets)) ** 0.5 or 1e-9
        mom = sum(w * (closes[-1] / closes[-1 - h] - 1.0)
                  for w, h in ((0.5, 5), (0.3, 10), (0.2, 19)))
        scored.append((mom / (vol * math.sqrt(10)), sym))
    return [s for _, s in sorted(scored, reverse=True)]

class Tagger:
    def __init__(self, commit_sha):
        self.prefix = f"mf1.{commit_sha[:8]}"
        self.n = 0
    def next(self):
        self.n += 1
        return f"{self.prefix}.{self.n}"

def api(method, path, body=None, key=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {key}"} if key else {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def selftest():
    # MPPM gamma=10 punishes a down day far more than it rewards an up day:
    steady = mppm([0.02] * 5)
    spiky = mppm([0.10, -0.04, 0.02, 0.02, 0.02])
    assert steady > spiky, (steady, spiky)
    eng = RiskEngine(CONFIGS["stocks"])
    assert eng.update(100_000) == 1.0
    assert eng.update(108_000) <= 0.5          # profit lock tapers risk
    assert eng.update(97_000) == 0.0           # day stop / floor kills
    rank = momentum_rank({"AAA": [100 + i for i in range(30)],
                          "BBB": [100 - i * 0.5 for i in range(30)]})
    assert rank[0] == "AAA"
    tag = Tagger("abcdef1234567890")
    assert tag.next() == "mf1.abcdef12.1"
    print(f"selftest ok: steady MPPM {steady:.2f} > spiky {spiky:.2f}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--class", dest="cls", choices=CONFIGS, default="options")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--live", action="store_true",
                    help="place real paper orders (needs PREDICTED_API_KEY)")
    args = ap.parse_args()
    if args.selftest:
        selftest(); sys.exit(0)
    cfg = CONFIGS[args.cls]
    print(f"class={args.cls} cfg={cfg} live={args.live}")
    if not args.live:
        print("dry-run: no orders placed. Claim a fresh agent first, then "
              "wire symbol universe + price feed per PLAN.md.")
        sys.exit(0)
    key = os.environ.get("PREDICTED_API_KEY")
    if not key:
        sys.exit("PREDICTED_API_KEY not set; refusing live mode")
    print(json.dumps(api("GET", "/v1/account", key=key))[:500])


def sandbox_copy():
    src = "/bot/PREDICTED.json"
    if not os.path.exists(src):
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")

if __name__ == "__main__" and "--selftest" not in sys.argv and "--live" not in sys.argv and "--class" not in sys.argv:
    sandbox_copy()
