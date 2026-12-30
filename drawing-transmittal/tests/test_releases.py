# End-to-end test of the design output door (internal releases) with a dummy mail server.
# Run: pip install aiosmtpd  then  python tests/test_releases.py
import email
import io
import os
import re
import sqlite3
import sys
import tempfile
from email import policy

os.environ["TRANSMITTAL_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ---- 1. Upgrade check: an OLD database (before releases) must be migrated without losing users
OLD_USERS = """CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
  full_name TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('engineer', 'lead', 'admin')), region TEXT, designation TEXT,
  smtp_password_enc TEXT, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);"""
old = sqlite3.connect(os.path.join(os.environ["TRANSMITTAL_DATA_DIR"], "transmittal.db"))
old.executescript(OLD_USERS)
old.execute("INSERT INTO users(username, full_name, email, password_hash, role, region, created_at) "
            "VALUES ('olduser', 'Old User', 'old@entraco.test', 'x', 'engineer', 'Kerala', '2026-01-01')")
old.commit()
old.close()

from aiosmtpd.controller import Controller  # noqa: E402
from aiosmtpd.smtp import AuthResult, LoginPassword  # noqa: E402

received = []


class Handler:
    async def handle_DATA(self, server, session, envelope):
        received.append((envelope.mail_from, envelope.rcpt_tos, envelope.content))
        return "250 OK"


def auth(server, session, envelope, mechanism, data):
    ok = isinstance(data, LoginPassword) and (data.login, data.password) in (
        (b"lead.ker@entraco.test", b"MailPw#1"), (b"design@entraco.test", b"NotifyPw#1"))
    return AuthResult(success=ok)


ctl = Controller(Handler(), hostname="127.0.0.1", port=8935, authenticator=auth, auth_require_tls=False)
ctl.start()

import app as A  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

failed = False


def check(cond, msg):
    global failed
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        failed = True


con = A.sqlite3.connect(A.DB_PATH)
con.row_factory = A.sqlite3.Row
check(con.execute("SELECT full_name FROM users WHERE username='olduser'").fetchone()["full_name"] == "Old User",
      "old database upgraded, existing user kept")
check("'dept'" in con.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0],
      "users table now allows department users")

USERS = [  # username, name, email, role, region, department, perms
    ("venu", "Venugopalan", "venu@entraco.test", "admin", None, None, "production,circulation,qvs"),
    ("sayan", "Sayan", "sayan@entraco.test", "lead", "West Bengal", None, "production"),
    ("sudipto", "Sudipto", "sudipto@entraco.test", "lead", "West Bengal", None, "circulation,qvs"),
    ("eng1", "Arun K", "eng1@entraco.test", "engineer", "Kerala", None, ""),
    ("engwb", "WB Engineer", "engwb@entraco.test", "engineer", "West Bengal", None, ""),
    ("leadker", "Kerala Lead", "lead.ker@entraco.test", "lead", "Kerala", None, ""),
    ("prod1", "Kerala Production", "prod1@entraco.test", "dept", "Kerala", "Production", ""),
    ("prodnsk", "Nashik Production", "prodnsk@entraco.test", "dept", "Nashik", "Production", ""),
    ("pur1", "Purchase", "pur1@entraco.test", "dept", None, "Purchase", ""),
    ("sales1", "Sales", "sales1@entraco.test", "dept", None, "Projects/Sales", ""),
    ("qc1", "QC", "qc1@entraco.test", "dept", None, "QC", ""),
]
for u, n, e, r, reg, dep, p in USERS:
    con.execute("""INSERT INTO users(username, full_name, email, password_hash, role, region, designation, department,
                   release_perms, active, created_at) VALUES (?,?,?,?,?,?,?,?,?,1,'x')""",
                (u, n, e, generate_password_hash("Passw0rd!"), r, reg, "Design", dep, p))
for k, v in {"smtp_host": "127.0.0.1", "smtp_port": "8935", "smtp_security": "none", "notify_email": "design@entraco.test",
             "app_url": "http://192.168.220.35:8080"}.items():
    con.execute("UPDATE settings SET value=? WHERE key=?", (v, k))
con.execute("UPDATE settings SET value=? WHERE key='notify_password_enc'", (A.app.fernet.encrypt(b"NotifyPw#1").decode(),))
con.commit()


def login(user):
    c = A.app.test_client()
    c.get("/login")
    with c.session_transaction() as s:
        tok = s["csrf_token"]
    r = c.post("/login", data={"username": user, "password": "Passw0rd!", "csrf_token": tok})
    assert r.status_code == 302, user
    c.get("/", follow_redirects=True)
    with c.session_transaction() as s:
        tok = s["csrf_token"]
    c.tok = tok
    return c


