#!/usr/bin/env python3
"""
identifier_lengths.py - how many unique adverts are the same brand in another length?

Read-only. Reads the delivered *_metadata.json files and nothing else: no video, no
ledger, no run directory. Writes a plain-text summary and CSV tables to --out.
只读：只读交付的 *_metadata.json，不读视频、不读台账，结果写进 --out。

Question (experiment E6, 2026-12-12). Chapter 4 counts every identifier as one
unique advertisement, so a 10 s and a 30 s entry under one brand count as two. How
much would the count change if entries of different stated length under the same
brand were merged into one advertisement?
问题：第四章一个 identifier 算一条广告。同品牌、不同时长的条目若合并，计数变多少？

Two layers, so the figures line up with Chapter 4:
两层口径，与第四章对齐：
  cleaned   the schedules as the 15 October run read them (--clean-schedule
            --own-channel, recordings named in --exclude left out), collapsed as
            loss_audit.py recon collapses them. Expected: 18,890 identifiers.
            清理后排期（与 v17 对账同一读法），应得 18,890。
  delivered every record of every metadata file, placeholders left out, nothing
            cleaned or collapsed. Expected: 19,923 identifiers.
            交付元数据全部记录（去掉占位行），应得 19,923。

What counts as "the same brand" is itself a decision, so four rules are reported
side by side. None of them is the truth; they bracket it.
"同品牌"怎么判定本身是一个决定，所以四条规则并列报告，互为参照。
  R0 same identifier but for its last three digits (the stated length)
     identifier 除末三位外完全相同
  R1 same brand field (lower case, runs of spaces collapsed; nothing else changed)
     品牌字段相同（只做小写和空格归并）
  R2 same first seven characters of the identifier (in identifiers of the form
     7 letters + 6 digits, which looks like agency code + advertiser code; this
     reading of the structure is inferred from the data, not confirmed)
     identifier 前 7 位相同（结构是从数据推断的，未经确认）
  R3 R1 and R2 together
     R1 与 R2 同时成立

For each rule a group is the set of identifiers sharing a key. Identifiers whose
length cannot be read from the identifier, or which have no key under the rule,
stay single. Within a group, identifiers of the SAME length are taken to be
different advertisements (Chapter 4's rule is kept there), so merging can at most
fold each group down to the number of identifiers at its most frequent length:
每组内同一时长的 identifier 仍算不同广告，所以合并最多把一组压到"最多那个时长的条目数"：
  merged count lies in [ N_min , N ],  N_min = sum over groups of max_d n(group, d)
Also reported: groups holding two or more lengths, the identifiers in them, the
number of different-length pairs, and "clean pairs" (a group of exactly two
identifiers, one of each length, as in Table 4.2 of Chapter 4). --check-pair gives
known pairs whose grouping under each rule is reported.

Usage:
    python3 src/identifier_lengths.py run --src SRC --out OUT [--exclude NAME ...] [--check-pair ID1,ID2 ...]
    python3 src/identifier_lengths.py selftest

Standard library only.
"""
import argparse
import csv
import json
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loss_audit                                                    # noqa: E402
from silence_detect import id_duration, is_placeholder              # noqa: E402

ID_FORM = re.compile(r"[A-Z]{7}\d{6}")


def brand_key(brand):
    k = " ".join(str(brand or "").lower().split())
    return k or None


def id_form(uid):
    return bool(ID_FORM.fullmatch(uid))


RULES = {
    "R0 identifier minus length": lambda u, b: u[:-3] if id_form(u) else None,
    "R1 brand field":             lambda u, b: brand_key(b),
    "R2 identifier prefix (7)":   lambda u, b: u[:7] if id_form(u) else None,
    "R3 brand and prefix":        lambda u, b: (brand_key(b), u[:7]) if id_form(u) and brand_key(b) else None,
}


# ---------------------------------------------------------------------------
# the two layers / 两层底数
# ---------------------------------------------------------------------------
def cleaned_layer(src: Path, exclude):
    """{uid: brand} exactly as `loss_audit.py recon --clean-schedule --own-channel` counts.

    与 v17 对账完全同一读法：调用 loss_audit 自己的函数，不另写一套。
    """
    loss_audit.CLEAN, loss_audit.OWN = True, True
    loss_audit.raw_ids.clear()
    sched, _ = loss_audit.load_schedule(src)
    if exclude:
        sched = {k: v for k, v in sched.items() if not any(x in k for x in exclude)}
    brands = defaultdict(Counter)
    for s in loss_audit.slots_of_schedule(sched):
        if not s["ph"] and s["uid"]:
            brands[s["uid"]][s["brand"]] += 1
    return brands, len(sched)


