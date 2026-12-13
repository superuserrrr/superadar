"""Download and verify the Argos en→es package used in the container build."""
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

URL = "https://argos-net.com/v1/translate-en_es-1_0.argosmodel"
SHA256 = "d698d0ef87ad70d5d184b7fa6965905bf4368f09a2bb9ffb165a79bac96af0c4"
FILES = (
    "sentencepiece.model", "model/model.bin", "model/shared_vocabulary.txt",
    "metadata.json", "README.md",
)


def install(destination, local_archive=None):
    with tempfile.TemporaryFile() as archive:
        request = Request(URL, headers={"User-Agent": "curl/8.0"})
        with (local_archive.open("rb") if local_archive else urlopen(request, timeout=60)) as response:
            shutil.copyfileobj(response, archive)
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != SHA256:
            raise ValueError("El modelo de traducción no coincide con la versión verificada.")
        with ZipFile(archive) as package:
            for name in FILES:
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(f"en_es/{name}") as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
