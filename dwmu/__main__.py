import sys

if sys.version_info < (3, 9):
    sys.exit("Dragonwilds Mod Updater needs Python 3.10 or newer (you have %d.%d)." % sys.version_info[:2])

from .cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
