"""Minimal in-cluster Kubernetes API client for the monitor.

Only what it needs: paged JSON lists with the pod's service-account token, re-read on every
request because bound tokens rotate. No kubeconfig, no watch streams.
"""

import os
import ssl
from pathlib import Path

import httpx

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class KubeError(Exception):
    def __init__(self, status, reason):
        super().__init__(f"Kubernetes API {status}: {reason}")
        self.status = status
        self.reason = reason


class Kube:
    def __init__(self, base_url=None, token_file=ACCOUNT / "token", ca_file=ACCOUNT / "ca.crt",
                 transport=None, timeout=15):
        if base_url is None:
            host = os.environ["KUBERNETES_SERVICE_HOST"]
            host = f"[{host}]" if ":" in host else host
            base_url = f"https://{host}:{os.environ.get('KUBERNETES_SERVICE_PORT', '443')}"
        self.token_file = Path(token_file)
        verify = ssl.create_default_context(cafile=str(ca_file)) if transport is None else True
        self.http = httpx.Client(base_url=base_url, verify=verify, transport=transport, timeout=timeout,
                                 trust_env=False)

    def get(self, path, params=None):
        headers = {"Authorization": f"Bearer {self.token_file.read_text().strip()}", "Accept": "application/json"}
        response = self.http.get(path, params=params, headers=headers)
        if response.status_code >= 400:
            try:
                reason = response.json().get("reason") or response.reason_phrase
            except ValueError:
                reason = response.reason_phrase
            raise KubeError(response.status_code, reason)
        return response.json()

    def list(self, path):
        items, token = [], None
        while True:
            page = self.get(path, {"limit": 500, **({"continue": token} if token else {})})
            items += page.get("items", [])
            token = page.get("metadata", {}).get("continue")
            if not token:
                return items

    def close(self):
        self.http.close()
