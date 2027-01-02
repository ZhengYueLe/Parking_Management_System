#!/usr/bin/env python3
"""Build dataset_yolov5_v4 from images/set1..set4.

Usage:
    python build_dataset_v4.py
    python build_dataset_v4.py --force

Important source facts encoded here
-----------------------------------
1. v4 keeps the v3 class order:
       0 = car_parked, 1 = car_illegal

2. The source labels do NOT all use that numeric space:
   * set1 / set2 / set3 legacy labels use 0 = car_parked, 1 = car_illegal.
   * A later labelImg session for set1 / set3 / set4 appended the two parking
     classes after labelImg's default placeholder classes, so these labels use
     15 = car_illegal and 16 = car_parked (see each set's classes.txt).
   * set4 was originally exported with 0 = car_illegal, 1 = car_parked
     (see set4.zip's classes.txt). These legacy ids are therefore swapped
     relative to set1-3.
   This script maps class ids to v4 ids per set; never copy source ids as-is.

3. For set1-3, PascalVOC .xml and YOLO .txt labels coexist, and they are not
   always the same. Some set1 XML files were edited after the YOLO txt
   conversion (they contain extra boxes), and most set2/set3 XML files were
   refreshed on 2026-12-27 while their txt files still date from 2026-12-15.
   For each image the newer of XML/TXT (by modification time) is used. XML
   classes are read by name, not by numeric id. set4 only has TXT labels.

4. Images in set4 without a label file are intentional background/negative
   images (no real car). They are kept and get an empty label file in v4.

5. images/set4/0318.jpg is missing, but the same image exists in
   images/set4.zip. It is restored into v4 from the archive. The source
   images folder is left untouched.

6. Splits: set1-3 keep the exact v3 train/val split. set4 is split with a
   fixed seed, stratified into 2 background, 4 car_illegal and 2 car_parked
   validation images. 0278 (禁停 sign hard negative) and 0318 (restored image)
   are forced into train.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import shutil
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
IMAGES = ROOT / "images"
V3 = ROOT / "dataset_yolov5_v3"
OUT = ROOT / "dataset_yolov5_v4"

SOURCE_SETS = ("set1", "set2", "set3", "set4")
KEEP_V3_SPLIT_SETS = ("set1", "set2", "set3")
CLASS_NAMES = ("car_parked", "car_illegal")
CLASS_TO_INDEX = {name: i for i, name in enumerate(CLASS_NAMES)}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}

# Source class id -> v4 class id. Legacy ids (0/1) differ between set1-3 and
# set4, so the mapping must be per set.
CLASS_ID_MAP = {
    "set1": {0: 0, 1: 1, 15: 1, 16: 0},
    "set2": {0: 0, 1: 1},
    "set3": {0: 0, 1: 1, 15: 1},
    "set4": {0: 1, 1: 0, 15: 1, 16: 0},
}

# labelImg's appended class ids, checked against each set's classes.txt.
EXPECTED_LABELIMG_IDS = {
    "set1": {15: "car_illegal", 16: "car_parked"},
    "set2": {},
    "set3": {15: "car_illegal"},
    "set4": {15: "car_illegal", 16: "car_parked"},
}

# set4 split: same validation budget as v3 (~15%), stratified.
SET4_SEED = 20261227
SET4_VAL_BACKGROUND = 2
SET4_VAL_ILLEGAL = 4
SET4_VAL_PARKED = 2
SET4_FORCE_TRAIN = {"0278", "0318"}  # 0278: no-parking sign hard negative; 0318: restored


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def read_classes_txt(set_name: str) -> list[str]:
    path = IMAGES / set_name / "classes.txt"
    if not path.exists():
        return []
    return [line.strip() for line in read_text(path).splitlines()]


def verify_source_class_lists() -> list[str]:
    """Check that labelImg's appended ids mean what CLASS_ID_MAP claims."""
    warnings: list[str] = []
    for set_name in SOURCE_SETS:
        names = read_classes_txt(set_name)
        if not names:
            warnings.append(f"{set_name}: classes.txt not found; appended ids could not be verified")
            continue

        if set_name == "set2":
            if names[:2] != list(CLASS_NAMES):
                raise SystemExit(
                    f"{set_name}/classes.txt: expected 0={CLASS_NAMES[0]}, 1={CLASS_NAMES[1]}, got {names[:2]}"
                )
            continue

        for class_id, expected_name in EXPECTED_LABELIMG_IDS[set_name].items():
            if class_id >= len(names) or names[class_id] != expected_name:
                actual = names[class_id] if class_id < len(names) else "<missing>"
                raise SystemExit(
                    f"{set_name}/classes.txt: id {class_id} is {actual!r}, expected {expected_name!r}. "
                    "Update CLASS_ID_MAP / EXPECTED_LABELIMG_IDS before rebuilding."
                )

        if names[:15] != [
            "dog",
            "person",
            "cat",
            "tv",
            "car",
            "meatballs",
            "marinara sauce",
            "tomato soup",
            "chicken noodle soup",
            "french onion soup",
            "chicken breast",
            "ribs",
            "pulled pork",
            "hamburger",
            "cavity",
        ]:
            warnings.append(
                f"{set_name}/classes.txt no longer starts with labelImg's placeholder classes; "
                "legacy 0/1 ids may need review"
            )
    return warnings