def delivered_layer(src: Path):
    """{uid: Counter(brand)} over every record of every metadata file, placeholders out.

    交付层：所有文件的所有记录，去掉三种占位行，不清理、不折叠。
    """
    brands, n_files, n_records, n_ph = defaultdict(Counter), 0, 0, 0
    for meta in sorted(src.rglob("*_metadata.json")):
        n_files += 1
        data = json.load(open(meta, encoding="utf-8"))
        for br in data.get("ad_breaks", []):
            for a in br.get("adverts", []):
                n_records += 1
                uid = str(a.get("unique_id", "") or "").strip()
                if is_placeholder(uid):
                    n_ph += 1
                    continue
                if uid:
                    brands[uid][a.get("brand", "")] += 1
    return brands, n_files, n_records, n_ph


# ---------------------------------------------------------------------------
# merging / 合并
# ---------------------------------------------------------------------------
def analyse(brands, rule):
    """Groups under one rule and the figures for the summary."""
    key_of = RULES[rule]
    groups, single = defaultdict(list), 0
    for uid, bc in brands.items():
        brand = bc.most_common(1)[0][0]          # most frequent brand string of this id
        d = id_duration(uid)
        k = key_of(uid, brand)
        if d is None or k is None:
            single += 1
            continue
        groups[k].append((uid, d, brand))
    n = len(brands)
    n_min, mixed, pairs, clean_pairs, ids_mixed = single, [], 0, 0, 0
    combos = Counter()
    for k, members in groups.items():
        by_d = Counter(d for _, d, _ in members)
        n_min += max(by_d.values())
        if len(by_d) < 2:
            continue
        m = len(members)
        mixed.append((k, members, by_d))
        ids_mixed += m
        pairs += m * (m - 1) // 2 - sum(c * (c - 1) // 2 for c in by_d.values())
        clean_pairs += (m == 2)
        combos[" + ".join(f"{d}s" for d in sorted(by_d))] += 1
    return {"n": n, "single": single, "groups": len(groups), "mixed": mixed,
            "ids_mixed": ids_mixed, "pairs": pairs, "clean_pairs": clean_pairs,
            "n_min": n_min, "combos": combos, "group_of": {u: k for k, ms in groups.items() for u, _, _ in ms}}


def pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "-"


def report(name, brands, out: Path, check_pairs=()):
    lines = [f"LAYER: {name}", f"  unique identifiers (N)            {len(brands):>8,}"]
    with_d = sum(1 for u in brands if id_duration(u) is not None)
    form = sum(1 for u in brands if id_form(u))
    multi_brand = sum(1 for bc in brands.values() if len(bc) > 1)
    lines += [f"  with a length in the identifier   {with_d:>8,}  ({pct(with_d, len(brands))})",
              f"  of the form 7 letters + 6 digits  {form:>8,}  ({pct(form, len(brands))})",
              f"  identifiers listed under >1 brand string {multi_brand:,}", ""]
    for rule in RULES:
        r = analyse(brands, rule)
        lines += [f"  {rule}",
                  f"    groups (identifiers with a length and a key)  {r['groups']:>8,}",
                  f"    groups holding two or more lengths            {len(r['mixed']):>8,}",
                  f"    identifiers in those groups                   {r['ids_mixed']:>8,}  ({pct(r['ids_mixed'], r['n'])} of N)",
                  f"    different-length pairs                        {r['pairs']:>8,}",
                  f"    clean pairs (group = one id of each of 2 lengths) {r['clean_pairs']:>8,}",
                  f"    merged count, lowest possible (N_min)         {r['n_min']:>8,}",
                  f"    largest possible reduction                    {r['n'] - r['n_min']:>8,}  ({pct(r['n'] - r['n_min'], r['n'])} of N)",
                  "    length combinations, most common: "
                  + "; ".join(f"{c} x{v:,}" for c, v in r["combos"].most_common(8))]
        g = r["group_of"]
        # known pairs given on the command line (e.g. Table 4.2 of Chapter 4); real
        # identifiers are kept out of this public file / 真实 identifier 不写进公开代码
        if check_pairs:
            res = ["same group" if g.get(x) is not None and g.get(x) == g.get(y)
                   else ("missing" if x not in brands or y not in brands else "apart")
                   for x, y in check_pairs]
            lines += [f"    check pairs: {', '.join(res)}"]
        lines += [""]
        slug = rule.split()[0]
        rows = sorted(r["mixed"], key=lambda x: -len(x[1]))
        loss_audit.write(out / f"{name}_{slug}_mixed_groups.csv",
                         ["key", "identifiers", "lengths", "ids", "brands"],
                         [[str(k), len(ms), " ".join(f"{d}s:{c}" for d, c in sorted(bd.items())),
                           " ".join(u for u, _, _ in sorted(ms)),
                           " | ".join(sorted({b for _, _, b in ms}))] for k, ms, bd in rows])
    # prefix and brand do not map one to one: how far apart are R1 and R2?
    # 前缀与品牌字段不是一一对应：R1 与 R2 差多远
    p2b, b2p = defaultdict(set), defaultdict(set)
    for u, bc in brands.items():
        b = brand_key(bc.most_common(1)[0][0])
        if id_form(u) and b:
            p2b[u[:7]].add(b)
            b2p[b].add(u[:7])
    lines += [f"  prefixes listed under >1 brand string  {sum(len(v) > 1 for v in p2b.values()):,} of {len(p2b):,}",
              f"  brand strings under >1 prefix          {sum(len(v) > 1 for v in b2p.values()):,} of {len(b2p):,}", ""]
    return lines


