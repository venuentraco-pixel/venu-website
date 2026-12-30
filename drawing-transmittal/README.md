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

## Design output door (internal releases)

Besides customer transmittals, the app releases design output inside the company. Every release gets a number,
goes through a named releaser, and each receiving department acknowledges in the app.

| Release | No. | Goes to | Allowed after | Released by (set per person in Users) |
|---|---|---|---|---|
| Production drawing release | PR-KER-2027-0001 | Production; BO items to Purchase **after Production acknowledges** | Customer approval of every drawing revision | People with "Can release production drawings" (e.g. Sayan, Venugopalan) |
| Quantity variation sheet | QV-... | Projects/Sales | Customer approval | People with "Can release QVS" |
| Approved drawings to departments | CR-... | Departments selected (QC, Stores, Site ...) | Customer approval | People with "Can release customer-approved drawings" (e.g. Sudipto, Venugopalan) |

How it works:

1. **Customer reply:** on a sent customer transmittal, the lead (or admin) clicks **Record customer reply**, selects
   Approved / Approved with comments / Rejected for each drawing, enters the date and attaches the customer's mail.
2. **New release:** the engineer opens **New Release**, chooses the type, lists drawings (production: tick "BO" for
   bought-out items) and attaches files (production: BO drawings / BO list in the separate BO field).
3. **Gate:** the release button works only when every drawing revision has customer approval. The admin (HoD) can
   **allow an early release** with a written reason; it is then shown in red to everyone as
   "Released before customer approval".
4. **Release:** the releaser checks and releases. Receiving department users get a mail (if the notification mailbox
   is set) and see it in their **Inbox**.
5. **Acknowledge:** each department clicks **Received and accepted** or **Raise a query**. For production releases,
   Purchase receives the BO drawings only after Production acknowledges, and Purchase sees only the BO items.
6. **Revision control:** when a new revision is released to Production, the older released revision is marked
   **SUPERSEDED** and Production is told to withdraw old prints. The **Drawing Register** shows the current
   production revision of every drawing.
7. **Follow-up:** **Pending Acks** lists every release not yet acknowledged, with days open.

Setup for this:
- **Users:** create department users (role "department user", choose the department; set a region if, for example,
  Kerala production should see only Kerala releases). Tick release authority for the named releasers.
- **Settings > Internal releases:** departments list, app address (for links in mails), and a notification mailbox
  (for example design@entracogroup.com and its password) for automatic mails.

## Built-in checks

| Check | Why |
|---|---|
| Drawing number and revision are mandatory | No drawing goes out without revision |
| Lead sees "earlier issues of this drawing" and a warning if the **same revision** was already sent | Catches wrong / old revision |
| Only allowed file types (default: pdf, dwg, dxf, dwf, zip, office files, images) | Native Inventor models (ipt/iam) and step files are blocked unless the admin allows them |
| Total size limit per mail (default 18 MB) | Google accepts 25 MB, but attachments grow about 33% when encoded |
| Above the limit, files go to the Synology NAS and the mail carries a download link (optional) | Large drawing sets still go through the same approval and log |
| Maximum 100 recipients per mail | Google SMTP limit |
| Lead must tick "I have checked..." before sending | Forces a conscious check |
| Engineer cannot send directly; lead of another region cannot see the request | Control and confidentiality |

---

## Option A: Setup on a Windows office PC (step by step)

Use one PC that stays on during office hours (or a small server). All engineers open the app in a browser from their own PCs on the office network.

### 1. Google Workspace: app password for each lead

The company mail is on Google Workspace. The app sends through `smtp.gmail.com` (port 587, STARTTLS)
with the lead's full email as login. Google does not accept the normal password for this. Each lead needs an **app password**:

1. The lead signs in to their Google account and opens `myaccount.google.com/security`. 2-Step Verification must be ON.
2. Open `myaccount.google.com/apppasswords`, type a name like "Drawing Transmittal", click Create.
3. Copy the 16-character password. Paste it in the app under **My Mail Login** and click **Test and save**.