def read_v3_split() -> dict[str, str]:
    path = V3 / "split_manifest.csv"
    splits = {}
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            splits[Path(row["file"]).stem] = row["split"]
    return splits


def zip_member_bytes(set_name: str, member_name: str) -> bytes | None:
    archive = IMAGES / f"{set_name}.zip"
    if not archive.exists():
        return None
    with zipfile.ZipFile(archive) as z:
        for prefix in (f"{set_name}/", ""):
            try:
                return z.read(prefix + member_name)
            except KeyError:
                continue
    return None


def parse_label(text: str, label_path: str, class_map: dict[int, int]):
    """Parse YOLO txt. Return mapped rows [(class, cx, cy, w, h)], raw ids, OOB."""
    rows = []
    raw_ids = Counter()
    out_of_bounds = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 5:
            raise SystemExit(f"{label_path}:{lineno}: expected 5 columns, got {len(parts)}")
        try:
            cls_float = float(parts[0])
            cls_id = int(cls_float)
            if cls_float != cls_id:
                raise ValueError
            cx, cy, w, h = (float(x) for x in parts[1:])
        except ValueError as exc:
            raise SystemExit(f"{label_path}:{lineno}: invalid number(s): {line!r}") from exc
        if cls_id not in class_map:
            raise SystemExit(
                f"{label_path}:{lineno}: class id {cls_id} has no mapping for this set "
                f"(known: {sorted(class_map)}). Update CLASS_ID_MAP."
            )
        if not all(0.0 <= v <= 1.0 for v in (cx, cy, w, h)) or w <= 0 or h <= 0:
            raise SystemExit(
                f"{label_path}:{lineno}: invalid YOLO box {cx, cy, w, h}; "
                "expected cx,cy,w,h in [0,1] with w,h > 0"
            )
        # Warn-level check only: labelImg can occasionally round a box a few
        # pixels past the image edge.
        if (cx - w / 2 < -1e-4 or cx + w / 2 > 1 + 1e-4 or
                cy - h / 2 < -1e-4 or cy + h / 2 > 1 + 1e-4):
            out_of_bounds.append((label_path, lineno, cls_id, cx, cy, w, h))
        rows.append((class_map[cls_id], cx, cy, w, h))
        raw_ids[cls_id] += 1
    return rows, dict(raw_ids), out_of_bounds


