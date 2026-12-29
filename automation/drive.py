"""Google Drive HTTPS API, OAuth refresh and private appDataFolder checkpoint."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from .core import InvalidInput

STATE_NAME = "hamburger-retirement-state-v1.json"


class Drive:
    def __init__(self, credentials, namespace):
        if not re.fullmatch(r"[a-z0-9][a-z0-9\-/]{0,150}", namespace):
            raise InvalidInput("INVALID_STATE_NAMESPACE")
        self.state_name = namespace.replace("/", "-") + "-" + STATE_NAME
        self.state_id = None
        self.credentials = credentials
        payload = urllib.parse.urlencode({"client_id": credentials["client_id"], "client_secret": credentials["client_secret"],
                                          "refresh_token": credentials["refresh_token"], "grant_type": "refresh_token"}).encode()
        token = self._request("https://oauth2.googleapis.com/token", method="POST", body=payload,
                              headers={"Content-Type": "application/x-www-form-urlencoded"}, authenticated=False)
        self.token = token["access_token"]

    def _request(self, url, method="GET", body=None, headers=None, authenticated=True, raw=False, limit=10_000_000):
        if not url.startswith(("https://www.googleapis.com/", "https://oauth2.googleapis.com/")):
            raise InvalidInput("UNEXPECTED_API_HOST")
        request_headers = dict(headers or {})
        if authenticated:
            request_headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise InvalidInput("DRIVE_RESPONSE_TOO_LARGE")
            return data if raw else json.loads(data)
        except urllib.error.HTTPError as error:
            service = "DRIVE" if authenticated else "OAUTH"
            raise InvalidInput(f"GOOGLE_{service}_HTTP_{error.code}") from None
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as error:
            raise InvalidInput(f"GOOGLE_DRIVE_REQUEST_FAILED_{type(error).__name__}") from None

    def _list(self, **params):
        files, token = [], None
        while True:
            query = {**params, "pageSize": 1000, "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,modifiedTime,createdTime,md5Checksum,version,size)"}
            if token:
                query["pageToken"] = token
            response = self._request("https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(query))
            if response.get("incompleteSearch"):
                raise InvalidInput("DRIVE_INCOMPLETE_LIST")
            files.extend(response.get("files", []))
            token = response.get("nextPageToken")
            if not token:
                return files
            if len(files) > 10000:
                raise InvalidInput("DRIVE_FOLDER_TOO_LARGE")

    def list_catalog(self, folder_id, selectors, allow_missing=False):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
            raise InvalidInput("INVALID_FOLDER_ID")
        files = self._list(q=f"'{folder_id}' in parents and trashed=false", spaces="drive")
        result = {}
        for stream, pattern in selectors.items():
            candidates = [f for f in files if re.fullmatch(pattern, f["name"], flags=re.I)]
            if not candidates:
                if allow_missing:
                    continue
                raise InvalidInput("LATEST_INPUT_NOT_FOUND")
            candidates.sort(key=lambda f: (f["modifiedTime"], f["id"]), reverse=True)
            if len(candidates) > 1 and candidates[0]["modifiedTime"] == candidates[1]["modifiedTime"]:
                raise InvalidInput("AMBIGUOUS_LATEST_INPUT")
            selected = candidates[0]
            if int(selected.get("size", "0")) > (12_000_000 if stream == "screenshot" else 2_000_000):
                raise InvalidInput("INPUT_TOO_LARGE")
            result[stream] = selected
        if len({s["id"] for s in result.values()}) != len(result):
            raise InvalidInput("SOURCE_SELECTORS_OVERLAP")
        return result

    def list_batches(self, folder_id, selectors):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
            raise InvalidInput("INVALID_FOLDER_ID")
        from datetime import date
        files = self._list(q=f"'{folder_id}' in parents and trashed=false", spaces="drive")
        batches = {}
        for stream, pattern in selectors.items():
            for item in files:
                match = re.fullmatch(pattern, item['name'], flags=re.I)
                if not match:
                    continue
                cycle = match.group('cycle')
                date.fromisoformat(cycle)
                if int(item.get('size', '0')) > (12_000_000 if stream == 'screenshot' else 2_000_000):
                    raise InvalidInput('INPUT_TOO_LARGE')
                selected = batches.setdefault(cycle, {}).get(stream)
                if selected and item['modifiedTime'] == selected['modifiedTime'] and item['id'] != selected['id']:
                    raise InvalidInput('AMBIGUOUS_DATED_BATCH')
                if not selected or item['modifiedTime'] > selected['modifiedTime']:
                    batches[cycle][stream] = {**item, 'cycleDate': cycle}
        return batches

    def list_inputs(self, folder_id, selectors):
        # Legacy local acceptance interface. Upload dates are NOT used by the production cycle coordinator.
        return {stream: {"id": item["id"], "asOf": datetime.fromisoformat(item["modifiedTime"].replace("Z", "+00:00")).astimezone(ZoneInfo("Asia/Taipei")).date().isoformat(),
                         "raw": self.download(item["id"], limit=12_000_000 if stream == "screenshot" else 2_000_000)}
                for stream, item in self.list_catalog(folder_id, selectors).items()}

    def download(self, file_id, limit=10_000_000):
        return self._request("https://www.googleapis.com/drive/v3/files/" + urllib.parse.quote(file_id, safe="") + "?alt=media", raw=True, limit=limit)

    def load_state(self):
        matches = self._list(q=f"name='{self.state_name}' and trashed=false", spaces="appDataFolder")
        if len(matches) > 1:
            raise InvalidInput("DUPLICATE_PRIVATE_CHECKPOINT")
        if not matches:
            return None
        self.state_id = matches[0]["id"]
        return json.loads(self.download(self.state_id))

    def save_state(self, state):
        content = json.dumps(state, ensure_ascii=False, allow_nan=False).encode()
        if self.state_id:
            url = "https://www.googleapis.com/upload/drive/v3/files/" + urllib.parse.quote(self.state_id, safe="") + "?uploadType=media"
            self._request(url, method="PATCH", body=content, headers={"Content-Type": "application/json"})
        else:
            boundary = "retirement_state_boundary"
            metadata = json.dumps({"name": self.state_name, "parents": ["appDataFolder"]}).encode()
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + metadata +
                    f"\r\n--{boundary}\r\nContent-Type: application/json\r\n\r\n".encode() + content + f"\r\n--{boundary}--\r\n".encode())
            result = self._request("https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id", method="POST", body=body,
                                   headers={"Content-Type": "multipart/related; boundary=" + boundary})
            self.state_id = result["id"]
