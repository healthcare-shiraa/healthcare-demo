"""النسخة الاحتياطية في Neon: فرع جديد من healthcare-preview بحالته الحالية (بلا حوسبة).

    python ops/preview_db/backup.py create   (يتطلب PREVIEW_BRANCH_ID من فحص ما قبل التحديث)
    python ops/preview_db/backup.py verify   (يتطلب BACKUP_BRANCH_ID)

الاستعادة عند الحاجة من واجهة Neon: Branches ← healthcare-preview ← Restore من هذا الفرع،
أو توجيه التطبيق إلى فرع النسخة. لا يُغيّر هذا السكربت فرع المعاينة نفسه.
"""
from __future__ import annotations

import os
import sys

from common import Abort, Report, load_secrets, set_output
from neon import Neon, project_id_hint


def main(cmd: str) -> int:
    rep = Report("النسخة الاحتياطية (Neon)" if cmd == "create" else "التحقق من وجود النسخة الاحتياطية")
    exp_branch = os.environ.get("EXPECTED_NEON_BRANCH", "healthcare-preview")
    sec = None
    try:
        sec = load_secrets()
        neon = Neon(os.environ.get("NEON_API_KEY", ""))
        t = neon.locate(sec.host, project_id_hint())
        same = (t.branch_id == os.environ.get("PREVIEW_BRANCH_ID") and t.branch_name == exp_branch
                and not t.branch_default)
        rep.check("الهدف هو فرع المعاينة نفسه الذي فُحص", same, f"branch={t.branch_name}")
        if not same:
            return rep.finish()

        if cmd == "create":
            run = os.environ.get("GITHUB_RUN_ID", "local")
            attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
            name = f"backup-{exp_branch}-before-schema-{run}-{attempt}"
            b = neon.create_backup(t, name)
            ok = b.get("parent_id") == t.branch_id and b.get("name") == name
            rep.check("أُنشئ فرع النسخة الاحتياطية من فرع المعاينة", ok,
                      f"{name} (id={b.get('id')}, created_at={b.get('created_at')})")
            if ok:
                set_output("backup_branch_id", b["id"])
                set_output("backup_branch_name", name)
                rep.note(f"نقطة الاستعادة: الفرع `{name}` في مشروع Neon نفسه، أُنشئ {b.get('created_at')}.")
        else:
            bid = os.environ.get("BACKUP_BRANCH_ID", "")
            b = neon.branch(t.project_id, bid) if bid else {}
            rep.check("فرع النسخة الاحتياطية موجود ومصدره فرع المعاينة",
                      bool(b) and b.get("parent_id") == t.branch_id, f"{b.get('name')} (id={bid})")
    except Abort as e:
        rep.check("Neon", False, sec.clean(e) if sec else str(e))
    return rep.finish()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("create", "verify"):
        sys.exit("الاستخدام: backup.py create|verify")
    sys.exit(main(sys.argv[1]))
