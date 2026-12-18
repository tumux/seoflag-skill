"""Web Bot Auth: the scanner signs every request with an Ed25519 key (HTTP
Message Signatures, RFC 9421) and publishes the public key at
/.well-known/http-message-signatures-directory, so firewalls can verify who is
asking instead of guessing from the user agent."""
import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

REQUEST_TTL_SECONDS = 60
DIRECTORY_TTL_SECONDS = 3600
# Cache well inside the signature's validity so a cached copy never verifies as expired.
DIRECTORY_CACHE_SECONDS = 600


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def generate_bot_seed() -> str:
    """A fresh 32-byte Ed25519 seed, base64url: the value to store in BOT_SIGNING_KEY."""
    return b64url(os.urandom(32))


def jwk_thumbprint(jwk: dict) -> str:
    """RFC 7638 thumbprint: SHA-256 over the canonical {"crv","kty","x"} JSON, base64url."""
    canonical = json.dumps({"crv": jwk["crv"], "kty": jwk["kty"], "x": jwk["x"]}, separators=(",", ":"))
    return b64url(hashlib.sha256(canonical.encode()).digest())


@dataclass(frozen=True)
class BotSigner:
    key_id: str
    public_jwk: dict
    private_key: Ed25519PrivateKey


def bot_signer_from_seed(seed_b64url: str) -> BotSigner:
    seed = b64url_decode(seed_b64url)
    if len(seed) != 32:
        raise ValueError(f"BOT_SIGNING_KEY must be a base64url-encoded 32 bytes Ed25519 seed (got {len(seed)} bytes)")
    private_key = Ed25519PrivateKey.from_private_bytes(seed)
    x = b64url(private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    jwk = {"kty": "OKP", "crv": "Ed25519", "x": x}
    return BotSigner(key_id=jwk_thumbprint(jwk), public_jwk=jwk, private_key=private_key)


def build_signature_base(components: list[tuple[str, str]], signature_params: str) -> str:
    """RFC 9421 signature base: one line per covered component, then @signature-params."""
    lines = [f"{ident}: {value}" for ident, value in components]
    lines.append(f'"@signature-params": {signature_params}')
    return "\n".join(lines)


def _sign(signer: BotSigner, base: str) -> str:
    return base64.b64encode(signer.private_key.sign(base.encode())).decode()


def sign_request(signer: BotSigner, authority: str, signature_agent: str,
                 now: Optional[int] = None, nonce: Optional[str] = None) -> dict:
    """The Signature-Agent, Signature-Input and Signature headers for one outbound request."""
    created = now if now is not None else int(time.time())
    expires = created + REQUEST_TTL_SECONDS
    nonce = nonce or b64url(os.urandom(32))
    # Structured-field string form: Cloudflare rejects the dictionary form.
    agent = f'"{signature_agent}"'
    params = (f'("@authority" "signature-agent");created={created};expires={expires};'
              f'keyid="{signer.key_id}";alg="ed25519";nonce="{nonce}";tag="web-bot-auth"')
    base = build_signature_base([('"@authority"', authority), ('"signature-agent"', agent)], params)
    return {"Signature-Agent": agent, "Signature-Input": f"sig1={params}", "Signature": f"sig1=:{_sign(signer, base)}:"}


def sign_directory(signer: BotSigner, authority: str, now: Optional[int] = None) -> tuple[str, dict]:
    """The key directory document and the headers that sign it."""
    created = now if now is not None else int(time.time())
    expires = created + DIRECTORY_TTL_SECONDS
    # Cloudflare's review requires "@authority";req: the response is signed over the
    # authority of the request that fetched it (the host finally serving the directory).
    params = (f'("@authority";req);created={created};expires={expires};keyid="{signer.key_id}";'
              f'alg="ed25519";tag="http-message-signatures-directory"')
    base = build_signature_base([('"@authority";req', authority)], params)
    body = json.dumps({"keys": [{**signer.public_jwk, "kid": signer.key_id}]}, separators=(",", ":"))
    return body, {
        "Content-Type": "application/http-message-signatures-directory+json",
        "Signature-Input": f"sig1={params}",
        "Signature": f"sig1=:{_sign(signer, base)}:",
        "Cache-Control": f"public, max-age={DIRECTORY_CACHE_SECONDS}",
    }
