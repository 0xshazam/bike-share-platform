"""List GCS archives first; download only explicitly requested months."""
import argparse
import logging
import os
from pathlib import Path
from google.cloud import storage
from src.config import GCS_BUCKET_NAME, GOOGLE_APPLICATION_CREDENTIALS, RAW_DIR

logger = logging.getLogger(__name__)


def get_bucket():
    key = Path(GOOGLE_APPLICATION_CREDENTIALS)
    client = storage.Client.from_service_account_json(str(key)) if key.is_file() else storage.Client()
    return client.bucket(GCS_BUCKET_NAME)


def download_trips(months):
    if not months:
        raise ValueError("Choose --months YYYYMM explicitly; refusing an accidental whole-bucket download")
    root = (RAW_DIR / "trips").resolve()
    root.mkdir(parents=True, exist_ok=True)
    downloaded = []
    for blob in get_bucket().list_blobs():
        if not blob.name.lower().endswith(".zip") or not any(Path(blob.name).name.startswith(m) for m in months):
            continue
        target = (root / blob.name).resolve()
        if root not in target.parents:
            raise ValueError(f"Unsafe object path: {blob.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Version marker is written only after a checksum-verified SDK download.
        marker = target.with_name(target.name + ".generation")
        if target.exists() and marker.exists() and marker.read_text() == str(blob.generation) and target.stat().st_size == blob.size:
            logger.info("Already downloaded %s", blob.name)
        else:
            if target.exists():
                raise FileExistsError(f"Preserve existing file before downloading changed object: {target}")
            partial = target.with_name(target.name + ".partial")
            logger.info("Downloading %s (%s bytes)", blob.name, blob.size)
            blob.download_to_filename(str(partial), checksum="auto", if_generation_match=blob.generation)
            os.replace(partial, target)
            marker.write_text(str(blob.generation))
        downloaded.append(str(target))
        logger.info("Ready: %s (%s bytes)", target, target.stat().st_size)
    if not downloaded:
        raise ValueError(f"No zip objects matched months {months} in {GCS_BUCKET_NAME}")
    return downloaded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="Verify access and list ZIP objects; download nothing")
    parser.add_argument("--months", nargs="+", help="YYYYMM prefixes, e.g. 202604")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.list:
        for blob in get_bucket().list_blobs():
            if blob.name.lower().endswith(".zip"):
                print(blob.name, blob.size, "bytes")
    elif args.months:
        download_trips(args.months)
    else:
        parser.error("Use --list first, then --months YYYYMM")


if __name__ == "__main__":
    main()
