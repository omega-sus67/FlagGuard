from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile, ZipInfo

demo = Path(__file__).resolve().parent
source = demo / "client"
output = demo / "builds"
output.mkdir(exist_ok=True)

for page, name in (("index.html", "checkout"), ("rehearsal.html", "rehearsal")):
    for parser in sorted(source.glob("v*.js")):
        archive = output / f"{name}-{parser.stem}.zip"
        with ZipFile(archive, "w") as build:
            build.writestr(ZipInfo("index.html"), (source / page).read_bytes())
            build.writestr(ZipInfo("build.js"), parser.read_bytes())
        print(archive.name, sha256(archive.read_bytes()).hexdigest())