If step 2 says *"The setting you are looking for is not available for your account"*, the Google Workspace admin has
blocked app passwords. Ask the admin to allow them (Admin console > Security > 2-Step Verification / app passwords).
Another option for IT is Google's SMTP relay service (`smtp-relay.gmail.com`), which checks the office static IP
instead of a password. In that case set the SMTP server to `smtp-relay.gmail.com` and untick "Server needs login".

Notes for Gmail:
- Mail sent from the app appears in the lead's Gmail **Sent** folder by itself. Keep IMAP blank and "BCC to lead" off.
- If a lead changes their Google password, Google cancels all their app passwords. They must create a new one.
- Limits: 25 MB per mail (so 18 MB of attachments), 100 recipients per mail, 2,000 mails per user per day.

### 2. Install Python on the server PC

1. Download Python 3.12 or newer from python.org.
2. During install, tick **"Add Python to PATH"**.

### 3. Copy the app and run setup (one time)

1. Copy the ZIP to the server PC and **extract it fully** (right-click > Extract All), for example to `D:\DrawingTransmittal`.
   Do not run anything from inside the ZIP window.
2. Double-click **`setup.bat`**. It checks Python, creates the `venv` folder, downloads the libraries (needs internet)
   and asks for the first admin username and password.
3. Wait for **SETUP COMPLETE**.

### 4. Start the server

Double-click **`start_server.bat`**. The window must stay open and show:

```
Drawing Transmittal server running.
  On this PC      : http://localhost:8080
  From other PCs  : http://192.168.x.x:8080
```

Closing this window stops the app. If the window shows `[ERROR]`, read the message; it says what to do.

If other PCs cannot open the app but `localhost` works on the server PC, allow port 8080 in Windows Firewall.
Run Command Prompt **as administrator** and paste:

```
netsh advfirewall firewall add rule name="Drawing Transmittal 8080" dir=in action=allow protocol=TCP localport=8080 profile=private,domain
```

To start automatically after reboot, add `start_server.bat` in Windows Task Scheduler ("At startup").
Ask IT to reserve the server PC's IP address on the router, so the address does not change.

### 5. First-time configuration (as admin)

1. Open `http://<server-ip>:8080` and log in as admin.
2. **Settings**: click **Fill Google Workspace values**, then fill the company name, regions, "Always CC" (your email) and allowed file types. Save.
3. **Users**: create one **lead** per region (with designation, used in the mail signature) and the engineers with their region.
4. Each lead logs in, opens **My Mail Login**, and clicks **Test login only** to confirm the mail server login works. They can save the password (encrypted) or type it at each approval.
5. Do one test transmittal to your own external Gmail before going live.

### 6. Optional: large files through the Synology NAS

When the total size is above 18 MB, the app can upload the files to the Synology NAS at the time of approval
and put a download link (with expiry) in the mail instead of attachments.

On the NAS (DSM), done by whoever manages the NAS:
1. Create a shared folder, for example `Transmittals`.
2. Create a NAS user, for example `transmittal`, with Read/Write on this folder only and **No access** to all other folders.
   Allow File Station for this user. Keep 2-step verification **off** for this user (the app cannot type a code).
3. External access: share links must open from outside the office. Set this in Control Panel > External Access
   (QuickConnect, or DDNS with HTTPS and a proper certificate). Set the hostname under External Access > Advanced,
   because the share link uses that address.
4. Test: create one share link by hand in File Station and open it on a mobile phone using 4G, not office Wi-Fi.

In the app (admin > Settings > Large files):
1. Tick "Send large transmittals as a NAS download link".
2. NAS address used by this app: the **office LAN** address, for example `https://192.168.1.10:5001`.
3. NAS username/password of the `transmittal` user, folder `/Transmittals`, link validity (default 30 days),
   maximum size (default 500 MB).
4. Click **Save and test NAS login**.

Files are stored on the NAS in `/Transmittals/<TR number>/`. Links stop working after the expiry date, but the files
stay on the NAS. Clean the folder once a year as per your retention policy. If you set a link password, tell it to the
external party by phone, not in the same mail.

---

## Option B: Install on a Synology NAS (Container Manager)

