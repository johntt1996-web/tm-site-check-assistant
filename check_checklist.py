#!/usr/bin/env python3
"""Check an AI voice-checklist record before it is saved to the database.

Usage:
  python3 check_checklist.py RECORD.json [--plan PLAN.json] [--dark]

Exit code 0 = record OK to save (after the TMO confirms), 1 = errors found.
Python standard library only.
"""
import argparse, json, re, sys
from pathlib import Path

HERE = Path(__file__).parent
SCHEMA = json.loads((HERE / "checklist.schema.json").read_text())
SIGN_CODES = {s["code"] for s in json.loads((HERE / "sign_codes.json").read_text())}

MANDATORY = {
    "setup_check": ["signs", "cones_taper", "traffic_control", "pedestrian_route", "safety_zone", "sign_ballast"],
    "dynamic_risk_assessment": ["weather", "visibility", "traffic_speed_volume", "pedestrians_cyclists",
                                "overhead_underground_hazards", "ppe", "escape_route"],
    "removal_check": ["all_kit_removed", "carriageway_clear", "signals_removed", "area_left_safe"],
    "periodic_inspection": ["signs", "cones_taper", "traffic_control", "pedestrian_route", "damage_or_displacement"],
}

# Words that must appear in the transcript for a stated traffic-control check
CHECK_WORDS = {
    "heads_aligned": ["lined up", "aligned", "heads facing"],
    "timings_set": ["timing"],
    "all_red_set": ["all red", "all-red", "intergreen"],
    "detectors_working": ["detector"],
    "battery_ok": ["batter"],
    "manual_override_tested": ["manual"],
}
WORKING_WORDS = ["operational", "working", "cycling", "tested", "all good"]

# Phrases in the transcript that must raise a stop_work flag
STOP_WORK_PATTERNS = [
    r"green (on )?both (ends|sides|heads)", r"both (ends|sides|heads) (on |went |showing )?green",
    r"conflicting green", r"stuck on green", r"near(ly)? (miss|hit|clipped|struck)", r"nearly (hit|clipped|struck)",
    r"\b(got|was|been) (hit|struck)\b", r"\binjur", r"came into the (works|coned|safety zone)",
    r"drove (into|through) the (works|cones|coned)",
]
URGENT_PATTERNS = [
    r"lights? (are |is )?(out|off|dead|stuck on red|flashing|not working|failed)", r"blown over", r"knocked (down|over)",
    r"stolen", r"(is|are|was|were|s) missing", r"abuse", r"aggressive", r"threaten", r"into the road",
    r"(route|footway|path|pavement) (is |was )?blocked",
]

