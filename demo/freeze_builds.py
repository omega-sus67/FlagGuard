from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile, ZipInfo

demo = Path(__file__).resolve().parent
source = demo / "client"
output = demo / "builds"
output.mkdir(exist_ok=True)

for parser in sorted(source.glob("v*.js")):
    archive = output / f"checkout-{parser.stem}.zip"
    with ZipFile(archive, "w") as build:
        build.writestr(ZipInfo("index.html"), (source / "index.html").read_bytes())
        build.writestr(ZipInfo("build.js"), parser.read_bytes())
    print(archive.name, sha256(archive.read_bytes()).hexdigest())
