"""Prepare reviewable source for a NEW repository; never copy private inputs."""
import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = ("index.html", "styles.css", "app.js", "data.mjs", "quotes.mjs", "server.mjs", "README.md", ".gitignore", ".nojekyll", "data/records.json")
DIRECTORIES = ("automation", "tests", "docs", ".github/workflows")
EXTENSIONS = {".py", ".swift", ".mjs", ".json", ".md", ".yml"}


def prepare(output):
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("Source review directory already exists; use a new directory.")
    output.mkdir(parents=True)
    for relative in ROOT_FILES:
        destination = output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, destination)
    for directory in DIRECTORIES:
        for path in (ROOT / directory).rglob("*"):
            if path.is_file() and path.suffix in EXTENSIONS and "__pycache__" not in path.parts:
                destination = output / path.relative_to(ROOT)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    prepare(parser.parse_args().output)
    print("Sanitized source prepared; nothing pushed or published.")
