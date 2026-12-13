"""One-time copy of FIOS's history from the Vercel Blob store into the local store folder (backend/data/store).

    BLOB_READ_WRITE_TOKEN=... python -m app.signals.history_import

Copies every file (ledger days, learning pool, Jev answers, minute bars) to the same path under the local
folder. Files already there are kept, so it is safe to run again. After it, FIOS runs without the token.
"""
from __future__ import annotations

import asyncio
import os
import sys

from app.signals import ledger


async def copy_all(tok: str) -> tuple[int, int]:
    paths = await ledger._list("", tok)
    copied = kept = 0
    for p in paths:
        dest = ledger._local(p)
        if dest.exists():
            kept += 1
            continue
        body = await ledger.get_bytes(p, tok)
        if body is None:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(body)
        tmp.replace(dest)
        copied += 1
    return copied, kept


def main() -> int:
    tok = os.getenv("BLOB_READ_WRITE_TOKEN")
    if not tok:
        print("BLOB_READ_WRITE_TOKEN is not set: nothing to import.")
        return 1
    copied, kept = asyncio.run(copy_all(tok))
    print(f"History import: {copied} files copied, {kept} already here, into {ledger.LOCAL_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
