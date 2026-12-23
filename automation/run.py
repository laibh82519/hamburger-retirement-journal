"""CLI: local review first; cloud staging/deployment are explicitly gated."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from .core import InvalidInput, parse_ocr
from .drive import Drive
from .pipeline import build_public, candidate, commit_pending, digest, recover

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_private(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(content, stream, ensure_ascii=False, indent=2, allow_nan=False)


def ocr(raw):
    with tempfile.TemporaryDirectory(prefix="retirement-ocr-") as temp:
        image = Path(temp) / "input.png"
        image.write_bytes(raw)
        executable = Path(os.environ.get("RETIREMENT_OCR_BIN", ROOT / ".private/ocr"))
        if not executable.is_file():
            subprocess.run(["swiftc", str(ROOT / "automation/ocr.swift"), "-o", str(Path(temp) / "ocr")],
                           check=True, capture_output=True, timeout=120)
            executable = Path(temp) / "ocr"
        result = subprocess.run([str(executable), str(image)], check=True, capture_output=True, timeout=150)
        return parse_ocr(json.loads(result.stdout))


def get_live_release(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".github.io") or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise InvalidInput("PAGES_URL_REQUIRED")
    request = urllib.request.Request(url.rstrip("/") + "/data/live.json?verify=" + uuid.uuid4().hex, headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read(10_000_001)
        if len(body) > 10_000_000:
            raise InvalidInput("PUBLIC_DATA_TOO_LARGE")
        return json.loads(body)["releaseId"]
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise InvalidInput("PUBLIC_SITE_READ_FAILED") from None
    except (urllib.error.URLError, KeyError, json.JSONDecodeError):
        raise InvalidInput("PUBLIC_SITE_READ_FAILED") from None


def cloud_client():
    if os.environ.get("PUBLICATION_APPROVED") != "true":
        raise InvalidInput("PUBLICATION_NOT_APPROVED")
    config = read_json(os.environ.get("RETIREMENT_CONFIG", ROOT / "automation/config.example.json"))
    config["drive_folder_id"] = os.environ.get("DRIVE_FOLDER_ID", config["drive_folder_id"])
    config["public_site_url"] = os.environ.get("PUBLIC_SITE_URL", config["public_site_url"])
    config["state_namespace"] = os.environ.get("STATE_NAMESPACE", config["state_namespace"])
    credentials = json.loads(os.environ["GOOGLE_OAUTH_JSON"])
    return config, Drive(credentials, config["state_namespace"])


def emit_changed(value):
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write("changed=" + ("true" if value else "false") + "\n")


def stage_cloud(output):
    config, drive = cloud_client()
    envelope = drive.load_state()
    state = recover(envelope, get_live_release(config["public_site_url"]))
    sources = drive.list_inputs(config["drive_folder_id"], config["selectors"])
    active = state.get("active")
    new_image = not active or active["sources"]["screenshot"]["hash"] != digest(sources["screenshot"]["raw"])
    result = candidate(active, sources, ocr(sources["screenshot"]["raw"]) if new_image else None,
                       read_json(ROOT / "data/records.json"))
        if result is None and os.environ.get("FORCE_PUBLISH") == "true" and active:
            import copy
            result = copy.deepcopy(active)
            result["releaseId"] = uuid.uuid4().hex
            result["public"]["releaseId"] = result["releaseId"]


    if result is None:
        # Recover a previously successful deployment whose checkpoint write failed.
        if state != envelope:
            drive.save_state(state)
        emit_changed(False)
        print("NO_NEW_DATA")
        return
    build_public(ROOT, output, result["public"])
    state["pending"] = result
    drive.save_state(state)
    emit_changed(True)
    print("SANITIZED_CANDIDATE_READY")


def finalize_cloud():
    config, drive = cloud_client()
    state = drive.load_state()
    if not state:
        raise InvalidInput("PRIVATE_CHECKPOINT_MISSING")
    drive.save_state(commit_pending(state, get_live_release(config["public_site_url"])))
    print("LIVE_RELEASE_CHECKPOINTED")


def preview(args):
    manifest = read_json(args.manifest)
    sources = {key: {**row, "raw": Path(row["path"]).read_bytes()} for key, row in manifest["sources"].items()}
    envelope = read_json(args.state) if args.state and Path(args.state).exists() else None
    active = envelope["active"] if envelope else None
    changed_image = not active or active["sources"]["screenshot"]["hash"] != digest(sources["screenshot"]["raw"])
    result = candidate(active, sources,
                       (parse_ocr(read_json(args.ocr_json)) if args.ocr_json else ocr(sources["screenshot"]["raw"])) if changed_image else None,
                       read_json(ROOT / "data/records.json"))
    if not result:
        print("NO_NEW_DATA")
        return
    build_public(ROOT, args.output, result["public"])
    save_private(Path(args.output).parent / "candidate-state.json", {"version": 1, "active": None, "pending": result})
    print(json.dumps({"mode": "LOCAL_REVIEW_ONLY", "markets": {m: len(result["holdings"][m]["positions"]) for m in ("TW", "US")},
                      "historyRecords": len(result["public"]["records"]), "changes": sum(len(g["events"]) for g in result["public"]["changes"])}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    local = sub.add_parser("preview")
    local.add_argument("--manifest", required=True)
    local.add_argument("--output", default=str(ROOT / ".private/preview"))
    local.add_argument("--ocr-json")
    local.add_argument("--state")
    cloud = sub.add_parser("stage")
    cloud.add_argument("--output", default=str(ROOT / "dist"))
    sub.add_parser("finalize")
    args = parser.parse_args()
    try:
        if args.command == "preview":
            preview(args)
        elif args.command == "stage":
            stage_cloud(args.output)
        else:
            finalize_cloud()
    except InvalidInput as error:
        print("UPDATE_REJECTED: " + str(error), file=sys.stderr)
        return 1
    except Exception:
        # Avoid credentials, raw CSV/OCR, source filenames or response bodies in public Actions logs.
        print("UPDATE_FAILED: private details suppressed; previous live version retained.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
