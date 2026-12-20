"""Upload large transmittals to a Synology NAS and create an external download link.

Uses the official Synology File Station Web API (DSM 6 and DSM 7):
  SYNO.API.Info          find the API paths and versions on this NAS
  SYNO.API.Auth          login / logout
  SYNO.FileStation.Upload   upload files (creates the folder if missing)
  SYNO.FileStation.Sharing  create a share link with an expiry date

The app logs in with a dedicated NAS account that has access only to the
transmittal shared folder. That account must NOT have 2-step verification.
"""
from datetime import date, timedelta

import requests

APIS = ["SYNO.API.Auth", "SYNO.FileStation.Upload", "SYNO.FileStation.Sharing"]
PREFERRED_VERSION = {"SYNO.API.Auth": 6, "SYNO.FileStation.Upload": 2, "SYNO.FileStation.Sharing": 3}

AUTH_ERRORS = {
    400: "Wrong NAS username or password.",
    401: "NAS account is disabled.",
    402: "NAS account has no permission for File Station.",
    403: "NAS account has 2-step verification ON. Use a separate account without it for this app.",
    404: "2-step verification code failed.",
    407: "This computer's IP is blocked by the NAS (auto block). Unblock it in DSM Security settings.",
}
FILE_ERRORS = {
    105: "NAS account has no permission for this folder.",
    119: "NAS session expired.",
    401: "Unknown File Station error.",
    406: "Cannot create folder on NAS (no permission or name problem).",
    407: "Operation not permitted on NAS.",
    408: "Folder does not exist on NAS. Create the shared folder first.",
    414: "File already exists on NAS.",
    415: "NAS disk quota is full.",
    416: "NAS has no free space.",
    2000: "Sharing link error: no permission to share this folder.",
}


class NasError(Exception):
    pass


class SynologyClient:
    def __init__(self, base_url, username, password, verify_cert=True, timeout=60):
        self.base = base_url.rstrip("/")
        self.username, self.password = username, password
        self.verify = verify_cert
        self.timeout = timeout
        self.sid = None
        self.info = {}

    # ---------- low level ----------
    def _call(self, api, method, params=None, files=None, data=None, errors=None):
        info = self.info.get(api)
        if not info:
            raise NasError(f"NAS does not offer {api}. Check that File Station is enabled.")
        version = min(PREFERRED_VERSION.get(api, info["maxVersion"]), info["maxVersion"])
        url = f"{self.base}/webapi/{info['path']}"
        query = {"api": api, "version": version, "method": method}
        if self.sid:
            query["_sid"] = self.sid
        try:
            if files is not None:
                form = dict(query)
                form.update(data or {})
                r = requests.post(url, data=form, files=files, verify=self.verify, timeout=self.timeout * 10)
            else:
                query.update(params or {})
                r = requests.get(url, params=query, verify=self.verify, timeout=self.timeout)
            r.raise_for_status()
            js = r.json()
        except requests.exceptions.SSLError as exc:
            raise NasError(f"NAS certificate not trusted ({exc}). Use the NAS name that matches its "
                           "certificate, or untick 'Verify NAS certificate' in Settings.") from exc
        except requests.exceptions.RequestException as exc:
            raise NasError(f"Cannot reach the NAS at {self.base}: {exc}") from exc
        except ValueError as exc:
            raise NasError("NAS gave an unexpected reply. Check the NAS address and port.") from exc
        if not js.get("success"):
            code = (js.get("error") or {}).get("code")
            msg = (errors or FILE_ERRORS).get(code, "NAS error")
            raise NasError(f"{msg} (Synology error code {code}, {api} {method})")
        return js.get("data") or {}

    # ---------- session ----------
    def login(self):
        try:
            r = requests.get(f"{self.base}/webapi/query.cgi",
                             params={"api": "SYNO.API.Info", "version": 1, "method": "query",
                                     "query": ",".join(APIS)},
                             verify=self.verify, timeout=self.timeout)
            r.raise_for_status()
            self.info = r.json().get("data") or {}
        except requests.exceptions.SSLError as exc:
            raise NasError(f"NAS certificate not trusted ({exc}). Use the NAS name that matches its "
                           "certificate, or untick 'Verify NAS certificate' in Settings.") from exc
        except (requests.exceptions.RequestException, ValueError) as exc:
            raise NasError(f"Cannot reach the NAS at {self.base}: {exc}") from exc
        data = self._call("SYNO.API.Auth", "login",
                          {"account": self.username, "passwd": self.password,
                           "session": "FileStation", "format": "sid"}, errors=AUTH_ERRORS)
        self.sid = data.get("sid")
        if not self.sid:
            raise NasError("NAS login gave no session.")

    def logout(self):
        if self.sid:
            try:
                self._call("SYNO.API.Auth", "logout", {"session": "FileStation"}, errors=AUTH_ERRORS)
            except NasError:
                pass
            self.sid = None

    # ---------- work ----------
    def upload(self, folder, filename, fileobj):
        self._call("SYNO.FileStation.Upload", "upload",
                   data={"path": folder, "create_parents": "true", "overwrite": "true"},
                   files={"file": (filename, fileobj, "application/octet-stream")})

    def create_link(self, path, days, password=""):
        params = {"path": path, "date_expired": (date.today() + timedelta(days=days)).strftime("%Y-%m-%d")}
        if password:
            params["password"] = password
        data = self._call("SYNO.FileStation.Sharing", "create", params)
        links = data.get("links") or []
        if not links or not links[0].get("url"):
            raise NasError("NAS did not return a share link.")
        return links[0]["url"]


def publish_transmittal(settings, nas_password, tr_no, files):
    """Upload files to <nas_folder>/<tr_no>/ and return (share_url, expiry_date_text).

    files: list of (original_name, path_on_disk)
    """
    days = int(settings.get("nas_link_days") or 30)
    folder = settings["nas_folder"].rstrip("/") + "/" + tr_no
    client = SynologyClient(settings["nas_url"], settings["nas_user"], nas_password,
                            verify_cert=settings.get("nas_verify_cert", "1") == "1")
    client.login()
    try:
        for name, path in files:
            with open(path, "rb") as fh:
                client.upload(folder, name, fh)
        url = client.create_link(folder, days, settings.get("nas_link_password", ""))
    finally:
        client.logout()
    return url, (date.today() + timedelta(days=days)).strftime("%d-%m-%Y")


def test_connection(settings, nas_password):
    client = SynologyClient(settings["nas_url"], settings["nas_user"], nas_password,
                            verify_cert=settings.get("nas_verify_cert", "1") == "1")
    client.login()
    client.logout()
