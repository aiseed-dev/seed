# SPDX-License-Identifier: AGPL-3.0-or-later
"""テスト用のソフトのパスキー（P-256）。登録の答え（証明は none）と、入る時の答えを作る。

本物の端末の代わり。秘密の鍵はこのオブジェクトの中だけで、どこにも書かない。
つまみ: origin（違う元を送る）、rp_id（違う名で作る）、uv（本人の確かめの印を落とす）、count（使った回数）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

UP, UV, AT = 0x01, 0x04, 0x40


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class SoftKey:
    def __init__(self, origin: str = "http://localhost:8010", rp_id: str = "localhost") -> None:
        self.origin = origin
        self.rp_id = rp_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.user: bytes | None = None  # 登録の時に問いから受け取る（resident）
        self.count = 0

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client(self, kind: str, challenge: str, origin: str | None) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": challenge, "origin": origin or self.origin, "crossOrigin": False}
        ).encode()

    def _auth_data(self, rp_id: str | None, flags: int, count: int, attested: bytes = b"") -> bytes:
        rp_hash = hashlib.sha256((rp_id or self.rp_id).encode()).digest()
        return rp_hash + bytes([flags]) + struct.pack(">I", count) + attested

    def register(
        self, options: dict, origin: str | None = None, rp_id: str | None = None, uv: bool = True
    ) -> dict:
        """navigator.credentials.create の答え（JSON の形）。"""
        self.user = unb64u(options["user"]["id"])
        attested = b"\x00" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose()
        flags = UP | AT | (UV if uv else 0)
        auth = self._auth_data(rp_id or options["rp"]["id"], flags, self.count, attested)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {
            "id": b64u(self.cred_id),
            "rawId": b64u(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64u(self._client("webauthn.create", options["challenge"], origin)),
                "attestationObject": b64u(att),
                "transports": ["internal", "hybrid"],
            },
            "clientExtensionResults": {},
        }

    def login(
        self,
        options: dict,
        origin: str | None = None,
        rp_id: str | None = None,
        uv: bool = True,
        count: int | None = None,
        user: bytes | None = None,
    ) -> dict:
        """navigator.credentials.get の答え（JSON の形）。count を渡せばその回数、無ければ今の回数のまま。"""
        if count is not None:
            self.count = count
        flags = UP | (UV if uv else 0)
        auth = self._auth_data(rp_id or options.get("rpId"), flags, self.count)
        client = self._client("webauthn.get", options["challenge"], origin)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        handle = user if user is not None else self.user
        return {
            "id": b64u(self.cred_id),
            "rawId": b64u(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64u(client),
                "authenticatorData": b64u(auth),
                "signature": b64u(sig),
                "userHandle": b64u(handle) if handle else None,
            },
            "clientExtensionResults": {},
        }
