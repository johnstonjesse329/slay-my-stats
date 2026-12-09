import sys
sys.path.insert(0, r"E:/GitHub repos/smst-wt-extras/tools")
import test_partners as t
tl = [t.node(1, 6, "elite", "ENC.EEL", 40), t.node(1, 10, "monster", "ENC.A", 30), t.node(1, 14, "elite", "ENC.EEL", 0)]
r = t.duo(tl, end_block=t.end("ENC.EEL", room_type="elite", enc="ENC.EEL"), bob_end=t.end("ENC.EEL", room_type="elite", enc="ENC.EEL"))
print("conflict", r["combatConflict"], "disagree", r["disagree"])
print([(x["enc"], x["fought"], x["ended"], x["unknown"], x["rate"]) for x in r["lethal"]])
