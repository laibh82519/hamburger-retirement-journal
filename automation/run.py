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


def corroborate_amounts(readings):
    common = readings["amount"].keys() & readings["chart_amount"].keys()
    if len(common) != 1:
        raise InvalidInput("OCR_AMOUNT_NOT_CORROBORATED")
    return common.pop()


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

            def read(box, mode, lang="chi_tra+eng", chars=None, *, scale=3, black_threshold=100, white_threshold=175, resample=None, psm=7):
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
                pixels = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
                mask.putdata([0 if ink(p) else 255 for p in pixels])
                mask = ImageOps.expand(mask.resize((mask.width * scale, mask.height * scale), resample=resample),
                                       border=20, fill=255)
                mask.save(path)
                cmd = ["tesseract", str(path), "stdout", "-l", lang, "--psm", str(psm)]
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
            status = {}
            errors = []

            def add(box, value):
                text, confidence = value
                rows.append({"text": text, "confidence": confidence, "x": box[0],
                             "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1]})

            def optional_read(*args, **kwargs):
                try:
                    return read(*args, **kwargs)
                except InvalidInput as error:
                    if str(error) != "OCR_EMPTY_REGION":
                        raise
                    return "", 0.0

            def compact(value):
                import unicodedata
                return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))

            lanczos = Image.Resampling.LANCZOS
            # Read actual glyphs with alternate preprocessing only when the initial
            # observation is invalid. Never fill in a missing label or digit.
            variants = (
                {"lang": "chi_tra+eng", "scale": 2, "resample": lanczos},
                {"lang": "chi_tra", "scale": 2, "white_threshold": 130, "resample": lanczos},
                {"lang": "chi_tra+eng", "scale": 3, "white_threshold": 130, "resample": lanczos},
                {"lang": "chi_tra", "scale": 5, "white_threshold": 130, "resample": lanczos},
            )

            def read_valid(box, mode, pattern, error, primary=None, fallback=variants, *, preserve_spaces=False):
                primary = primary or {}

                def valid(opts):
                    value, confidence = optional_read(box, mode, **opts)
                    value = value.strip() if preserve_spaces else compact(value)
                    if confidence < .25 or not re.fullmatch(pattern, value):
                        return None
                    return value, confidence

                first = valid(primary)
                if first:
                    return first
                accepted = [v for opts in fallback if (v := valid(opts))]
                if not accepted:
                    raise InvalidInput(error)
                # Distinct valid numeric observations cannot be resolved by guessing.
                if len({v[0] for v in accepted}) != 1:
                    raise InvalidInput(error + "_AMBIGUOUS")
                return max(accepted, key=lambda v: v[1])

            # Both phone layouts have the same aspect ratio. Identify the new
            # screen by its actual navigation title before choosing crop coordinates.
            new_phone = False
            if full_phone:
                new_title = (.365, .080, .635, .113)
                try:
                    # On a high-resolution upload, enlargement can distort 裸 and 辭.
                    title_reading = read_valid(new_title, "white", r"裸辭倒數", "OCR_TITLE_INVALID",
                                               {"lang": "chi_tra", "scale": 1}, ({}, *variants))
                except InvalidInput:
                    pass
                else:
                    new_phone = True
                    boxes.update({
                        "title": new_title,
                        "countdown": (.275, .248, .715, .316),
                        "months": (.245, .248, .385, .316),
                        "days": (.457, .248, .657, .316),
                        "monthly_label": (.057, .465, .163, .495),
                        "monthly_target": (.164, .461, .425, .495),
                        "chart_target": (.126, .671, .320, .689),
                        "chart_target_label": (.126, .671, .197, .689),
                        "chart_target_label_inner": (.128, .672, .197, .689),
                        "chart_target_value": (.188, .671, .318, .689),
                        "amount": (.596, .550, .963, .607),
                        "chart_amount": (.837, .685, .984, .703),
                        "percent": (.642, .609, .972, .636),
                        "day": (.836, .702, .984, .723),
                    })

            def check(name, action):
                try:
                    action()
                    status[name] = "PASS"
                except InvalidInput as error:
                    # No raw OCR, numbers, file names, hashes or account details.
                    status[name] = "FAIL"
                    errors.append(str(error))

            def title():
                box = boxes["title"]
                if new_phone:
                    add(box, title_reading)
                    return
                # The real label must be present; other words are not significant.
                add(box, read_valid(box, "white", r".*離職.*", "OCR_TITLE_INVALID",
                                    fallback=variants))

            def amount_label():
                box = boxes["amount_label"]
                primary = {"lang": "chi_tra+eng", "scale": 2, "resample": lanczos} if full_phone else {}
                add(box, read_valid(box, "white", r"月初提領報酬", "OCR_AMOUNT_LABEL_INVALID", primary))

            def countdown():
                box = boxes["countdown"]
                if new_phone:
                    digits = {"lang": "eng", "chars": "0123456789", "psm": 8}
                    alternatives = tuple({**digits, "scale": scale, "resample": lanczos} for scale in (2, 4))
                    months, m_conf = read_valid(boxes["months"], "white", r"[0-9]+",
                                                "OCR_COUNTDOWN_MISSING", digits, alternatives)
                    days, d_conf = read_valid(boxes["days"], "white", r"[0-9]+",
                                              "OCR_COUNTDOWN_MISSING", digits, alternatives)
                    conf = min(m_conf, d_conf)
                else:
                    count, conf = read_valid(box, "white", r"\d+\s+\d+", "OCR_COUNTDOWN_MISSING",
                                             {"lang": "eng", "chars": "0123456789 "}, (),
                                             preserve_spaces=True)
                    months, days = count.split()
                if not 0 <= int(months) <= 1200 or not 0 <= int(days) <= 31:
                    raise InvalidInput("OCR_COUNTDOWN_INVALID")
                add(box, (months + "月" + days + "日", conf))

            currency = r"\$(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)"
            amount_pattern = r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)"
            money_primary = {"lang": "eng", "chars": "0123456789,$"}
            money_fallback = tuple({**money_primary, "scale": scale, "resample": lanczos} for scale in (2, 3, 5))
            monthly = {}

            def monthly_label():
                monthly["label"] = read_valid(boxes["monthly_label"], "white", r"每月",
                                               "OCR_MONTHLY_LABEL_INVALID",
                                               {"lang": "chi_tra", "scale": 5, "white_threshold": 130,
                                                "resample": lanczos})

            def monthly_target():
                monthly["value"] = read_valid(boxes["monthly_target"], "yellow", currency,
                                               "OCR_MONTHLY_VALUE_INVALID", money_primary, money_fallback, preserve_spaces=True)

            def chart_target():
                # The chart repeats the target in a separate yellow label.
                # Mixed Chinese/English OCR can confuse commas or currency symbols.
                # Read the chart amount independently, twice, without using the top amount.
                graph_box = boxes["chart_target"]
                label_box = boxes["chart_target_label"]
                value_box = boxes["chart_target_value"]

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

            amount_rows = {}

            def amount():
                box = boxes["amount"]
                primary = {"lang": "eng", "chars": "0123456789,"}
                fallback = tuple({**primary, "scale": scale, "resample": lanczos} for scale in (2, 3, 5))
                value, conf = read_valid(box, "white", amount_pattern, "OCR_AMOUNT_INVALID", primary, fallback, preserve_spaces=True)
                add(box, ("$" + value, conf))
                amount_rows["amount"] = rows[-1]

            def chart_amount():
                box = boxes["chart_amount"]
                add(box, read_valid(box, "white", currency, "OCR_AMOUNT_NOT_CORROBORATED",
                                    money_primary, money_fallback, preserve_spaces=True))
                amount_rows["chart_amount"] = rows[-1]

            def retry_amounts():
                readings = {}
                for name, row in amount_rows.items():
                    chart = name == "chart_amount"
                    pattern = currency if chart else amount_pattern
                    values = {row["text"].replace(",", ""): row["confidence"]}
                    for scale, threshold in ((2, 175), (3, 130), (5, 200), (2, 110)):
                        value, conf = optional_read(boxes[name], "white", "eng",
                                                    "0123456789,$" if chart else "0123456789,",
                                                    scale=scale, white_threshold=threshold, resample=lanczos)
                        if conf >= .25 and re.fullmatch(pattern, value.strip()):
                            key = value.strip().replace(",", "")
                            values[key if chart else "$" + key] = conf
                    readings[name] = values
                value = corroborate_amounts(readings)
                for name, row in amount_rows.items():
                    row.update(text=value, confidence=readings[name][value])

            def percent():
                box = boxes["percent"]
                primary = {"lang": "chi_tra+eng", "scale": 2, "resample": lanczos} if full_phone else {}
                add(box, read_valid(box, "bright", r"達成進度[0-9]+(?:\.[0-9]+)?%",
                                    "OCR_PERCENT_INVALID", primary))

            def day():
                box = boxes["day"]
                primary = {"lang": "chi_tra+eng", "scale": 3, "resample": lanczos} if full_phone else {}
                # An optional leading graph dot is not part of the day.
                add(box, read_valid(box, "white" if full_phone else "bright",
                                    r"[.·]?第[0-9]+天", "OCR_DAY_INVALID", primary))

            for name, action in (
                ("TITLE", title), ("AMOUNT_LABEL", amount_label), ("COUNTDOWN", countdown),
                ("MONTHLY_LABEL", monthly_label), ("MONTHLY_VALUE", monthly_target),
                ("CHART_TARGET", chart_target), ("AMOUNT", amount), ("CHART_AMOUNT", chart_amount),
                ("PERCENT", percent), ("DAY", day),
            ):
                check(name, action)
            if "label" in monthly and "value" in monthly:
                label, label_conf = monthly["label"]
                target, target_conf = monthly["value"]
                add(boxes["monthly_target"], (label + target, min(label_conf, target_conf)))
            if errors:
                print("OCR_DIAGNOSTICS: " + " ".join(name + "=" + result for name, result in status.items())
                      + " CROSS_VALIDATION=SKIPPED", file=sys.stderr)
                raise InvalidInput(errors[0])
            try:
                if len({row["text"].replace(",", "") for row in amount_rows.values()}) > 1:
                    print("OCR_AMOUNT_RETRY", file=sys.stderr)
                    retry_amounts()
                result = parse_ocr(rows)
            except InvalidInput:
                print("OCR_DIAGNOSTICS: " + " ".join(name + "=" + result for name, result in status.items())
                      + " CROSS_VALIDATION=FAIL", file=sys.stderr)
                raise
            print("OCR_DIAGNOSTICS: " + " ".join(name + "=" + value for name, value in status.items())
                  + " CROSS_VALIDATION=PASS", file=sys.stderr)
            return result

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
        raise InvalidInput(f"PUBLIC_SITE_HTTP_{error.code}") from None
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