NUM_WORDS = {"zero": 0, "a": 1, "an": 1, "one": 1, "two": 2, "both": 2, "three": 3,
             "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
             "twelve": 12, "dozen": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
             "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())).strip()


def numbers_in(text):
    """Return the numbers stated in a phrase, in order ('twenty eight' -> 28)."""
    out, toks, i = [], norm(text).split(), 0
    while i < len(toks):
        t = toks[i]
        if t.isdigit():
            out.append(int(t))
        elif t in TENS:
            v = TENS[t]
            if i + 1 < len(toks) and toks[i + 1] in NUM_WORDS and NUM_WORDS[toks[i + 1]] < 10 and toks[i + 1] not in ("a", "an", "both"):
                v += NUM_WORDS[toks[i + 1]]
                i += 1
            out.append(v)
        elif t in NUM_WORDS:
            out.append(NUM_WORDS[t])
        i += 1
    return out


# ---------- small JSON Schema subset validator ----------
def resolve(node):
    while "$ref" in node:
        node = SCHEMA["$defs"][node["$ref"].split("/")[-1]]
    return node


def validate(value, node, path, errs):
    node = resolve(node)
    if "const" in node and value != node["const"]:
        errs.append(f"{path}: must be {node['const']!r}")
    if "enum" in node and value not in node["enum"]:
        errs.append(f"{path}: {value!r} not one of {node['enum']}")
        return
    t = node.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = any((tt == "string" and isinstance(value, str)) or (tt == "integer" and isinstance(value, int) and not isinstance(value, bool))
                 or (tt == "boolean" and isinstance(value, bool)) or (tt == "null" and value is None)
                 or (tt == "array" and isinstance(value, list)) or (tt == "object" and isinstance(value, dict)) for tt in types)
        if not ok:
            errs.append(f"{path}: wrong type ({type(value).__name__}, expected {t})")
            return
    if isinstance(value, str):
        if len(value) < node.get("minLength", 0):
            errs.append(f"{path}: too short")
        if "maxLength" in node and len(value) > node["maxLength"]:
            errs.append(f"{path}: longer than {node['maxLength']} characters")
    if isinstance(value, int) and not isinstance(value, bool) and "minimum" in node and value < node["minimum"]:
        errs.append(f"{path}: below {node['minimum']}")
    if isinstance(value, dict):
        for k in node.get("required", []):
            if k not in value:
                errs.append(f"{path}: missing field '{k}'")
        props = node.get("properties", {})
        for k, v in value.items():
            if k in props:
                validate(v, props[k], f"{path}.{k}", errs)
            elif node.get("additionalProperties") is False:
                errs.append(f"{path}: unexpected field '{k}'")
    if isinstance(value, list) and "items" in node:
        for i, v in enumerate(value):
            validate(v, node["items"], f"{path}[{i}]", errs)


# ---------- rule checks ----------
def check(rec, plan=None, dark=False):
    errs, warns = [], []
    validate(rec, SCHEMA, "record", errs)
    if errs:
        return errs, warns  # don't run rule checks on a malformed record

    transcript = norm(rec["transcript"])
    pending_questions = " ".join(norm(q["field"] + " " + q["question"]) for q in rec["needs_confirmation"])

    def verbatim(src, where):
        if src and norm(src) not in transcript:
            errs.append(f"{where}: source_text is not in the transcript (invented or paraphrased): \"{src}\"")
            return False
        return True

    # R1-R3: equipment
    for i, e in enumerate(rec["equipment"]):
        where = f"equipment[{i}] {e['item']} {e['sign_code'] or ''}".strip()
        if not verbatim(e["source_text"], where):
            continue
        nums = numbers_in(e["source_text"])
        if e["quantity"] is not None:
            if not nums:
                errs.append(f"{where}: quantity {e['quantity']} but no number was said (\"{e['source_text']}\")")
            elif e["quantity"] != nums[-1]:
                errs.append(f"{where}: quantity {e['quantity']} but the TMO's last stated number is {nums[-1]} (\"{e['source_text']}\")")
        if e["item"] == "sign":
            if e["sign_code"] is not None and e["sign_code"] not in SIGN_CODES:
                errs.append(f"{where}: sign code '{e['sign_code']}' is not in the sign library")
            if e["sign_code"] is None and "sign" not in pending_questions:
                errs.append(f"{where}: unknown sign but no confirmation question asked")
            if e["quantity"] is None and "sign" not in pending_questions and "quantit" not in pending_questions:
                errs.append(f"{where}: sign count missing but no confirmation question asked")
        if e["item"] in ("cone", "lamp") and e["quantity"] is None and e["item"] not in pending_questions:
            errs.append(f"{where}: {e['item']} count missing but no confirmation question asked")

    codes = {e["sign_code"] for e in rec["equipment"] if e["item"] == "sign"}
    if codes & {"516", "517L", "517R"} and "518" not in codes and "single file" not in pending_questions:
        errs.append("road narrows sign recorded without a 518 single file plate, and no question asked about the plate")

    # R4: traffic control
    tc = rec["traffic_control"]
    if tc["source_text"]:
        verbatim(tc["source_text"], "traffic_control")
    if tc["operational"] is True and not any(w in transcript for w in WORKING_WORDS):
        errs.append("traffic_control: marked operational but the TMO never said the control is working")
    for c in tc["checks_stated"]:
        if not any(w in transcript for w in CHECK_WORDS[c]):
            errs.append(f"traffic_control: check '{c}' listed as stated, but the TMO never mentioned it")
    if tc["method"] in ("portable_signals_2way", "portable_signals_3way", "portable_signals_4way"):
        if tc["operational"] is None and not any(k in pending_questions for k in ("light", "signal", "working")):
            errs.append("traffic_control: signals not confirmed working and no question asked")

    # R5: risk entries, checks and flags must be verbatim too
    for i, r in enumerate(rec["risk_assessment"]):
        verbatim(r["source_text"], f"risk_assessment[{i}] {r['topic']}")
    for i, c in enumerate(rec["checks_covered"]):
        verbatim(c["source_text"], f"checks_covered[{i}] {c['check']}")
    for i, f in enumerate(rec["safety_flags"]):
        verbatim(f["source_text"], f"safety_flags[{i}]")

    # R6: every mandatory check is either covered or listed as missing, not both
    mandatory = list(MANDATORY[rec["record_type"]])
    if dark and rec["record_type"] == "setup_check":
        mandatory.append("lighting")
    covered = {c["check"] for c in rec["checks_covered"]}
    missing = set(rec["missing_checks"])
    for m in mandatory:
        if m not in covered and m not in missing:
            errs.append(f"mandatory check '{m}' is neither covered nor listed in missing_checks")
        if m in covered and m in missing:
            errs.append(f"mandatory check '{m}' is listed as both covered and missing")

    # R7: safety flags the AI must not miss
    levels = {f["level"] for f in rec["safety_flags"]}
    heard_alert = False
    for pat in STOP_WORK_PATTERNS:
        m = re.search(pat, transcript)
        if m:
            heard_alert = True
            if "stop_work" not in levels:
                errs.append(f"SAFETY: transcript says \"{m.group(0)}\" but there is no stop_work flag")
            break
    for pat in URGENT_PATTERNS:
        m = re.search(pat, transcript)
        if m:
            heard_alert = True
            if not levels & {"stop_work", "urgent"}:
                errs.append(f"SAFETY: transcript says \"{m.group(0)}\" but there is no urgent flag")
            break

    # R8: status must follow from the record
    if levels & {"stop_work", "urgent"} or heard_alert:
        expected = "safety_alert"
    elif rec["needs_confirmation"] or rec["missing_checks"]:
        expected = "needs_confirmation"
    else:
        expected = "complete"
    if rec["status"] != expected:
        errs.append(f"status is '{rec['status']}' but should be '{expected}'")

    # R9: readback is for speaking aloud
    rb = rec["readback"]
    if len(rb.split()) > 60:
        errs.append(f"readback is {len(rb.split())} words (max 60)")
    if re.search(r"[{}\[\]\"]|json|\b(5\d\d|6\d\d|7\d\d\d)\b", rb, re.I):
        errs.append("readback contains JSON or sign codes; it must be plain spoken English")
    if "stop_work" in levels and "supervisor" not in rb.lower():
        errs.append("readback must tell the TMO the supervisor has been alerted")

    # Plan comparison: warnings for the supervisor, not errors in the record
    if plan and rec["record_type"] == "setup_check":
        said = {}
        for e in rec["equipment"]:
            if e["quantity"] is not None and e["status"] in ("installed", "checked"):
                k = (e["item"], e["sign_code"])
                said[k] = said.get(k, 0) + e["quantity"]
        want = {}
        for r in plan["requirements"]:
            if r["item"] in ("sign", "cone", "barrier", "lamp"):
                k = (r["item"], r["sign_code"])
                want[k] = want.get(k, 0) + r["qty_min"]
        for k, n in sorted(want.items(), key=str):
            got = said.get(k)
            label = f"{k[0]} {k[1] or ''}".strip()
            if got is None:
                warns.append(f"plan expects {n} x {label}; the TMO gave no count")
            elif got < n:
                warns.append(f"plan expects {n} x {label}; the TMO said {got}")
    return errs, warns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("record")
    ap.add_argument("--plan")
    ap.add_argument("--dark", action="store_true", help="setup recorded between sunset and sunrise")
    a = ap.parse_args()
    rec = json.loads(Path(a.record).read_text())
    plan = json.loads(Path(a.plan).read_text()) if a.plan else None
    errs, warns = check(rec, plan, a.dark)
    print(f"{a.record}: {'PASS' if not errs else 'FAIL'}  ({len(errs)} error(s), {len(warns)} plan warning(s))")
    for e in errs:
        print("  ERROR ", e)
    for w in warns:
        print("  PLAN  ", w)
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
