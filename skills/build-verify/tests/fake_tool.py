#!/usr/bin/env python3
"""A fake resolver CLI for build-verify's tests: `fake_tool.py TOOL ARGS...` logs the call (tool,
args, cwd and the Go / npm environment it got) to $BV_FAKE_LOG and answers from the first matching
rule in $BV_FAKE_RULES (a JSON list):

  {"tool": "go", "has": ["list", "-deps"], "not": ["-test"], "req_has": "x", "req_not": "x",
   "cwd": "hack/tools",                             # the working directory ends with it
   "stdout": "...", "stderr": "...", "rc": 0,
   "write": {"package-lock.json": "..."},           # files written into the working directory
   "write_arg": {"--report": "...", "-DoutputFile": "..."}}  # into the path an argument names

An unmatched call fails with rc 97, so a command the tests did not expect never passes silently.
"""
import json
import os
import sys

tool, args = sys.argv[1], sys.argv[2:]
with open(os.environ["BV_FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"tool": tool, "args": args, "cwd": os.getcwd(),
                        "env": {k: os.environ.get(k) for k in ("GOFLAGS", "GOWORK")}}) + "\n")


def arg_value(flag):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


req = arg_value("-r")
req_text = open(req, encoding="utf-8").read() if req and os.path.exists(req) else ""
with open(os.environ["BV_FAKE_RULES"], encoding="utf-8") as f:
    rules = json.load(f)
for r in rules:
    if r["tool"] != tool or not all(x in args for x in r.get("has", [])) or any(x in args for x in r.get("not", [])):
        continue
    if r.get("req_has") and r["req_has"] not in req_text or r.get("req_not") and r["req_not"] in req_text:
        continue
    if r.get("cwd") and not os.getcwd().endswith(r["cwd"]):
        continue
    for name, text in r.get("write", {}).items():
        with open(name, "w", encoding="utf-8") as f:
            f.write(text)
    for flag, text in r.get("write_arg", {}).items():
        with open(arg_value(flag), "w", encoding="utf-8") as f:
            f.write(text)
    sys.stdout.write(r.get("stdout", ""))
    sys.stderr.write(r.get("stderr", ""))
    sys.exit(r.get("rc", 0))
sys.stderr.write(f"fake {tool}: no rule for {args}\n")
sys.exit(97)
