"""Stamp the release version into venice_bot.APP_VERSION (used by CI / builds)."""
import pathlib
import re
import sys

ver = sys.argv[1] if len(sys.argv) > 1 else "0.0.0-dev"
p = pathlib.Path("venice_bot.py")
s = p.read_text(encoding="utf-8")
s2, n = re.subn(r'APP_VERSION = "[^"]*"', f'APP_VERSION = "{ver}"', s, count=1)
if n != 1:
    raise SystemExit("APP_VERSION line not found in venice_bot.py")
p.write_text(s2, encoding="utf-8")
print(f"stamped APP_VERSION = {ver}")
