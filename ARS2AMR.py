import argparse
import json
import logging
import math
import ntpath
import os
import shutil
import stat
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from uuid import uuid4


DEFAULT_CONFIG = Path(__file__).resolve().with_name("config.json")
XML_WAIT_SECONDS = 50
READINESS_POLL_SECONDS = 0.1
PICTURE_FIELDS = ("PicPath1", "PicPath2")
LOGGER = logging.getLogger(__name__)


class ImageValidationError(ValueError):
    pass


def write_output(destination, write):
    """Publish a complete file using a temporary file in the destination directory."""
    temporary_path = destination.with_name(f".ars2amr-{uuid4().hex}.tmp")
    output = temporary_path.open("xb")
    try:
        with output:
            write(output)
        os.replace(temporary_path, destination)
    except BaseException:
        try:
            temporary_path.unlink()
        except OSError:
            LOGGER.warning("Could not remove incomplete output %s", temporary_path, exc_info=True)
        raise


def copy_image(source, destination):
    with source.open("rb") as image:
        before = os.fstat(image.fileno())
        if before.st_size == 0:
            raise OSError(f"Source image became empty before copy: {source}")

        def write(output):
            shutil.copyfileobj(image, output)
            after = os.fstat(image.fileno())
            if (output.tell() != before.st_size or after.st_size != before.st_size
                    or after.st_mtime_ns != before.st_mtime_ns):
                raise OSError(f"Source image changed during copy: {source}")

        write_output(destination, write)


