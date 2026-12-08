"""`python -m nexaloid` runs the same CLI the `nexaloid` script does."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
