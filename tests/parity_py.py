"""Rechnet die Faelle aus tests/test_parity.js mit optimizer.py nach."""

import importlib.util
import json
import sys
from pathlib import Path

# Ohne das Paket zu laden - optimizer.py braucht kein Home Assistant
spec = importlib.util.spec_from_file_location(
    "optimizer", Path(__file__).parents[1] / "custom_components" / "smartflow_preisampel" / "optimizer.py")
opt = importlib.util.module_from_spec(spec)
sys.modules["optimizer"] = opt
spec.loader.exec_module(opt)

out = []
for sc in json.loads(Path(sys.argv[1]).read_text()):
    eff = sc["efficiency"]
    margin = sc["margin"]
    floor = opt.margin_floor(eff, sc["mode"], 0, 100, 1)
    if floor is not None and floor > margin:
        margin = floor
    market = opt.Market(
        prices=sc["prices"], now_index=sc["now_index"], margin_pct=margin, very_cheap=0, very_expensive=0,
        expensive_threshold=sc["expensive_threshold"], avg_charge_price=sc["avg_charge_price"], feed_in=sc["feed_in"],
        efficiency=eff, cost_out=sc["cost_charge_price"] / (eff or 1), mode=sc["mode"], load_w=sc["load_w"])
    result = opt.optimize(market, opt.Battery(**sc["battery"]), (sc["discount"], sc["markup"]),
                          opt.steps(*sc["ranges"]["discount"]), opt.steps(*sc["ranges"]["markup"]))
    out.append({"discount": result.discount, "markup": result.markup, "margin": margin, "save": result.save})
print(json.dumps(out))