class ARS_func:
    def __init__(self, cfg=DEFAULT_CONFIG):
        self.config_path = Path(cfg).absolute()
        with self.config_path.open(encoding="utf-8-sig") as config_file:
            config = json.load(config_file)

        if not isinstance(config, dict):
            raise ValueError(f"Expected a JSON object in {self.config_path}")

        folders = config.get("folder_path")
        if not isinstance(folders, dict):
            raise ValueError("folder_path must be a JSON object")

        self.paths = {}
        for name in (
            "src_xml", "folder_sfcTemp", "folder_AMR", "folder_AMR_Error_Image", "folder_AMR_Error_Xml"
        ):
            value = folders.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"folder_path.{name} must be a non-empty path")
            self.paths[name] = self.config_path.parent / value

        self.debug_mode = config.get("debug_mode", False)
        if not isinstance(self.debug_mode, bool):
            raise ValueError("debug_mode must be true or false")

        images = config.get("images", {})
        if not isinstance(images, dict):
            raise ValueError("images must be a JSON object")
        self.image_validation = images.get("validation", "any_available")
        if self.image_validation not in ("any_available", "both_required"):
            raise ValueError("images.validation must be any_available or both_required")

        wait_seconds = images.get("wait_seconds", 2)
        if type(wait_seconds) not in (int, float):
            raise ValueError("images.wait_seconds must be a finite, non-negative number")
        try:
            self.image_wait_seconds = float(wait_seconds)
        except OverflowError as error:
            raise ValueError("images.wait_seconds must be a finite, non-negative number") from error
        if not math.isfinite(self.image_wait_seconds) or self.image_wait_seconds < 0:
            raise ValueError("images.wait_seconds must be a finite, non-negative number")

    def configure_logging(self):
        logging.basicConfig(
            level=logging.DEBUG if self.debug_mode else logging.INFO,
            format="%(asctime)s - %(levelname)s - %(message)s",
            handlers=[
                logging.StreamHandler(),
                logging.FileHandler(str(self.config_path.with_name("debug.log")), encoding="utf-8"),
            ],
        )

    def read_panel(self, source):
        deadline = time.monotonic() + XML_WAIT_SECONDS
        while True:
            try:
                tree = ET.parse(source)
            except ET.ParseError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(READINESS_POLL_SECONDS, remaining))
                continue

            if tree.getroot().tag != "Panel":
                raise ValueError("Expected Panel as the XML root")
            return tree

    def find_available_images(self, sources):
        deadline = time.monotonic() + self.image_wait_seconds
        available = set()
        while True:
            for source in sources - available:
                try:
                    if not stat.S_ISREG(source.stat().st_mode):
                        continue
                    with source.open("rb") as image:
                        if image.read(1):
                            available.add(source)
                except (FileNotFoundError, PermissionError, IsADirectoryError):
                    continue

            remaining = deadline - time.monotonic()
            if available == sources or remaining <= 0:
                return available
            time.sleep(min(READINESS_POLL_SECONDS, remaining))

    def prepare_images(self, tree, source, timestamp, output_prefix):
        root = tree.getroot()
        source_prefix = f"{timestamp}~{root.get('StationId')}~"
        groups = []
        sources = set()

        for element in root.iter():
            if element.tag not in ("Image", "Window"):
                continue

            references = {}
            for field in PICTURE_FIELDS:
                reference = (element.get(field) or "").strip()
                if not reference:
                    continue
                name = ntpath.basename(reference)
                if name in ("", ".", "..") or ":" in name:
                    raise ImageValidationError(f"Invalid {field} path: {reference}")
                references[field] = source.parent / name

            if references:
                groups.append((element, references))
                sources.update(references.values())

        if not groups and root.get("Status", "").strip().upper() == "FAIL":
            raise ImageValidationError("FAIL panel has no image references")

        available = self.find_available_images(sources)
        copies = {}
        omitted = set()
        for element, references in groups:
            present = {field: path for field, path in references.items() if path in available}
            if not present or (self.image_validation == "both_required" and len(present) != 2):
                missing = ", ".join(
                    f"{field}={references.get(field, '<empty>')}"
                    for field in PICTURE_FIELDS if field not in present
                )
                raise ImageValidationError(f"{element.tag} is missing image(s): {missing}")

            for field, path in references.items():
                if field not in present:
                    omitted.add(path)
                    element.set(field, "")
                    continue
                name = path.name
                if name.startswith(source_prefix):
                    name = name[len(source_prefix):]
                relative_path = output_prefix + name
                if copies.setdefault(relative_path, path) != path:
                    raise ImageValidationError(f"Conflicting images for {relative_path}")
                element.set(field, relative_path)

        if omitted:
            LOGGER.warning("%s: omitted missing image(s): %s", source, ", ".join(map(str, sorted(omitted))))
        return copies

    def process_file(self, source, time_range=None):
        try:
            barcode, timestamp = source.stem.rsplit("_", 1)
            if not barcode or len(timestamp) != 14:
                raise ValueError("Expected <barcode>_YYYYMMDDHHMMSS.xml")
            captured_at = datetime.strptime(timestamp, "%Y%m%d%H%M%S")
        except ValueError as error:
            if time_range is None:
                self.move_error(source, self.paths["folder_AMR_Error_Xml"], error)
            else:
                LOGGER.warning("%s: skipping XML with an invalid filename timestamp: %s", source, error)
            return

        if time_range is not None and not time_range[0] <= captured_at <= time_range[1]:
            return

        try:
            tree = self.read_panel(source)
        except (ET.ParseError, ValueError, LookupError) as error:
            self.move_error(source, self.paths["folder_AMR_Error_Xml"], error)
            return

        day = captured_at.date().isoformat()
        result_name = f"{timestamp}_{barcode}_T"
        output_prefix = f"{day}/{timestamp}/{result_name}@"
        try:
            copies = self.prepare_images(tree, source, timestamp, output_prefix)
        except ImageValidationError as error:
            self.move_error(source, self.paths["folder_AMR_Error_Image"], error)
            return

        sfc_root = self.paths["folder_sfcTemp"]
        sfc_folder = sfc_root / day / timestamp
        amr_folder = self.paths["folder_AMR"]
        sfc_folder.mkdir(parents=True, exist_ok=True)
        amr_folder.mkdir(parents=True, exist_ok=True)

        for relative_path, image_path in copies.items():
            copy_image(image_path, sfc_root / relative_path)

        xml_name = result_name + ".xml"
        write_output(sfc_folder / xml_name, tree.write)
        write_output(amr_folder / xml_name, tree.write)
        source.unlink()
        LOGGER.info("%s: published XML and %d image(s)", source, len(copies))

    def move_error(self, source, destination, error):
        LOGGER.warning("%s: %s; moving XML to %s", source, error, destination)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination / source.name))

    def run(self, scan_date=None, time_range=None):
        if time_range is None:
            day = scan_date or datetime.now().date()
            first_day = last_day = day.isoformat().replace("-", "")
        else:
            first_day, last_day = (bound.date().isoformat().replace("-", "") for bound in time_range)

        source_root = self.paths["src_xml"]
        try:
            with os.scandir(source_root) as entries:
                folders = sorted(
                    entry.path for entry in entries
                    if len(entry.name) == 8 and entry.name.isdigit()
                    and first_day <= entry.name <= last_day and entry.is_dir()
                )
        except OSError:
            LOGGER.exception("Cannot scan AOI source directory %s", source_root)
            return

        if not folders and (scan_date is not None or time_range is not None):
            LOGGER.warning("No AOI date folders found under %s for %s through %s", source_root, first_day, last_day)

        def log_scan_error(error):
            LOGGER.error("Cannot scan AOI directory: %s", error)

        for folder in folders:
            for directory, _, files in os.walk(folder, onerror=log_scan_error):
                for name in files:
                    if not name.lower().endswith(".xml"):
                        continue
                    source = Path(directory) / name
                    try:
                        self.process_file(source, time_range)
                    except OSError:
                        LOGGER.exception(
                            "Could not process %s; source XML can be retried if it still exists", source
                        )



