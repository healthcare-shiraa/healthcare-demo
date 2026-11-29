"""إدارة الحسابات من خارج التطبيق.

    python scripts/manage_users.py create --username sara.doc --full-name "..." --role doctor --operator "اسم المنفّذ"
    python scripts/manage_users.py deactivate --username sara.doc --operator "..."
    python scripts/manage_users.py reset-password --username sara.doc --operator "..."
    python scripts/manage_users.py create-trial --role doctor --operator "..." --password-stdin
        (حساب تجريبي عام للزوار؛ اسم المستخدم ثابت لكل دور: try.reg / try.dr / try.ph / try.rn)

كلمة السر تُطلب بإدخال مخفي (لا تظهر على الشاشة ولا في سجل الأوامر)،
أو تُقرأ من الإدخال القياسي مع --password-stdin (للأتمتة). لا توجد كلمة سر افتراضية.
"""
import argparse
import getpass
import sys

from _common import admin_ctx

from hc import admin_users
from hc.errors import DomainError
from hc.oplog import oplog_event

# رسالة عامة للأخطاء غير المتوقعة. لا تُطبع رسالة الخطأ الأصلية ولا تتبّعه: قد تتضمن معاملات الاستعلام
# (ومنها بصمة bcrypt)، وسجلات Workflow في المستودع العام مرئية للجميع.
UNEXPECTED = "تعذّر التنفيذ بسبب خطأ غير متوقع. لم يُعرض أي تفصيل حفاظًا على الأسرار؛ نوع الخطأ مسجّل في سجل التشغيل."


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    pw1 = getpass.getpass("كلمة السر الجديدة: ")
    pw2 = getpass.getpass("أعد كتابة كلمة السر: ")
    if pw1 != pw2:
        sys.exit("كلمتا السر غير متطابقتين.")
    return pw1


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--username", required=True)
    c.add_argument("--full-name", required=True)
    c.add_argument("--role", required=True, choices=["registration", "doctor", "pharmacist", "nurse"])
    c.add_argument("--operator", required=True)
    c.add_argument("--password-stdin", action="store_true")
    d = sub.add_parser("deactivate")
    d.add_argument("--username", required=True)
    d.add_argument("--operator", required=True)
    r = sub.add_parser("reset-password")
    r.add_argument("--username", required=True)
    r.add_argument("--operator", required=True)
    r.add_argument("--password-stdin", action="store_true")
    t = sub.add_parser("create-trial")
    t.add_argument("--role", required=True, choices=["registration", "doctor", "pharmacist", "nurse"])
    t.add_argument("--operator", required=True)
    t.add_argument("--password-stdin", action="store_true")
    t.add_argument("--skip-existing", action="store_true",
                   help="لا تعتبر وجود الحساب خطأ إذا تحقق أنه حساب تجريبي مسجل بالدور نفسه ونشط وبكلمة السر نفسها")
    args = p.parse_args(argv)

    ctx = admin_ctx()
    try:
        if args.cmd == "create":
            uid = admin_users.create_user(ctx, operator=args.operator, username=args.username,
                                          full_name=args.full_name, role=args.role,
                                          password=_read_password(args.password_stdin))
            print(f"أُنشئ الحساب {args.username} (رقم {uid}).")
        elif args.cmd == "create-trial":
            try:
                uid = admin_users.create_trial_user(ctx, operator=args.operator, role=args.role,
                                                    password=_read_password(args.password_stdin))
                print(f"أُنشئ الحساب التجريبي لدور {args.role} (رقم {uid}).")
            except DomainError as e:
                # يُتخطى فقط حساب تحقق أنه مسجل تجريبيًا، بالدور نفسه، ونشط، وبكلمة السر المُعطاة؛ غير ذلك خطأ
                if args.skip_existing and e.code == "trial_exists":
                    print(f"الحساب التجريبي لدور {args.role} موجود مسبقًا ومطابق؛ لم يتغير شيء.")
                else:
                    raise
        elif args.cmd == "deactivate":
            admin_users.deactivate_user(ctx, operator=args.operator, username=args.username)
            print(f"أُوقف الحساب {args.username}.")
        else:
            admin_users.reset_password(ctx, operator=args.operator, username=args.username,
                                       new_password=_read_password(args.password_stdin))
            print(f"أُعيد تعيين كلمة سر {args.username}.")
    except DomainError as e:
        print(f"مرفوض: {e.message}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 — يُسجَّل نوع الخطأ فقط، دون رسالته أو معاملاته
        cause = e.__cause__ or e.__context__
        oplog_event("manage_users_failed", command=args.cmd, error_type=type(e).__name__,
                    cause_type=type(cause).__name__ if cause else None)
        print(UNEXPECTED, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
