"""Design Output Door: internal releases from the design department.

Release types
  production   Production drawing release. Drawings marked "BO item" (bought-out) and the BO files go to
               Purchase automatically, but only AFTER Production acknowledges.
  qvs          Quantity variation sheet to Projects/Sales.
  circulation  Customer-approved drawings to selected departments.

Rules
  * Every drawing revision in an internal release must have a customer approval recorded
    (Approved / Approved with comments). Only the admin (HoD) can allow an early release, with a reason.
  * Only named people may release each type (users.release_perms, set by the admin).
  * Each receiving department acknowledges in the app (or raises a query).
  * Releasing a new revision to Production marks earlier released revisions as superseded.

register(m) is called from app.py with the app module, so this file can use its helpers.
"""
import hashlib
import os
import uuid
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from flask import abort, flash, g, redirect, render_template, request, send_file, url_for

RTYPES = {
    "production": "Production drawing release",
    "qvs": "Quantity variation sheet",
    "circulation": "Approved drawings to departments",
}
PREFIX = {"production": "PR", "qvs": "QV", "circulation": "CR"}
PRODUCTION, PURCHASE, SALES = "Production", "Purchase", "Projects/Sales"
APPROVAL_LABEL = {"approved": "Approved", "approved_comments": "Approved with comments", "rejected": "Rejected"}
GOOD = ("approved", "approved_comments")


