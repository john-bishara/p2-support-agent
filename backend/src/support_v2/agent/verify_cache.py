"""A cache of model files that were hashed and matched their pinned sha256 (so a restart does not re-read 563 MB).

An entry is trusted only while the file's stamp (size, mtime, ctime, inode, device) is exactly what it was when the
full hash matched, AND the digest it matched is the digest pinned now. Any other change misses the cache and the file
is hashed again. The stamp is taken before the hash and recorded only if it is unchanged after it, so a file swapped
during the hash is never cached. ctime and inode cannot be set back with `touch -r`; someone with root on the host can
still forge a stamp (the container mounts the model folder read-only). A cache that is missing, corrupt or unwritable
is only a miss.
"""

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("support_v2.wolf_guard")


def stamp(file: Path) -> dict[str, int]:
    st = file.stat()
    return {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "ctime_ns": st.st_ctime_ns,
        "ino": st.st_ino,
        "dev": st.st_dev,
    }


class VerifyCache:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, dict[str, object]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def is_verified(self, file: Path, digest: str) -> bool:
        entry = self._read().get(str(file.resolve()))
        if not isinstance(entry, dict):
            return False
        try:
            return entry == {**stamp(file), "sha256": digest}
        except OSError:
            return False

    def record(self, file: Path, digest: str, before: dict[str, int]) -> None:
        """Call only after the full hash matched `digest`; `before` is the stamp taken before that hash."""
        try:
            now = stamp(file)
        except OSError:
            return
        if now != before:
            log.warning("model file %s changed while it was hashed: not cached", file.name)
            return
        entries = self._read()
        entries[str(file.resolve())] = {**now, "sha256": digest}
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(entries, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("could not write the verified-hash cache %s: %s", self.path, type(exc).__name__)
