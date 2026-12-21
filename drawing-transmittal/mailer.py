"""Builds and sends the transmittal email through the company mail server (SMTP).

The mail is sent from the approving lead's own email ID, using that lead's
own mail password (stored encrypted in the database).
"""
import html
import imaplib
import mimetypes
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, formatdate


def split_emails(text):
    if not text:
        return []
    parts = text.replace(";", ",").replace("\n", ",").split(",")
    return [p.strip() for p in parts if p.strip()]


def build_message(req, drawings, attachments, lead, engineer, settings, file_path_fn, share=None, logo=None):
    """Return an EmailMessage ready to send. file_path_fn(stored_name) -> path on disk.

    share: (url, expiry_text) when files are sent as a NAS download link instead of attachments.
    """
    msg = EmailMessage()
    msg["From"] = formataddr((lead["full_name"], lead["email"]))
    msg["To"] = ", ".join(split_emails(req["to_emails"]))

    cc = split_emails(req["cc_emails"])
    if settings.get("cc_engineer", "1") == "1" and engineer["email"] not in cc:
        cc.append(engineer["email"])
    cc += [e for e in split_emails(settings.get("always_cc", "")) if e not in cc]
    if cc:
        msg["Cc"] = ", ".join(cc)

    msg["Subject"] = f"{req['subject']} [{req['tr_no']}]"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=lead["email"].split("@")[-1])
    msg["Reply-To"] = lead["email"]

    company = settings.get("company_name", "")
    signature = f"{lead['full_name']}\n{lead['designation'] or ''}\n{company}".strip()

    # ---------- plain text part ----------
    lines = [req["message"].strip(), "", f"Transmittal No : {req['tr_no']}",
             f"Project        : {req['project']}", f"Purpose        : {req['purpose']}", "",
             "Drawings enclosed:"]
    for i, d in enumerate(drawings, 1):
        lines.append(f"  {i}. {d['drawing_no']}  Rev {d['revision']}  {d['title'] or ''}")
    total_mb = sum(a["size"] for a in attachments) / 1048576
    if share:
        lines += ["", f"The files are large ({total_mb:.1f} MB), so they are shared as a download link:",
                  f"  {share[0]}", f"  Link valid till {share[1]}.", "", "Files in the link:"]
        lines += [f"  - {a['orig_name']} ({a['size']/1048576:.1f} MB)" for a in attachments]
    lines += ["", "Regards,", signature]
    footer = settings.get("mail_footer", "").strip()
    if footer:
        lines += ["", footer]
    msg.set_content("\n".join(lines))

    # ---------- HTML part ----------
    e = html.escape
    rows = "".join(
        f"<tr><td style='border:1px solid #999;padding:4px 8px'>{i}</td>"
        f"<td style='border:1px solid #999;padding:4px 8px'>{e(d['drawing_no'])}</td>"
        f"<td style='border:1px solid #999;padding:4px 8px;text-align:center'>{e(d['revision'])}</td>"
        f"<td style='border:1px solid #999;padding:4px 8px'>{e(d['title'] or '')}</td></tr>"
        for i, d in enumerate(drawings, 1))
    th = "style='border:1px solid #999;padding:4px 8px;background:#e8eef5;text-align:left'"
    share_html = ""
    if share:
        items = "".join(f"<li>{e(a['orig_name'])} ({a['size']/1048576:.1f} MB)</li>" for a in attachments)
        share_html = (f'<div style="margin:14px 0;padding:10px 14px;border:1px solid #9cb8d8;background:#eef4fb">'
                      f'The files are large ({total_mb:.1f} MB), so they are shared as a download link:<br>'
                      f'<a href="{e(share[0])}" style="font-weight:bold">{e(share[0])}</a><br>'
                      f'Link valid till <b>{e(share[1])}</b>.<ul style="margin:6px 0">{items}</ul></div>')
    html_body = f"""
<div style="font-family:Arial,sans-serif;font-size:14px;color:#222">
  <p style="white-space:pre-wrap">{e(req['message'].strip())}</p>
  <table style="border-collapse:collapse;margin:10px 0">
    <tr><td style="padding:2px 10px 2px 0"><b>Transmittal No</b></td><td>{e(req['tr_no'])}</td></tr>
    <tr><td style="padding:2px 10px 2px 0"><b>Project</b></td><td>{e(req['project'])}</td></tr>
    <tr><td style="padding:2px 10px 2px 0"><b>Purpose</b></td><td>{e(req['purpose'])}</td></tr>
  </table>
  <table style="border-collapse:collapse">
    <tr><th {th}>Sl</th><th {th}>Drawing No</th><th {th}>Rev</th><th {th}>Title</th></tr>
    {rows}
  </table>
  {share_html}
  <p>Regards,<br>{'<br>'.join(e(x) for x in signature.splitlines())}</p>
  <!--LOGO-->
  {f'<p style="font-size:11px;color:#666;white-space:pre-wrap">{e(footer)}</p>' if footer else ''}
</div>"""
    logo_cid = make_msgid(domain="logo.local")[1:-1] if logo else None
    if logo:
        html_body = html_body.replace("<!--LOGO-->",
                                      f'<img src="cid:{logo_cid}" alt="{e(company)}" style="height:48px;max-width:220px">')
    msg.add_alternative(html_body, subtype="html")
    if logo:
        with open(logo, "rb") as fh:
            sub = "png" if logo.lower().endswith(".png") else "jpeg"
            msg.get_body(("html",)).add_related(fh.read(), "image", sub, cid=f"<{logo_cid}>")

    # ---------- attachments (not when sent as a NAS link) ----------
    for a in ([] if share else attachments):
        ctype, _ = mimetypes.guess_type(a["orig_name"])
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        with open(file_path_fn(a["stored_name"]), "rb") as f:
            msg.add_attachment(f.read(), maintype=maintype, subtype=subtype, filename=a["orig_name"])

    return msg, cc


