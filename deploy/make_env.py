"""Write deploy/cloud.env from cloud.env.example with freshly generated secrets.

    python deploy/make_env.py            # refuses to overwrite an existing cloud.env
    python deploy/make_env.py --force
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet

HERE = Path(__file__).resolve().parent


def main() -> None:
    out = HERE / "cloud.env"
    if out.exists() and "--force" not in sys.argv:
        raise SystemExit(f"{out} already exists (pass --force to replace it and its secrets)")
    lines = []
    for line in (HERE / "cloud.env.example").read_text().splitlines():
        if line == "ATLAS_SECRET_KEY=":
            line += secrets.token_urlsafe(48)
        elif line == "ATLAS_ENCRYPTION_KEY=":
            line += Fernet.generate_key().decode()
        lines.append(line)
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