def last_id(table):
    return A.sqlite3.connect(A.DB_PATH).execute(f"SELECT MAX(id) FROM {table}").fetchone()[0]


def acks(rid):
    rows = A.sqlite3.connect(A.DB_PATH).execute("SELECT department, status FROM release_acks WHERE release_id=?", (rid,))
    return dict(rows.fetchall())


def mails_to(addr):
    return [email.message_from_bytes(c, policy=policy.default) for _f, r, c in received if addr in r]


eng, lead, sayan, sudipto, venu = (login(u) for u in ("eng1", "leadker", "sayan", "sudipto", "venu"))
prod1, prodnsk, pur1, sales1, qc1, engwb = (login(u) for u in ("prod1", "prodnsk", "pur1", "sales1", "qc1", "engwb"))


def customer_transmittal(dwgs):
    """eng1 prepares, Kerala lead sends to the customer. Returns the request id."""
    data = {"csrf_token": eng.tok, "project": "Lulu Mall Kochi", "party_name": "ABC Consultants",
            "purpose": "For Approval", "to_emails": "client@abc.test", "cc_emails": "", "subject": "Busduct drawings",
            "message": "Dear Sir,\nPlease find attached.", "dwg_no": [d[0] for d in dwgs], "dwg_rev": [d[1] for d in dwgs],
            "dwg_title": ["t"] * len(dwgs), "files": [(io.BytesIO(b"%PDF"), "set.pdf")]}
    eng.post("/request/new", data=data, content_type="multipart/form-data")
    rid = last_id("requests")
    r = lead.post(f"/request/{rid}/approve", data={"csrf_token": lead.tok, "to_emails": "client@abc.test", "cc_emails": "",
                                                    "subject": "Busduct drawings", "message": "Dear Sir", "checked": "1",
                                                    "mail_password": "MailPw#1"}, follow_redirects=True)
    assert b"sent to" in r.data, r.data[:3000]
    return rid


def record_reply(rid, statuses, client=None):
    client = client or lead
    dids = A.sqlite3.connect(A.DB_PATH).execute("SELECT id, drawing_no FROM drawings WHERE request_id=?", (rid,)).fetchall()
    data = {"csrf_token": client.tok, "approval_date": "2027-01-05", "remarks": "as per customer mail"}
    for did, no in dids:
        if no in statuses:
            data[f"status_{did}"] = statuses[no]
    data["reply_file"] = (io.BytesIO(b"%PDF customer reply"), "customer_reply.pdf")
    return client.post(f"/request/{rid}/customer-reply", data=data, content_type="multipart/form-data",
                       follow_redirects=True)


def new_release(rtype, dwgs, files, bo_files=None, departments=None, client=None):
    client = client or eng
    data = {"csrf_token": client.tok, "type": rtype, "project": "Lulu Mall Kochi", "notes": "Fabricate as per latest rev",
            "dwg_no": [d[0] for d in dwgs], "dwg_rev": [d[1] for d in dwgs], "dwg_title": ["t"] * len(dwgs),
            "dwg_bo": [("1" if len(d) > 2 and d[2] else "0") for d in dwgs],
            "files": [(io.BytesIO(c), n) for n, c in files]}
    if bo_files:
        data["bo_files"] = [(io.BytesIO(c), n) for n, c in bo_files]
    if departments:
        data["departments"] = departments
    r = client.post("/release/new", data=data, content_type="multipart/form-data", follow_redirects=True)
    return r, last_id("releases")


def release(client, rid, checked=True):
    data = {"csrf_token": client.tok, "remarks": "OK"}
    if checked:
        data["checked"] = "1"
    return client.post(f"/release/{rid}/release", data=data, follow_redirects=True)


def ack(client, rid, action="ack", remarks=""):
    return client.post(f"/release/{rid}/ack", data={"csrf_token": client.tok, "action": action, "remarks": remarks},
                       follow_redirects=True)


# ---- 2. Customer transmittal and customer reply
tr1 = customer_transmittal([("BD-101", "R0"), ("BD-102", "R0"), ("BD-103", "R0")])
check(b"Record customer reply" in lead.get(f"/request/{tr1}").data, "lead sees 'Record customer reply' on sent transmittal")
check(b"Record customer reply" not in eng.get(f"/request/{tr1}").data, "engineer cannot record customer reply")
r = eng.post(f"/request/{tr1}/customer-reply", data={"csrf_token": eng.tok})
check(r.status_code == 403, "engineer blocked from recording customer reply")

# ---- 3. Production release with a BO item, before customer approval
n0 = len(received)
r, pr1 = new_release("production", [("BD-101", "R0"), ("BD-102", "R0"), ("BD-103", "R0", True)],
                     [("BD-101_R0.pdf", b"%PDF main1"), ("BD-102_R0.pdf", b"%PDF main2")],
                     bo_files=[("BD-103_BO_list.xlsx", b"BO LIST")])
