"""Build the private Alexa-hosted ZIP using the operator's local configuration."""
from pathlib import Path
import json
from urllib.parse import urlsplit
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parents[1]
source = root / "lambda"
config = json.loads((source / "config.json").read_text(encoding="utf-8"))
origin = urlsplit(config["origin"])
if origin.scheme != "https" or not origin.hostname or origin.hostname.endswith(".invalid") or origin.username or origin.password or origin.path not in ("", "/") or origin.query or origin.fragment:
    raise SystemExit("Set a valid public HTTPS Home Assistant origin in lambda/config.json")
if not config["cameras"] or any(not c.get("entity", "").startswith("camera.") or
        ":browse:" not in c.get("source", "") or not c.get("name") for c in config["cameras"]):
    raise SystemExit("Each camera needs a name, entity and Protect media browser source")
model = json.loads((root / "model/en-US.json").read_text(encoding="utf-8"))
locations = next(slot for slot in model["interactionModel"]["languageModel"]["types"]
                 if slot["name"] == "CAMERA_LOCATION")
defaults = {row["name"]["value"]: row["name"] for row in locations["values"]}
locations["values"] = [
    {"name": {"value": camera["name"], "synonyms": camera.get(
        "synonyms", defaults.get(camera["name"], {}).get("synonyms", []))}}
    for camera in config["cameras"]
]
(root / "model/en-US.private.json").write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")
files = ("index.js", "protect.js", "views.js", "settings.js", "config.json", "package.json", "package-lock.json")
with ZipFile(root / "camera-review.zip", "w", ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(source / name, "lambda/" + name)
