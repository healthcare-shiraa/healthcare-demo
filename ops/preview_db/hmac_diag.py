"""تشخيص مفتاح سجل التدقيق لقاعدة healthcare-preview. قراءة فقط، ولا يغيّر أي شرط إلزامي.

ما يُطبع: شكل السر (أطوال وأعلام نعم/لا ونوع الأحرف)، وأسماء الصيغ المجرَّبة، وعدد السجلات التي تطابق
كل صيغة ونطاقاتها، ونوع كاتب السجلات في كل نطاق. ما لا يُطبع أبدًا: المفتاح أو أي جزء منه أو بصمته،
وعناوين الاتصال، وقيم التوقيع (entry_hash / prev_hash).

الصيغ المجرَّبة كلها مشتقة من السر نفسه دون تعديله في GitHub:
  كما هو؛ بعد حذف المسافات ونهايات الأسطر من الطرفين؛ بعد حذف علامتي تنصيص محيطتين؛ بقراءة TOML
  (كما يقرأ Streamlit سطر الأسرار)؛ بعد حذف BOM. ويُجرَّب السر الاختياري PREVIEW_AUDIT_HMAC_KEY_LEGACY
  بالصيغ نفسها إن وُجد.

النتيجة وصف لما يمكن إثباته فقط: سجل لا تطابقه أي صيغة متاحة يبقى «غير مُثبت»، ولا يُعدّ سليمًا.
الشرط الإلزامي في preflight.py لم يتغير: السلسلة كاملة بمفتاح واحد.
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from collections import Counter

from common import Abort, Report, load_secrets, mask

from sqlalchemy import text  # noqa: E402

from hc.audit import GENESIS_HASH, compute_hash  # noqa: E402
from hc.db import make_engine  # noqa: E402

QUOTES = ('"', "'")


def shape(raw: str) -> list[tuple[str, str]]:
    """وصف شكل السر دون أي جزء من قيمته."""
    s = raw.strip()
    core = s[1:-1] if len(s) >= 2 and s[0] == s[-1] and s[0] in QUOTES else s
    kind = ("hex" if re.fullmatch(r"[0-9a-fA-F]+", core or "-") else
            "base64url" if re.fullmatch(r"[A-Za-z0-9_-]+", core or "-") else
            "base64" if re.fullmatch(r"[A-Za-z0-9+/=]+", core or "-") else "أخرى")
    return [
        ("الطول كما هو", str(len(raw))),
        ("الطول بعد حذف المسافات من الطرفين", str(len(s))),
        ("الطول بعد حذف علامتي التنصيص", str(len(core))),
        ("يبدأ وينتهي بعلامة تنصيص مزدوجة", _yn(len(s) >= 2 and s[0] == s[-1] == '"')),
        ("يبدأ وينتهي بعلامة تنصيص مفردة", _yn(len(s) >= 2 and s[0] == s[-1] == "'")),
        ("فيه علامة تنصيص في أي موضع", _yn(any(q in raw for q in QUOTES))),
        ("مسافة أو Tab في البداية/النهاية", _yn(raw[:1] in (" ", "\t") or raw[-1:] in (" ", "\t"))),
        ("مسافة أو Tab في الداخل", _yn(any(c in " \t" for c in s))),
        ("ينتهي بنهاية سطر (LF)", _yn(raw.endswith("\n"))),
        ("فيه CR", _yn("\r" in raw)),
        ("عدد نهايات الأسطر", str(raw.count("\n"))),
        ("فيه BOM", _yn("﻿" in raw)),
        ("فيه علامة = (سطر TOML كامل؟)", _yn("=" in raw and not re.fullmatch(r"[A-Za-z0-9+/]+=*", core))),
        ("فيه أحرف غير ASCII", _yn(any(ord(c) > 127 for c in raw))),
        ("نوع أحرف القيمة الداخلية", kind),
    ]


def _yn(b: bool) -> str:
    return "نعم" if b else "لا"


def variants(raw: str, label: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = [(f"{label}: كما هو", raw)]
    s = raw.strip()
    out.append((f"{label}: دون مسافات/نهايات أسطر في الطرفين", s))
    if len(s) >= 2 and s[0] == s[-1] and s[0] in QUOTES:
        out.append((f"{label}: دون علامتي التنصيص", s[1:-1]))
        out.append((f"{label}: دون علامتي التنصيص ثم دون مسافات", s[1:-1].strip()))
    for attempt in (f"k = {s}", s):  # قيمة TOML وحدها، أو سطر TOML كامل KEY = "…"
        try:
            d = tomllib.loads(attempt)
        except tomllib.TOMLDecodeError:
            continue
        vals = [v for v in d.values() if isinstance(v, str)]
        if len(vals) == 1:
            out.append((f"{label}: كما يقرؤه TOML/Streamlit", vals[0]))
            break
    if "﻿" in raw:
        out.append((f"{label}: دون BOM", raw.replace("﻿", "").strip()))
    seen, uniq = set(), []
    for name, v in out:
        if v and v not in seen:
            seen.add(v)
            uniq.append((name, v))
            mask(v)
    return uniq


def ranges(seqs: list[int]) -> str:
    if not seqs:
        return "—"
    seqs = sorted(seqs)
    parts, start, prev = [], seqs[0], seqs[0]
    for s in seqs[1:]:
        if s != prev + 1:
            parts.append(f"{start}–{prev}" if start != prev else f"{start}")
            start = s
        prev = s
    parts.append(f"{start}–{prev}" if start != prev else f"{start}")
    return "، ".join(parts)


def main() -> int:
    rep = Report("تشخيص مفتاح سجل التدقيق (قراءة فقط، لا يغيّر أي شرط)")
    try:
        sec = load_secrets()
    except Abort as e:
        rep.check("الأسرار موجودة", False, str(e))
        return rep.finish()

    # الهدف: نفس تحقق preflight (فرع healthcare-preview وليس الافتراضي) قبل أي اتصال بالقاعدة
    exp_branch = os.environ.get("EXPECTED_NEON_BRANCH", "healthcare-preview")
    if not (sec.is_local and os.environ.get("REHEARSAL") == "1"):
        from neon import Neon, project_id_hint
        try:
            t = Neon(os.environ.get("NEON_API_KEY", "")).locate(sec.host, project_id_hint())
        except Abort as e:
            rep.check("تحديد فرع Neon", False, sec.clean(e))
            return rep.finish()
        if not rep.check("الهدف فرع المعاينة وليس الافتراضي", t.branch_name == exp_branch and not t.branch_default,
                         f"branch={t.branch_name}, default={t.branch_default}"):
            return rep.finish()

    raw_main = os.environ["PREVIEW_AUDIT_HMAC_KEY"]
    raw_legacy = os.environ.get("PREVIEW_AUDIT_HMAC_KEY_LEGACY") or ""
    for name, value in shape(raw_main):
        rep.note(f"- شكل PREVIEW_AUDIT_HMAC_KEY — {name}: {value}")
    if raw_legacy:
        mask(raw_legacy)
        for name, value in shape(raw_legacy):
            rep.note(f"- شكل PREVIEW_AUDIT_HMAC_KEY_LEGACY — {name}: {value}")
    else:
        rep.note("- PREVIEW_AUDIT_HMAC_KEY_LEGACY غير موجود (اختياري)")

    cands = variants(raw_main, "PREVIEW_AUDIT_HMAC_KEY")
    if raw_legacy:
        cands += [c for c in variants(raw_legacy, "PREVIEW_AUDIT_HMAC_KEY_LEGACY") if c[1] not in {v for _, v in cands}]

    eng = make_engine(sec.admin_url)
    try:
        with eng.connect() as c:
            c.exec_driver_sql("SET TRANSACTION READ ONLY")
            rows = [dict(r) for r in c.execute(text("SELECT * FROM audit_log ORDER BY seq")).mappings()]
    except Exception as e:  # noqa: BLE001
        rep.check("قراءة سجل التدقيق", False, f"{type(e).__name__}: {sec.clean(e)}")
        return rep.finish()
    finally:
        eng.dispose()

    # البنية: الترقيم والروابط (لا تعتمد على المفتاح)
    gaps = [r["seq"] for i, r in enumerate(rows) if r["seq"] != i + 1]
    breaks = [r["seq"] for i, r in enumerate(rows)
              if r["prev_hash"] != (rows[i - 1]["entry_hash"] if i else GENESIS_HASH)]
    rep.note(f"\n**البنية:** {len(rows)} سجلًا؛ فجوات الترقيم: {ranges(gaps)}؛ روابط مقطوعة: {ranges(breaks)}")

    keys = [(name, v.encode("utf-8")) for name, v in cands]
    matched_by: dict[int, list[str]] = {r["seq"]: [] for r in rows}
    lines = ["", "| الصيغة | السجلات المطابقة | النطاق | كاتبو السجلات المطابقة |", "|---|---|---|---|"]
    for name, k in keys:
        hits = [r for r in rows if compute_hash(k, r) == r["entry_hash"]]
        for r in hits:
            matched_by[r["seq"]].append(name)
        actors = Counter(r["actor_type"] for r in hits)
        lines.append(f"| {name} | {len(hits)} من {len(rows)} | {ranges([r['seq'] for r in hits])} |"
                     f" {', '.join(f'{a}={n}' for a, n in sorted(actors.items())) or '—'} |")
        print(f"[DIAG] {name}: {len(hits)}/{len(rows)} — {ranges([r['seq'] for r in hits])}", flush=True)
    rep.notes += lines

    unproven = [s for s, names in matched_by.items() if not names]
    un_actors = Counter(r["actor_type"] for r in rows if r["seq"] in set(unproven))
    rep.note(f"\n**ما يمكن إثباته بالمفاتيح المتاحة:** {len(rows) - len(unproven)} من {len(rows)} سجلًا.")
    rep.note(f"**غير مُثبت (لا تطابقه أي صيغة):** {len(unproven)} سجلًا؛ النطاق: {ranges(unproven)}"
             + (f"؛ كاتبوها: {', '.join(f'{a}={n}' for a, n in sorted(un_actors.items()))}" if unproven else ""))
    rep.note("السجل غير المُثبت لا يُعدّ سليمًا. هذا التشخيص لا يغيّر شرط preflight: السلسلة كاملة بمفتاح واحد.")
    print(f"[DIAG] unproven: {len(unproven)} — {ranges(unproven)}", flush=True)
    rep.write_summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
