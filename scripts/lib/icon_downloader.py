"""Download the files of one ICON-D2 run and join them into a single GRIB2 file."""

import re
import sys
import time
from pathlib import Path

import eccodes
import numpy as np
import requests

from .forecast_writer import message_spans, read_message
from .icon_runs import BASE_URL
from .missing_values import encode, missing_message

RETRIES = 3
RETRY_DELAY = 10
TIMEOUT_S = 60
# Step in a DWD file URL: .../p/T_2M/r/2026-12-06T21:00/s/PT012H00M.grib2
STEP = re.compile(r"/PT(\d{3})H00M\.grib2$")


class IconDownloader:
    """Fetches the files of a run into a raw folder; each holds one message.

    The server delivers CCSDS packed GRIB2 without further compression.
    A raw file that exists was written via .part, so an
    interrupted call can simply be repeated. A file the server lacks or
    delivers damaged becomes a placeholder with missing values when the
    files are joined. The joined file is packed without compression: it
    decodes about twice as fast, with the same values.
    """

    def __init__(self, raw_dir: Path):
        self.raw_dir = raw_dir

    def raw_file(self, url: str) -> Path:
        """Raw file of a URL in the raw folder, named by parameter, level, run and step."""
        # .../p/T/lvt1/100/lv1/85000/r/2026-12-06T21:00/s/PT003H00M.grib2 -> T_lvt1_100_lv1_85000_r_2026-12-06T21-00_s_PT003H00M.grib2
        return self.raw_dir / url.removeprefix(BASE_URL).replace(":", "-").replace("/", "_")

    def fetch(self, url: str) -> Path | None:
        """Raw GRIB2 file of one URL, downloaded unless it is already there;
        None if the server lacks the file or it stays damaged after the last attempt."""
        target = self.raw_file(url)
        if target.exists():
            return target
        part = target.with_name(target.name + ".part")
        for attempt in range(1, RETRIES + 1):
            try:
                response = requests.get(url, timeout=TIMEOUT_S)
                response.raise_for_status()
                part.write_bytes(response.content)
                if not self._messages(part):
                    raise ValueError("no intact GRIB message")
                break
            except (requests.RequestException, OSError, ValueError, eccodes.CodesInternalError) as error:
                if attempt == RETRIES:
                    print(f"warning: {target.name}: {error}", file=sys.stderr, flush=True)
                    part.unlink(missing_ok=True)
                    return None
                time.sleep(RETRY_DELAY * attempt)
        part.replace(target)
        return target

    @staticmethod
    def _uncompressed(message: bytes) -> bytes:
        """The message in simple packing, with the same bits per value and the same decoded values."""
        gid = eccodes.codes_new_from_message(message)
        try:
            values = eccodes.codes_get_values(gid)
            missing = eccodes.codes_get(gid, "missingValue")
        finally:
            eccodes.codes_release(gid)
        # The values must be written again: setting packingType alone keeps the compressed bytes of the data section.
        return encode(message, np.where(values == missing, np.nan, values), {"packingType": "grid_simple"})

    def join(self, urls: list[str], raw_files: list[Path | None], target: Path) -> int:
        """Concatenate the raw files in the given order, uncompressed; returns the number of messages.

        A file that is missing (None) or holds no intact message is replaced
        by a placeholder copied from the same field at another step; without
        such a file it is left out, and the count falls short.
        """
        intact = [raw is not None and bool(self._messages(raw)) for raw in raw_files]
        # Field of a file: its name without the step; the first intact file of a field is the template.
        field = lambda url: STEP.sub("/", url)  # noqa: E731
        templates = {}
        for url, raw, ok in zip(urls, raw_files, intact):
            if ok:
                templates.setdefault(field(url), raw)
        replaced, lost = [], []
        count = 0
        with target.open("wb") as out:
            for url, raw, ok in zip(urls, raw_files, intact):
                if ok:
                    messages = self._messages(raw)
                elif field(url) in templates:
                    template = self._messages(templates[field(url)])[0]
                    messages = [missing_message(template, int(STEP.search(url).group(1)))]
                    replaced.append(self.raw_file(url).name)
                else:
                    lost.append(self.raw_file(url).name)
                    continue
                for message in messages:
                    out.write(self._uncompressed(message))
                count += len(messages)
        if replaced:
            print(f"warning: {len(replaced)} files lost on the server, written with missing values: "
                  f"{', '.join(replaced)}", file=sys.stderr, flush=True)
        if lost:
            print(f"warning: {len(lost)} files lost without a template: {', '.join(lost)}", file=sys.stderr, flush=True)
        return count

    @staticmethod
    def _messages(raw: Path) -> list[bytes]:
        """Intact messages of a raw file whose header decodes."""
        messages = []
        for message in map(read_message, message_spans(raw)):
            try:
                eccodes.codes_release(eccodes.codes_new_from_message(message))
            except eccodes.CodesInternalError:
                continue
            messages.append(message)
        return messages
