import configparser
import hashlib
import hmac
import http.client
import json
import time
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

CONTROL = ".cosserver-control"


class Cos:
    def __init__(self, config, bucket, region):
        ini = configparser.ConfigParser(interpolation=None)
        ini.read_string(Path(config).read_text(encoding="utf-8-sig"))
        remote = ini["cos"]
        endpoint = f"cos.{region}.myqcloud.com"
        if remote["provider"] != "TencentCOS" or remote["endpoint"] not in (endpoint, f"https://{endpoint}"):
            raise ValueError("COS 连接的地域与 endpoint 不一致。")
        self.host = f"{bucket}.{endpoint}"
        self.access_id = remote["access_key_id"]
        self.secret = remote["secret_access_key"].encode()
        self.requests = 0
        self.timeout = 30
        self.clock_file = Path(config).with_name("cos-clock.json")
        try:
            self.offset = float(json.loads(self.clock_file.read_text())["offset"])
        except (OSError, ValueError, KeyError):
            self.offset = 0

    def request(self, method, key, parameters=None, data=None, headers=None, retry_clock=True):
        path = "/" + quote(key, safe="/-_.~")
        query = sorted((quote(k, safe=""), quote(v, safe="")) for k, v in (parameters or {}).items())
        query_string = "&".join(f"{name}={value}" for name, value in query)
        period = f"{int(time.time() + self.offset) - 60};{int(time.time() + self.offset) + 300}"
        sign_key = hmac.new(self.secret, period.encode(), hashlib.sha1).hexdigest()
        canonical = f"{method.lower()}\n/{key}\n{query_string}\nhost={self.host}\n"
        hashed = hashlib.sha1(canonical.encode()).hexdigest()
        signature = hmac.new(sign_key.encode(), f"sha1\n{period}\n{hashed}\n".encode(), hashlib.sha1).hexdigest()
        authorization = (
            f"q-sign-algorithm=sha1&q-ak={self.access_id}&q-sign-time={period}&q-key-time={period}"
            f"&q-header-list=host&q-url-param-list={';'.join(name for name, _ in query)}&q-signature={signature}"
        )
        connection = http.client.HTTPSConnection(self.host, timeout=self.timeout)
        try:
            self.requests += 1
            connection.request(method, path + ("?" + query_string if query_string else ""),
                               body=data, headers={"Host": self.host, "Authorization": authorization, **(headers or {})})
            response = connection.getresponse()
            server_date = response.getheader("Date")
            self.modified = response.getheader("Last-Modified")
            self.server_date = server_date
            if server_date:
                correction = parsedate_to_datetime(server_date).timestamp() - time.time()
                if response.status == 403 and retry_clock and abs(correction - self.offset) > 120:
                    response.read()
                    self.offset = correction
                    self.clock_file.write_text(json.dumps({"offset": correction}))
                    connection.close()
                    if hasattr(data, "seek"):
                        data.seek(0)
                    return self.request(method, key, parameters, data, headers, retry_clock=False)
            return response.status, response.read(32 * 1024 * 1024)
        finally:
            connection.close()

    def checked(self, method, key, allowed=(200,), **kwargs):
        status, body = self.request(method, key, **kwargs)
        if status not in allowed:
            try:
                code = ET.fromstring(body).findtext("Code", "Unknown")
            except ET.ParseError:
                code = "InvalidResponse"
            raise RuntimeError(f"COS {method} failed: HTTP {status} {code}.")
        return status, body

    def put_json(self, key, value):
        self.checked("PUT", key, data=json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

    def delete(self, key):
        self.checked("DELETE", key, allowed=(204, 404))

    def acquire(self, owner, key):
        status, _ = self.checked("POST", key, allowed=(200, 409),
                                 parameters={"append": "", "position": "0"}, data=owner)
        return status == 200

    def release(self, owner, key):
        status, body = self.checked("GET", key, allowed=(200, 404))
        if status == 404:
            return
        if body != owner:
            raise RuntimeError("Cloud lock changed ownership. Leaving it intact.")
        self.delete(key)
