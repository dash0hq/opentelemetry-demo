#!/usr/bin/python
# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0
# /// script
# requires-python = ">=3.12"
# dependencies = ["PyYAML"]
# ///
"""Reconcile a Dash0 organization with the asset definitions under dash0/assets/.

    sync.py validate          offline checks on the definitions, no API calls
    sync.py plan              diff the definitions and list what prune would delete
    sync.py apply [--prune]   apply the definitions, then delete every asset not in git

Credentials come from DASH0_API_URL, DASH0_AUTH_TOKEN and DASH0_DATASET; plan and apply also need DASH0_ORG.
"""

import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import uuid

import yaml

ASSETS = pathlib.Path(__file__).resolve().parent / "assets"

# Directory -> CLI subcommand, whether it needs --experimental, and the kinds the directory may hold.
# Kinds are compared without their "Dash0" prefix: exports write Dash0View, the apply docs write View.
TYPES = {
    "dashboards": ("dashboards", False, {"Dashboard", "PersesDashboard"}),
    "check-rules": ("check-rules", False, {"CheckRule", "PrometheusRule"}),
    "views": ("views", False, {"View"}),
    "slos": ("slos", False, {"SLO"}),
    "synthetic-checks": ("synthetic-checks", False, {"SyntheticCheck"}),
    "evals": ("evals", True, {"GenerativeAiEvaluation"}),
    "spam-filters": ("spam-filters", False, {"SpamFilter"}),
    "sampling-rules": ("sampling-rules", False, {"Sampling"}),
    "signal-to-metrics-rules": ("signal-to-metrics-rules", False, {"SignalToMetrics"}),
    "recording-rules": ("recording-rules", False, {"PrometheusRule"}),
}

# The field `dash0 apply` upserts on, per kind (see `dash0 skill show`, "Asset identifiers").
# A document without it is created anew on every apply, and prune could not match it.
UPSERT_KEY = {
    "Dashboard": "origin",
    "PersesDashboard": "id",
    "CheckRule": "top-level id",
    "View": "id",
    "SLO": "origin",
    "SyntheticCheck": "id",
    "GenerativeAiEvaluation": "origin",
    "SpamFilter": "origin",
    "Sampling": "origin",
    "SignalToMetrics": "origin",
    "PrometheusRule": "id",
}

# The list endpoints can omit records (dash0-configuration docs/playbooks/dash0-cli.md), so prune re-lists.
MAX_PRUNE_PASSES = 3
# Pause between API calls; an unthrottled sweep tripped the rate limiter once (SUP-1069).
PACE_SECONDS = 0.25


def labels(doc):
    return ((doc.get("metadata") or {}).get("labels")) or doc.get("labels") or {}


def kind(doc):
    return (doc.get("kind") or "").removeprefix("Dash0")


def upsert_key(doc):
    field = UPSERT_KEY[kind(doc)]
    if field == "top-level id":
        return doc.get("id")
    return labels(doc).get(f"dash0.com/{field}")


def identifiers(asset):
    """Every identifier an asset returned by `list` can be matched on."""
    found = {asset.get("id"), asset.get("origin")}
    found |= {labels(asset).get("dash0.com/id"), labels(asset).get("dash0.com/origin")}
    found.add(((asset.get("metadata") or {}).get("dash0Extensions") or {}).get("id"))
    found.discard(None)
    return found


def owned_by_slo(asset):
    """Burn-rate check rules an SLO creates for itself; the API refuses to delete them, and they go with the SLO."""
    return any(i.startswith("slo_") and i.endswith("_built_in_burn_alerts") for i in identifiers(asset))


def delete_id(asset):
    return labels(asset).get("dash0.com/id") or asset.get("id") or labels(asset).get("dash0.com/origin")


def display_name(asset):
    meta = asset.get("metadata") or {}
    spec = asset.get("spec") or {}
    return meta.get("name") or (spec.get("display") or {}).get("name") or asset.get("name") or ""


def load_documents():
    """Return {directory: [(path, document)]}, failing on anything the sync cannot handle."""
    errors = []
    documents = {}
    for path in sorted(ASSETS.rglob("*.y*ml")):
        directory = path.relative_to(ASSETS).parts[0]
        if directory not in TYPES:
            errors.append(f"{path}: directory {directory!r} is not one of {', '.join(TYPES)}")
            continue
        for doc in yaml.safe_load_all(path.read_text()):
            if doc is None:
                continue
            if kind(doc) not in TYPES[directory][2]:
                errors.append(f"{path}: kind {doc.get('kind')!r} does not belong in {directory}/")
                continue
            if not upsert_key(doc):
                errors.append(f"{path}: {doc['kind']} needs its upsert key ({UPSERT_KEY[kind(doc)]}) set")
                continue
            if kind(doc) == "PrometheusRule":
                alerts = sum("alert" in r for g in doc.get("spec", {}).get("groups", []) for r in g.get("rules", []))
                # apply derives a separate ID per alert from a multi-alert CRD, which prune cannot match.
                if directory == "check-rules" and alerts != 1:
                    errors.append(f"{path}: a PrometheusRule in check-rules/ must hold exactly one alert, has {alerts}")
                    continue
                if directory == "recording-rules" and alerts:
                    errors.append(f"{path}: move the alerting rules to check-rules/")
                    continue
            if kind(doc) == "SyntheticCheck":
                # The API rejects other timing operators on write, which `dash0 diff` cannot catch.
                assertions = ((doc["spec"].get("plugin") or {}).get("spec") or {}).get("assertions") or {}
                for a in [a for group in assertions.values() for a in group or []]:
                    if a.get("kind") == "timing" and a.get("spec", {}).get("operator") not in ("lte", "gte"):
                        errors.append(f"{path}: timing assertions support only lte and gte, not {a['spec'].get('operator')!r}")
            documents.setdefault(directory, []).append((path, doc))

    for directory, docs in documents.items():
        seen = {}
        for path, doc in docs:
            key = upsert_key(doc)
            if key in seen:
                errors.append(f"{path}: {directory} key {key!r} is also used in {seen[key]}")
            seen[key] = path

    if errors:
        sys.exit("\n".join(errors))
    return documents


