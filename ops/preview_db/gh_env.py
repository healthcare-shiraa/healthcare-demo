"""يتحقق أن بيئة الموافقة في GitHub تتطلب مراجِعًا فعلًا، وأن بيئة الأسرار مقصورة على فروع محددة.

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


_OPEN = urllib.request.urlopen


def get_env(repo: str, name: str, token: str | None, suffix: str = "") -> dict | None:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "preview-db-upgrade"}
    for auth in ([f"Bearer {token}"] if token else []) + [None]:
        h = dict(headers, **({"Authorization": auth} if auth else {}))
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/environments/{name}{suffix}",
                                     headers=h)
        try:
            with _OPEN(req, timeout=30) as r:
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

    secrets_env = os.environ.get("SECRETS_ENVIRONMENT", "healthcare-preview")
    main_env = get_env(repo, secrets_env, os.environ.get("GITHUB_TOKEN"))
    allowed = {b.strip() for b in (os.environ.get("REQUIRED_BRANCHES") or "").split(",") if b.strip()}
    if not allowed:
        if main_env is not None and not main_env.get("deployment_branch_policy"):
            rep.warn("بيئة الأسرار غير مقيدة بفرع", "يُنصح بقصر healthcare-preview على الفرع ops/preview-db-upgrade")
        return rep.finish()

    # شرط إلزامي: بيئة الأسرار مقصورة على فروع بأسمائها الحرفية (لا أنماط ولا «الفروع المحمية»)، كلها من المسموح
    policy = (main_env or {}).get("deployment_branch_policy") or {}
    custom = bool(policy.get("custom_branch_policies")) and not policy.get("protected_branches")
    names: list[str] = []
    if custom:
        data = get_env(repo, secrets_env, os.environ.get("GITHUB_TOKEN"), "/deployment-branch-policies?per_page=100") or {}
        names = [(b.get("name"), b.get("type", "branch")) for b in data.get("branch_policies", [])]
    branches = sorted(n for n, t in names if t == "branch")
    bad = sorted(f"{n} ({t})" for n, t in names if t != "branch" or n not in allowed or any(c in n for c in "*?[]"))
    current = os.environ.get("GITHUB_REF_NAME", "")
    rep.check(f"بيئة «{secrets_env}» مقصورة على فروع محددة بالاسم", custom and bool(branches) and not bad,
              ("مقصورة على: " + ", ".join(branches)) if custom and branches and not bad else
              ("غير مقيدة: Settings ← Environments ← " + secrets_env + " ← Deployment branches ← Selected branches ← "
               + " و ".join(sorted(allowed))) if not custom else
              ("فروع غير مسموحة أو أنماط: " + ", ".join(bad)) if bad else "لا فروع في القائمة")
    rep.check("الفرع الحالي ضمن الفروع المسموحة", current in branches, current or "—")
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())
