#!/usr/bin/env python3
"""Validate every desk file listed in desks.json against schema/. Needs: pip install jsonschema
Usage: validate-desks.py [DATA_DIR] [--desks PATH]
DATA_DIR (default: repo root) holds the desk files. desks.json and schemas always
come from this script's repo unless --desks names another index. A desk-data
checkout can carry a stale desks.json; that copy is not the index.
x_buzz.json, x_buzz_history.jsonl, buzz_outcomes.jsonl and buzz_outcomes_summary.json
are checked when present. JSONL files: each non-empty line is one record.
Outcome lines also get a privacy check."""
import json,os,sys,glob
from jsonschema import Draft202012Validator
ROOT=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..")
SCHEMA=os.path.abspath(os.path.join(ROOT,"schema"))
sys.path.insert(0, os.path.join(os.path.abspath(ROOT), "scripts"))
import buzz_outcomes as outcome_mod
# Same letters as the pre-filter writer. Not spelled here, so a public grep stays on the coin ticker.
RETIRED_RISK_KEY="".join(chr(n) for n in (115,117,114,105))

def risk_maps(doc):
    """risk_check and the retired key, on the log and on each history snapshot."""
    found=[]
    if not isinstance(doc, dict):
        return found
    def take(node, where):
        if not isinstance(node, dict):
            return
        for key, label in (("risk_check", "risk_check"), (RETIRED_RISK_KEY, "retired risk map")):
            bag=node.get(key)
            if isinstance(bag, dict):
                found.append((where + label, bag, key == "risk_check" and where == ""))
    take(doc, "")
    for item in doc.get("history") or []:
        take(item, "history ")
    return found

_argv=sys.argv[1:]
_desks=os.path.join(os.path.abspath(ROOT),"desks.json")
if "--desks" in _argv:
    _i=_argv.index("--desks")
    if _i+1>=len(_argv):
        sys.exit("usage: validate-desks.py [DATA_DIR] [--desks PATH]")
    _desks=_argv[_i+1]
    del _argv[_i:_i+2]
