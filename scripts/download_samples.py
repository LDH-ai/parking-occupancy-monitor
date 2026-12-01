"""Download pinned upstream sample assets without running upstream code."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
EVALUATION_VIDEO_FILENAMES = {
    "video.mp4": "sample_1.mp4",
    "parking_lot_1.mp4": "sample_3.mp4",
    "parking_lot_2.mp4": "sample_4.mp4",
}


def git_hash(path):
    digest = hashlib.sha1()
    digest.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_evaluation_video(source, expected_hash):
    folder = (ROOT / "data/evaluation/videos").resolve()
    if not folder.is_relative_to(ROOT):
        raise ValueError("Evaluation video folder outside project")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / EVALUATION_VIDEO_FILENAMES.get(source.name, source.name)
    if target.exists():
        if not target.samefile(source) and git_hash(target) != expected_hash:
            raise ValueError(f"Existing evaluation video differs: {target}")
        return
    try:
        os.link(source, target)
    except FileExistsError:
        if not target.samefile(source) and git_hash(target) != expected_hash:
            raise ValueError(f"Existing evaluation video differs: {target}")
    except OSError:
        # A volume that does not support hard links still gets a complete file.
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(source, temporary)
            temporary.rename(target)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    manifest = json.loads((ROOT / "data/manifests/upstream_assets.json").read_text(encoding="utf-8"))
    unique = [item for item in manifest["assets"] if not item["duplicate"]]
    for index, item in enumerate(unique, 1):
        target = (ROOT / item["local_path"]).resolve()
        if not target.is_relative_to((ROOT / "data/raw").resolve()):
            raise ValueError("Asset path outside data/raw")
        if target.exists():
            if git_hash(target) != item["git_blob_sha1"]:
                raise ValueError(f"Existing asset differs: {target}")
            print(f"[{index}/{len(unique)}] verified {item['local_path']}", flush=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".part")
            request = urllib.request.Request(item["url"], headers={"User-Agent": "parking-occupancy-monitor"})
            with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as stream:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    stream.write(chunk)
            if temporary.stat().st_size != item["bytes"] or git_hash(temporary) != item["git_blob_sha1"]:
                raise ValueError(f"Download verification failed: {temporary}")
            temporary.rename(target)
            print(f"[{index}/{len(unique)}] downloaded {item['local_path']}", flush=True)
        if item["kind"] == "video":
            collect_evaluation_video(target, item["git_blob_sha1"])


if __name__ == "__main__":
    main()
