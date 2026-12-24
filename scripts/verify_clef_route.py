"""Verify one synthetic Clef stream from local LiNeP routing JSONL on stdin."""
import argparse
import json
import re
import sys


def verify(lines, request, execution, key_id):
    stream = dict(request_id=request, execution_id=execution, output_id=0)
    events = {}
    for line in lines:
        record = json.loads(line)
        if record.get("stream") != stream:
            continue
        event = record["event"]
        if event not in ("dispatch", "terminal"):
            continue
        if (event in events or record["schema"] != "linep-routing/1"
                or record["client"]["key_id"] != key_id
                or record["resolved_model_id"] != "clef:cloud"):
            return False
        events[event] = record
    if list(events) != ["dispatch", "terminal"]:
        return False
    start, end = events.values()
    runtime = start["runtime"]
    return (start["client"] == end["client"] and start["ts_us"] <= end["ts_us"]
            and start["requested_model"] == "task:clef-decision"
            and start["task"] == "clef-decision" and start["profile"] == 5
            and bool(re.fullmatch("[0-9a-f]{16}", start["task_policy_hash"]))
            and runtime["kind"] == "runtime" and runtime["name"] == "ollama"
            and runtime["trust"] == "node" and runtime["class"] == "cloud"
            and end["runtime"] == "ollama" and end["outcome"] == "completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("request_id", "execution_id", "key_id"):
        parser.add_argument(name, type=int)
    args = parser.parse_args()
    try:
        ok = verify(sys.stdin, args.request_id, args.execution_id, args.key_id)
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    print("route=verified model=clef:cloud runtime=ollama class=cloud" if ok
          else "route=unverified")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
