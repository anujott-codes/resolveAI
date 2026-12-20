from io import BytesIO
from tokenize import detect_encoding

EXCLUDED = {
    ".git", ".venv", "venv", "env", ".tox", ".nox", "__pycache__", "node_modules",
    "site-packages", "build", "dist", "vendor", "vendored", "third_party", "generated",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
}


def eligible(path: str) -> bool:
    parts = path.split("/")
    return (
        path.endswith(".py") and not path.endswith(("_pb2.py", "_pb2_grpc.py"))
        and "\\" not in path and path.isprintable()
        and not any(part in ("", ".", "..") or part.lower() in EXCLUDED for part in parts)
    )


def decode_source(blob: bytes) -> str | None:
    if b"\0" in blob:
        return None
    try:
        encoding, _ = detect_encoding(BytesIO(blob).readline)
        return blob.decode(encoding)
    except (SyntaxError, UnicodeError, LookupError, ValueError):
        return None
