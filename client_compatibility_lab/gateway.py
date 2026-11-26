import json
from io import BytesIO
from mimetypes import guess_type
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithClientError

from .flagsmith_lab import LabError
from .models import Manifest, digest

CONFIG_PATH = "/api/checkout-config"


def load_builds(manifest: Manifest, directory: Path) -> dict[str, dict[str, bytes]]:
    builds = {}
    for name, build in manifest.builds.items():
        content = (directory / build.archive).read_bytes()
        if digest(content) != build.sha256:
            raise LabError(f"Build {name} does not match its declared SHA-256")
        assets = {}
        with ZipFile(BytesIO(content)) as archive:
            for item in archive.infolist():
                if item.is_dir():
                    continue
                path = PurePosixPath(item.filename)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or item.filename != path.as_posix()
                ):
                    raise LabError(f"Invalid file path in build {name}")
                if item.filename in assets:
                    raise LabError(f"Duplicate file in build {name}")
                assets[item.filename] = archive.read(item)
        if "index.html" not in assets:
            raise LabError(f"Build {name} must contain index.html")
        builds[name] = assets
    return builds


def create_app(
    sdk: Flagsmith, flag: str, manifest: Manifest, builds: dict[str, dict[str, bytes]]
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get(CONFIG_PATH)
    def checkout_config(
        x_lab_identity: str = Header(),
        x_client_version: str | None = Header(default=None),
    ):
        traits = (
            {"app_version": x_client_version} if x_client_version is not None else {}
        )
        try:
            flags = sdk.get_identity_flags(x_lab_identity, traits, transient=True)
            if not flags.is_feature_enabled(flag):
                raise HTTPException(502, "The candidate flag is disabled")
            value = json.loads(flags.get_feature_value(flag))
            if not isinstance(value, dict):
                raise HTTPException(502, "Expected a JSON object from Flagsmith")
        except (FlagsmithClientError, TypeError, ValueError) as error:
            raise HTTPException(
                502, "Could not resolve the Flagsmith config"
            ) from error
        return JSONResponse(
            value,
            headers={
                "Cache-Control": "no-store",
                "X-Lab-Evaluated-App-Version": x_client_version
                if x_client_version is not None
                else "missing",
            },
        )

    @app.get("/builds/{name}/{asset:path}")
    def get_build(name: str, asset: str):
        asset = asset or "index.html"
        content = builds.get(name, {}).get(asset)
        if content is None:
            raise HTTPException(404, "Build file not found")
        return Response(
            content,
            media_type=guess_type(asset)[0] or "application/octet-stream",
            headers={"X-Lab-Build-SHA256": manifest.builds[name].sha256},
        )

    return app
