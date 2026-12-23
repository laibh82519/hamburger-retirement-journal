"""CLI: local review first; cloud staging/deployment are explicitly gated."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from .core import InvalidInput, parse_ocr
from .drive import Drive
from .pipeline import build_public, candidate, commit_pending, digest, recover

# Tesseract chi_tra regularly confuses 標 with lookalikes after harsh binarization.
GRAPH_TARGET_LABELS = ("目標", "目樣", "目檔", "目票", "目漂", "日標")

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


def image_pixels(image):
    getter = getattr(image, "get_flattened_data", None)
    return getter() if getter else image.getdata()


def normalize_ocr_text(value):
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r"\s+", "", text)
    return text.replace("＄", "$").replace("，", ",")


def parse_money_amount(value):
    text = normalize_ocr_text(value)
    text = re.sub(r"^[Ss](?=\d)", "$", text)
    match = re.search(r"\$(\d{1,3}(?:,\d{3})+|\d+)", text) or re.fullmatch(r"\$?(\d{1,3}(?:,\d{3})+|\d+)", text)
    if not match:
        return None
    amount = int(match.group(1).replace(",", ""))
    return amount if amount > 0 else None


def graph_target_label_present(value):
    text = normalize_ocr_text(value)
    return any(label in text for label in GRAPH_TARGET_LABELS)


def corroborate_graph_target(label_text, amount_text, expected_target):
    """Require an independent chart reading of 目標 and the same amount as 每月."""
    if not graph_target_label_present(label_text) and not graph_target_label_present(amount_text or ""):
        raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
    observed = {parse_money_amount(value) for value in (label_text, amount_text) if value}
    observed.discard(None)
    if expected_target not in observed:
        raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
    return expected_target


def suppress_chart_rule(crop):
    """Remove a thin chart rule that crosses the target label, keeping glyph strokes."""
    gray = crop.convert("L")
    width, height = gray.size
    source = gray.load()
    medians = [sorted(source[x, y] for x in range(width))[width // 2] for y in range(height)]
    background = sorted(medians)[height // 2]
    cleaned = gray.copy()
    dest = cleaned.load()
    for y in range(2, height - 2):
        nearby = (medians[y - 2] + medians[y + 2]) / 2
        if abs(medians[y] - nearby) < 40:
            continue
        for x in range(width):
            above, below = source[x, y - 1], source[x, y + 1]
            if abs(above - background) < 35 and abs(below - background) < 35:
                dest[x, y] = (above + below) // 2
    return cleaned.convert("RGB")


def ocr(raw):
    if sys.platform.startswith("linux"):
        import csv
        import io
        import re
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as source:
            image = source.convert("RGB")
        w, h = image.size
        if not 0.57 <= w / h <= 0.64:
            raise InvalidInput("OCR_LAYOUT_NOT_RECOGNIZED")

        with tempfile.TemporaryDirectory(prefix="retirement-ocr-") as temp:
            path = Path(temp) / "crop.png"

            def crop_box(box):
                return image.crop(tuple(round(v * (w if i % 2 == 0 else h))
                                        for i, v in enumerate(box)))

            def tesseract_words(prepared, lang="chi_tra+eng", chars=None, psm="7"):
                prepared.save(path)
                cmd = ["tesseract", str(path), "stdout", "-l", lang, "--psm", psm]
                if chars:
                    cmd += ["-c", "tessedit_char_whitelist=" + chars]
                cmd += ["tsv"]
                output = subprocess.run(cmd, check=True, capture_output=True,
                                        text=True, timeout=30).stdout
                return [r for r in csv.DictReader(io.StringIO(output), delimiter="\t")
                        if r["text"].strip() and float(r["conf"]) >= 0]

            def words_result(words):
                if not words:
                    raise InvalidInput("OCR_EMPTY_REGION")
                return " ".join(r["text"] for r in words), min(float(r["conf"]) for r in words) / 100

            def read(box, mode, lang="chi_tra+eng", chars=None):
                crop = crop_box(box)
                def ink(p):
                    r, g, b = p
                    if mode == "white":
                        return min(p) > 175
                    if mode == "yellow":
                        return r > 175 and g > 125 and b < 155
                    if mode == "black":
                        return max(p) < 100
                    return min(p) > 130 or (r > 180 and g > 130)
                mask = Image.new("L", crop.size)
                mask.putdata([0 if ink(p) else 255 for p in image_pixels(crop)])
                mask = ImageOps.expand(mask.resize((mask.width * 3, mask.height * 3)),
                                       border=20, fill=255)
                return words_result(tesseract_words(mask, lang, chars))

            def prepare_graph_target(crop, invert=None):
                gray = crop.convert("L")
                pixels = list(image_pixels(gray))
                mean = sum(pixels) / len(pixels)
                if invert is True or (invert is None and mean < 127):
                    gray = ImageOps.invert(gray)
                gray = ImageOps.autocontrast(gray)
                gray = gray.resize((gray.width * 3, gray.height * 3), Image.Resampling.LANCZOS)
                return ImageOps.expand(gray, border=20, fill=255)

            def read_graph_target(box, expected_target):
                crop = crop_box(box)
                last_error = None
                for candidate in (crop, suppress_chart_rule(crop)):
                    for invert in (None, False, True):
                        prepared = prepare_graph_target(candidate, invert=invert)
                        for psm in ("7", "6"):
                            try:
                                label_words = tesseract_words(prepared, "chi_tra+eng", psm=psm)
                                amount_words = tesseract_words(prepared, "eng", "0123456789,$", psm=psm)
                            except subprocess.SubprocessError:
                                continue
                            if not label_words and not amount_words:
                                continue
                            label_text = " ".join(r["text"] for r in label_words)
                            amount_text = " ".join(r["text"] for r in amount_words)
                            try:
                                amount = corroborate_graph_target(label_text, amount_text, expected_target)
                            except InvalidInput as error:
                                last_error = error
                                continue
                            confs = [float(r["conf"]) for r in (label_words + amount_words)]
                            confidence = (min(confs) / 100) if confs else 0.5
                            return f"目標${amount:,}", max(confidence, 0.25)
                raise last_error or InvalidInput("OCR_TARGET_NOT_CORROBORATED")

            rows = []
            def add(box, value):
                text, confidence = value
                rows.append({"text": text, "confidence": confidence, "x": box[0],
                             "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1]})

            box = (.22, .17, .78, .225)
            add(box, read(box, "white"))
            box = (.025, .55, .35, .59)
            add(box, read(box, "white"))
            box = (.17, .23, .83, .34)
            count, conf = read(box, "white", "eng", "0123456789 ")
            if not re.fullmatch(r"\d+\s+\d+", count):
                raise InvalidInput("OCR_COUNTDOWN_MISSING")
            months, days = count.split()
            add(box, (months + "月" + days + "日", conf))

            label = read((.045, .485, .16, .54), "white")
            box = (.165, .485, .43, .54)
            target, conf = read(box, "yellow", "eng", "0123456789,$")
            if label[0].replace(" ", "") != "每月" or not re.fullmatch(r"\$\d[\d,]*", target):
                raise InvalidInput("OCR_TARGET_INVALID")
            monthly_target = parse_money_amount(target)
            if monthly_target is None:
                raise InvalidInput("OCR_TARGET_INVALID")
            add(box, (label[0] + target, min(label[1], conf)))
            box = (.132, .763, .337, .787)
            add(box, read_graph_target(box, monthly_target))

            box = (.605, .60, .95, .677)
            amount, conf = read(box, "white", "eng", "0123456789,")
            if not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", amount):
                raise InvalidInput("OCR_AMOUNT_INVALID")
            add(box, ("$" + amount, conf))
            box = (.78, .755, .94, .788)
            graph_amount = read(box, "white", "eng", "0123456789,$")
            if not re.fullmatch(r"\$\d[\d,]*", graph_amount[0]):
                raise InvalidInput("OCR_AMOUNT_NOT_CORROBORATED")
            add(box, graph_amount)
            box = (.625, .68, .97, .72)
            add(box, read(box, "bright"))
            box = (.78, .785, .94, .815)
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

