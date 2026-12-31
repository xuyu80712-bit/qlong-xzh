import re

# Fix auction_pick_927.py: use execution date for filename
p1 = r"G:\qlong-xzh\LocModel\auction_pick_927.py"
t1 = open(p1, encoding="utf-8").read()
old1 = 'fp = PICKS_DIR / f"{base_date}_927.json"'
new1 = 'TODAY_STR = datetime.now().strftime("%Y%m%d")\n    fp = PICKS_DIR / f"{TODAY_STR}_927.json"'
if old1 in t1:
    t1 = t1.replace(old1, new1)
    open(p1, "w", encoding="utf-8").write(t1)
    print("auction_pick_927.py: FIXED")
else:
    print("auction_pick_927.py: pattern not found (already fixed?)")

# Fix run_morning.py: use TODAY for file check
p2 = r"G:\qlong-xzh\LocModel\scheduler\run_morning.py"
t2 = open(p2, encoding="utf-8").read()
old2 = 'fp = LM / "picks" / f"{bd}_927.json"'
new2 = 'fp = LM / "picks" / f"{TODAY}_927.json"'
if old2 in t2:
    t2 = t2.replace(old2, new2)
    open(p2, "w", encoding="utf-8").write(t2)
    print("run_morning.py: FIXED")
else:
    print("run_morning.py: pattern not found (already fixed?)")