def _ssl_context(settings):
    ctx = ssl.create_default_context()
    if settings.get("smtp_verify_cert", "1") != "1":
        # Only for in-house servers with self-signed certificates.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def send_message(msg, all_recipients, settings, username, password, envelope_from):
    host = settings.get("smtp_host", "").strip()
    port = int(settings.get("smtp_port", "587") or 587)
    security = settings.get("smtp_security", "starttls")
    if not host:
        raise RuntimeError("SMTP server is not configured. Ask the admin to fill Mail Server Settings.")

    ctx = _ssl_context(settings)
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, context=ctx, timeout=60)
    else:
        server = smtplib.SMTP(host, port, timeout=60)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if settings.get("smtp_auth", "1") == "1":
            server.login(username, password)
        server.send_message(msg, from_addr=envelope_from, to_addrs=all_recipients)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def save_to_sent_folder(msg, settings, username, password):
    """Optional: put a copy in the lead's Sent folder via IMAP. Returns error text or None."""
    host = settings.get("imap_host", "").strip()
    if not host:
        return None
    try:
        port = int(settings.get("imap_port", "993") or 993)
        folder = settings.get("imap_sent_folder", "Sent") or "Sent"
        imap = imaplib.IMAP4_SSL(host, port, ssl_context=_ssl_context(settings))
        try:
            imap.login(username, password)
            imap.append(f'"{folder}"', r"(\Seen)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except Exception as exc:  # do not fail the transmittal for this
        return f"Mail sent, but copy to Sent folder failed: {exc}"
    return None


def test_login(settings, username, password):
    """Connect and log in without sending. Raises on failure."""
    host = settings.get("smtp_host", "").strip()
    port = int(settings.get("smtp_port", "587") or 587)
    security = settings.get("smtp_security", "starttls")
    if not host:
        raise RuntimeError("SMTP server is not configured.")
    ctx = _ssl_context(settings)
    server = smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) if security == "ssl" \
        else smtplib.SMTP(host, port, timeout=30)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if settings.get("smtp_auth", "1") == "1":
            server.login(username, password)
    finally:
        try:
            server.quit()
        except Exception:
            pass