def parse_voc_label(xml_path: Path):
    """Parse PascalVOC xml. Return mapped rows, flags, OOB and the XML image size."""
    root = ET.parse(xml_path).getroot()
    size = root.find("size")
    if size is None:
        raise SystemExit(f"{xml_path}: missing <size>")
    width = int(float(size.findtext("width")))
    height = int(float(size.findtext("height")))
    if width <= 0 or height <= 0:
        raise SystemExit(f"{xml_path}: invalid <size> {width}x{height}")

    rows = []
    flags = Counter()
    out_of_bounds = []
    for obj in root.findall("object"):
        name = (obj.findtext("name") or "").strip()
        if name not in CLASS_TO_INDEX:
            raise SystemExit(
                f"{xml_path}: object class {name!r} is not one of {list(CLASS_NAMES)}"
            )
        box = obj.find("bndbox")
        if box is None:
            raise SystemExit(f"{xml_path}: object {name} has no <bndbox>")
        try:
            x1, y1, x2, y2 = (
                float(box.findtext(k)) for k in ("xmin", "ymin", "xmax", "ymax")
            )
        except (TypeError, ValueError) as exc:
            raise SystemExit(f"{xml_path}: invalid bndbox for {name}") from exc
        if x2 <= x1 or y2 <= y1:
            raise SystemExit(f"{xml_path}: non-positive box for {name}: {(x1, y1, x2, y2)}")

        if x1 < -1 or y1 < -1 or x2 > width + 1 or y2 > height + 1:
            out_of_bounds.append((str(xml_path), None, name, x1, y1, x2, y2))

        flags["difficult"] += int((obj.findtext("difficult") or "0").strip() == "1")
        flags["truncated"] += int((obj.findtext("truncated") or "0").strip() == "1")
        cx = ((x1 + x2) / 2) / width
        cy = ((y1 + y2) / 2) / height
        w = (x2 - x1) / width
        h = (y2 - y1) / height
        if not all(0.0 <= v <= 1.0 for v in (cx, cy, w, h)) or w <= 0 or h <= 0:
            raise SystemExit(f"{xml_path}: box for {name} normalises outside [0,1]")
        rows.append((CLASS_TO_INDEX[name], cx, cy, w, h))
    return rows, dict(flags), out_of_bounds, (width, height)


def collect_label_candidates(set_name: str, stem: str):
    """Read the available txt/xml labels for one image and summarise them."""
    candidates: dict[str, dict] = {}
    txt_path = IMAGES / set_name / f"{stem}.txt"
    if txt_path.exists():
        rows, raw_ids, oob = parse_label(
            read_text(txt_path), str(txt_path), CLASS_ID_MAP[set_name]
        )
        candidates["txt"] = {
            "format": "txt",
            "path": txt_path,
            "mtime_ns": txt_path.stat().st_mtime_ns,
            "rows": rows,
            "raw_ids": raw_ids,
            "flags": {},
            "out_of_bounds": oob,
            "voc_size": None,
        }

    xml_path = IMAGES / set_name / f"{stem}.xml"
    if xml_path.exists():
        rows, flags, oob, voc_size = parse_voc_label(xml_path)
        candidates["xml"] = {
            "format": "xml",
            "path": xml_path,
            "mtime_ns": xml_path.stat().st_mtime_ns,
            "rows": rows,
            "raw_ids": {},
            "flags": flags,
            "out_of_bounds": oob,
            "voc_size": voc_size,
        }
    return candidates