Better than an office PC: the NAS is on 24x7, and VPN users who connect to the NAS can reach it.

**Check first:** DSM > Package Center > search **Container Manager**. If it can be installed, the NAS is supported
(most "+" models are; most "j" models are not). DSM 7.2 or newer is assumed.

1. **Install Container Manager** from Package Center. This creates a shared folder named `docker`.
2. **Copy the app:** in File Station, create the folder `docker/transmittal`. Upload all files of the extracted ZIP into it,
   so that `docker/transmittal/Dockerfile` and `docker/transmittal/docker-compose.yml` exist.
3. **Create the project:** Container Manager > **Project** > **Create**
   - Project name: `drawing-transmittal`
   - Path: `/docker/transmittal`
   - Source: **Use existing docker-compose.yml** > Next > (skip Web Station portal) > Done
   - The NAS downloads Python and the libraries and builds the app (needs internet, 3 to 10 minutes the first time).
4. **Open the app:** `http://<NAS-IP>:8085`. The first visit shows **First-time Setup**: create the admin there.
   Do this immediately after starting, because whoever opens it first creates the admin.
5. **DSM firewall** (only if it is enabled): Control Panel > Security > Firewall > allow TCP port **8085**.
6. **Backup:** add `docker/transmittal/data` to Hyper Backup. It holds the database, drawings and key files.
7. Then do the configuration in step 5 of Option A (settings, users, mail test).

Port: if 8085 is already used on the NAS, change the left number in `docker-compose.yml` (for example `"8095:8080"`),
then in Container Manager stop the project, **Build** it and start it again.

**Moving from the office PC to the NAS:** stop the app on the PC, copy the PC's whole `data` folder
(transmittal.db, uploads, and both `.key` files) into `docker/transmittal/data` on the NAS, then create/start the project.
All users, transmittals and saved passwords move with it.

**Updating the app later:** upload the new files over the old ones (never delete the `data` folder),
then Container Manager > Project > drawing-transmittal > Action > **Build**, and start it.

**Large files on the same NAS:** in Settings > Large files, use the NAS's own LAN address, for example `https://192.168.x.x:5001`.

---

## Data, backup and security

- All live data is in the `data` folder: `transmittal.db` (database), `uploads` (drawings), and two key files.
- **Back up the whole `data` folder daily** (to NAS or external disk). Without `mail_password.key`, saved mail passwords cannot be read; leads just need to enter them again.
- Do not share the `data` folder on the network. Only the app needs it.
- Lead mail passwords are stored encrypted, never in plain text. User login passwords are stored as hashes.
- When an employee leaves, untick **Active** for that user. Do not delete users, so the register history stays correct.
- This app is meant for the office LAN only. Do not expose port 8080 to the internet. For access from other locations (West Bengal, Nashik) use the company VPN, or ask IT to put it behind HTTPS.

## Limitations to know

- The NAS share link was tested against a mock NAS that follows Synology's published API, not against your real NAS. Do one real test before going live.
- Uploading to the NAS happens at approval time, so a 300 MB set takes a few minutes on the lead's screen.
- No email notification to the lead when a new request comes (the dashboard shows a count badge). Can be added later.
- Uses SQLite, which is fine for a few hundred transmittals per month and around 50 users.

## Files

| File | Purpose |
|---|---|
| `app.py` | Main application (screens, rules, approval flow) |
| `mailer.py` | Builds the mail and sends it through SMTP |
| `nas.py` | Uploads large transmittals to the Synology NAS and creates the share link |
| `releases.py` | Design output door: customer approval record, internal releases, acknowledgments, drawing register |
| `tests/test_workflow.py` | End-to-end test with a dummy mail server and a mock NAS (`pip install aiosmtpd`) |
| `tests/test_releases.py` | End-to-end test of the internal release workflow |
| `schema.sql` | Database tables |
| `setup.bat` | One-time setup on the server PC |
| `Dockerfile`, `docker-compose.yml` | Install on a Synology NAS (Container Manager) or any Docker host |
| `run_server.py` / `start_server.bat` | Start the server on the office network |
| `templates/`, `static/` | Screens and styling |
