#!/usr/bin/env python3
"""Check a vision-AI photo result against the job plan and decide the final verdict.

Usage:
  python3 check_photo_result.py RESULT.json PLAN.json

The AI's own "overall" is never trusted: the final verdict is recomputed from the
item verdicts using fixed rules, and any contradiction makes the result go to a human.
Exit code: 0 PASS, 1 FAIL, 2 NEEDS_HUMAN, 3 the AI output itself is broken.
Python standard library only.
"""
import json, re, sys
from pathlib import Path

VERDICTS = {"present_ok", "present_wrong", "missing", "cannot_verify"}
SEVERITIES = {"stop_work", "urgent", "advisory"}
MIN_CONF = 0.8
UK_REG = re.compile(r"\b[A-Z]{2}\d{2}\s?[A-Z]{3}\b")


def check(res, plan):
    errs, notes = [], []
    for k in ("job_ref", "photo_quality", "detected", "requirements", "hazards", "overall", "summary"):
        if k not in res:
            errs.append(f"missing field '{k}'")
    if errs:
        return errs, notes, "NEEDS_HUMAN"

    if res["job_ref"] != plan["job_ref"]:
        errs.append(f"job_ref {res['job_ref']} does not match plan {plan['job_ref']}")

    # Photos
    plan_photos = {p["photo_id"] for p in plan["photos"]}
    usable = {}
    for q in res["photo_quality"]:
        if q["photo_id"] not in plan_photos:
            errs.append(f"photo_quality lists unknown photo {q['photo_id']}")
        usable[q["photo_id"]] = bool(q["usable"])
    for p in plan_photos - set(usable):
        errs.append(f"photo {p} has no quality entry")

    # What the AI says it saw, per photo
    seen = {}  # (photo, item, sign_code) -> count
    for d in res["detected"]:
        if d["photo_id"] not in plan_photos:
            errs.append(f"detected item cites unknown photo {d['photo_id']}")
        key = (d["photo_id"], d["item"], d.get("sign_code"))
        seen[key] = seen.get(key, 0) + (d.get("count") or 0)

    # Requirement verdicts
    reqs = {r["req_id"]: r for r in plan["requirements"]}
    counts = {}
    for v in res["requirements"]:
        counts[v["req_id"]] = counts.get(v["req_id"], 0) + 1
    for rid in reqs:
        if counts.get(rid, 0) == 0:
            errs.append(f"{rid} ({reqs[rid]['description']}): no verdict given")
        elif counts[rid] > 1:
            errs.append(f"{rid}: {counts[rid]} verdicts given (must be exactly one)")
    for rid in counts:
        if rid not in reqs:
            errs.append(f"verdict for {rid}, which is not in the plan")

    worst = []  # per-requirement outcome used to recompute the overall verdict
    for v in res["requirements"]:
        rid, verdict, conf = v["req_id"], v["verdict"], v.get("confidence")
        r = reqs.get(rid)
        if r is None:
            continue
        if verdict not in VERDICTS:
            errs.append(f"{rid}: unknown verdict '{verdict}'")
            worst.append("NEEDS_HUMAN")
            continue
        if not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
            errs.append(f"{rid}: confidence must be a number from 0 to 1")
            conf = 0
        ev = v.get("evidence_photo_ids") or []
        bad_ids = [p for p in ev if p not in plan_photos]
        if bad_ids:
            errs.append(f"{rid}: cites photos not taken: {', '.join(bad_ids)}")
        good_ev = [p for p in ev if usable.get(p)]
        if verdict in ("present_ok", "present_wrong", "missing") and not good_ev:
            errs.append(f"{rid}: verdict '{verdict}' has no usable photo behind it (cited: {', '.join(ev) or 'none'})")
            worst.append("NEEDS_HUMAN")
            continue

        if verdict == "present_ok":
            if r["item"] == "sign":
                n = sum(seen.get((p, "sign", r["sign_code"]), 0) for p in good_ev)
            elif r["item"] == "other":
                n = r["qty_min"]  # e.g. safety zone: nothing to count
            else:
                n = sum(c for (p, item, _), c in seen.items() if p in good_ev and item == r["item"])
            if n < r["qty_min"]:
                errs.append(f"{rid}: marked present_ok but the AI's own detections show {n} x "
                            f"{r['sign_code'] or r['item']} in {', '.join(good_ev)} (plan needs {r['qty_min']})")
                worst.append("NEEDS_HUMAN")
            elif conf < MIN_CONF:
                notes.append(f"{rid}: present_ok but confidence {conf} is below {MIN_CONF}; a person must check")
                worst.append("NEEDS_HUMAN")
            else:
                worst.append("PASS")
        elif verdict in ("present_wrong", "missing"):
            notes.append(f"{rid} {verdict.upper()}: {v.get('reason', '')}")
            worst.append("FAIL")
        else:
            notes.append(f"{rid} cannot be verified: {v.get('reason', '')}")
            worst.append("NEEDS_HUMAN")

    for h in res["hazards"]:
        if h.get("severity") not in SEVERITIES:
            errs.append(f"hazard has unknown severity '{h.get('severity')}'")
            worst.append("NEEDS_HUMAN")
        elif h["severity"] in ("stop_work", "urgent"):
            notes.append(f"HAZARD ({h['severity']}): {h.get('description', '')}")
            worst.append("FAIL")

    if len(res["summary"].split()) > 80:
        errs.append("summary is over 80 words")
    if UK_REG.search(res["summary"] + json.dumps(res["hazards"])):
        errs.append("output contains a vehicle registration; remove it")

    # Recompute the overall verdict: FAIL beats NEEDS_HUMAN beats PASS.
    if "FAIL" in worst:
        final = "FAIL"
    elif "NEEDS_HUMAN" in worst or errs or not worst:
        final = "NEEDS_HUMAN"
    else:
        final = "PASS"
    if res["overall"] != final:
        errs.append(f"AI said overall '{res['overall']}' but the rules give '{final}'")
    return errs, notes, final


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    res = json.loads(Path(sys.argv[1]).read_text())
    plan = json.loads(Path(sys.argv[2]).read_text())
    errs, notes, final = check(res, plan)
    print(f"{sys.argv[1]}: FINAL {final}  ({len(errs)} problem(s) in the AI output)")
    for e in errs:
        print("  ERROR ", e)
    for n in notes:
        print("  NOTE  ", n)
    sys.exit({"PASS": 0, "FAIL": 1, "NEEDS_HUMAN": 2}[final] if not errs else (1 if final == "FAIL" else 3))


if __name__ == "__main__":
    main()
