"""المرحلة 1: نسخة احتياطية من healthcare-preview، ثم فرع healthcare-preview-v2 منه، وفيه قاعدة «healthcare» فارغة.

    python ops/preview_db/v2_neon.py plan     (قراءة فقط: الهدف والشروط، ولا يغيّر شيئًا)
    python ops/preview_db/v2_neon.py create   (بعد الموافقة: الكتابات الثلاث في Neon فقط)
    python ops/preview_db/v2_neon.py verify   (قراءة فقط)

كل ما يُنشأ إضافة: فرع نسخة احتياطية، وفرع جديد بحوسبة، وقاعدة جديدة فيه. لا يُعدَّل فرع المعاينة ولا الإنتاج،
ولا يُقرأ الإنتاج. لا يُطبع مضيف ولا كلمة سر (استجابة إنشاء الفرع تحوي عناوين اتصال: تُخفى ولا تُستعمل).
"""
from __future__ import annotations

import os
import sys

from common import ADMIN_USER, Abort, Report, load_secrets, set_output
from neon import Neon, project_id_hint
from v2 import SOURCE_BRANCH, SOURCE_PREFIX, V2_BRANCH, V2_DATABASE


def main(cmd: str, opener=None) -> int:
    rep = Report({"plan": "المرحلة 1: الخطة (قراءة فقط)", "create": "المرحلة 1: إنشاء الفرع والقاعدة",
                  "verify": "المرحلة 1: التحقق"}[cmd])
    sec = None
    try:
        sec = load_secrets(SOURCE_PREFIX, "healthcare-preview")
        neon = Neon(os.environ.get("NEON_API_KEY", ""), opener=opener)
        s = neon.locate(sec.host, project_id_hint())
        if not rep.check("المصدر فرع المعاينة الحالي وليس الافتراضي (الإنتاج)",
                         s.branch_name == SOURCE_BRANCH and not s.branch_default,
                         f"branch={s.branch_name}, id={s.branch_id}, default={s.branch_default}"):
            return rep.finish()
        pinned = (os.environ.get("EXPECTED_SOURCE_BRANCH_ID") or "").strip()
        if not rep.check("معرّف فرع المعاينة هو المعرّف المؤكد", not pinned or s.branch_id == pinned,
                         f"المتوقع {pinned or '—'}"):
            return rep.finish()
        existing = neon.find_branch(s.project_id, V2_BRANCH)

        if cmd == "plan":
            rep.check(f"لا يوجد فرع باسم {V2_BRANCH} بعد", existing is None,
                      "غير موجود" if existing is None else f"موجود (id={existing['id']}): لا شيء يُنشأ")
            rep.note(f"سيُنشأ بعد الموافقة: (1) فرع نسخة احتياطية من {SOURCE_BRANCH} بلا حوسبة؛ "
                     f"(2) الفرع {V2_BRANCH} ابنًا لـ {SOURCE_BRANCH} بحوسبة قراءة وكتابة؛ "
                     f"(3) القاعدة «{V2_DATABASE}» فيه بمالكها {ADMIN_USER}. لا شيء غير ذلك.")
            return rep.finish()

        if cmd == "create":
            if not rep.check(f"لا يوجد فرع باسم {V2_BRANCH} بعد", existing is None,
                             "غير موجود" if existing is None else f"موجود (id={existing['id']}): توقف دون تغيير"):
                return rep.finish()
            run = os.environ.get("GITHUB_RUN_ID", "local")
            attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
            bname = f"backup-{SOURCE_BRANCH}-before-v2-{run}-{attempt}"
            b = neon.create_backup(s, bname)
            if not rep.check("1. النسخة الاحتياطية من فرع المعاينة", b.get("parent_id") == s.branch_id,
                             f"{bname} (id={b.get('id')}, created_at={b.get('created_at')})"):
                return rep.finish()
            set_output("backup_branch_id", b["id"])
            v2 = neon.create_child_branch(s, V2_BRANCH)
            rep.check(f"2. الفرع {V2_BRANCH}", v2.get("parent_id") == s.branch_id and not v2.get("default"),
                      f"id={v2.get('id')}, created_at={v2.get('created_at')}")
            if rep.failed:
                return rep.finish()
            neon.create_database(s.project_id, v2["id"], V2_DATABASE, ADMIN_USER)
            existing = neon.branch(s.project_id, v2["id"])

        # verify (وبعد create مباشرة)
        if not rep.check(f"الفرع {V2_BRANCH} موجود", existing is not None):
            return rep.finish()
        v2 = neon.branch(s.project_id, existing["id"])
        rep.check("ابن مباشر لفرع المعاينة، وليس الافتراضي",
                  v2.get("parent_id") == s.branch_id and not (v2.get("default") or v2.get("primary")),
                  f"parent={v2.get('parent_id')}")
        dbs = {d.get("name"): d.get("owner_name") for d in neon.databases(s.project_id, v2["id"])}
        rep.check(f"القاعدة «{V2_DATABASE}» موجودة ومالكها {ADMIN_USER}", dbs.get(V2_DATABASE) == ADMIN_USER,
                  f"owner={dbs.get(V2_DATABASE)}")
        eps = neon.endpoints(s.project_id, v2["id"])
        rep.check("للفرع حوسبة قراءة وكتابة", any(e.get("type") == "read_write" for e in eps),
                  ", ".join(e.get("type", "?") for e in eps) or "لا حوسبة")
        set_output("v2_branch_id", v2["id"])
        rep.note(f"الخطوة التالية (يدويًا منك في Neon Console): فرع {V2_BRANCH} ← Roles ← {sec.app_user} ← Reset password،"
                 f" ثم أسرار GitHub الجديدة PREVIEW_V2_* بعنوانين لقاعدة «{V2_DATABASE}».")
    except Abort as e:
        rep.check("Neon", False, sec.clean(e) if sec else str(e))
    return rep.finish()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("plan", "create", "verify"):
        sys.exit("الاستخدام: v2_neon.py plan|create|verify")
    sys.exit(main(sys.argv[1]))
