"""Module entrypoint for `python3 -m docaudit`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
