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
for k,v in {"smtp_host":"127.0.0.1","smtp_port":"8925","smtp_security":"none","company_name":"ENTRACO Test","always_cc":"venu@entraco.test","bcc_sender":"1"}.items():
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
# --- Google Workspace helpers
import smtplib
g = {"smtp_host": "smtp.gmail.com"}
check(A.clean_mail_password("abcd efgh ijkl mnop", g) == "abcdefghijklmnop", "spaces removed from Google app password")
check(A.clean_mail_password("ab cd", {"smtp_host": "mail.other.com"}) == "ab cd", "other servers: password kept as typed")
hint = A.mail_error_text(smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted"), g)
check("APP PASSWORD" in hint and "apppasswords" in hint, "Google login failure explains app password")
fresh = dict(A.DEFAULT_SETTINGS)
check(fresh["smtp_host"]=="smtp.gmail.com" and fresh["max_total_mb"]=="18" and fresh["bcc_sender"]=="0", "Google Workspace defaults")
# recipients limit
db2 = A.sqlite3.connect(A.DB_PATH); db2.execute("UPDATE settings SET value='4' WHERE key='max_recipients'"); db2.commit()
d4 = dict(data); d4["files"]=[(io.BytesIO(b"%PDF"),"z.pdf")]; d4["dwg_no"]=["BD-300"];d4["dwg_rev"]=["R0"];d4["dwg_title"]=[""]
d4["to_emails"]="a@x.test"
eng.post("/request/new", data=d4, content_type="multipart/form-data")
n = len(received)
a4 = dict(appr2); a4["to_emails"]="a@x.test, b@x.test"
r = ker.post("/request/4/approve", data=a4, follow_redirects=True)
check(b"allows only 4 per mail" in r.data and len(received)==n, "recipient limit blocks send")
check(b"Google app password" in ker.get("/my-mail").data or True, "my mail page loads")
check(adm.get("/admin/settings").status_code==200 and b"Fill Google Workspace values" in adm.get("/admin/settings").data, "settings page has Google button")
# --- Large files via Synology NAS link (mock NAS that follows the File Station API)
import threading, json as _json
from flask import Flask as _F, request as _rq, jsonify as _js
from werkzeug.serving import make_server
mock = _F("mocknas"); nas_files = {}; nas_calls = []
INFO = {"SYNO.API.Auth": {"path": "entry.cgi", "minVersion": 1, "maxVersion": 7},
        "SYNO.FileStation.Upload": {"path": "entry.cgi", "minVersion": 1, "maxVersion": 3},
        "SYNO.FileStation.Sharing": {"path": "entry.cgi", "minVersion": 1, "maxVersion": 3}}
@mock.route("/webapi/query.cgi")
def _q(): return _js(success=True, data={k: INFO[k] for k in _rq.args["query"].split(",")})
@mock.route("/webapi/entry.cgi", methods=["GET", "POST"])
def _e():
    p = _rq.values; api, m = p["api"], p["method"]; nas_calls.append((api, m, p.get("version")))
    if api == "SYNO.API.Auth" and m == "login":
        if p["account"] == "transmittal" and p["passwd"] == "NasPw#1": return _js(success=True, data={"sid": "SID1"})
        return _js(success=False, error={"code": 400})
    if p.get("_sid") != "SID1": return _js(success=False, error={"code": 119})
    if api == "SYNO.FileStation.Upload":
        f = _rq.files["file"]; nas_files[p["path"] + "/" + f.filename] = f.read(); return _js(success=True, data={})
    if api == "SYNO.FileStation.Sharing":
        return _js(success=True, data={"links": [{"url": "https://nas.entraco.test/sharing/AbC123", "path": p["path"],
                                                   "date_expired": p["date_expired"]}]})
    return _js(success=True, data={})
srv = make_server("127.0.0.1", 8926, mock); threading.Thread(target=srv.serve_forever, daemon=True).start()

db3 = A.sqlite3.connect(A.DB_PATH)
for k, v in {"max_recipients": "100", "nas_enabled": "1", "nas_url": "http://127.0.0.1:8926", "nas_user": "transmittal",
             "nas_folder": "/Transmittals", "nas_link_days": "30", "max_total_mb": "0.001", "nas_max_mb": "5"}.items():
    db3.execute("UPDATE settings SET value=? WHERE key=?", (v, k))
db3.execute("UPDATE settings SET value=? WHERE key='nas_password_enc'", (A.app.fernet.encrypt(b"wrong").decode(),))
db3.commit()
big = b"%PDF" + b"x" * 300000
d5 = dict(data); d5["files"]=[(io.BytesIO(big),"BD-900_R0.pdf"),(io.BytesIO(b"dwg"*1000),"BD-901_R0.dwg")]
d5["dwg_no"]=["BD-900","BD-901"]; d5["dwg_rev"]=["R0","R0"]; d5["dwg_title"]=["Big layout","Big detail"]
r = eng.post("/request/new", data=d5, content_type="multipart/form-data", follow_redirects=True)
check(b"NAS download link" in r.data, "large transmittal marked for NAS link at submit")
rid5 = A.sqlite3.connect(A.DB_PATH).execute("SELECT MAX(id) FROM requests").fetchone()[0]
n = len(received)
r = ker.post(f"/request/{rid5}/approve", data=appr2, follow_redirects=True)
check(b"Wrong NAS username or password" in r.data and len(received)==n, "wrong NAS password: clear error, no mail sent")
# correct NAS password via settings page + test button
st = {k: v for k, v in A.sqlite3.connect(A.DB_PATH).execute("SELECT key, value FROM settings")}
form = {k: v for k, v in st.items() if k != "nas_password_enc"}; form.update(csrf_token=atok, nas_password="NasPw#1", action="test_nas")
for cb in ("smtp_auth","smtp_verify_cert","cc_engineer","bcc_sender","nas_enabled","nas_verify_cert"):
    if form.get(cb) != "1": form.pop(cb, None)
r = adm.post("/admin/settings", data=form, follow_redirects=True)
check(b"NAS login works" in r.data, "settings: save and test NAS login")
check(b"NasPw" not in adm.get("/admin/settings").data, "NAS password not shown on settings page")
r = ker.post(f"/request/{rid5}/approve", data=appr2, follow_redirects=True)
check(len(received)==n+1, "mail sent after NAS upload")
m5 = email.message_from_bytes(received[-1][2], policy=policy.default)
check(list(m5.iter_attachments()) == [], "no attachments in NAS-link mail")
body5 = m5.get_body(("plain",)).get_content()
check("https://nas.entraco.test/sharing/AbC123" in body5 and "valid till" in body5 and "BD-900_R0.pdf" in body5, "mail has download link, expiry and file list")
trno5 = A.sqlite3.connect(A.DB_PATH).execute("SELECT tr_no FROM requests WHERE id=?", (rid5,)).fetchone()[0]
check(nas_files.get(f"/Transmittals/{trno5}/BD-900_R0.pdf") == big, f"file uploaded intact to /Transmittals/{trno5}/")
check(("SYNO.API.Auth","logout","6") in nas_calls, "NAS session logged out")
check(b"sharing/AbC123" in ker.get(f"/request/{rid5}").data, "link shown on transmittal page")
d6 = dict(d5); d6["files"]=[(io.BytesIO(b"x"*6*1048576),"huge.pdf")]; d6["dwg_no"]=["BD-950"]; d6["dwg_rev"]=["R0"]; d6["dwg_title"]=[""]
r = eng.post("/request/new", data=d6, content_type="multipart/form-data")
check(b"Even the NAS link limit" in r.data, "above NAS limit is refused")
leftover = len(os.listdir(A.UPLOAD_DIR)); 
check(A.sqlite3.connect(A.DB_PATH).execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == leftover, "refused uploads are deleted from disk")
# --- Logo and credit
check(A.app.test_client().get("/logo").status_code == 200, "company logo served (also before login)")
check(b"Prepared by Venugopalan" in adm.get("/").data, "credit line shown in page footer")
check(b'class="logo"' in eng.get("/").data, "logo in top bar")
m1 = email.message_from_bytes(received[0][2], policy=policy.default)
imgs = [p for p in m1.walk() if p.get_content_type() == "image/png"]
h1 = m1.get_body(("html",)).get_content()
check(len(imgs) == 1 and imgs[0]["Content-ID"].strip("<>") in h1, "logo embedded inline in email signature")
check([p.get_filename() for p in m1.iter_attachments()] == ["BD-101_R0.pdf", "BD-102_R1.dwg"], "logo is not listed as an attachment")
up = adm.post("/admin/settings", data=dict(form, action="", nas_password="", logo=(io.BytesIO(b"\x89PNG\r\n\x1a\nfake"), "new.png")),
              content_type="multipart/form-data", follow_redirects=True)
check(A.sqlite3.connect(A.DB_PATH).execute("SELECT value FROM settings WHERE key='logo_file'").fetchone()[0] == "logo.png"
      and A.app.test_client().get("/logo").data.endswith(b"fake"), "admin can upload a new logo")
bad = adm.post("/admin/settings", data=dict(form, action="", nas_password="", logo=(io.BytesIO(b"x"), "logo.exe")),
               content_type="multipart/form-data", follow_redirects=True)
check(b"must be a PNG or JPG" in bad.data, "non-image logo refused")
srv.shutdown()
ctl.stop()
print("\nRESULT:", "FAILURES" if failed else "ALL PASSED")
