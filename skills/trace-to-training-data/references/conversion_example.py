"""Pure conversion examples for plain text chat traces.

The caller supplies protected task IDs, existing row fingerprints and a
redaction-and-verification function that returns the approved row or None.
Keep the returned provenance sidecar within the authorized data boundary.
"""

import hashlib
import json


def fingerprint(row):
    encoded = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def _has_evidence(value):
    return isinstance(value, dict) and all(
        _nonempty_string(value.get(key)) for key in ("id", "evidence")
    )


def _source(trace, held_out):
    fields = ("task_id", "trace_id", "run_id", "source_split")
    if not all(_nonempty_string(trace.get(field)) for field in fields):
        return None
    if trace["task_id"] in held_out or trace.get("verdict") not in ("pass", "fail"):
        return None
    decision = {
        kind: trace[kind] for kind in ("grader", "review") if _has_evidence(trace.get(kind))
    }
    if not decision:
        return None
    return {**{key: trace[key] for key in fields}, "verdict": trace["verdict"], **decision}


def _plain_messages(trace):
    messages = trace.get("messages")
    if not isinstance(messages, list) or len(messages) < 2:
        return None
    if any(
        not isinstance(message, dict)
        or message.keys() != {"role", "content"}
        or message["role"] not in ("system", "user", "assistant")
        or not _nonempty_string(message["content"])
        for message in messages
    ):
        return None
    if messages[-1]["role"] != "assistant" or not any(m["role"] == "user" for m in messages[:-1]):
        return None
    return messages


def _finish(row, provenance, redact_and_verify, seen):
    approved = redact_and_verify(row)
    if approved is None:
        return None
    if "chosen" in approved and approved["chosen"] == approved["rejected"]:
        return None
    digest = fingerprint(approved)
    if digest in seen:
        return None
    seen.add(digest)
    return approved, {"row_sha256": digest, "conversion_version": 1, **provenance}


def sft_example(trace, held_out, seen, redact_and_verify):
    """Return one accepted or reviewed-corrected example, or None."""
    source = _source(trace, held_out)
    messages = _plain_messages(trace)
    if source is None or messages is None:
        return None
    messages = [dict(message) for message in messages]
    if source["verdict"] == "fail":
        correction = trace.get("correction")
        if (
            not isinstance(correction, dict)
            or correction.get("verdict") != "pass"
            or not _has_evidence(correction.get("review"))
            or not _nonempty_string(correction.get("content"))
        ):
            return None
        messages[-1]["content"] = correction["content"]
        source["correction_review"] = correction["review"]
    return _finish({"messages": messages}, {"source": source}, redact_and_verify, seen)


def dpo_example(preferred, other, held_out, seen, redact_and_verify):
    """Require a pass over a distinct fail on the same task and prompt."""
    chosen_source = _source(preferred, held_out)
    rejected_source = _source(other, held_out)
    chosen_messages = _plain_messages(preferred)
    rejected_messages = _plain_messages(other)
    if (
        chosen_source is None
        or rejected_source is None
        or chosen_messages is None
        or rejected_messages is None
        or chosen_source["verdict"] != "pass"
        or rejected_source["verdict"] != "fail"
        or chosen_source["task_id"] != rejected_source["task_id"]
        or (chosen_source["run_id"], chosen_source["trace_id"])
        == (rejected_source["run_id"], rejected_source["trace_id"])
        or chosen_messages[:-1] != rejected_messages[:-1]
        or chosen_messages[-1] == rejected_messages[-1]
    ):
        return None
    row = {
        "prompt": [dict(message) for message in chosen_messages[:-1]],
        "chosen": [dict(chosen_messages[-1])],
        "rejected": [dict(rejected_messages[-1])],
    }
    provenance = {"chosen_source": chosen_source, "rejected_source": rejected_source}
    return _finish(row, provenance, redact_and_verify, seen)