def read_public_note():
    # Acknowledgement is public-only and optional. Failure retains the outbox.
    url = 'https://laibh82519.github.io/hamburger-investment-notes/confirmed.json?ack=' + uuid.uuid4().hex
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            body = response.read(200_001)
        return json.loads(body) if len(body) <= 200_000 else None
    except Exception:
        return None


def inspect_batch(now=None):
    from datetime import datetime, timezone
    from .coordinator import plan, WaitForBatch
    config, drive = cloud_client()
    envelope = drive.load_state()
    state = recover(envelope, get_live_release(config['public_site_url']))
    if envelope is not None and state != envelope:
        drive.save_state(state)
    now = now or datetime.now(timezone.utc)
    batches = drive.list_batches(config['drive_folder_id'], config['selectors'])
    pending = state.get('pending')
    if pending and not pending.get('tradingState'):
        raise WaitForBatch('WAIT_LEGACY_PENDING_REQUIRES_REVIEW')
    pending_cycle = (pending or {}).get('tradingState', {}).get('cycle')
    if pending_cycle and not batches.get(pending_cycle):
        # A validated failed deployment can be retried even if its original Drive files were removed.
        # It contains only the existing private parsed checkpoint + sanitized public output, no invented data.
        from .cycles import completed_day
        from .pipeline import validate_public
        validate_public(pending['public'])
        if pending_cycle > completed_day(now).isoformat():
            raise WaitForBatch('WAIT_SESSION_CLOSE')
        latest = pending['public']['trading']['latest']
        opened = {m['market']: m['isOpen'] for m in latest['markets']}
        relevant = ['screenshot'] + [m for m in ('TW', 'US') if opened[m]]
        batch = {'cycle': pending_cycle, 'open': opened, 'completedAt': latest['completedAt'],
                 'catalog': {m: {'md5Checksum': pending['sources'][m]['md5']} for m in relevant}}
    else:
        batch = plan(state.get('active'), batches, now)
    return config, drive, state, batch


