"""Neon API: تحديد الفرع الذي يخدم عنوان الاتصال، وإنشاء فرع نسخة احتياطية منه.

لا يُطبع مفتاح Neon ولا اسم المضيف. الطلبات الوحيدة التي تغيّر شيئًا في Neon: إنشاء فرع النسخة الاحتياطية
(إضافة فرع جديد بلا حوسبة؛ لا يمس الفرع الأصلي ولا بياناته).
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from common import Abort, mask

API = "https://console.neon.tech/api/v2"


@dataclass
class Target:
    project_id: str
    branch_id: str
    branch_name: str
    branch_default: bool
    endpoint_type: str


class Neon:
    def __init__(self, api_key: str, opener=None):
        if not api_key:
            raise Abort("السر NEON_API_KEY غير موجود في بيئة GitHub «healthcare-preview»")
        mask(api_key)
        self._key = api_key
        self._open = opener or urllib.request.urlopen

    def req(self, method: str, path: str, body: dict | None = None, *, tries: int = 5):
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(tries):
            r = urllib.request.Request(API + path, data=data, method=method, headers={
                "Authorization": f"Bearer {self._key}", "Accept": "application/json",
                "Content-Type": "application/json", "User-Agent": "preview-db-upgrade"})
            try:
                with self._open(r, timeout=30) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                # 423: عملية أخرى جارية على المشروع؛ 429/5xx: مؤقت
                if e.code in (423, 429, 500, 502, 503, 504) and attempt < tries - 1:
                    time.sleep(3 * (attempt + 1))
                    continue
                route = path.split("?")[0]
                raise NeonHTTPError(e.code, f"Neon API {method} {route}: HTTP {e.code}") from None
            except urllib.error.URLError as e:
                if attempt < tries - 1:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise Abort(f"تعذر الوصول إلى Neon API: {type(e.reason).__name__}") from None
        raise Abort("Neon API: استُنفدت المحاولات")

    # ---------------------------------------------------------------- اكتشاف المشروع والفرع
    def _project_ids(self, explicit: str | None) -> list[str]:
        if explicit:
            return [explicit]
        ids: list[str] = []
        try:
            ids += [p["id"] for p in self.req("GET", "/projects?limit=400").get("projects", [])]
        except NeonHTTPError:
            pass
        try:
            orgs = self.req("GET", "/users/me/organizations").get("organizations", [])
        except NeonHTTPError:
            orgs = []
        for o in orgs:
            q = urllib.parse.urlencode({"limit": 400, "org_id": o["id"]})
            try:
                ids += [p["id"] for p in self.req("GET", f"/projects?{q}").get("projects", [])]
            except NeonHTTPError:
                pass
        if not ids:
            raise Abort("مفتاح Neon لا يرى أي مشروع. أضيفي متغير GitHub «NEON_PROJECT_ID» لبيئة healthcare-preview"
                        " أو استخدمي مفتاحًا يملك الوصول إلى مشروع المعاينة")
        return list(dict.fromkeys(ids))

    def locate(self, host: str, project_id: str | None = None) -> Target:
        """يجد الفرع الذي تخدمه حوسبة هذا المضيف بالضبط."""
        for pid in self._project_ids(project_id):
            try:
                eps = self.req("GET", f"/projects/{pid}/endpoints").get("endpoints", [])
            except NeonHTTPError:
                continue
            ep_id = host.split(".")[0]
            for ep in eps:
                # معرّف الحوسبة هو أول جزء من اسم المضيف (ep-…)، وقد يختلف باقي الاسم بين صيغ العناوين
                if ep.get("host") == host or (ep_id.startswith("ep-") and ep.get("id") == ep_id):
                    b = self.req("GET", f"/projects/{pid}/branches/{ep['branch_id']}")["branch"]
                    return Target(project_id=pid, branch_id=b["id"], branch_name=b.get("name", ""),
                                  branch_default=bool(b.get("default") or b.get("primary")),
                                  endpoint_type=ep.get("type", ""))
        raise Abort("لم يُعثر في Neon على حوسبة تطابق مضيف عنوان الاتصال (تحققي من أن العنوان مباشر بلا -pooler،"
                    " وأن مفتاح Neon يملك الوصول إلى مشروع المعاينة)")

    def branch(self, project_id: str, branch_id: str) -> dict:
        return self.req("GET", f"/projects/{project_id}/branches/{branch_id}")["branch"]

    # ---------------------------------------------------------------- النسخة الاحتياطية
    def create_backup(self, t: Target, name: str, *, timeout_s: int = 600) -> dict:
        res = self.req("POST", f"/projects/{t.project_id}/branches",
                       {"branch": {"parent_id": t.branch_id, "name": name}})
        branch = res["branch"]
        self.wait_operations(t.project_id, [op["id"] for op in res.get("operations", [])], timeout_s)
        return self.branch(t.project_id, branch["id"])

    # ---------------------------------------------------------------- فرع المعاينة الجديد (v2)
    def find_branch(self, project_id: str, name: str) -> dict | None:
        branches = self.req("GET", f"/projects/{project_id}/branches").get("branches", [])
        hits = [b for b in branches if b.get("name") == name]
        if len(hits) > 1:
            raise Abort(f"يوجد أكثر من فرع باسم {name} في المشروع")
        return hits[0] if hits else None

    def create_child_branch(self, t: Target, name: str, *, timeout_s: int = 600) -> dict:
        """فرع ابن لفرع t مع حوسبة قراءة وكتابة. الاستجابة تحوي عناوين اتصال بكلمات سر: لا تُطبع ولا تُعاد."""
        res = self.req("POST", f"/projects/{t.project_id}/branches",
                       {"branch": {"parent_id": t.branch_id, "name": name},
                        "endpoints": [{"type": "read_write"}]})
        for c in res.get("connection_uris") or []:
            mask(c.get("connection_uri"))
            mask((c.get("connection_parameters") or {}).get("password"))
        branch = res["branch"]
        self.wait_operations(t.project_id, [op["id"] for op in res.get("operations", [])], timeout_s)
        return self.branch(t.project_id, branch["id"])

    def databases(self, project_id: str, branch_id: str) -> list[dict]:
        return self.req("GET", f"/projects/{project_id}/branches/{branch_id}/databases").get("databases", [])

    def create_database(self, project_id: str, branch_id: str, name: str, owner: str, *,
                        timeout_s: int = 300) -> None:
        res = self.req("POST", f"/projects/{project_id}/branches/{branch_id}/databases",
                       {"database": {"name": name, "owner_name": owner}})
        self.wait_operations(project_id, [op["id"] for op in res.get("operations", [])], timeout_s)

    def endpoints(self, project_id: str, branch_id: str) -> list[dict]:
        eps = self.req("GET", f"/projects/{project_id}/endpoints").get("endpoints", [])
        return [e for e in eps if e.get("branch_id") == branch_id]

    def wait_operations(self, project_id: str, op_ids: list[str], timeout_s: int) -> None:
        deadline = time.time() + timeout_s
        pending = list(op_ids)
        while pending:
            if time.time() > deadline:
                raise Abort("انتهت مهلة انتظار عمليات Neon")
            op = self.req("GET", f"/projects/{project_id}/operations/{pending[0]}")["operation"]
            status = op.get("status")
            if status == "finished":
                pending.pop(0)
            elif status in ("failed", "error", "cancelled", "skipped"):
                raise Abort(f"فشلت عملية Neon ({op.get('action')}: {status})")
            else:
                time.sleep(2)


class NeonHTTPError(Abort):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


def project_id_hint() -> str | None:
    v = (os.environ.get("NEON_PROJECT_ID") or "").strip()
    return v or None
