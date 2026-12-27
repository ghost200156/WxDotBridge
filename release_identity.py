"""Windows maintainer tool: new per-user DPAPI-wrapped release identity, never uploaded."""
import base64,os
from pathlib import Path
import win32crypt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
def location():
    base=Path(__file__).resolve().parent.parent/".WxDotBridge-publishing"
    if base.resolve()!=base:raise RuntimeError("redirect")
    return base/"publisher.dpapi"
def prep():
    f=location()
    if not f.exists():
        f.parent.mkdir(exist_ok=True)
        raw=Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.Raw,serialization.PrivateFormat.Raw,serialization.NoEncryption())
        wrapped=win32crypt.CryptProtectData(raw,"WxDotBridge release identity",None,None,None,1)
        with f.open("xb") as out:out.write(wrapped);out.flush();os.fsync(out.fileno())
    return key()
def key():
    f=location()
    if f.resolve()!=f:raise RuntimeError("redirect")
    _,raw=win32crypt.CryptUnprotectData(f.read_bytes(),None,None,None,1)
    return Ed25519PrivateKey.from_private_bytes(raw)
def pub(k):return k.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex()
if __name__=="__main__":print(pub(prep()))
