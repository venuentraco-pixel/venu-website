# End-to-end workflow test with a dummy mail server.
# Run: pip install aiosmtpd  then  python tests/test_workflow.py
import os, re, sys, io, tempfile, time, email
from email import policy
os.environ["TRANSMITTAL_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

received = []
class Handler:
    async def handle_DATA(self, server, session, envelope):
        received.append((envelope.mail_from, envelope.rcpt_tos, envelope.content, session.login_data))
        return "250 OK"
def auth(server, session, envelope, mechanism, auth_data):
    ok = isinstance(auth_data, LoginPassword) and auth_data.login == b"lead.ker@entraco.test" and auth_data.password == b"MailPw#1"
    return AuthResult(success=ok)
ctl = Controller(Handler(), hostname="127.0.0.1", port=8925, authenticator=auth, auth_require_tls=False)
ctl.start()

import app as A
from werkzeug.security import generate_password_hash
db = A.sqlite3.connect(A.DB_PATH)
for u, n, e, r, reg in [("admin","Venu","venu@entraco.test","admin",None),
                        ("eng1","Junior One","eng1@entraco.test","engineer","Kerala"),
                        ("leadker","Kerala Lead","lead.ker@entraco.test","lead","Kerala"),
                        ("leadwb","WB Lead","lead.wb@entraco.test","lead","West Bengal")]:
    db.execute("INSERT INTO users(username,full_name,email,password_hash,role,region,designation,active,created_at) VALUES (?,?,?,?,?,?,?,1,'x')",
               (u,n,e,generate_password_hash("Passw0rd!"),r,reg,"Design Lead"))
for k,v in {"smtp_host":"127.0.0.1","smtp_port":"8925","smtp_security":"none","company_name":"ENTRACO Test","always_cc":"venu@entraco.test"}.items():
    db.execute("UPDATE settings SET value=? WHERE key=?", (v,k))
db.commit()

def client_login(user):
    c = A.app.test_client()
    c.get("/login")
    with c.session_transaction() as s: tok = s["csrf_token"]
    r = c.post("/login", data={"username":user,"password":"Passw0rd!","csrf_token":tok})
    assert r.status_code == 302, r.data
    c.get("/")
    with c.session_transaction() as s: tok = s["csrf_token"]
    return c, tok

def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: globals()["failed"] = True
failed = False

# --- engineer submits
eng, tok = client_login("eng1")
data = {"csrf_token":tok,"project":"Lulu Mall Kochi","party_name":"ABC Consultants","purpose":"For Approval",
        "to_emails":"client@abc.test; pm@abc.test","cc_emails":"","subject":"Busduct layout",
        "message":"Dear Sir,\nPlease find attached.","dwg_no":["BD-101","BD-102"],"dwg_rev":["R0","R1"],"dwg_title":["Layout","Sections"],
        "files":[(io.BytesIO(b"%PDF-1.4 test"),"BD-101_R0.pdf"),(io.BytesIO(b"dwgdata"),"BD-102_R1.dwg")]}
r = eng.post("/request/new", data=data, content_type="multipart/form-data")
check(r.status_code == 302, "engineer submit redirects")
check(b"TR-KER-" in eng.get(r.headers["Location"]).data, "TR number generated TR-KER-...")

# blocked file type
bad = dict(data); bad["files"]=[(io.BytesIO(b"x"),"model.ipt")]; bad["dwg_no"]=["X"];bad["dwg_rev"]=["0"];bad["dwg_title"]=[""]
r = eng.post("/request/new", data=bad, content_type="multipart/form-data")
check(r.status_code == 200 and b"is not allowed" in r.data, "native .ipt file blocked")

# missing CSRF
r = eng.post("/request/new", data={"project":"x"})
check(r.status_code == 400, "POST without CSRF token rejected")

# engineer cannot approve
r = eng.post("/request/1/approve", data={"csrf_token":tok})
check(r.status_code == 403, "engineer cannot approve")

# other region lead cannot see
wb, wtok = client_login("leadwb")
check(wb.get("/request/1").status_code == 403, "West Bengal lead cannot open Kerala transmittal")
check(wb.get("/attachment/1").status_code == 403, "West Bengal lead cannot download Kerala attachment")

# kerala lead: wrong password -> failed
ker, ktok = client_login("leadker")
check(b"Waiting for your approval (1)" in ker.get("/").data and b"Lulu Mall" in ker.get("/").data, "Kerala lead sees pending request on dashboard")
appr = {"csrf_token":ktok,"to_emails":"client@abc.test, pm@abc.test","cc_emails":"","subject":"Busduct layout",
        "message":"Dear Sir,\nPlease find attached.","checked":"1","mail_password":"wrong"}
r = ker.post("/request/1/approve", data=appr, follow_redirects=True)
check(b"NOT sent" in r.data, "wrong mail password shows failure")
check(len(received)==0, "no mail delivered on failure")

# correct password + remember
appr["mail_password"]="MailPw#1"; appr["remember"]="1"
r = ker.post("/request/1/approve", data=appr, follow_redirects=True)
check(b"sent to client@abc.test" in r.data, "approve and send success")
check(len(received)==1, "one mail delivered")
frm, rcpts, content, login = received[0]
m = email.message_from_bytes(content, policy=policy.default)
check(frm == "lead.ker@entraco.test", f"envelope from is lead: {frm}")
check(m["From"] == "Kerala Lead <lead.ker@entraco.test>", f"From header: {m['From']}")
check("[TR-KER-2026-0001]" in m["Subject"] or "[TR-KER-" in m["Subject"], f"Subject: {m['Subject']}")
check(set(rcpts) == {"client@abc.test","pm@abc.test","eng1@entraco.test","venu@entraco.test","lead.ker@entraco.test"}, f"recipients: {rcpts}")
check("lead.ker@entraco.test" not in (m["Cc"] or ""), "lead BCC not visible in headers")
atts = [p.get_filename() for p in m.iter_attachments()]
check(atts == ["BD-101_R0.pdf","BD-102_R1.dwg"], f"attachments: {atts}")
html = m.get_body(("html",)).get_content()
check("BD-102" in html and "R1" in html and "ENTRACO Test" in html, "HTML body has drawing table and company")

# saved password works without typing; second request same drawing same rev -> warning
data2 = dict(data); data2["files"]=[(io.BytesIO(b"%PDF"),"BD-101_R0.pdf")]; data2["dwg_no"]=["BD-101"];data2["dwg_rev"]=["R0"];data2["dwg_title"]=["Layout"]
r = eng.post("/request/new", data=data2, content_type="multipart/form-data")
page = ker.get("/request/2").data
check(b"SAME REVISION SENT BEFORE" in page, "warns lead when same revision was sent before")
appr2 = dict(appr); appr2.pop("mail_password"); appr2.pop("remember")
r = ker.post("/request/2/approve", data=appr2, follow_redirects=True)
check(len(received)==2, "saved encrypted password used for second send")
check(b"TR-KER-2026-0002" in r.data, "sequence increments")

# reject flow
data3 = dict(data); data3["files"]=[(io.BytesIO(b"%PDF"),"a.pdf")]; data3["dwg_no"]=["BD-200"];data3["dwg_rev"]=["R0"];data3["dwg_title"]=[""]
eng.post("/request/new", data=data3, content_type="multipart/form-data")
r = ker.post("/request/3/reject", data={"csrf_token":ktok,"remarks":"Wrong title block"}, follow_redirects=True)
check(b"Wrong title block" in eng.get("/request/3").data, "engineer sees rejection reason")
check(b"Lulu Mall Kochi" in eng.get("/request/new?copy=3").data, "copy to new transmittal prefills")

# register + csv
adm, atok = client_login("admin")
csvdata = adm.get("/register.csv").data.decode()
check(csvdata.count("TR-KER-")==3, "CSV register has 3 rows")
check(b"BD-101" in adm.get("/register?q=BD-101").data, "register search by drawing no")
check(adm.get("/admin/audit").status_code==200 and adm.get("/admin/settings").status_code==200 and adm.get("/admin/users").status_code==200, "admin pages load")
check(eng.get("/admin/users").status_code==403, "engineer blocked from admin")
# stored pw is encrypted
row = A.sqlite3.connect(A.DB_PATH).execute("SELECT smtp_password_enc FROM users WHERE username='leadker'").fetchone()[0]
check(row and "MailPw" not in row, "mail password stored encrypted")
ctl.stop()
print("\nRESULT:", "FAILURES" if failed else "ALL PASSED")
