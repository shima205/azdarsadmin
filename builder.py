#!/usr/bin/env python3
"""
تبدیل اکسل کارت‌های مرور به بسته‌های JSON + index.json
هم به‌صورت کتابخانه (برای پنل مدیریت) و هم به‌صورت دستور خط فرمان:

    python builder.py --src excel --out dist
"""
import argparse, hashlib, json, os, sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from openpyxl import load_workbook

COLUMNS = ["id", "grade", "track", "subject", "chapter", "type",
           "front", "back", "difficulty", "image"]
REQUIRED = ["id", "grade", "subject", "chapter", "type", "front", "back", "difficulty"]
TYPES = {"تعریف", "فرمول", "سؤال", "نکته"}
TRACKS = {"", "ریاضی", "تجربی", "انسانی"}
SCHEMA_VERSION = 1


@dataclass
class BuildResult:
    errors: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    packs: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors


def norm(v):
    """ي/ك عربی ← ی/ک فارسی، حذف نشانه‌های جهت و فاصله‌های اضافی."""
    if v is None:
        return ""
    s = str(v).replace("\u064A", "\u06CC").replace("\u0643", "\u06A9")
    s = s.replace("\u200f", "").replace("\u200e", "")
    return "\n".join(line.strip() for line in s.strip().splitlines())


def to_int(v):
    try:
        return int(float(str(v).strip()))
    except (ValueError, TypeError):
        return None


def atomic_write(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, path)


def read_pack(path, errors):
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb["Cards"] if "Cards" in wb.sheetnames else wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception:
        errors.append(f"{path.name}: فایل اکسل قابل خواندن نیست (خراب است یا فرمت درستی ندارد)")
        return []
    if not rows:
        errors.append(f"{path.name}: شیت خالی است")
        return []
    header = [norm(h).lower() for h in rows[0]]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        errors.append(f"{path.name}: ستون‌های ضروری وجود ندارد: {', '.join(missing)}")
        return []
    idx = {c: header.index(c) for c in COLUMNS if c in header}
    cards = []
    for n, row in enumerate(rows[1:], start=2):
        if row is None or all(c in (None, "") for c in row):
            continue
        g = lambda c: norm(row[idx[c]]) if c in idx and idx[c] < len(row) else ""
        card = {c: g(c) for c in COLUMNS}
        if card["id"].lower().startswith("example"):
            continue  # ردیف نمونه
        where = f"{path.name} ردیف {n}"
        for c in REQUIRED:
            if not card[c]:
                errors.append(f"{where}: ستون «{c}» خالی است")
        grade = to_int(card["grade"])
        if grade is None or not 4 <= grade <= 12:
            errors.append(f"{where}: پایه باید عددی از ۴ تا ۱۲ باشد (مقدار: {card['grade']!r})")
        diff = to_int(card["difficulty"])
        if diff is None or not 1 <= diff <= 3:
            errors.append(f"{where}: دشواری باید ۱ تا ۳ باشد (مقدار: {card['difficulty']!r})")
        if card["type"] and card["type"] not in TYPES:
            errors.append(f"{where}: نوع «{card['type']}» مجاز نیست؛ یکی از {', '.join(sorted(TYPES))}")
        if card["track"] not in TRACKS:
            errors.append(f"{where}: رشته «{card['track']}» مجاز نیست")
        if card["track"] and grade is not None and grade < 10:
            errors.append(f"{where}: رشته فقط برای پایه ۱۰ تا ۱۲ معنی دارد")
        card["grade"], card["difficulty"] = grade, diff
        card["image"] = card["image"] or None
        card["track"] = card["track"] or None
        cards.append(card)
    return cards


def build(src, out=None, base_url="packs/", write=True) -> BuildResult:
    """همه‌ی .xlsx های src را اعتبارسنجی می‌کند؛ با write=True بسته‌ها و index.json را در out می‌نویسد."""
    src = Path(src)
    res = BuildResult()
    files = sorted(p for p in src.glob("*.xlsx") if not p.name.startswith("~$"))
    packs, seen = {}, {}
    for f in files:
        cards = read_pack(f, res.errors)
        for c in cards:
            if c["id"] in seen:
                res.errors.append(f"{f.name}: شناسه تکراری «{c['id']}» (قبلاً در {seen[c['id']]})")
            seen[c["id"]] = f.name
        packs[f.stem] = cards
    if res.errors:
        return res

    old = {}
    if write:
        out = Path(out)
        (out / "packs").mkdir(parents=True, exist_ok=True)
        idx_path = out / "index.json"
        if idx_path.exists():
            try:
                old = {p["id"]: p for p in json.loads(idx_path.read_text("utf-8")).get("packs", [])}
            except Exception:
                old = {}

    index = []
    for pid, cards in packs.items():
        body = json.dumps(cards, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        prev = old.get(pid)
        version = 1 if not prev else prev["version"] + (0 if prev["sha256"] == digest else 1)
        text = json.dumps({"id": pid, "version": version, "cards": cards}, ensure_ascii=False, indent=1)
        if write:
            atomic_write(out / "packs" / f"{pid}.json", text)
        index.append({
            "id": pid, "version": version, "sha256": digest, "count": len(cards),
            "grades": sorted({c["grade"] for c in cards}),
            "subjects": sorted({c["subject"] for c in cards}),
            "url": f"{base_url}{pid}.json", "size": len(text.encode("utf-8")),
        })
        status = "جدید" if not prev else ("به‌روز شد" if version != prev["version"] else "بدون تغییر")
        res.lines.append(f"{pid}: {len(cards)} کارت، نسخه {version} ({status})")

    if write:
        for p in (out / "packs").glob("*.json"):
            if p.stem not in packs:
                p.unlink(missing_ok=True)
                res.lines.append(f"{p.stem} حذف شد")
        atomic_write(out / "index.json", json.dumps({
            "schema": SCHEMA_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "packs": index,
        }, ensure_ascii=False, indent=1))
    res.packs = index
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="excel")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--base-url", default="packs/", help="پیشوند آدرس بسته‌ها در index.json")
    a = ap.parse_args()
    if not list(Path(a.src).glob("*.xlsx")):
        sys.exit(f"هیچ فایل .xlsx در {a.src} پیدا نشد")
    res = build(a.src, a.out, a.base_url)
    if res.errors:
        print(f"❌ {len(res.errors)} خطا؛ هیچ خروجی ساخته نشد:\n")
        print("\n".join(" - " + e for e in res.errors))
        sys.exit(1)
    for l in res.lines:
        print("✓", l)
    print(f"\nindex.json ساخته شد ({len(res.packs)} بسته) ← {a.out}")


if __name__ == "__main__":
    main()
