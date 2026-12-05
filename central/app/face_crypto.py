"""Encrypted dlib vectors. Associated data binds each record to its owner and version."""
import base64
import hmac
import json
import os
import struct

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VECTOR = struct.Struct("!128d")


class TemplateKeys:
    def __init__(self, active, encoded):
        self.active = active
        self.keys = {name: AESGCM(base64.b64decode(value, validate=True)) for name, value in encoded.items()}
        self.issuance_keys = {name: hmac.digest(base64.b64decode(value), b"FaceTech member code issuance v1", "sha256")
                              for name, value in encoded.items()}
        if active not in self.keys or any(len(base64.b64decode(value)) != 32 for value in encoded.values()):
            raise ValueError("A 32-byte active template key is required.")

    def issuance_code(self, version, request_scope):
        signature = hmac.digest(self.issuance_keys[version], request_scope.encode("ascii"), "sha256")
        return base64.urlsafe_b64encode(signature).rstrip(b"=").decode()

    @classmethod
    def from_env(cls):
        return cls(os.environ["FT_ACTIVE_TEMPLATE_KEY"], json.loads(os.environ["FT_TEMPLATE_KEYS"]))

    @staticmethod
    def associated(chain, member, revision, model, key):
        return json.dumps([str(chain), str(member), revision, model, key], separators=(",", ":")).encode()

    def encrypt(self, vector, chain, member, revision, model):
        nonce = os.urandom(12)
        aad = self.associated(chain, member, revision, model, self.active)
        return nonce + self.keys[self.active].encrypt(nonce, VECTOR.pack(*vector), aad)

    def decrypt(self, row):
        key = row["key_version"]
        aad = self.associated(row["chain_id"], row["member_id"], row["consent_revision"], row["model_version"], key)
        data = row["ciphertext"]
        return VECTOR.unpack(self.keys[key].decrypt(data[:12], data[12:], aad))