def parse_scan_date(value):
    date_format = "%Y%m%d" if len(value) == 8 else "%Y-%m-%d"
    try:
        return datetime.strptime(value, date_format).date()
    except ValueError:
        raise argparse.ArgumentTypeError("expected a date in YYYY-MM-DD or YYYYMMDD format") from None


def parse_scan_time(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise argparse.ArgumentTypeError("expected a local time in YYYY-MM-DDTHH:MM:SS format") from None


def main():
    parser = argparse.ArgumentParser(description="Process AOI exports for AMR.")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="Path to the JSON configuration")
    parser.add_argument("--once", action="store_true", help="Scan the AOI source once and exit")
    parser.add_argument("--date", type=parse_scan_date, metavar="YYYY-MM-DD",
                        help="Process the specified date folder once (also accepts YYYYMMDD)")
    parser.add_argument("--start", type=parse_scan_time, metavar="YYYY-MM-DDTHH:MM:SS",
                        help="First AOI filename timestamp to include; use with --end")
    parser.add_argument("--end", type=parse_scan_time, metavar="YYYY-MM-DDTHH:MM:SS",
                        help="Last AOI filename timestamp to include; use with --start")
    args = parser.parse_args()

    if args.date is not None and (args.start is not None or args.end is not None):
        parser.error("use --date or --start and --end")
    if (args.start is None) != (args.end is None):
        parser.error("--start and --end must be used together")
    if args.start is not None and args.start > args.end:
        parser.error("--start must be at or before --end")

    time_range = (args.start, args.end) if args.start is not None else None
    run_once = args.once or args.date is not None or time_range is not None

    try:
        processor = ARS_func(cfg=args.config)
        processor.configure_logging()
    except (OSError, ValueError) as error:
        parser.exit(1, "Configuration error ({}): {}\n".format(args.config, error))

    try:
        while True:
            processor.run(scan_date=args.date, time_range=time_range)
            if run_once:
                return
            time.sleep(1)
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