def register(m):
    app = m.app

    # ------------------------------------------------------------------ helpers
    def db():
        return m.get_db()

    def rel_audit(action, release_id, details=None, user_id=None):
        uid = user_id if user_id is not None else (g.user["id"] if g.get("user") else None)
        db().execute("INSERT INTO audit(ts, user_id, release_id, action, details) VALUES (?,?,?,?,?)",
                     (m.now(), uid, release_id, action, details))
        db().commit()

    def perms(user):
        return [p for p in (user["release_perms"] or "").split(",") if p]

    def can_release(user, rtype):
        return rtype in perms(user)

    def releasers(rtype):
        return [u for u in db().execute("SELECT * FROM users WHERE active=1").fetchall() if can_release(u, rtype)]

    def dept_scope_ok(user, rel):
        """Department user with a region sees only that region's releases."""
        return not user["region"] or user["region"] == rel["region"]

    def latest_approval(drawing_no, revision):
        return db().execute("""SELECT ca.*, u.full_name AS recorded_by_name FROM customer_approvals ca
                               LEFT JOIN users u ON u.id = ca.recorded_by
                               WHERE ca.drawing_no=? AND ca.revision=? ORDER BY ca.id DESC LIMIT 1""",
                            (drawing_no, revision)).fetchone()

    def gate_problems(drawings):
        problems = []
        for d in drawings:
            a = latest_approval(d["drawing_no"], d["revision"])
            if a is None:
                problems.append(f"{d['drawing_no']} Rev {d['revision']}: no customer approval recorded")
            elif a["status"] not in GOOD:
                problems.append(f"{d['drawing_no']} Rev {d['revision']}: customer status is "
                                f"{APPROVAL_LABEL[a['status']]}")
        return problems

    def load_release(rel_id):
        rel = db().execute("""SELECT r.*, u.full_name AS creator_name, u.email AS creator_email,
                                     rb.full_name AS releaser_name, ob.full_name AS override_name
                              FROM releases r JOIN users u ON u.id=r.created_by
                              LEFT JOIN users rb ON rb.id=r.released_by
                              LEFT JOIN users ob ON ob.id=r.override_by WHERE r.id=?""", (rel_id,)).fetchone()
        if rel is None:
            abort(404)
        if not can_view(rel):
            abort(403)
        return rel

    def my_ack(rel_id):
        """The acknowledgment row of the logged-in department user's department, if visible to them."""
        u = g.user
        if u["role"] != "dept":
            return None
        return db().execute("SELECT * FROM release_acks WHERE release_id=? AND department=? AND status<>'waiting'",
                            (rel_id, u["department"])).fetchone()

    def can_view(rel):
        u = g.user
        if u["role"] == "admin" or rel["created_by"] == u["id"] or can_release(u, rel["rtype"]):
            return True
        if u["role"] == "lead" and u["region"] == rel["region"]:
            return True
        if u["role"] == "dept" and dept_scope_ok(u, rel):
            return my_ack(rel["id"]) is not None
        return False

    def purchase_view():
        return g.user["role"] == "dept" and g.user["department"] == PURCHASE

    def visible_sql():
        u = g.user
        if u["role"] == "admin":
            return "1=1", []
        if u["role"] == "dept":
            sql = ("EXISTS (SELECT 1 FROM release_acks a WHERE a.release_id=r.id AND a.department=? "
                   "AND a.status<>'waiting')")
            params = [u["department"]]
            if u["region"]:
                sql += " AND r.region=?"
                params.append(u["region"])
            return sql, params
        clauses, params = ["r.created_by=?"], [u["id"]]
        mine = perms(u)
        if mine:
            clauses.append("r.rtype IN (%s)" % ",".join("?" * len(mine)))
            params += mine
        if u["role"] == "lead":
            clauses.append("r.region=?")
            params.append(u["region"])
        return "(" + " OR ".join(clauses) + ")", params

    def base_url():
        return (m.get_settings()["app_url"] or "").rstrip("/")

    def notify(recipients, subject, body):
        """Internal notification mail from the configured notification mailbox. Never blocks the workflow."""
        s = m.get_settings()
        recipients = sorted({r for r in recipients if r})
        if not recipients or not s["notify_email"]:
            return
        password = m.decrypt(s["notify_password_enc"]) if s["notify_password_enc"] else ""
        msg = EmailMessage()
        msg["From"] = formataddr(("Design Output - " + (s["company_name"] or "Drawing Transmittal"), s["notify_email"]))
        msg["To"] = ", ".join(recipients)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=s["notify_email"].split("@")[-1])
        msg.set_content(body + "\n\n-- \nThis is an automatic message from the Drawing Transmittal system.")
        try:
            m.mailer.send_message(msg, recipients, s, m.smtp_username_for({"email": s["notify_email"]}, s),
                                  password, envelope_from=s["notify_email"])
        except Exception as exc:  # internal workflow must not stop because a mail failed
            flash(f"Saved, but the notification mail could not be sent: {exc}", "error")
            rel_audit("notification mail failed", None, str(exc)[:300])

    def dept_emails(department, region):
        rows = db().execute("SELECT email, region FROM users WHERE active=1 AND role='dept' AND department=?",
                            (department,)).fetchall()
        return [r["email"] for r in rows if not r["region"] or r["region"] == region]

    def link(rel_id):
        return f"{base_url()}/release/{rel_id}" if base_url() else f"(open the Drawing Transmittal app, release no. above)"

    def save_uploads(files, allowed, errors):
        saved = []
        for fl in files:
            name = os.path.basename(fl.filename.replace("\\", "/"))
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in allowed:
                errors.append(f"File type '.{ext}' is not allowed ({name}).")
                continue
            stored = uuid.uuid4().hex + ".bin"
            h, size = hashlib.sha256(), 0
            with open(os.path.join(m.UPLOAD_DIR, stored), "wb") as out:
                for chunk in iter(lambda: fl.stream.read(1024 * 1024), b""):
                    h.update(chunk)
                    size += len(chunk)
                    out.write(chunk)
            saved.append((name, stored, size, h.hexdigest()))
        return saved

    def discard(saved):
        for _n, stored, _s, _h in saved:
            try:
                os.remove(os.path.join(m.UPLOAD_DIR, stored))
            except OSError:
                pass

    # --------------------------------------------------- template helpers/badges
    @app.context_processor
    def release_globals():
        u = g.get("user")
        to_release = acks = 0
        if u:
            mine = perms(u)
            if mine:
                to_release = db().execute(
                    "SELECT COUNT(*) FROM releases WHERE status='pending' AND rtype IN (%s)" % ",".join("?" * len(mine)),
                    mine).fetchone()[0]
            if u["role"] == "dept":
                sql, params = visible_sql()
                acks = db().execute(
                    f"""SELECT COUNT(*) FROM releases r JOIN release_acks a ON a.release_id=r.id
                        WHERE {sql} AND a.department=? AND a.status='pending'""",
                    params + [u["department"]]).fetchone()[0]
        return {"RTYPES": RTYPES, "rel_to_release_count": to_release, "ack_count": acks,
                "can_release_any": bool(u and perms(u)), "APPROVAL_LABEL": APPROVAL_LABEL}

    def customer_status(drawing_no, revision):
        return latest_approval(drawing_no, revision)

    def can_record_reply(req):
        u = g.user
        return req["status"] == "sent" and (u["role"] == "admin" or (u["role"] == "lead" and u["region"] == req["region"]))

    def release_lists():
        """Release sections for the main dashboard."""
        u = g.user
        out = {"to_release": [], "mine": []}
        mine = perms(u)
        q = """SELECT r.*, u.full_name AS creator_name,
                      (SELECT COUNT(*) FROM release_drawings d WHERE d.release_id=r.id) AS n_drawings
               FROM releases r JOIN users u ON u.id=r.created_by"""
        if mine:
            out["to_release"] = db().execute(
                q + " WHERE r.status='pending' AND r.rtype IN (%s) ORDER BY r.id" % ",".join("?" * len(mine)),
                mine).fetchall()
        out["mine"] = db().execute(q + " WHERE r.created_by=? ORDER BY r.id DESC LIMIT 10", (u["id"],)).fetchall()
        return out

    app.jinja_env.globals.update(customer_status=customer_status, can_record_reply=can_record_reply,
                                 release_lists=release_lists)

    # ------------------------------------------------- customer approval record
    @app.route("/request/<int:req_id>/customer-reply", methods=["POST"])
    @m.login_required("lead", "admin")
    def customer_reply(req_id):
        req = m.load_request(req_id)
        if not can_record_reply(req):
            abort(403)
        f = request.form
        date = f.get("approval_date", "").strip()
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            flash("Enter the date of the customer's reply.", "error")
            return redirect(url_for("view_request", req_id=req_id))
        drawings = db().execute("SELECT * FROM drawings WHERE request_id=?", (req_id,)).fetchall()
        chosen = [(d, f.get(f"status_{d['id']}", "")) for d in drawings]
        chosen = [(d, st) for d, st in chosen if st in APPROVAL_LABEL]
        if not chosen:
            flash("Select the customer status for at least one drawing.", "error")
            return redirect(url_for("view_request", req_id=req_id))
        stored = fname = None
        up = request.files.get("reply_file")
        if up and up.filename:
            errs = []
            saved = save_uploads([up], ["pdf", "msg", "eml", "jpg", "jpeg", "png", "zip", "docx", "xlsx"], errs)
            if errs:
                flash(errs[0] + " Attach the customer's mail as PDF, EML/MSG or an image.", "error")
                return redirect(url_for("view_request", req_id=req_id))
            fname, stored = saved[0][0], saved[0][1]
        for d, st in chosen:
            db().execute("""INSERT INTO customer_approvals(request_id, drawing_no, revision, status, approval_date,
                            remarks, file_stored, file_name, recorded_by, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                         (req_id, d["drawing_no"], d["revision"], st, date, f.get("remarks", "").strip(),
                          stored, fname, g.user["id"], m.now()))
        db().commit()
        m.audit("customer reply recorded", req_id,
                "; ".join(f"{d['drawing_no']} R{d['revision']}: {APPROVAL_LABEL[st]}" for d, st in chosen)
                + f" (customer date {date})")
        flash("Customer reply recorded.", "ok")
        return redirect(url_for("view_request", req_id=req_id))

    @app.route("/approval-file/<int:ca_id>")
    @m.login_required()
    def approval_file(ca_id):
        ca = db().execute("SELECT * FROM customer_approvals WHERE id=?", (ca_id,)).fetchone()
        if ca is None or not ca["file_stored"]:
            abort(404)
        if g.user["role"] == "dept":
            abort(403)
        return send_file(os.path.join(m.UPLOAD_DIR, ca["file_stored"]), as_attachment=True,
                         download_name=ca["file_name"])

    # ----------------------------------------------------------- new release
    @app.route("/release/new", methods=["GET", "POST"])
    @m.login_required("engineer", "lead", "admin")
    def release_new():
        s = m.get_settings()
        rtype = request.values.get("type", "production")
        if rtype not in RTYPES:
            abort(404)
        depts = m.departments_list(s)
        allowed = [x.strip().lower().lstrip(".") for x in s["allowed_ext"].split(",") if x.strip()]
        for extra in ("xlsx", "xls", "pdf"):
            if extra not in allowed:
                allowed.append(extra)
        region = g.user["region"] or (m.regions_list(s)[0] if m.regions_list(s) else "")
        if request.method == "POST":
            f = request.form
            errors = []
            project, notes = f.get("project", "").strip(), f.get("notes", "").strip()
            if g.user["role"] == "admin":
                region = f.get("region", region)
            if not project:
                errors.append("Project name / Job no is required.")
            if region not in m.regions_list(s):
                errors.append("Select the region.")
            drawings = []
            rows = zip(f.getlist("dwg_no"), f.getlist("dwg_rev"), f.getlist("dwg_title"), f.getlist("dwg_bo"))
            for no, rev, title, bo in rows:
                no, rev, title = no.strip(), rev.strip(), title.strip()
                if not (no or rev or title):
                    continue
                if not no or not rev:
                    errors.append(f"Drawing row '{no or title}': drawing number and revision are both required.")
                drawings.append({"drawing_no": no, "revision": rev, "title": title,
                                 "is_bo": 1 if (bo == "1" and rtype == "production") else 0})
            if not drawings:
                errors.append("Enter at least one drawing (for a QVS, the drawings it is based on).")
            targets = []
            if rtype == "circulation":
                targets = [d for d in f.getlist("departments") if d in depts]
                if not targets:
                    errors.append("Select at least one department.")
            main_files = [fl for fl in request.files.getlist("files") if fl and fl.filename]
            bo_files = [fl for fl in request.files.getlist("bo_files") if fl and fl.filename] if rtype == "production" else []
            if not main_files and not bo_files:
                errors.append("Attach the files.")
            if bo_files and not any(d["is_bo"] for d in drawings):
                errors.append("You attached BO files, so tick 'BO item' for the bought-out drawings in the list.")
            saved_main = save_uploads(main_files, allowed, errors)
            saved_bo = save_uploads(bo_files, allowed, errors)
            total = sum(x[2] for x in saved_main + saved_bo)
            if total > float(s["internal_max_mb"] or 500) * 1048576:
                errors.append(f"Total size {total/1048576:.0f} MB is above the limit of {s['internal_max_mb']} MB.")
            if errors:
                discard(saved_main + saved_bo)
                for e in errors:
                    flash(e, "error")
                return render_template("release_new.html", rtype=rtype, form=f, drawings=drawings or [{}],
                                       depts=depts, sel_depts=targets or depts, allowed=allowed, region=region,
                                       regions=m.regions_list(s))
            year = datetime.now().year
            prefix = f"{PREFIX[rtype]}-{m.region_code(region)}-{year}-"
            con = db()
            con.execute("BEGIN IMMEDIATE")
            last = con.execute("SELECT rel_no FROM releases WHERE rel_no LIKE ? ORDER BY id DESC LIMIT 1",
                               (prefix + "%",)).fetchone()
            rel_no = f"{prefix}{(int(last['rel_no'].rsplit('-', 1)[1]) + 1) if last else 1:04d}"
            cur = con.execute("""INSERT INTO releases(rel_no, rtype, region, created_by, project, notes, departments,
                                 status, created_at) VALUES (?,?,?,?,?,?,?, 'pending', ?)""",
                              (rel_no, rtype, region, g.user["id"], project, notes, ",".join(targets), m.now()))
            rid = cur.lastrowid
            for d in drawings:
                con.execute("INSERT INTO release_drawings(release_id, drawing_no, revision, title, is_bo) VALUES (?,?,?,?,?)",
                            (rid, d["drawing_no"], d["revision"], d["title"], d["is_bo"]))
            for audience, saved in (("all", saved_main), ("bo", saved_bo)):
                for name, stored, size, sha in saved:
                    con.execute("""INSERT INTO release_files(release_id, orig_name, stored_name, size, sha256, audience)
                                   VALUES (?,?,?,?,?,?)""", (rid, name, stored, size, sha, audience))
            con.commit()
            problems = gate_problems(drawings)
            rel_audit("submitted", rid, f"{RTYPES[rtype]}: {len(drawings)} drawings, "
                                        f"{len(saved_main) + len(saved_bo)} files")
            names = ", ".join(u["full_name"] for u in releasers(rtype)) or "nobody yet (ask the admin)"
            flash(f"{rel_no} submitted. It can be released by: {names}.", "ok")
            if problems:
                flash("Note: customer approval is missing for some drawings, so it cannot be released yet "
                      "(unless the HoD allows an early release): " + "; ".join(problems), "error")
            notify([u["email"] for u in releasers(rtype)], f"[{rel_no}] waiting for your release - {project}",
                   f"{g.user['full_name']} submitted {RTYPES[rtype]} {rel_no} for project {project}.\n"
                   f"{len(drawings)} drawing(s).\n\nOpen: {link(rid)}")
            return redirect(url_for("release_view", rel_id=rid))
        return render_template("release_new.html", rtype=rtype, form={}, drawings=[{}], depts=depts,
                               sel_depts=depts, allowed=allowed, region=region, regions=m.regions_list(s))

    # ----------------------------------------------------------- view release
    @app.route("/release/<int:rel_id>")
    @m.login_required()
    def release_view(rel_id):
        rel = load_release(rel_id)
        pview = purchase_view()
        drawings = db().execute("SELECT * FROM release_drawings WHERE release_id=?" + (" AND is_bo=1" if pview else ""),
                                (rel_id,)).fetchall()
        files = db().execute("SELECT * FROM release_files WHERE release_id=?" + (" AND audience='bo'" if pview else ""),
                             (rel_id,)).fetchall()
        acks = db().execute("""SELECT a.*, u.full_name FROM release_acks a LEFT JOIN users u ON u.id=a.user_id
                               WHERE a.release_id=? ORDER BY a.id""", (rel_id,)).fetchall()
        history = db().execute("""SELECT a.ts, a.action, a.details, u.full_name FROM audit a
                                  LEFT JOIN users u ON u.id=a.user_id WHERE a.release_id=? ORDER BY a.id""",
                               (rel_id,)).fetchall()
        if pview:   # Purchase must not see the names of the in-house production files in the history
            bo_names = {f["orig_name"] for f in files}
            history = [h for h in history if h["action"] != "downloaded file" or h["details"] in bo_names]
            history = [h for h in history if h["action"] not in ("submitted", "released")]
        status = {d["id"]: latest_approval(d["drawing_no"], d["revision"]) for d in drawings}
        all_drawings = db().execute("SELECT * FROM release_drawings WHERE release_id=?", (rel_id,)).fetchall()
        problems = gate_problems(all_drawings)
        u = g.user
        return render_template(
            "release_detail.html", rel=rel, drawings=drawings, files=files, acks=acks, history=history,
            status=status, problems=problems, my_ack=my_ack(rel_id), pview=pview,
            can_release=rel["status"] == "pending" and can_release(u, rel["rtype"]),
            can_override=rel["status"] == "pending" and u["role"] == "admin" and problems and not rel["override_reason"],
            gate_ok=not problems or bool(rel["override_reason"]),
            releaser_names=", ".join(x["full_name"] for x in releasers(rel["rtype"])))

    @app.route("/release-file/<int:file_id>")
    @m.login_required()
    def release_file(file_id):
        fl = db().execute("SELECT * FROM release_files WHERE id=?", (file_id,)).fetchone()
        if fl is None:
            abort(404)
        load_release(fl["release_id"])      # permission check
        if purchase_view() and fl["audience"] != "bo":
            abort(403)
        rel_audit("downloaded file", fl["release_id"], fl["orig_name"])
        return send_file(os.path.join(m.UPLOAD_DIR, fl["stored_name"]), as_attachment=True,
                         download_name=fl["orig_name"])

    # ----------------------------------------------------------- actions
    @app.route("/release/<int:rel_id>/override", methods=["POST"])
    @m.login_required("admin")
    def release_override(rel_id):
        rel = load_release(rel_id)
        reason = request.form.get("reason", "").strip()
        if rel["status"] != "pending":
            abort(403)
        if len(reason) < 10:
            flash("Write a clear reason (at least 10 characters) for releasing before customer approval.", "error")
            return redirect(url_for("release_view", rel_id=rel_id))
        db().execute("UPDATE releases SET override_reason=?, override_by=?, override_at=? WHERE id=?",
                     (reason, g.user["id"], m.now(), rel_id))
        db().commit()
        rel_audit("early release allowed by HoD", rel_id, reason)
        flash("Early release allowed. The release will be marked 'Released before customer approval'.", "ok")
        return redirect(url_for("release_view", rel_id=rel_id))

    @app.route("/release/<int:rel_id>/release", methods=["POST"])
    @m.login_required()
    def release_do(rel_id):
        rel = load_release(rel_id)
        if rel["status"] != "pending" or not can_release(g.user, rel["rtype"]):
            abort(403)
        drawings = db().execute("SELECT * FROM release_drawings WHERE release_id=?", (rel_id,)).fetchall()
        problems = gate_problems(drawings)
        if problems and not rel["override_reason"]:
            flash("Cannot release: " + "; ".join(problems) + ". Record the customer approval on the customer "
                  "transmittal, or ask the HoD to allow an early release.", "error")
            return redirect(url_for("release_view", rel_id=rel_id))
        if request.form.get("checked") != "1":
            flash("Tick the confirmation box after checking the drawings and files.", "error")
            return redirect(url_for("release_view", rel_id=rel_id))

        # Which departments receive it
        has_bo = any(d["is_bo"] for d in drawings) or db().execute(
            "SELECT 1 FROM release_files WHERE release_id=? AND audience='bo'", (rel_id,)).fetchone()
        if rel["rtype"] == "production":
            targets = [(PRODUCTION, "pending")] + ([(PURCHASE, "waiting")] if has_bo else [])
        elif rel["rtype"] == "qvs":
            targets = [(SALES, "pending")]
        else:
            targets = [(d, "pending") for d in (rel["departments"] or "").split(",") if d]

        # Supersede: earlier released revisions of the same drawings (production only)
        notes = []
        if rel["rtype"] == "production":
            for d in drawings:
                olds = db().execute(
                    """SELECT DISTINCT rd.revision, r.rel_no FROM release_drawings rd JOIN releases r ON r.id=rd.release_id
                       WHERE rd.drawing_no=? AND rd.revision<>? AND r.status='released' AND r.rtype='production'""",
                    (d["drawing_no"], d["revision"])).fetchall()
                for o in olds:
                    notes.append(f"{d['drawing_no']}: Rev {o['revision']} ({o['rel_no']}) is SUPERSEDED by "
                                 f"Rev {d['revision']}. Withdraw the old prints from the shop floor.")
        con = db()
        con.execute("""UPDATE releases SET status='released', released_by=?, released_at=?, release_remarks=?,
                       supersede_note=? WHERE id=?""",
                    (g.user["id"], m.now(), request.form.get("remarks", "").strip(), "\n".join(notes), rel_id))
        for dept, st in targets:
            con.execute("INSERT INTO release_acks(release_id, department, status, opened_at) VALUES (?,?,?,?)",
                        (rel_id, dept, st, m.now() if st == "pending" else None))
        con.commit()
        early = " (BEFORE customer approval, allowed by HoD)" if problems else ""
        rel_audit("released" + early, rel_id, "To: " + ", ".join(d for d, st in targets if st == "pending")
                  + (" | Purchase gets BO items after Production acknowledges" if has_bo and rel["rtype"] == "production" else "")
                  + (" | " + " ".join(notes) if notes else ""))
        for dept, st in targets:
            if st == "pending":
                notify(dept_emails(dept, rel["region"]) + [rel["creator_email"]],
                       f"[{rel['rel_no']}] {RTYPES[rel['rtype']]} - {rel['project']} - please acknowledge",
                       f"{RTYPES[rel['rtype']]} {rel['rel_no']} for project {rel['project']} has been released to "
                       f"{dept} by {g.user['full_name']}{early}.\n"
                       + ("\n".join(notes) + "\n" if notes else "")
                       + f"\nOpen, download and acknowledge: {link(rel_id)}")
        flash(f"{rel['rel_no']} released to " + ", ".join(d for d, st in targets if st == "pending")
              + (". Purchase will receive the BO items after Production acknowledges." if has_bo and rel["rtype"] == "production" else "."),
              "ok")
        return redirect(url_for("release_view", rel_id=rel_id))

    @app.route("/release/<int:rel_id>/reject", methods=["POST"])
    @m.login_required()
    def release_reject(rel_id):
        rel = load_release(rel_id)
        if rel["status"] != "pending" or not can_release(g.user, rel["rtype"]):
            abort(403)
        reason = request.form.get("remarks", "").strip()
        if not reason:
            flash("Write the reason so the engineer can correct it.", "error")
            return redirect(url_for("release_view", rel_id=rel_id))
        db().execute("UPDATE releases SET status='rejected', released_by=?, release_remarks=? WHERE id=?",
                     (g.user["id"], reason, rel_id))
        db().commit()
        rel_audit("rejected", rel_id, reason)
        notify([rel["creator_email"]], f"[{rel['rel_no']}] returned - {rel['project']}",
               f"{g.user['full_name']} returned {rel['rel_no']}.\nReason: {reason}\n\nOpen: {link(rel_id)}")
        flash(f"{rel['rel_no']} returned to {rel['creator_name']}.", "ok")
        return redirect(url_for("release_view", rel_id=rel_id))

    @app.route("/release/<int:rel_id>/withdraw", methods=["POST"])
    @m.login_required()
    def release_withdraw(rel_id):
        rel = load_release(rel_id)
        if rel["created_by"] != g.user["id"] or rel["status"] != "pending":
            abort(403)
        db().execute("UPDATE releases SET status='withdrawn' WHERE id=?", (rel_id,))
        db().commit()
        rel_audit("withdrawn", rel_id)
        flash(f"{rel['rel_no']} withdrawn.", "ok")
        return redirect(url_for("releases_list"))

    @app.route("/release/<int:rel_id>/ack", methods=["POST"])
    @m.login_required("dept")
    def release_ack(rel_id):
        rel = load_release(rel_id)
        ack = my_ack(rel_id)
        if ack is None or ack["status"] not in ("pending", "query"):
            abort(403)
        action, remarks = request.form.get("action"), request.form.get("remarks", "").strip()
        if action == "query":
            if not remarks:
                flash("Write your query.", "error")
                return redirect(url_for("release_view", rel_id=rel_id))
            new = "query"
        elif action == "ack":
            new = "acknowledged"
        else:
            abort(400)
        con = db()
        con.execute("UPDATE release_acks SET status=?, user_id=?, ts=?, remarks=? WHERE id=?",
                    (new, g.user["id"], m.now(), remarks, ack["id"]))
        opened_purchase = False
        if new == "acknowledged" and ack["department"] == PRODUCTION and rel["rtype"] == "production":
            # Production has accepted: now the BO items go to Purchase
            cur = con.execute("""UPDATE release_acks SET status='pending', opened_at=? WHERE release_id=?
                                 AND department=? AND status='waiting'""", (m.now(), rel_id, PURCHASE))
            opened_purchase = cur.rowcount > 0
        con.commit()
        rel_audit(f"{ack['department']}: {'acknowledged' if new == 'acknowledged' else 'query raised'}", rel_id,
                  remarks or None)
        releaser = db().execute("SELECT email FROM users WHERE id=?", (rel["released_by"],)).fetchone()
        if new == "query":
            notify([rel["creator_email"], releaser["email"] if releaser else ""],
                   f"[{rel['rel_no']}] QUERY from {ack['department']} - {rel['project']}",
                   f"{g.user['full_name']} ({ack['department']}) raised a query on {rel['rel_no']}:\n\n{remarks}"
                   f"\n\nOpen: {link(rel_id)}")
            flash("Query sent to the design team.", "ok")
        else:
            flash("Acknowledged. Thank you.", "ok")
        if opened_purchase:
            rel_audit("BO items released to Purchase (after Production acknowledgment)", rel_id)
            notify(dept_emails(PURCHASE, rel["region"]) + [rel["creator_email"]],
                   f"[{rel['rel_no']}] BO item drawings for purchase - {rel['project']}",
                   f"Production has acknowledged {rel['rel_no']} (project {rel['project']}).\n"
                   f"The bought-out item drawings are now released to Purchase.\n\nOpen and acknowledge: {link(rel_id)}")
        return redirect(url_for("release_view", rel_id=rel_id))

    # ----------------------------------------------------------- lists
    @app.route("/inbox")
    @m.login_required("dept")
    def dept_inbox():
        sql, params = visible_sql()
        rows = db().execute(
            f"""SELECT r.*, a.status AS ack_status, a.opened_at, a.ts AS ack_ts, u.full_name AS releaser_name
                FROM releases r JOIN release_acks a ON a.release_id=r.id LEFT JOIN users u ON u.id=r.released_by
                WHERE {sql} AND a.department=? AND a.status<>'waiting'
                ORDER BY CASE a.status WHEN 'pending' THEN 0 WHEN 'query' THEN 1 ELSE 2 END, r.released_at DESC
                LIMIT 200""", params + [g.user["department"]]).fetchall()
        return render_template("dept_inbox.html", rows=rows)

    @app.route("/releases")
    @m.login_required()
    def releases_list():
        if g.user["role"] == "dept":
            return redirect(url_for("dept_inbox"))
        sql, params = visible_sql()
        a = request.args
        if a.get("type") in RTYPES:
            sql += " AND r.rtype=?"
            params.append(a["type"])
        if a.get("status"):
            sql += " AND r.status=?"
            params.append(a["status"])
        if a.get("q"):
            q = f"%{a['q'].strip()}%"
            sql += """ AND (r.rel_no LIKE ? OR r.project LIKE ? OR EXISTS (SELECT 1 FROM release_drawings d
                       WHERE d.release_id=r.id AND d.drawing_no LIKE ?))"""
            params += [q, q, q]
        rows = db().execute(
            f"""SELECT r.*, u.full_name AS creator_name, rb.full_name AS releaser_name,
                   (SELECT COUNT(*) FROM release_drawings d WHERE d.release_id=r.id) AS n_drawings,
                   (SELECT GROUP_CONCAT(x.department || ':' || x.status, ', ') FROM release_acks x
                    WHERE x.release_id=r.id) AS ack_summary
                FROM releases r JOIN users u ON u.id=r.created_by LEFT JOIN users rb ON rb.id=r.released_by
                WHERE {sql} ORDER BY r.id DESC LIMIT 500""", params).fetchall()
        return render_template("releases_list.html", rows=rows, args=a)

    @app.route("/acks/pending")
    @m.login_required()
    def acks_pending():
        u = g.user
        if not (u["role"] in ("admin", "lead") or perms(u)):
            abort(403)
        sql, params = visible_sql()
        rows = db().execute(
            f"""SELECT r.id, r.rel_no, r.rtype, r.project, r.region, a.department, a.status, a.opened_at, a.remarks
                FROM release_acks a JOIN releases r ON r.id=a.release_id
                WHERE {sql} AND a.status IN ('pending', 'query', 'waiting') ORDER BY a.opened_at""", params).fetchall()
        today = datetime.now()
        out = []
        for r in rows:
            days = (today - datetime.strptime(r["opened_at"], "%Y-%m-%d %H:%M:%S")).days if r["opened_at"] else None
            out.append({**dict(r), "days": days})
        return render_template("acks_pending.html", rows=out)

    @app.route("/drawings")
    @m.login_required()
    def drawing_register():
        """One line per drawing number: latest revision, customer status, current production revision."""
        q = request.args.get("q", "").strip()
        like = f"%{q}%"
        con = db()
        nos = [r[0] for r in con.execute(
            """SELECT drawing_no FROM (
                   SELECT d.drawing_no, r.project FROM drawings d JOIN requests r ON r.id=d.request_id
                   UNION SELECT rd.drawing_no, rl.project FROM release_drawings rd JOIN releases rl ON rl.id=rd.release_id)
               WHERE (? = '' OR drawing_no LIKE ? OR project LIKE ?) GROUP BY drawing_no ORDER BY drawing_no LIMIT 500""",
            (q, like, like)).fetchall()]
        lines = []
        for no in nos:
            sent = con.execute("""SELECT d.revision, r.tr_no, r.id, r.sent_at, r.project, r.party_name FROM drawings d
                                  JOIN requests r ON r.id=d.request_id WHERE d.drawing_no=? AND r.status='sent'
                                  ORDER BY r.sent_at DESC, r.id DESC LIMIT 1""", (no,)).fetchone()
            prod = con.execute("""SELECT rd.revision, r.rel_no, r.id, r.released_at, r.project,
                                         (SELECT a.status FROM release_acks a WHERE a.release_id=r.id
                                          AND a.department='Production') AS ack
                                  FROM release_drawings rd JOIN releases r ON r.id=rd.release_id
                                  WHERE rd.drawing_no=? AND r.status='released' AND r.rtype='production'
                                  ORDER BY r.released_at DESC, r.id DESC""", (no,)).fetchall()
            appr = latest_approval(no, sent["revision"]) if sent else None
            current = prod[0] if prod else None
            superseded = sorted({p["revision"] for p in prod[1:] if not current or p["revision"] != current["revision"]})
            lines.append({"no": no, "project": (sent or current or {"project": ""})["project"], "sent": sent,
                          "appr": appr, "prod": current, "superseded": superseded,
                          "is_bo": con.execute("SELECT MAX(is_bo) FROM release_drawings WHERE drawing_no=?",
                                               (no,)).fetchone()[0]})
        return render_template("drawing_register.html", lines=lines, q=q)
