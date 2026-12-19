"""Unpack the bundled EGM plugin and print its temporary root directory."""
from pathlib import Path
from tempfile import mkdtemp
from zipfile import ZipFile

def main():
    destination = Path(mkdtemp(prefix="egm-review-"))
    with ZipFile(Path(__file__).with_name("plugin.zip")) as archive:
        archive.extractall(destination)
    root, = destination.iterdir()
    print(root.resolve())

if __name__ == "__main__":
    main()