def preflight_cloud():
    from .coordinator import WaitForBatch
    try:
        _, _, _, batch = inspect_batch()
        allowed = batch is not None
        from .market_calendar import emit_output
        emit_output(allowed)
        print('COMPLETE_CYCLE_BATCH_READY' if allowed else 'NO_NEW_DATA')
    except WaitForBatch as error:
        from .market_calendar import emit_output
        emit_output(False)
        print(str(error))


def stage_cloud(output):
    from datetime import datetime, timezone
    from .coordinator import candidate as cycle_candidate, WaitForBatch, checksum
    try:
        config, drive, state, batch = inspect_batch()
        active = state.get('active')
        if batch is None:
            emit_changed(False)
            print('NO_NEW_DATA')
            return
        pending = state.get('pending')
        # Reuse a validated failed deployment without OCR or generating another releaseId.
        reusable = pending and pending.get('tradingState', {}).get('cycle') == batch['cycle'] and all(
            pending.get('sources', {}).get(m, {}).get('md5') == checksum(meta) for m, meta in batch['catalog'].items())
        if reusable:
            result = pending
        else:
            downloads = {}
            for stream, meta in batch['catalog'].items():
                if not active or active.get('sources', {}).get(stream, {}).get('md5') != checksum(meta):
                    downloads[stream] = drive.download(meta['id'], limit=12_000_000 if stream == 'screenshot' else 2_000_000)
            # Detect replacement/overwrite during the read; never publish a mixed catalog.
            after = drive.list_batches(config['drive_folder_id'], config['selectors']).get(batch['cycle'], {})
            if any(any(after.get(m, {}).get(k) != meta.get(k) for k in ('id', 'modifiedTime', 'md5Checksum', 'version')) for m, meta in batch['catalog'].items()):
                raise WaitForBatch('WAIT_SOURCE_CHANGED_DURING_READ')
            import hashlib
            from .core import parse_holdings
            for stream, raw in downloads.items():
                if hashlib.md5(raw).hexdigest() != checksum(batch['catalog'][stream]):
                    raise WaitForBatch('WAIT_SOURCE_CHANGED_DURING_READ')
                if stream in ('TW', 'US'):
                    parse_holdings(raw, stream, batch['cycle'])
            observed = ocr(downloads['screenshot']) if 'screenshot' in downloads else None
            result = cycle_candidate(active, batch, downloads, observed,
                                     read_json(ROOT / 'data/records.json'), datetime.now(timezone.utc), read_public_note())
        build_public(ROOT, output, result['public'])
        state['pending'] = result
        drive.save_state(state)
        emit_changed(True)
        print('SANITIZED_COMPLETE_CYCLE_READY')
    except WaitForBatch as error:
        emit_changed(False)
        print(str(error))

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
    sub.add_parser("preflight")
    args = parser.parse_args()
    try:
        if args.command == "preview":
            preview(args)
        elif args.command == "preflight":
            preflight_cloud()
        elif args.command == "stage":
            stage_cloud(args.output)
        else:
            finalize_cloud()
    except InvalidInput as error:
        print("UPDATE_REJECTED: " + str(error), file=sys.stderr)
        return 1
    except Exception as error:
        # Only report project code locations, never exception text, paths or locals.
        import traceback
        if args.command == "preflight":
            frames = [f"{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}:{line}"
                      for frame, line in traceback.walk_tb(error.__traceback__)
                      if Path(frame.f_code.co_filename).parent == ROOT / "automation"]
            print(f"PREFLIGHT_FAILED type={type(error).__name__} steps={' > '.join(frames)}", file=sys.stderr)
        print("UPDATE_FAILED: private details suppressed; previous live version retained.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