os.chdir(_argv[0] if _argv else ROOT)
S={k:Draft202012Validator(json.load(open(f"{SCHEMA}/{k}.schema.json"))) for k in("desks","paper-book","run-log","brief","pulse","solada-vetoes","solana-rugger-log","x-buzz","x-buzz-history","buzz-outcomes","buzz-outcomes-summary","whale-roster","scan-timing","slot-redispatch","v2-manifest","v2-pool-snap","v2-death")}
for v in S.values(): v.check_schema(v.schema)
jobs=[]
_desks_doc=json.load(open(_desks))
_desk_errs=list(S["desks"].iter_errors(_desks_doc))
for e in _desk_errs[:20]: print(f"INVALID desks.json (desks) at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
if not _desk_errs: print("ok desks.json (desks)")
for d in _desks_doc["desks"]:
    if d.get("log"): jobs.append((d["log"],"run-log"))
    for b in d.get("books",[]): jobs.append((b["paper"],"paper-book"))
    if d.get("briefs"): jobs+= [(f,"brief") for f in sorted(glob.glob(os.path.join(d["briefs"],"*.json"))) if not f.endswith("index.json") and not f.endswith("manifest.json")]
    pulse=d.get("pulse") or os.path.join(d["id"],"pulse.json")
    if os.path.exists(pulse): jobs.append((pulse,"pulse"))
    else: print(f"skip {pulse} (not written yet)")
    base=os.path.dirname(pulse) or d["id"]
    arch=os.path.join(base,"archive")
    if os.path.isdir(arch):
        jobs+= [(f,"pulse") for f in sorted(glob.glob(os.path.join(arch,"pulse-*.json")))]
for fix in ("scripts/fixtures/pulse-example.json", "scripts/fixtures/pulse-factors.json"):
    if os.path.exists(fix): jobs.append((fix,"pulse"))
for fix in ("solada-prefilter/vetoes.json", "solada-prefilter/tests/fixtures/vetoes.json"):
    if os.path.exists(fix): jobs.append((fix,"solada-vetoes"))
for fix in ("solana-desk/rugger_would_veto.json", "solana-desk/tests/fixtures/rugger_would_veto.json"):
    if os.path.exists(fix): jobs.append((fix,"solana-rugger-log"))
roster="solada-prefilter/whale_roster.json"
if os.path.exists(roster): jobs.append((roster,"whale-roster"))
else: print(f"skip {roster} (not written yet)")
for fix in ("scripts/fixtures/whale-roster.json",):
    if os.path.exists(fix): jobs.append((fix,"whale-roster"))
# Root of desk-data. Absent until a run writes it; the guard checks it when present.
buzz="x_buzz.json"
if os.path.exists(buzz): jobs.append((buzz,"x-buzz"))
else: print(f"skip {buzz} (not written yet)")
for fix in ("scripts/fixtures/x-buzz.json",):
    if os.path.exists(fix): jobs.append((fix,"x-buzz"))
# Append-only. One JSON object per non-empty line. Absent until a run writes it.
history=[]
hist="x_buzz_history.jsonl"
if os.path.exists(hist): history.append(hist)
else: print(f"skip {hist} (not written yet)")
for fix in ("scripts/fixtures/x-buzz-history.jsonl",):
    if os.path.exists(fix): history.append(fix)
# One line per spike. Rewritten each run. Absent until the outcomes script writes it.
outcome_files=[]
outp="buzz_outcomes.jsonl"
if os.path.exists(outp): outcome_files.append(outp)
else: print(f"skip {outp} (not written yet)")
for fix in ("scripts/fixtures/buzz-outcomes.jsonl",):
    if os.path.exists(fix): outcome_files.append(fix)
sum_name="buzz_outcomes_summary.json"
if os.path.exists(sum_name): jobs.append((sum_name,"buzz-outcomes-summary"))
else: print(f"skip {sum_name} (not written yet)")
for fix in ("scripts/fixtures/buzz-outcomes-summary.json",):
    if os.path.exists(fix): jobs.append((fix,"buzz-outcomes-summary"))
# One line per Solana desk scan: cron slot, actual start, delay. Logging only.
# Absent on main until a desk-data run writes solana-desk/scan_timing.jsonl.
timing=[]
for cand in ("solana-desk/scan_timing.jsonl", "scripts/fixtures/solana-desk/scan_timing.jsonl"):
    if os.path.exists(cand): timing.append(cand)
    else: print(f"skip {cand} (not written yet)")
# Same-slot re-dispatch record. Absent until a follow-up writes it.
slot_files=[]
for cand in ("solana-desk/slot_redispatch.json", "scripts/fixtures/solana-desk/slot_redispatch.json"):
    if os.path.exists(cand): slot_files.append(cand)
    else: print(f"skip {cand} (not written yet)")
# v2 prerequisite logs. One JSON object per line. Absent until a scan writes them.
V2_LOGS = (
    ("manifest", "v2-manifest"),
    ("pool-snaps", "v2-pool-snap"),
    ("death", "v2-death"),
)
v2_files = []
for stem, kind in V2_LOGS:
    found = sorted(glob.glob(f"solana-desk/v2/{stem}-*.jsonl"))
    fix = f"scripts/fixtures/solana-desk/v2-{stem}.jsonl"
    if os.path.exists(fix): found.append(fix)
    elif not found: print(f"skip {fix} (not written yet)")
    v2_files.append((kind, found))
bad=1 if _desk_errs else 0
risk_schema=S["run-log"].schema["properties"]["risk_check"]
risk_check=Draft202012Validator(risk_schema)
for f,k in jobs:
    if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
    data=json.load(open(f))
    errs=list(S[k].iter_errors(data))
    extra=[]
    # Top-level risk_check is part of the run-log schema. History copies and the retired
    # key use that same shape, so a desk-data file still on the old name does not fail.
    if k=="run-log":
        for label, bag, already in risk_maps(data):
            if already:
                continue
            for e in risk_check.iter_errors(bag):
                extra.append(f"{label} at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    if k=="buzz-outcomes-summary":
        for msg in outcome_mod.privacy_problems(data)[:20]:
            extra.append("privacy "+msg)
    for e in errs[:20]: print(f"INVALID {f} ({k}) at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    for msg in extra[:20]: print(f"INVALID {f} ({k}) {msg}")
    bad+=bool(errs or extra)
    if not errs and not extra: print(f"ok {f} ({k})")

def history_errors(path):
    """Validate each non-empty line. Blank lines are not records."""
    found=[]
    with open(path,encoding="utf-8") as fh:
        for n,line in enumerate(fh,1):
            if not line.strip(): continue
            try: row=json.loads(line)
            except json.JSONDecodeError as e:
                found.append(f"line {n}: {e.msg}"); continue
            for e in S["x-buzz-history"].iter_errors(row):
                found.append(f"line {n} at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    return found

def timing_errors(path):
    """One scan-timing record per non-empty line."""
    found=[]
    with open(path,encoding="utf-8") as fh:
        for n,line in enumerate(fh,1):
            if not line.strip(): continue
            try: row=json.loads(line)
            except json.JSONDecodeError as e:
                found.append(f"line {n}: {e.msg}"); continue
            for e in S["scan-timing"].iter_errors(row):
                found.append(f"line {n} at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    return found

def v2_line_errors(path, kind):
    """One v2 manifest, snapshot, or death record per non-empty line."""
    found=[]
    with open(path,encoding="utf-8") as fh:
        for n,line in enumerate(fh,1):
            if not line.strip(): continue
            try: row=json.loads(line)
            except json.JSONDecodeError as e:
                found.append(f"line {n}: {e.msg}"); continue
            for e in S[kind].iter_errors(row):
                found.append(f"line {n} at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    return found

def outcome_errors(path):
    """Schema plus privacy. A match reports the field, not the value."""
    found=[]
    with open(path,encoding="utf-8") as fh:
        for n,line in enumerate(fh,1):
            if not line.strip(): continue
            try: row=json.loads(line)
            except json.JSONDecodeError as e:
                found.append(f"line {n}: {e.msg}"); continue
            for e in S["buzz-outcomes"].iter_errors(row):
                found.append(f"line {n} at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
            for msg in outcome_mod.privacy_problems(row):
                found.append(f"line {n} privacy {msg}")
    return found

for f in history:
    if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
    errs=history_errors(f)
    for msg in errs[:20]: print(f"INVALID {f} (x-buzz-history) {msg}")
    bad+=bool(errs)
    if not errs: print(f"ok {f} (x-buzz-history)")
for f in timing:
    if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
    errs=timing_errors(f)
    for msg in errs[:20]: print(f"INVALID {f} (scan-timing) {msg}")
    bad+=bool(errs)
    if not errs: print(f"ok {f} (scan-timing)")
for f in slot_files:
    if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
    try: doc=json.load(open(f))
    except json.JSONDecodeError as e:
        print(f"INVALID {f} (slot-redispatch) {e.msg}"); bad+=1; continue
    errs=list(S["slot-redispatch"].iter_errors(doc))
    for e in errs[:20]: print(f"INVALID {f} (slot-redispatch) at /{'/'.join(map(str,e.path))}: {e.message[:200]}")
    bad+=bool(errs)
    if not errs: print(f"ok {f} (slot-redispatch)")
for kind, paths in v2_files:
    for f in paths:
        if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
        errs=v2_line_errors(f, kind)
        for msg in errs[:20]: print(f"INVALID {f} ({kind}) {msg}")
        bad+=bool(errs)
        if not errs: print(f"ok {f} ({kind})")
for f in outcome_files:
    if not os.path.exists(f): print(f"MISSING {f}"); bad+=1; continue
    errs=outcome_errors(f)
    for msg in errs[:20]: print(f"INVALID {f} (buzz-outcomes) {msg}")
    bad+=bool(errs)
    if not errs: print(f"ok {f} (buzz-outcomes)")
sys.exit(1 if bad else 0)