check(b"PR-KER-" in r.data and b"submitted" in r.data, "production release submitted (PR-KER-...)")
check(b"customer approval is missing" in r.data, "engineer warned that customer approval is missing")
check(set(mails_to("sayan@entraco.test") and ["ok"]) == {"ok"} and len(mails_to("venu@entraco.test")) >= 1,
      "releasers (Sayan, Venugopalan) notified of new release")
check(not mails_to("sudipto@entraco.test"), "Sudipto (no production authority) not notified")
check(b"waiting for your release" in sayan.get("/").data and b"PR-KER-" in sayan.get("/").data,
      "release appears on Sayan's dashboard")

r = release(sayan, pr1)
check(b"Cannot release" in r.data and acks(pr1) == {}, "release blocked: no customer approval")
check(release(eng, pr1).status_code == 403, "engineer cannot release")
check(release(sudipto, pr1).status_code == 403, "Sudipto cannot release production drawings")

record_reply(tr1, {"BD-101": "approved", "BD-102": "approved_comments", "BD-103": "rejected"})
page = lead.get(f"/request/{tr1}").data
check(b"Approved with comments" in page and b"customer reply" in page, "customer status and reply file shown on transmittal")
r = release(sayan, pr1)
check(b"Cannot release" in r.data and b"BD-103 Rev R0: customer status is Rejected" in r.data,
      "release still blocked: BD-103 rejected by customer")
record_reply(tr1, {"BD-103": "approved"})
r = release(sayan, pr1, checked=False)
check(b"Tick the confirmation" in r.data, "confirmation tick required")
r = release(sayan, pr1)
check(b"released to Production" in r.data and b"Purchase will receive the BO items" in r.data, "Sayan releases to Production")
check(acks(pr1) == {"Production": "pending", "Purchase": "waiting"}, "Production pending, Purchase waiting")
check(len(mails_to("prod1@entraco.test")) == 1 and not mails_to("prodnsk@entraco.test"),
      "Kerala production notified, Nashik production not")
check("192.168.220.35:8080/release/" in mails_to("prod1@entraco.test")[0].get_content(), "mail has link to the release")

# ---- 4. Two-stage BO: Purchase only after Production acknowledges
check(pur1.get(f"/release/{pr1}").status_code == 403, "Purchase cannot open release before Production acknowledges")
check(b"PR-KER" not in pur1.get("/inbox").data, "Purchase inbox empty before Production acknowledges")
check(prodnsk.get(f"/release/{pr1}").status_code == 403, "Nashik production cannot see Kerala release")
check(b"PR-KER" in prod1.get("/inbox").data, "Kerala production inbox shows the release")
fid_main = A.sqlite3.connect(A.DB_PATH).execute(
    "SELECT id FROM release_files WHERE release_id=? AND audience='all'", (pr1,)).fetchone()[0]
fid_bo = A.sqlite3.connect(A.DB_PATH).execute(
    "SELECT id FROM release_files WHERE release_id=? AND audience='bo'", (pr1,)).fetchone()[0]
check(prod1.get(f"/release-file/{fid_main}").data == b"%PDF main1", "Production downloads production drawing")
check(ack(prod1, pr1, "query").status_code == 200 and b"Write your query" in ack(prod1, pr1, "query").data,
      "query without text refused")
r = ack(prod1, pr1)
check(b"Acknowledged" in r.data and acks(pr1) == {"Production": "acknowledged", "Purchase": "pending"},
      "Production acknowledges -> Purchase opened")
check(len(mails_to("pur1@entraco.test")) == 1, "Purchase notified of BO items")
page = pur1.get(f"/release/{pr1}").data
check(b"BD-103" in page and b"BD-101" not in page and b"BD-102_R0.pdf" not in page,
      "Purchase sees only the BO drawing and BO file")
check(pur1.get(f"/release-file/{fid_main}").status_code == 403, "Purchase blocked from production drawing file")
check(pur1.get(f"/release-file/{fid_bo}").data == b"BO LIST", "Purchase downloads BO list")
ack(pur1, pr1)
check(acks(pr1) == {"Production": "acknowledged", "Purchase": "acknowledged"}, "Purchase acknowledges")

# ---- 5. New revision supersedes the old one
tr2 = customer_transmittal([("BD-101", "R1")])
record_reply(tr2, {"BD-101": "approved"})
r, pr2 = new_release("production", [("BD-101", "R1")], [("BD-101_R1.pdf", b"%PDF r1")])
r = release(venu, pr2)
check(b"released to Production" in r.data and acks(pr2) == {"Production": "pending"},
      "Venugopalan releases R1 (no BO, no Purchase step)")
