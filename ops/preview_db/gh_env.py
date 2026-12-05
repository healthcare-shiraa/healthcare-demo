"""يتحقق أن بيئة الموافقة في GitHub تتطلب مراجِعًا فعلًا.

GitHub ينشئ أي بيئة يذكرها الـ workflow تلقائيًا بلا حماية إن لم تكن موجودة، فبدون هذا الفحص قد تمر خطوة
«الموافقة» دون أن يوافق أحد. يقرأ إعدادات البيئة عبر GitHub API (قراءة فقط).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from common import Report


def get_env(repo: str, name: str, token: str | None) -> dict | None:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "preview-db-upgrade"}
    for auth in ([f"Bearer {token}"] if token else []) + [None]:
        h = dict(headers, **({"Authorization": auth} if auth else {}))
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/environments/{name}", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (401, 403) and auth:
                continue
            raise
    return None


def main() -> int:
    rep = Report("حماية الموافقة اليدوية")
    repo = os.environ["GITHUB_REPOSITORY"]
    name = os.environ.get("APPROVAL_ENVIRONMENT", "healthcare-preview-approval")
    data = get_env(repo, name, os.environ.get("GITHUB_TOKEN"))
    if data is None:
        rep.check(f"بيئة «{name}» موجودة", False, "أنشئيها في Settings ← Environments مع Required reviewers")
        return rep.finish()
    rules = data.get("protection_rules") or []
    reviewers = [r for rule in rules if rule.get("type") == "required_reviewers" for r in rule.get("reviewers", [])]
    who = [(r.get("reviewer") or {}).get("login") or (r.get("reviewer") or {}).get("slug") for r in reviewers]
    rep.check(f"بيئة «{name}» تتطلب موافقة مراجِع", bool(reviewers), ", ".join(filter(None, who)) or "لا مراجعين")
    if any(rule.get("prevent_self_review") for rule in rules):
        rep.warn("Prevent self-review مفعّل", "إن كنتِ المراجِعة الوحيدة فلن تستطيعي الموافقة على تشغيل بدأ باسمك")

    main_env = get_env(repo, os.environ.get("SECRETS_ENVIRONMENT", "healthcare-preview"), os.environ.get("GITHUB_TOKEN"))
    if main_env is not None and not main_env.get("deployment_branch_policy"):
        rep.warn("بيئة الأسرار غير مقيدة بفرع", "يُنصح بقصر healthcare-preview على الفرع ops/preview-db-upgrade")
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())
