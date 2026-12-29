# -*- coding: utf8 -*-
##
#   Film.py       The film behind the button "Don Hector" on the display (js/film.js of the WebUI)
#
#   The WebUI brings its own film. Another one can be uploaded on /admin: it stays on this machine, next to
#   stats.db, and only the display of this machine gets it back, the network does not.
#
import json
import os
import tempfile
import threading

MAX_BYTES = 30 * 1000 * 1000
OFFSET_MS = 500             # the bell can be moved so far, earlier (-) or later (+)
CHUNK = 64 * 1024


class Film:
    def __init__(self, folder):
        self.folder = folder            # None = nothing can be kept
        self._lock = threading.Lock()

    def _path(self, name):
        return os.path.join(self.folder, name)

    def info(self):
        """{"size", "version", "offset_ms"}, size 0 = none uploaded, the display plays its own"""
        found = {"size": 0, "version": 0, "offset_ms": 0}
        if self.folder is None:
            return found
        try:
            with open(self._path("film.json"), encoding="utf-8") as f:
                offset = json.load(f)["offset_ms"]
            if type(offset) is int and abs(offset) <= OFFSET_MS:
                found["offset_ms"] = offset
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            stat = os.stat(self._path("film.mp4"))
            found.update(size=stat.st_size, version=stat.st_mtime_ns // 1000000)
        except OSError:
            pass
        return found

    def read(self):
        if self.folder is None:
            return None
        try:
            with open(self._path("film.mp4"), "rb") as f:
                return f.read()
        except OSError:
            return None

    def save(self, stream, length):
        """Takes the file from the request. None = saved, otherwise what is wrong. The old one stays until then."""
        if self.folder is None:
            return "Hier kann kein Film gespeichert werden."
        if not 0 < length <= MAX_BYTES:
            return "Der Film darf höchstens %d MB groß sein." % (MAX_BYTES // 1000000)
        with self._lock:                # one at a time: each takes space on the card
            fd, tmp = tempfile.mkstemp(prefix="film-", suffix=".tmp", dir=self.folder)
            try:
                with os.fdopen(fd, "wb") as f:
                    left, first = length, True
                    while left:
                        data = stream.read(min(CHUNK, left))
                        if not data:
                            return "Die Übertragung ist abgebrochen."
                        if first and data[4:8] != b"ftyp":
                            return "Das ist keine MP4-Datei."
                        first = False
                        f.write(data)
                        left -= len(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._path("film.mp4"))
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        return None

    def set_offset(self, ms):
        if self.folder is None or type(ms) is not int or abs(ms) > OFFSET_MS:
            return False
        with self._lock:
            tmp = self._path("film.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"offset_ms": ms}, f)
            os.replace(tmp, self._path("film.json"))
        return True

    def delete(self):
        with self._lock:
            try:
                os.unlink(self._path("film.mp4"))
            except (OSError, TypeError):
                pass