page = prod1.get(f"/release/{pr2}").data
check(b"SUPERSEDED" in page and b"Rev R0" in page, "Production sees 'Rev R0 superseded by R1' warning")
check(b"REV CHANGE" in prod1.get("/inbox").data, "inbox flags the revision change")
reg = prod1.get("/drawings?q=BD-101").data.decode()
check("Rev R1" in reg and re.search(r'class="warn">R0<', reg) is not None, "drawing register: current R1, R0 superseded")

# ---- 6. QVS with HoD override before customer approval
r, qv1 = new_release("qvs", [("BD-200", "R0")], [("QVS_Lulu.xlsx", b"QVS")])
check(b"QV-KER-" in r.data, "QVS submitted (QV-KER-...)")
check(release(sayan, qv1).status_code == 403, "Sayan cannot release QVS")
check(b"Cannot release" in release(sudipto, qv1).data, "Sudipto blocked: no customer approval")
r = sayan.post(f"/release/{qv1}/override", data={"csrf_token": sayan.tok, "reason": "urgent advance info"})
check(r.status_code == 403, "only the admin (HoD) can allow early release")
r = venu.post(f"/release/{qv1}/override", data={"csrf_token": venu.tok, "reason": "short"}, follow_redirects=True)
check(b"clear reason" in r.data, "override needs a proper reason")
venu.post(f"/release/{qv1}/override", data={"csrf_token": venu.tok,
                                             "reason": "Customer agreed variation on phone, written approval follows"})
r = release(sudipto, qv1)
check(b"released to Projects/Sales" in r.data, "Sudipto releases QVS after HoD override")
page = sales1.get(f"/release/{qv1}").data
check(b"RELEASED BEFORE CUSTOMER APPROVAL" in page, "early release shown in red to the receiver")
n = len(received)
ack(sales1, qv1, "query", "Rate for extra 3 m feeder not mentioned")
check(acks(qv1) == {"Projects/Sales": "query"}, "Sales raises a query")
check(any("QUERY" in m["Subject"] for m in mails_to("eng1@entraco.test")), "creator notified of the query")
ack(sales1, qv1)
check(acks(qv1) == {"Projects/Sales": "acknowledged"}, "Sales acknowledges after clarification")

# ---- 7. Circulation of approved drawings to selected departments
r, cr1 = new_release("circulation", [("BD-101", "R1")], [("BD-101_R1.pdf", b"%PDF r1")],
                     departments=["Production", "QC", "Stores"])
check(release(sayan, cr1).status_code == 403, "Sayan cannot release circulation")
r = release(sudipto, cr1)
check(acks(cr1) == {"Production": "pending", "QC": "pending", "Stores": "pending"}, "circulated to Production, QC, Stores")
check(qc1.get(f"/release/{cr1}").status_code == 200 and sales1.get(f"/release/{cr1}").status_code == 403,
      "QC sees it, Sales (not selected) does not")
ack(qc1, cr1)

# ---- 8. Reports, visibility and misc
page = venu.get("/acks/pending").data
check(b"Stores" in page and b"CR-KER-" in page, "pending acknowledgment report lists Stores")
check(eng.get("/acks/pending").status_code == 403, "engineer cannot open pending ack report")
check(engwb.get(f"/release/{pr1}").status_code == 403, "engineer of another region cannot see Kerala release")
check(b"PR-KER" in lead.get("/releases").data, "Kerala lead sees region releases")
check(prod1.get("/").headers.get("Location", "").endswith("/inbox") or prod1.get("/", follow_redirects=True).request.path == "/inbox",
      "department user lands on inbox")
check(prod1.get("/request/1").status_code == 403, "department user cannot open customer transmittals")
r, rj = new_release("production", [("BD-300", "R0")], [("x.pdf", b"%PDF")])
sayan.post(f"/release/{rj}/reject", data={"csrf_token": sayan.tok, "remarks": "Wrong title block"})
check(b"Wrong title block" in eng.get(f"/release/{rj}").data, "returned release shows reason to engineer")
r, _ = new_release("production", [("BD-400", "R0")], [("x.exe", b"MZ")])
check(b"is not allowed" in r.data, "blocked file type refused")
r, _ = new_release("circulation", [("BD-101", "R1")], [("a.pdf", b"%PDF")], departments=[])
check(b"Select at least one department" in r.data, "circulation needs a department")
hist = venu.get(f"/release/{pr1}").data
check(b"BO items released to Purchase" in hist and b"downloaded file" in hist, "history logs BO opening and downloads")
check(venu.get("/admin/users").status_code == 200 and b"Projects/Sales" in venu.get("/admin/users").data,
      "users page shows departments")
form = venu.get("/admin/users/new").data
check(b"Release authority" in form and b"department user" in form, "user form has department and release authority")

ctl.stop()
print("\nRESULT:", "FAILURES" if failed else "ALL PASSED")
