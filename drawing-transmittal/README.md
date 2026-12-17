# Drawing Transmittal App

A small office web app to control drawings going to external parties
(consultants, clients, contractors).

- **Engineer** fills project, external party, drawing list (drawing no + revision), attaches files, writes the mail and submits.
- **Regional lead** (Kerala / West Bengal / Nashik) sees only their region's requests, checks, corrects if needed, and clicks **Approve and Send**.
  The mail goes out from **the lead's own email ID** through the company mail server. Or the lead returns it with a reason.
- **Admin** manages users, mail server settings and allowed file types, and can see everything.
- Every transmittal gets a number like `TR-KER-2026-0001`. Every action (submit, edit, send, reject, download) is logged.
  The register can be filtered and exported to Excel (CSV).

## What the external party receives

- From: the regional lead (e.g. `Rajesh M <rajesh@yourcompany.com>`)
- To: external party emails. CC: the engineer, plus anyone in "Always CC" (e.g. Head of Design)
- Subject: `<subject> [TR-KER-2026-0001]`
- Body: message, transmittal number, project, purpose, a drawing table (Sl / Drawing No / Rev / Title), lead's signature and the company disclaimer
- Attachments: the uploaded files with their original names

## Built-in checks

| Check | Why |
|---|---|
| Drawing number and revision are mandatory | No drawing goes out without revision |
| Lead sees "earlier issues of this drawing" and a warning if the **same revision** was already sent | Catches wrong / old revision |
| Only allowed file types (default: pdf, dwg, dxf, dwf, zip, office files, images) | Native Inventor models (ipt/iam) and step files are blocked unless the admin allows them |
| Total size limit per mail (default 20 MB) | Avoids bounce from mail servers |
| Lead must tick "I have checked..." before sending | Forces a conscious check |
| Engineer cannot send directly; lead of another region cannot see the request | Control and confidentiality |

---

## Setup (step by step, Windows office PC)

Use one PC that stays on during office hours (or a small server). All engineers open the app in a browser from their own PCs on the office network.

### 1. Get the mail server details from your mail vendor / IT

Ask the "black box" mail server vendor for:

1. SMTP server name (e.g. `mail.yourcompany.com`) and port (587 or 465)
2. Security type: STARTTLS (587) or SSL (465)
3. Login name: full email or only the name part
4. Whether the server allows sending from an application on the office PC (some servers allow only Outlook; ask them to allow SMTP login for the lead accounts)
5. Maximum mail size allowed
6. (Optional) IMAP server and port, if you want a copy in the lead's Sent folder

### 2. Install Python on the server PC

1. Download Python 3.12 or newer from python.org.
2. During install, tick **"Add Python to PATH"**.

### 3. Copy the app and install

Copy the `drawing-transmittal` folder to the server PC, for example `D:\DrawingTransmittal`. Then open Command Prompt:

```
cd /d D:\DrawingTransmittal
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py init
```

`init` creates the database and asks for the first admin username and password.

### 4. Start the server

Double-click `start_server.bat`. It shows something like:

```
Drawing Transmittal server running. Open http://192.168.1.20:8080 from office computers.
```

If Windows Firewall asks, allow access on **Private networks**.
To start automatically after reboot, add `start_server.bat` in Windows Task Scheduler ("At startup").

### 5. First-time configuration (as admin)

1. Open `http://<server-ip>:8080` and log in as admin.
2. **Settings**: company name, regions, SMTP details from step 1, "Always CC" (your email), allowed file types, size limit.
3. **Users**: create one **lead** per region (with designation, used in the mail signature) and the engineers with their region.
4. Each lead logs in, opens **My Mail Login**, and clicks **Test login only** to confirm the mail server login works. They can save the password (encrypted) or type it at each approval.
5. Do one test transmittal to your own external Gmail before going live.

---

## Data, backup and security

- All live data is in the `data` folder: `transmittal.db` (database), `uploads` (drawings), and two key files.
- **Back up the whole `data` folder daily** (to NAS or external disk). Without `mail_password.key`, saved mail passwords cannot be read; leads just need to enter them again.
- Do not share the `data` folder on the network. Only the app needs it.
- Lead mail passwords are stored encrypted, never in plain text. User login passwords are stored as hashes.
- When an employee leaves, untick **Active** for that user. Do not delete users, so the register history stays correct.
- This app is meant for the office LAN only. Do not expose port 8080 to the internet. For access from other locations (West Bengal, Nashik) use the company VPN, or ask IT to put it behind HTTPS.

## Limitations to know

- Mail sent by the app does not appear in the lead's Outlook Sent folder by itself. Each lead gets a BCC copy in the inbox; fill IMAP settings if you also want it in Sent.
- No email notification to the lead when a new request comes (the dashboard shows a count badge). Can be added later.
- Uses SQLite, which is fine for a few hundred transmittals per month and around 50 users.

## Files

| File | Purpose |
|---|---|
| `app.py` | Main application (screens, rules, approval flow) |
| `mailer.py` | Builds the mail and sends it through SMTP |
| `schema.sql` | Database tables |
| `run_server.py` / `start_server.bat` | Start the server on the office network |
| `templates/`, `static/` | Screens and styling |