def image_size_from_bytes(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        return im.size


def force_train_validation(items: list[dict]) -> None:
    names = {item["stem"] for item in items if item["set"] == "set4"}
    for stem in sorted(SET4_FORCE_TRAIN):
        if stem not in names:
            raise SystemExit(f"set4 force-train image {stem} not found; check the source data")


def check_v3_class_consistency(items: list[dict]) -> tuple[bool, list[dict]]:
    """Compare v4 class counts with the older v3 labels.

    v4 intentionally prefers newer XML labels for set1-3, so differences here
    are expected where the user added boxes or re-classified cars after v3.
    """
    mismatches = []
    for item in items:
        if item["set"] not in KEEP_V3_SPLIT_SETS:
            continue
        split = item["split"]
        old_path = V3 / "labels" / split / f"{item['stem']}.txt"
        if not old_path.exists():
            mismatches.append({"file": item["name"], "reason": "missing v3 label"})
            continue
        old_rows, _, _ = parse_label(read_text(old_path), str(old_path), {0: 0, 1: 1})
        old = Counter(r[0] for r in old_rows)
        new = Counter(r[0] for r in item["rows"])
        if old != new:
            mismatches.append({
                "file": item["name"],
                "set": item["set"],
                "v3_counts": dict(sorted(old.items())),
                "v4_counts": dict(sorted(new.items())),
            })
    return not mismatches, mismatches


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="delete an existing dataset_yolov5_v4 first")
    args = parser.parse_args()

    if OUT.exists():
        if not args.force:
            raise SystemExit(f"{OUT} already exists; pass --force to rebuild it")
        shutil.rmtree(OUT)

    warnings = verify_source_class_lists()
    warnings.append(
        "Source labelImg classes.txt files still contain the placeholder classes "
        "(dog/person/cat/...); labels in v4 are normalised to 0/1."
    )

    v3_split = read_v3_split()
    items: list[dict] = []
    restored_from_zip: list[str] = []
    bg_images: list[str] = []
    out_of_bounds: list = []
    label_format_conflicts: list[dict] = []
    xml_difficult_objects: list[dict] = []

    for set_name in SOURCE_SETS:
        set_dir = IMAGES / set_name
        if not set_dir.exists():
            raise SystemExit(f"missing source folder: {set_dir}")

        image_files = sorted(p for p in set_dir.iterdir() if p.suffix.lower() in IMAGE_EXTS)
        stems_seen = set()

        def add_item(
            stem: str,
            image_path: Path | None,
            candidates: dict[str, dict],
            image_bytes: bytes | None = None,
            image_name: str | None = None,
        ):
            if stem in stems_seen:
                raise SystemExit(f"duplicate image stem in {set_name}: {stem}")
            stems_seen.add(stem)

            # Latest modification wins. max() keeps the first maximum, and
            # candidates were inserted txt first, so a tie prefers txt.
            chosen = max(candidates.values(), key=lambda c: c["mtime_ns"]) if candidates else None
            if chosen is None:
                rows, raw_ids, flags, label_source = [], {}, {}, "empty"
            else:
                rows = chosen["rows"]
                raw_ids = chosen["raw_ids"]
                flags = chosen["flags"]
                label_source = chosen["format"]
                out_of_bounds.extend(chosen["out_of_bounds"])

            if not rows:
                bg_images.append(f"{set_name}/{stem}")

            name = image_name or (image_path.name if image_path is not None else f"{stem}.jpg")
            if image_path is not None:
                with Image.open(image_path) as im:
                    actual_size = im.size
            else:
                actual_size = image_size_from_bytes(image_bytes)

            # The XML pixel boxes were drawn on the XML's declared image size.
            # Refuse to convert them if the image has since changed size.
            if chosen is not None and chosen["format"] == "xml" and chosen["voc_size"] != actual_size:
                raise SystemExit(
                    f"{set_name}/{stem}.xml declares size {chosen['voc_size']} but the image is {actual_size}"
                )

            candidates_summary = {}
            for fmt, candidate in candidates.items():
                cls_counts = Counter(r[0] for r in candidate["rows"])
                candidates_summary[fmt] = {
                    "boxes": len(candidate["rows"]),
                    "car_parked": cls_counts[0],
                    "car_illegal": cls_counts[1],
                    "mtime": datetime.fromtimestamp(
                        candidate["mtime_ns"] / 1_000_000_000
                    ).isoformat(timespec="seconds"),
                }

            if "txt" in candidates_summary and "xml" in candidates_summary:
                t = candidates_summary["txt"]
                x = candidates_summary["xml"]
                if (t["boxes"], t["car_parked"], t["car_illegal"]) != (
                    x["boxes"], x["car_parked"], x["car_illegal"]
                ):
                    label_format_conflicts.append({
                        "file": name,
                        "set": set_name,
                        "chosen": label_source,
                        "candidates": candidates_summary,
                    })

            if chosen is not None and chosen["format"] == "xml" and flags.get("difficult"):
                xml_difficult_objects.append({
                    "file": name,
                    "set": set_name,
                    "difficult": flags.get("difficult", 0),
                })

            items.append({
                "set": set_name,
                "stem": stem,
                "name": name,
                "image_path": image_path,
                "image_bytes": image_bytes,
                "rows": rows,
                "raw_ids": raw_ids,
                "label_source": label_source,
                "label_candidates": candidates_summary,
                "label_flags": flags,
                "width": actual_size[0],
                "height": actual_size[1],
                "restored_from_zip": image_path is None and image_bytes is not None,
            })

        # Normal image + optional label pairs in the folder.
        for image_path in image_files:
            stem = image_path.stem
            add_item(stem, image_path, collect_label_candidates(set_name, stem))

        # Labels without their image: recover the image from the set archive.
        # This is how set4/0318.jpg is restored (its .txt is in the folder).
        label_stems = {
            p.stem for p in set_dir.glob("*.txt") if p.name != "classes.txt"
        } | {p.stem for p in set_dir.glob("*.xml")}
        for stem in sorted(label_stems - {p.stem for p in image_files}):
            candidates = collect_label_candidates(set_name, stem)
            image_name = None
            data = None
            for ext in (".jpg", ".jpeg", ".png"):
                candidate = zip_member_bytes(set_name, f"{stem}{ext}")
                if candidate is not None:
                    image_name = f"{stem}{ext}"
                    data = candidate
                    break
            if data is None:
                raise SystemExit(
                    f"{set_name}/{stem} has labels but no image and no copy in {set_name}.zip"
                )
            restored_from_zip.append(f"{set_name}/{image_name}")
            add_item(stem, None, candidates, image_bytes=data, image_name=image_name)

    # Assign splits.
    for item in items:
        if item["set"] in KEEP_V3_SPLIT_SETS:
            split = v3_split.get(item["stem"])
            if split not in ("train", "val"):
                raise SystemExit(
                    f"{item['set']}/{item['stem']} is not in v3 split_manifest.csv; "
                    "update the split logic before adding new set1-3 images"
                )
            item["split"] = split
        else:
            item["split"] = None

    force_train_validation(items)

    set4_items = [i for i in items if i["set"] == "set4"]
    fixed = set(SET4_FORCE_TRAIN)
    bg = sorted(i["stem"] for i in set4_items if not i["rows"] and i["stem"] not in fixed)
    illegal = sorted(
        i["stem"] for i in set4_items
        if i["rows"] and any(r[0] == 1 for r in i["rows"]) and i["stem"] not in fixed
    )
    parked = sorted(
        i["stem"] for i in set4_items
        if i["rows"] and all(r[0] == 0 for r in i["rows"]) and i["stem"] not in fixed
    )
    mixed = sorted(
        i["stem"] for i in set4_items
        if i["rows"] and any(r[0] == 1 for r in i["rows"]) and any(r[0] == 0 for r in i["rows"])
    )

    needed = (SET4_VAL_BACKGROUND, SET4_VAL_ILLEGAL, SET4_VAL_PARKED)
    available = (len(bg), len(illegal), len(parked))
    if any(a < n for a, n in zip(available, needed)):
        raise SystemExit(
            f"set4 has too few candidates for the requested val split: available bg/illegal/parked="
            f"{available}, needed={needed}"
        )

    rng = random.Random(SET4_SEED)
    val_bg = set(rng.sample(bg, SET4_VAL_BACKGROUND))
    val_illegal = set(rng.sample(illegal, SET4_VAL_ILLEGAL))
    val_parked = set(rng.sample(parked, SET4_VAL_PARKED))
    val_set4 = val_bg | val_illegal | val_parked
    for item in set4_items:
        item["split"] = "val" if item["stem"] in val_set4 else "train"

    # Safety: every item must have a split; names must be unique.
    assert all(i["split"] in ("train", "val") for i in items)
    all_names = [i["name"] for i in items]
    if len(all_names) != len(set(all_names)):
        raise SystemExit("duplicate file names across source sets; cannot flatten into v4")

    v3_consistent, v3_mismatches = check_v3_class_consistency(items)
    if not v3_consistent:
        warnings.append(
            f"v4 label classes differ from v3 for {len(v3_mismatches)} image(s); "
            "this is expected because newer XML labels were used."
        )

    # Write dataset.
    for split in ("train", "val"):
        (OUT / "images" / split).mkdir(parents=True, exist_ok=True)
        (OUT / "labels" / split).mkdir(parents=True, exist_ok=True)

    manifest_rows = []
    counts = {split: Counter() for split in ("train", "val")}
    for item in items:
        split = item["split"]
        dst_img = OUT / "images" / split / item["name"]
        dst_lbl = OUT / "labels" / split / f"{item['stem']}.txt"
        if item["image_path"] is not None:
            shutil.copy2(item["image_path"], dst_img)
        else:
            dst_img.write_bytes(item["image_bytes"])
        lines = [
            f"{cls} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}\n"
            for cls, cx, cy, w, h in item["rows"]
        ]
        dst_lbl.write_text("".join(lines), encoding="utf-8")

        width, height = item["width"], item["height"]
        cls_counts = Counter(r[0] for r in item["rows"])
        manifest_rows.append({
            "file": item["name"],
            "source": item["set"],
            "split": split,
            "boxes": len(item["rows"]),
            "parked": cls_counts[0],
            "illegal": cls_counts[1],
            "width": width,
            "height": height,
        })
        counts[split]["images"] += 1
        counts[split]["background"] += int(not item["rows"])
        counts[split]["boxes"] += len(item["rows"])
        counts[split]["parked"] += cls_counts[0]
        counts[split]["illegal"] += cls_counts[1]

    manifest_rows.sort(key=lambda r: r["file"])
    with (OUT / "split_manifest.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["file", "source", "split", "boxes", "parked", "illegal", "width", "height"],
        )
        writer.writeheader()
        writer.writerows(manifest_rows)

    yaml_text = (
        f"path: {OUT.as_posix()}\n"
        "train: images/train\n"
        "val: images/val\n"
        "nc: 2\n"
        "names: ['car_parked', 'car_illegal']\n"
    )
    (OUT / "data.yaml").write_text(yaml_text, encoding="utf-8")

    # Independent read-back verification.
    for split in ("train", "val"):
        imgs = sorted((OUT / "images" / split).glob("*"))
        lbls = sorted((OUT / "labels" / split).glob("*.txt"))
        if len(imgs) != len(lbls):
            raise SystemExit(f"post-write check failed for {split}: {len(imgs)} images vs {len(lbls)} labels")
        if {p.stem for p in imgs} != {p.stem for p in lbls}:
            raise SystemExit(f"post-write check failed for {split}: image/label stems differ")

    raw_class_ids_by_set = {}
    label_sources_by_set = {}
    for s in SOURCE_SETS:
        raw = Counter()
        sources = Counter()
        for item in items:
            if item["set"] == s:
                raw.update(item["raw_ids"])
                sources[item["label_source"]] += 1
        raw_class_ids_by_set[s] = dict(sorted(raw.items()))
        label_sources_by_set[s] = dict(sorted(sources.items()))

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "output": str(OUT),
        "source_sets": list(SOURCE_SETS),
        "class_names": list(CLASS_NAMES),
        "class_id_map": {k: {str(a): b for a, b in v.items()} for k, v in CLASS_ID_MAP.items()},
        "mapping_note": (
            "0/1 are legacy ids. set1-3 legacy: 0=car_parked,1=car_illegal. "
            "set4 legacy (set4.zip classes.txt): 0=car_illegal,1=car_parked. "
            "15=car_illegal and 16=car_parked are the later labelImg ids."
        ),
        "label_source_policy": (
            "For set1-3 the newer of the PascalVOC xml and YOLO txt is used per image "
            "(file modification time). Ties prefer txt. XML class names map by name. "
            "set4 has txt labels only; unlabeled set4 images are background."
        ),
        "label_sources_by_set": label_sources_by_set,
        "sets": {
            s: {
                "images": sum(1 for i in items if i["set"] == s),
                "labeled": sum(1 for i in items if i["set"] == s and i["rows"]),
                "background": sum(1 for i in items if i["set"] == s and not i["rows"]),
                "label_sources": label_sources_by_set[s],
                "raw_class_ids": raw_class_ids_by_set[s],
            }
            for s in SOURCE_SETS
        },
        "split": {
            "v3_preserved_sets": list(KEEP_V3_SPLIT_SETS),
            "set4_seed": SET4_SEED,
            "set4_val_targets": {
                "background": SET4_VAL_BACKGROUND,
                "car_illegal": SET4_VAL_ILLEGAL,
                "car_parked": SET4_VAL_PARKED,
            },
            "set4_force_train": sorted(SET4_FORCE_TRAIN),
            "set4_val_images": sorted(val_set4),
            "set4_mixed_class_images": mixed,
        },
        "counts": {
            split: {
                "images": counts[split]["images"],
                "background": counts[split]["background"],
                "boxes": counts[split]["boxes"],
                "car_parked": counts[split]["parked"],
                "car_illegal": counts[split]["illegal"],
                "by_source": {
                    s: sum(1 for i in items if i["set"] == s and i["split"] == split)
                    for s in SOURCE_SETS
                },
            }
            for split in ("train", "val")
        },
        "total": {
            "images": sum(c["images"] for c in counts.values()),
            "background": sum(c["background"] for c in counts.values()),
            "boxes": sum(c["boxes"] for c in counts.values()),
        },
        "background_images": sorted(bg_images),
        "restored_from_zip": restored_from_zip,
        "out_of_bounds_boxes": out_of_bounds,
        "label_format_conflicts": label_format_conflicts,
        "xml_difficult_objects": xml_difficult_objects,
        "v3_class_consistency": {
            "ok": v3_consistent,
            "mismatches": v3_mismatches,
        },
        "warnings": warnings,
    }
    (OUT / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Built {OUT}")
    for split in ("train", "val"):
        c = counts[split]
        print(
            f"  {split}: images={c['images']} (background={c['background']}) "
            f"boxes={c['boxes']} parked={c['parked']} illegal={c['illegal']}"
        )
    print(f"  total images={sum(c['images'] for c in counts.values())} "
          f"background={sum(c['background'] for c in counts.values())}")
    for s in SOURCE_SETS:
        print(f"  {s} label sources: {label_sources_by_set[s]}")
    print(f"  set4 val images: {', '.join(sorted(val_set4))}")
    if restored_from_zip:
        print(f"  restored from zip: {', '.join(restored_from_zip)}")
    if label_format_conflicts:
        print(f"  XML/TXT class-count conflicts resolved by mtime: {len(label_format_conflicts)}")
    if xml_difficult_objects:
        print(f"  XML objects marked difficult (kept as normal YOLO boxes): {len(xml_difficult_objects)}")
    if out_of_bounds:
        print(f"  WARNING: {len(out_of_bounds)} box(es) extend past the image edge")
    for w in warnings:
        print(f"  WARNING: {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