# Kinds whose IDs are unique across organizations; dashboard IDs are not, and keep the one in git.
GLOBAL_ID_KINDS = {"CheckRule", "PrometheusRule", "SyntheticCheck", "View"}
# The API generates synthetic check IDs with this prefix.
SYNTHETIC_CHECK_ID_PREFIX = b"dash0synth"


def scoped_id(org, doc):
    scoped = uuid.uuid5(uuid.NAMESPACE_URL, f"{org}/{upsert_key(doc)}")
    if kind(doc) == "SyntheticCheck":
        scoped = uuid.UUID(bytes=SYNTHETIC_CHECK_ID_PREFIX + scoped.bytes[len(SYNTHETIC_CHECK_ID_PREFIX):])
    return str(scoped)


def scope_ids(documents, org):
    """Give each organization its own IDs for GLOBAL_ID_KINDS, derived from the ones in git."""
    for _, doc in (d for docs in documents.values() for d in docs):
        if kind(doc) == "CheckRule":
            doc["id"] = scoped_id(org, doc)
        elif kind(doc) in GLOBAL_ID_KINDS:
            labels(doc)["dash0.com/id"] = scoped_id(org, doc)
    return documents


def org_documents():
    org = os.environ.get("DASH0_ORG")
    if not org:
        sys.exit("DASH0_ORG must name the organization")
    return scope_ids(load_documents(), org)


def render(documents, directory):
    """Write the documents as `dash0 apply -f` reads them, one file per source file."""
    files = {}
    for path, doc in (d for docs in documents.values() for d in docs):
        files.setdefault(path, []).append(doc)
    for path, docs in files.items():
        target = pathlib.Path(directory) / path.relative_to(ASSETS)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump_all(docs, sort_keys=False, allow_unicode=True))
    return directory


def dash0(*args, experimental=False, capture=False, ok_codes=(0,)):
    cmd = ["dash0", "--agent-mode=false", "--color", "none"]
    if experimental:
        cmd.append("--experimental")
    cmd += args
    print("+ " + " ".join(cmd), flush=True)
    result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE if capture else None)
    if result.returncode not in ok_codes:
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout)
    time.sleep(PACE_SECONDS)
    return result.stdout


def list_assets(directory):
    command, experimental, _ = TYPES[directory]
    return json.loads(dash0(command, "list", "--all", "-o", "json", experimental=experimental, capture=True) or "[]")


def prune_candidates(documents):
    """Assets in the organization whose identifiers match no definition in git."""
    candidates = []
    for directory in TYPES:
        keys = {upsert_key(doc) for _, doc in documents.get(directory, [])}
        for asset in list_assets(directory):
            if not identifiers(asset) & keys and not owned_by_slo(asset):
                candidates.append((directory, asset))
    return candidates


def summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")


def report_candidates(title, candidates):
    lines = [f"### {title}: {len(candidates)}", ""]
    if candidates:
        lines += ["| Type | ID | Name |", "|---|---|---|"]
        lines += [f"| {d} | `{delete_id(a)}` | {display_name(a)} |" for d, a in candidates]
    print("\n".join(lines))
    summary(lines)


def has_documents(documents):
    return any(documents.values())


def cmd_validate(_):
    documents = load_documents()
    total = sum(len(d) for d in documents.values())
    print(f"{total} definitions valid across {len(documents)} types")


def cmd_plan(_):
    documents = org_documents()
    if has_documents(documents):
        with tempfile.TemporaryDirectory() as rendered:
            # diff exits 1 when changes are pending, 2 on errors.
            dash0("diff", "-f", render(documents, rendered), experimental=True, ok_codes=(0, 1))
    report_candidates("Would delete", prune_candidates(documents))


def cmd_apply(args):
    documents = org_documents()
    if has_documents(documents):
        with tempfile.TemporaryDirectory() as rendered:
            dash0("apply", "-f", render(documents, rendered))
    if not args.prune:
        report_candidates("Prune disabled, would delete", prune_candidates(documents))
        return

    failures = []
    for attempt in range(1, MAX_PRUNE_PASSES + 1):
        candidates = prune_candidates(documents)
        report_candidates(f"Deleting (pass {attempt})", candidates)
        if not candidates:
            break
        for directory, asset in candidates:
            command, experimental, _ = TYPES[directory]
            try:
                dash0(command, "delete", delete_id(asset), "--force", experimental=experimental)
            except subprocess.CalledProcessError as e:
                failures.append(f"{directory} {delete_id(asset)}: exit {e.returncode}")
    else:
        remaining = prune_candidates(documents)
        if remaining:
            report_candidates(f"Still present after {MAX_PRUNE_PASSES} passes", remaining)
            failures.append(f"{len(remaining)} assets still listed after {MAX_PRUNE_PASSES} prune passes")

    if failures:
        sys.exit("Prune failed:\n" + "\n".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True)
    sub.add_parser("validate").set_defaults(func=cmd_validate)
    sub.add_parser("plan").set_defaults(func=cmd_plan)
    apply = sub.add_parser("apply")
    apply.add_argument("--prune", action="store_true", help="delete assets that are not in git")
    apply.set_defaults(func=cmd_apply)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
