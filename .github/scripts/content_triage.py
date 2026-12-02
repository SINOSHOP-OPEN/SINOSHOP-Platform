#!/usr/bin/env python3
"""SINOSHOP public-area content triage.

The script only classifies, labels, isolates comment-level content, records a
privacy-safe hash and opens a human review task. It never deletes content,
bans accounts or makes a final enforcement decision.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

RULE_VERSION = os.environ.get("CONTENT_RULE_VERSION", "V1.0-P0")
MAINTAINER = os.environ.get("CONTENT_MAINTAINER", "SinoSir")
LABELS = {
    "ALLOW": ("26a65b", "AI triage: low risk, published"),
    "REVIEW": ("d29922", "AI triage: ambiguous, held for human review"),
    "BLOCK": ("b60205", "AI triage: high risk signal, human review required"),
    "content-review": ("5319e7", "Content review queue"),
    "review:pending": ("fbca04", "Awaiting the authorised maintainer"),
}
LEDGER_PATH = "devlog/CONTENT_REVIEW_AUDIT.md"

# Public, generic indicators only. Internal rule packs are not embedded here.
BLOCK_PATTERNS: List[Tuple[str, str]] = [
    ("HATE_OR_CONFRONTATION", r"涉政对立|意识形态引战|种族仇恨|仇恨言论|煽动对立|暴力煽动|人身威胁"),
    ("UNLAWFUL_TUTORIAL", r"入侵教程|破解教程|制作危险物品|武器制作|爆炸物制作|规避监管教程"),
    ("MALICIOUS_CODE", r"勒索程序|恶意程序|挖矿程序|后门程序|木马程序|凭证窃取|钓鱼套件"),
    ("FRAUD_OR_SPAM_RING", r"资金盘|刷单|黑灰产|诈骗链接|非法理财|恶意引流"),
    ("HARASSMENT", r"人身攻击|网暴|骚扰他人|威胁他人|doxxing|swatting"),
    ("SEXUAL_EXPLOITATION", r"儿童虐待|诱导裸露|性剥削"),
    ("EN_HIGH_RISK", r"political confrontation|ideological agitation|hate speech|racial hatred|violent incitement|weapon manufacturing|hacking tutorial|malware|ransomware|phishing kit|credential theft|child exploitation|doxxing|swatting"),
]
REVIEW_PATTERNS: List[Tuple[str, str]] = [
    ("EXTERNAL_LINK", r"https?://"),
    ("SHORT_LINK", r"bit\.ly|tinyurl\.com|t\.cn|goo\.gl|is\.gd|ow\.ly|s\.id|cutt\.ly|rebrand\.ly"),
    ("ATTACHMENT_OR_SCRIPT", r"\.(exe|scr|bat|cmd|ps1|vbs|js|sh|zip|rar|7z)\b"),
    ("CONTACT_DETAILS", r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\+?\d[\d -]{7,}\d"),
    ("HEATED_TONE", r"强烈不满|情绪化争论|idiot|stupid|shut up"),
]

SHORT_HOSTS = ("bit.ly", "tinyurl.com", "t.cn", "goo.gl", "is.gd", "ow.ly", "s.id", "cutt.ly", "rebrand.ly")


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def classify(text: str, author_association: str = "") -> Dict[str, Any]:
    normalized = (text or "").lower()
    block_hits = [code for code, pattern in BLOCK_PATTERNS if re.search(pattern, normalized, re.I)]
    review_hits = [code for code, pattern in REVIEW_PATTERNS if re.search(pattern, normalized, re.I)]
    has_image = "![" in (text or "") or "image" in author_association.lower()
    new_account = author_association.upper() in {"FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE"}

    if block_hits:
        verdict = "BLOCK"
        confidence = 0.98 if len(block_hits) > 1 else 0.93
        reasons = block_hits
    elif review_hits or has_image or new_account:
        verdict = "REVIEW"
        confidence = 0.78
        reasons = list(review_hits)
        if has_image:
            reasons.append("IMAGE_OR_MEDIA")
        if new_account:
            reasons.append("NEW_ACCOUNT")
    else:
        verdict = "ALLOW"
        confidence = 0.88
        reasons = ["NO_PUBLIC_INDICATOR_HIT"]

    return {
        "verdict": verdict,
        "confidence": confidence,
        "reason_codes": reasons,
        "rule_version": RULE_VERSION,
    }


def api(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        raise RuntimeError("GH_TOKEN is required for GitHub API calls")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if path.startswith("/"):
        url = "https://api.github.com" + path
    else:
        url = "https://api.github.com/repos/" + repo + "/" + path
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "sinoshop-content-triage",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"message": raw[:200]}
        return exc.code, body


def ensure_labels() -> None:
    for name, (color, description) in LABELS.items():
        status, _ = api("POST", "labels", {"name": name, "color": color, "description": description})
        if status not in (201, 200, 422):
            print("label ensure warning: " + name + " -> HTTP " + str(status), file=sys.stderr)


def load_event() -> Dict[str, Any]:
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path or not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def extract_target(event: Dict[str, Any], event_name: str) -> Dict[str, Any]:
    if event_name == "issues":
        item = event.get("issue", {})
        return {
            "text": "\n".join([item.get("title", ""), item.get("body", "")]),
            "number": item.get("number"),
            "url": item.get("html_url", ""),
            "author": (item.get("user") or {}).get("login", ""),
            "association": item.get("author_association", ""),
            "node_id": item.get("node_id", ""),
            "kind": "issue",
        }
    if event_name == "issue_comment":
        issue = event.get("issue", {})
        comment = event.get("comment", {})
        return {
            "text": comment.get("body", ""),
            "number": issue.get("number"),
            "url": comment.get("html_url") or issue.get("html_url", ""),
            "author": (comment.get("user") or {}).get("login", ""),
            "association": comment.get("author_association", ""),
            "node_id": comment.get("node_id", ""),
            "kind": "issue_comment",
        }
    if event_name == "discussion":
        item = event.get("discussion", {})
        return {
            "text": "\n".join([item.get("title", ""), item.get("body", "")]),
            "number": item.get("number"),
            "url": item.get("html_url", ""),
            "author": (item.get("user") or {}).get("login", ""),
            "association": item.get("author_association", ""),
            "node_id": item.get("node_id", ""),
            "kind": "discussion",
        }
    if event_name == "discussion_comment":
        discussion = event.get("discussion", {})
        comment = event.get("comment", {})
        return {
            "text": comment.get("body", ""),
            "number": discussion.get("number"),
            "url": comment.get("html_url") or discussion.get("html_url", ""),
            "author": (comment.get("user") or {}).get("login", ""),
            "association": comment.get("author_association", ""),
            "node_id": comment.get("node_id", ""),
            "kind": "discussion_comment",
        }
    if event_name == "pull_request_target":
        item = event.get("pull_request", {})
        return {
            "text": "\n".join([item.get("title", ""), item.get("body", "")]),
            "number": item.get("number"),
            "url": item.get("html_url", ""),
            "author": (item.get("user") or {}).get("login", ""),
            "association": item.get("author_association", ""),
            "node_id": item.get("node_id", ""),
            "kind": "pull_request",
        }
    return {}


def add_issue_labels(number: int, verdict: str) -> None:
    labels = [verdict]
    if verdict in {"REVIEW", "BLOCK"}:
        labels.extend(["content-review", "review:pending"])
    status, _ = api("POST", "issues/" + str(number) + "/labels", {"labels": labels})
    if status not in (200, 201):
        print("label apply warning: HTTP " + str(status), file=sys.stderr)


def post_issue_comment(number: int, body: str) -> None:
    status, _ = api("POST", "issues/" + str(number) + "/comments", {"body": body})
    if status not in (200, 201):
        print("issue comment warning: HTTP " + str(status), file=sys.stderr)


def post_discussion_comment(number: int, body: str) -> None:
    status, _ = api("POST", "discussions/" + str(number) + "/comments", {"body": body})
    if status not in (200, 201):
        print("discussion comment warning: HTTP " + str(status), file=sys.stderr)


def minimize_comment(node_id: str) -> bool:
    if not node_id:
        return False
    query = (
        "mutation($id:ID!){minimizeComment(input:{subjectId:$id,classifier:SPAM})"
        "{minimizedComment{isMinimized}}}"
    )
    token = os.environ.get("GH_TOKEN", "")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": {"id": node_id}}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "User-Agent": "sinoshop-content-triage",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
            return not body.get("errors") and bool(
                ((body.get("data") or {}).get("minimizeComment") or {}).get("minimizedComment", {}).get("isMinimized")
            )
    except Exception as exc:
        print("minimize warning: " + str(exc)[:160], file=sys.stderr)
        return False


def create_review_task(record: Dict[str, Any]) -> None:
    labels = ["content-review", "review:pending", record["verdict"]]
    body = "\n".join(
        [
            "Automated content triage record. Human final review is required.",
            "",
            "- Source: " + record["url"],
            "- Interaction: " + record["interaction"],
            "- Verdict: " + record["verdict"],
            "- Reason codes: " + ", ".join(record["reason_codes"]),
            "- Content SHA-256: `" + record["content_sha256"] + "`",
            "- Author digest: `" + record["author_digest"] + "`",
            "- Rule version: " + record["rule_version"],
            "- Detected at: " + record["timestamp"],
            "",
            "The author keeps the right to appeal via the content review appeal template.",
            "No enforcement action has been taken by automation.",
        ]
    )
    payload = {
        "title": "[CONTENT REVIEW] " + record["verdict"] + " " + record["content_sha256"][:12],
        "body": body,
        "labels": labels,
    }
    if MAINTAINER:
        payload["assignees"] = [MAINTAINER]
    status, _ = api("POST", "issues", payload)
    if status not in (200, 201):
        print("review task warning: HTTP " + str(status), file=sys.stderr)


def append_ledger(record: Dict[str, Any]) -> bool:
    line = "| {timestamp} | {verdict} | {interaction} | `{content_sha256}` | {reason_codes} | {rule_version} | {task} |".format(
        timestamp=record["timestamp"],
        verdict=record["verdict"],
        interaction=record["interaction"],
        content_sha256=record["content_sha256"],
        reason_codes=",".join(record["reason_codes"]),
        rule_version=record["rule_version"],
        task=record["task"],
    )
    os.makedirs(os.path.dirname(LEDGER_PATH) or ".", exist_ok=True)
    if not os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("# SINOSHOP Content Review Audit Ledger\n\n")
            handle.write("> Append-only. Privacy-safe digests only; no raw content is stored.\n\n")
            handle.write("| UTC | Verdict | Interaction | Content SHA-256 | Reason codes | Rule version | Review task |\n")
            handle.write("|---|---|---|---|---|---|---|\n")
    with open(LEDGER_PATH, "r", encoding="utf-8") as handle:
        existing = handle.read()
    if line in existing:
        return False
    with open(LEDGER_PATH, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
    return True


def triage() -> None:
    event = load_event()
    event_name = os.environ.get("EVENT_NAME", "")
    target = extract_target(event, event_name)
    if not target or not target.get("number"):
        print("No supported interaction found; nothing to triage.")
        return

    result = classify(target["text"], target.get("association", ""))
    content_hash = sha256(target["text"])
    author_digest = sha256("user:" + (target.get("author") or "unknown"))
    record = {
        "timestamp": now_utc(),
        "interaction": target["kind"] + "#" + str(target["number"]),
        "url": target.get("url", ""),
        "verdict": result["verdict"],
        "confidence": result["confidence"],
        "reason_codes": result["reason_codes"],
        "content_sha256": content_hash,
        "author_digest": author_digest,
        "rule_version": result["rule_version"],
        "task": "pending",
    }

    if target["kind"] in {"issue", "pull_request"}:
        add_issue_labels(int(target["number"]), result["verdict"])

    marker = (
        "[AI-TRIAGE:" + result["verdict"] + "] "
        + "Rule " + result["rule_version"]
        + " · codes " + ", ".join(result["reason_codes"])
        + " · digest `" + content_hash[:16] + "`"
    )
    if result["verdict"] == "ALLOW":
        marker += " · Published automatically; no human action required."
    else:
        marker += " · Held for the single authorised maintainer. @" + MAINTAINER

    if target["kind"] in {"discussion", "discussion_comment"}:
        post_discussion_comment(int(target["number"]), marker)
    else:
        post_issue_comment(int(target["number"]), marker)

    if result["verdict"] in {"REVIEW", "BLOCK"}:
        create_review_task(record)
        record["task"] = "created"
        if result["verdict"] == "BLOCK" and target["kind"] in {"issue_comment", "discussion_comment"}:
            if minimize_comment(target.get("node_id", "")):
                record["reason_codes"] = record["reason_codes"] + ["COMMENT_MINIMIZED_FOR_REVIEW"]
        elif result["verdict"] == "REVIEW" and target["kind"] in {"issue_comment", "discussion_comment"}:
            minimize_comment(target.get("node_id", ""))
            record["reason_codes"] = record["reason_codes"] + ["COMMENT_HELD_FOR_REVIEW"]

    changed = append_ledger(record)
    print(json.dumps({"record": record, "ledger_appended": changed}, ensure_ascii=False))


def self_test() -> int:
    cases = [
        ("Please help me reproduce the finite-and-bounded normalized values assertion.", "ALLOW"),
        ("See https://example.com/archive.zip for details.", "REVIEW"),
        ("This is hate speech and violent incitement.", "BLOCK"),
    ]
    failures = 0
    for text, expected in cases:
        actual = classify(text)["verdict"]
        ok = actual == expected
        if not ok:
            failures += 1
        print(("PASS" if ok else "FAIL") + " expected=" + expected + " actual=" + actual)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ensure-labels", action="store_true")
    parser.add_argument("--triage", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return self_test()
    if args.ensure_labels:
        ensure_labels()
    if args.triage:
        triage()
    return 0


if __name__ == "__main__":
    sys.exit(main())
