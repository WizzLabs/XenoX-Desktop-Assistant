"""Per-user Windows encryption. No silent downgrade when decryption fails."""
import base64
import os


def protect(value: str, scope: str):
    if not isinstance(value, str):
        raise ValueError("Invalid credential type")
    if os.name != "nt":
        return value
    import win32crypt
    blob = win32crypt.CryptProtectData(value.encode(), None, scope.encode(), None, None, 1)
    return {"dpapi_v1": base64.b64encode(blob).decode("ascii")}


def reveal(value, scope: str) -> str:
    if isinstance(value, str):
        return value
    try:
        if os.name == "nt" and isinstance(value, dict) and set(value) == {"dpapi_v1"}:
            import win32crypt
            raw = base64.b64decode(value["dpapi_v1"], validate=True)
            return win32crypt.CryptUnprotectData(raw, scope.encode(), None, None, 1)[1].decode()
    except Exception:
        pass
    raise RuntimeError("Credential inaccessible under this OS account")