# ---------------------------------------------------------------------------
def cmd_run(a):
    src, out = Path(a.src), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cleaned, n_rec = cleaned_layer(src, a.exclude)
    delivered, n_files, n_records, n_ph = delivered_layer(src)
    lines = [f"source   : {a.src}", f"excluded : {a.exclude}", "",
             f"cleaned layer: {n_rec:,} recordings (expected unique identifiers 18,890)",
             f"delivered layer: {n_files:,} metadata files, {n_records:,} records, "
             f"{n_ph:,} placeholders (expected unique identifiers 19,923)", ""]
    pairs = [tuple(p.split(",")) for p in a.check_pair]
    lines += report("cleaned", cleaned, out, pairs)
    lines += report("delivered", delivered, out, pairs)
    text = "\n".join(lines)
    (out / "summary.txt").write_text(text + "\n", encoding="utf-8")
    print(text)


def cmd_selftest(_):
    """Synthetic metadata with known answers. Touches no real data. 合成数据自测，不碰真实数据。"""
    ad = lambda uid, brand, t: {"unique_id": uid, "brand": brand, "start_time": t}
    meta = {"ad_breaks": [
        {"index": 1, "start_time": "10:00:00", "adverts": [
            ad("AAADDDD006010", "Brand A store", "10:00:00"),
            ad("SKYADSMART00030", "Sky AdSmart", "10:00:00"),          # placeholder
            ad("AAADDDD008030", "Brand  A Store", "10:00:10"),     # same brand, other spaces/case
            ad("AAABBBB001030", "Brand B", "10:00:40"),
            ad("AAABBBB002030", "Brand B", "10:01:10"),
            ad("AAABBBB003030", "Brand B", "10:01:40"),
            ad("AAABBBB004010", "Brand B", "10:02:10"),
            ad("AAABBBB004020", "Brand B", "10:02:20"),                # R0 pair with ...004010
            ad("XYZCCCC001030", "Brand C", "10:02:40"),
            ad("XYZCCCC002010", "Brand C extra", "10:03:10"),          # same prefix, other brand string
            ad("NOLENGTH", "Brand D", "10:03:20"),                     # no stated length
        ]}]}
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src"
        src.mkdir()
        with open(src / "2024-03-26_ITV1_10-00-00_metadata.json", "w", encoding="utf-8") as f:
            json.dump(meta, f)
        delivered, _, n_records, n_ph = delivered_layer(src)
        res = {r: analyse(delivered, r) for r in RULES}
        cleaned, _ = cleaned_layer(src, [])
        checks = [
            ("delivered: 10 identifiers, 1 placeholder", len(delivered) == 10 and n_ph == 1 and n_records == 11),
            ("cleaned: same 10 identifiers", set(cleaned) == set(delivered)),
            # R1: Brand A {10,30} -> 1; Brand B {30x3,10,20} -> 3; C 1; C extra 1; D single -> N_min 7
            ("R1 N_min = 7", res["R1 brand field"]["n_min"] == 7),
            ("R1 mixed groups = 2", len(res["R1 brand field"]["mixed"]) == 2),
            # pairs: Brand A 1; Brand B: C(5,2)=10 minus C(3,2)=3 -> 7; total 8
            ("R1 pairs = 8", res["R1 brand field"]["pairs"] == 8),
            ("R1 clean pairs = 1", res["R1 brand field"]["clean_pairs"] == 1),
            # R2: prefix XYZCCCC joins C and C extra -> N_min 6
            ("R2 N_min = 6", res["R2 identifier prefix (7)"]["n_min"] == 6),
            # R3: like R1 (C and C extra apart) -> 7
            ("R3 N_min = 7", res["R3 brand and prefix"]["n_min"] == 7),
            # R0: only AAABBBB004010 / 004020 share all but the length -> N_min 9
            ("R0 N_min = 9", res["R0 identifier minus length"]["n_min"] == 9),
        ]
        out = Path(tmp) / "out"
        out.mkdir()
        report("delivered", delivered, out)
    print("SELFTEST")
    for name, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    sys.exit(0 if all(ok for _, ok in checks) else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--src", required=True, help="directory of <name>.mp4 + <name>_metadata.json")
    p.add_argument("--out", required=True)
    p.add_argument("--exclude", nargs="+", default=[], metavar="NAME",
                   help="leave recordings whose name contains any of these strings out of the cleaned layer")
    p.add_argument("--check-pair", nargs="+", default=[], metavar="ID1,ID2",
                   help="pairs of identifiers known to be one brand in two lengths; "
                        "the summary says whether each rule puts them in one group")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("selftest")
    p.set_defaults(fn=cmd_selftest)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
