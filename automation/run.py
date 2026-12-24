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
    if sys.platform.startswith("linux"):
        import csv
        import io
        import re
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as source:
            image = source.convert("RGB")
        w, h = image.size

        # Separate layouts: preserve cropped screenshots and read full-phone
        # screenshots directly, without guessing a crop offset.
        ratio = w / h
        full_phone = 0.44 <= ratio <= 0.49
        if full_phone:
            boxes = {
                "title": (.22, .201, .78, .233),
                "amount_label": (.035, .510, .35, .540),
                "countdown": (.24, .248, .75, .320),
                "monthly_label": (.055, .463, .164, .497),
                "monthly_target": (.167, .462, .43, .497),
                "chart_target": (.126, .670, .320, .689),
                "chart_target_label": (.126, .670, .191, .689),
                "chart_target_label_inner": (.127, .672, .191, .688),
                "chart_target_value": (.190, .670, .320, .689),
                "amount": (.605, .550, .95, .603),
                "chart_amount": (.835, .675, .978, .695),
                "percent": (.65, .607, .967, .636),
                "day": (.838, .695, .980, .711),
            }
        elif 0.57 <= ratio <= 0.64:
            boxes = {
                "title": (.22, .17, .78, .225),
                "amount_label": (.025, .55, .35, .59),
                "countdown": (.17, .23, .83, .34),
                "monthly_label": (.045, .485, .16, .54),
                "monthly_target": (.165, .485, .43, .54),
                "chart_target": (.132, .763, .337, .787),
                "chart_target_label": (.140, .763, .204, .787),
                "chart_target_label_inner": (.141, .765, .203, .785),
                "chart_target_value": (.200, .759, .337, .791),
                "amount": (.605, .60, .95, .677),
                "chart_amount": (.78, .755, .94, .788),
                "percent": (.625, .68, .97, .72),
                "day": (.78, .785, .94, .815),
            }
        else:
            raise InvalidInput("OCR_LAYOUT_NOT_RECOGNIZED")
        with tempfile.TemporaryDirectory(prefix="retirement-ocr-") as temp:
            path = Path(temp) / "crop.png"

            def read(box, mode, lang="chi_tra+eng", chars=None, *, scale=3, black_threshold=100, white_threshold=175, resample=None):
                crop = image.crop(tuple(round(v * (w if i % 2 == 0 else h))
                                        for i, v in enumerate(box)))
                def ink(p):
                    r, g, b = p
                    if mode == "white":
                        return min(p) > white_threshold
                    if mode == "yellow":
                        return r > 175 and g > 125 and b < 155
                    if mode == "black":
                        return max(p) < black_threshold
                    return min(p) > 130 or (r > 180 and g > 130)
                mask = Image.new("L", crop.size)
                mask.putdata([0 if ink(p) else 255 for p in crop.getdata()])
                mask = ImageOps.expand(mask.resize((mask.width * scale, mask.height * scale), resample=resample),
                                       border=20, fill=255)
                mask.save(path)
                cmd = ["tesseract", str(path), "stdout", "-l", lang, "--psm", "7"]
                if chars:
                    cmd += ["-c", "tessedit_char_whitelist=" + chars]
                cmd += ["tsv"]
                output = subprocess.run(cmd, check=True, capture_output=True,
                                        text=True, timeout=30).stdout
                words = [r for r in csv.DictReader(io.StringIO(output), delimiter="\t")
                         if r["text"].strip() and float(r["conf"]) >= 0]
                if not words:
                    raise InvalidInput("OCR_EMPTY_REGION")
                return " ".join(r["text"] for r in words), min(float(r["conf"]) for r in words) / 100

            rows = []
            def add(box, value):
                text, confidence = value
                rows.append({"text": text, "confidence": confidence, "x": box[0],
                             "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1]})

            box = boxes["title"]
            add(box, read(box, "white"))
            box = boxes["amount_label"]
            if full_phone:
                add(box, read(box, "white", "chi_tra", scale=2, white_threshold=130,
                              resample=Image.Resampling.LANCZOS))
            else:
                add(box, read(box, "white"))
            box = boxes["countdown"]
            count, conf = read(box, "white", "eng", "0123456789 ")
            if not re.fullmatch(r"\d+\s+\d+", count):
                raise InvalidInput("OCR_COUNTDOWN_MISSING")
            months, days = count.split()
            add(box, (months + "月" + days + "日", conf))

            label = read(
                boxes["monthly_label"], "white", "chi_tra",
                scale=5, white_threshold=130,
                resample=Image.Resampling.LANCZOS
            )
            box = boxes["monthly_target"]
            target, conf = read(box, "yellow", "eng", "0123456789,$")
            if label[0].replace(" ", "") != "每月":
                raise InvalidInput("OCR_MONTHLY_LABEL_INVALID")
            if not re.fullmatch(r"\$\d[\d,]*", target):
                raise InvalidInput("OCR_MONTHLY_VALUE_INVALID")
            add(box, (label[0] + target, min(label[1], conf)))
            # The chart repeats the target in a separate yellow label.
            # Mixed Chinese/English OCR can confuse commas or currency symbols.
            # Read the chart amount independently, twice, without using the top amount.
            graph_box = boxes["chart_target"]
            label_box = boxes["chart_target_label"]
            value_box = boxes["chart_target_value"]

            def optional_read(*args, **kwargs):
                try:
                    return read(*args, **kwargs)
                except InvalidInput as error:
                    if str(error) != "OCR_EMPTY_REGION":
                        raise
                    return "", 0.0

            combined, combined_conf = optional_read(graph_box, "black")
            combined = re.sub(r"\s+", "", combined)
            label_conf = combined_conf if combined.startswith("目標") else 0.0
            if label_conf < .25:
                # Recognize the actual Chinese label, not a fabricated label.
                label_regions = [label_box, boxes["chart_target_label_inner"]]
                if not full_phone:
                    label_regions.extend([(.132, .759, .207, .791), (.132, .763, .204, .787)])
                for label_region in label_regions:
                    observed, observed_conf = optional_read(
                        label_region, "black", "chi_tra", scale=5,
                        black_threshold=130, resample=Image.Resampling.LANCZOS)
                    if re.sub(r"\s+", "", observed) in ("目標", "目標:", "目標："):
                        label_conf = max(label_conf, observed_conf)
            if label_conf < .25:
                raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")

            chart_values = []
            chart_confidences = []
            for scale, threshold, resample in (
                (3, 100, Image.Resampling.LANCZOS),
                (5, 130, Image.Resampling.LANCZOS),
            ):
                observed, observed_conf = optional_read(
                    value_box, "black", "eng", "0123456789,$",
                    scale=scale, black_threshold=threshold, resample=resample)
                observed = re.sub(r"\s+", "", observed)
                # Do not guess, strip a decimal point, or repair a wrong digit.
                if observed_conf < .25 or not re.fullmatch(r"\$(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", observed):
                    raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
                chart_values.append(int(observed[1:].replace(",", "")))
                chart_confidences.append(observed_conf)

            if len(set(chart_values)) != 1 or chart_values[0] <= 0:
                raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
            # A valid mixed-language reading must not conflict with the split readings.
            if combined_conf >= .25 and re.fullmatch(r"目標\$(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", combined):
                if int(combined.split("$", 1)[1].replace(",", "")) != chart_values[0]:
                    raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
            # The original parse_ocr independently compares this chart amount
            # against the monthly target above and verifies the return percentage.
            add(graph_box, ("目標$" + str(chart_values[0]),
                            min(label_conf, *chart_confidences)))

            box = boxes["amount"]
            amount, conf = read(box, "white", "eng", "0123456789,")
            if not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", amount):
                raise InvalidInput("OCR_AMOUNT_INVALID")
            add(box, ("$" + amount, conf))
            box = boxes["chart_amount"]
            graph_amount = read(box, "white", "eng", "0123456789,$")
            if not re.fullmatch(r"\$\d[\d,]*", graph_amount[0]):
                raise InvalidInput("OCR_AMOUNT_NOT_CORROBORATED")
            add(box, graph_amount)
            box = boxes["percent"]
            add(box, read(box, "bright"))
            box = boxes["day"]
            if full_phone:
                add(box, read(box, "white", "chi_tra+eng", scale=5,
                              resample=Image.Resampling.LANCZOS))
            else:
                add(box, read(box, "bright"))
            return parse_ocr(rows)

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