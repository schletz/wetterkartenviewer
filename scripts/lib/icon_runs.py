"""Which ICON-D2 runs are published on the open data server of DWD, and which files make up one."""

import re
import time
from urllib.parse import unquote

import requests

from .icon_run import IconRun

BASE_URL = "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2/p/"
MAX_STEP = 48
TIMEOUT_S = 30
# The server now and then resets a connection; a listing is requested again after 10 s, then 20 s.
RETRIES = 3
RETRY_DELAY = 10
# '<a href="2026-12-06T21%3A00/">' (run folder) in the nginx listings.
RUN_FOLDER = re.compile(r'href="(\d{4}-\d{2}-\d{2}T\d{2}(?:%3A|:)\d{2})/"')
# '<a href="PT012H00M.grib2">': the step in whole hours; the quarter-hour files of tot_prec (PT012H15M) are skipped.
FILE = re.compile(r'href="PT(\d{3})H00M\.grib2"')
STEP_FILE = "PT{step:03d}H00M.grib2"


class IconRuns:
    """Finds the newest complete ICON-D2 run of a set of parameters (raw icosahedral grid).

    Every run has its own folder (<param>/r/<YYYY-MM-DDTHH:MM>/s/ for fields on one level, with
    lvt1/100/lv1/<Pa>/ before r/ on pressure levels), so the folders of
    different runs never mix. A run counts once every forecast parameter
    reaches T+48; the newest run may still be written, then the one before is taken.
    """

    def __init__(self, forecast_params: tuple[str, ...], static_params: tuple[str, ...]):
        """Parameters as named by DWD in lower case, e.g. "clct", "tot_prec", with "@<hPa>" on pressure levels ("t@850").

        Static parameters are time invariant.
        """
        self.forecast_params, self.static_params = forecast_params, static_params

    def latest(self) -> IconRun:
        """The newest complete run.

        Raises:
            RuntimeError: if no run folder holds a complete run.
        """
        for run in self._published_runs():
            found = self.complete_run(run)
            if found is not None:
                return found
        raise RuntimeError(f"no complete ICON-D2 run on {BASE_URL}")

    def run(self, run: str) -> IconRun:
        """A given run (YYYYMMDDHH), if its folder still holds it complete.

        Raises:
            RuntimeError: if the run is no longer (or not yet completely) published.
        """
        found = self.complete_run(run) if run in self._published_runs() else None
        if found is None:
            raise RuntimeError(f"ICON-D2 run {run} is not (or no longer) completely published")
        return found

    def complete_run(self, run: str) -> IconRun | None:
        """The run YYYYMMDDHH, or None while it is incomplete."""
        # The forecast parameters first: a run still being written fails there with few requests.
        steps = {}
        for param in self.forecast_params:
            steps[param] = self._steps(run, param)
            # DWD writes the steps in order, so a parameter with T+48 is complete.
            if not steps[param] or max(steps[param]) < MAX_STEP:
                return None
        static = [self.url(run, param, 0) for param in self.static_params]
        if any(not self._steps(run, param) for param in self.static_params):
            return None
        files = sorted((step, order, self.url(run, param, step)) for order, param in enumerate(self.forecast_params)
                       for step in range(min(steps[param]), MAX_STEP + 1))
        # A step missing in a listing stays in the list: the download gets a 404 and IconDownloader writes a placeholder.
        return IconRun(run, tuple(static + [url for _, _, url in files]))

    @classmethod
    def url(cls, run: str, param: str, step: int) -> str:
        """URL of the file of a parameter at a step in a run (YYYYMMDDHH)."""
        return f"{cls._folder(run, param)}{STEP_FILE.format(step=step)}"

    @staticmethod
    def _runs_folder(param: str) -> str:
        """URL of the folder with one subfolder per run of a parameter."""
        name, _, level = param.partition("@")
        # Pressure levels are named in Pa on the server; lvt1/100 is the GRIB2 level type "isobaric".
        where = f"lvt1/100/lv1/{int(level) * 100}/" if level else ""
        return f"{BASE_URL}{name.upper()}/{where}r/"

    @classmethod
    def _folder(cls, run: str, param: str) -> str:
        """URL of the folder with the step files of a parameter in a run (YYYYMMDDHH)."""
        return f"{cls._runs_folder(param)}{run[:4]}-{run[4:6]}-{run[6:8]}T{run[8:10]}:00/s/"

    def _published_runs(self) -> list[str]:
        """The runs (YYYYMMDDHH) whose folder exists for the first forecast parameter, newest first."""
        try:
            listing = self._listing(self._runs_folder(self.forecast_params[0]))
        except requests.RequestException as error:
            raise RuntimeError(f"cannot list the ICON-D2 runs: {error}") from error
        stamps = (unquote(stamp) for stamp in RUN_FOLDER.findall(listing))
        return sorted((re.sub(r"[-T:]", "", stamp)[:10] for stamp in stamps), reverse=True)

    def _steps(self, run: str, param: str) -> list[int]:
        """The whole-hour steps listed for a parameter in a run; empty if its folder does not exist."""
        try:
            listing = self._listing(self._folder(run, param))
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code == 404:
                return []
            raise
        return [int(step) for step in FILE.findall(listing)]

    @staticmethod
    def _listing(url: str) -> str:
        """HTML of a directory listing, requested up to RETRIES times.

        Raises:
            requests.RequestException: if the last attempt fails as well.
        """
        for attempt in range(1, RETRIES + 1):
            try:
                response = requests.get(url, timeout=TIMEOUT_S)
                response.raise_for_status()
                break
            except requests.RequestException as error:
                # A folder that does not exist will not appear within seconds.
                if attempt == RETRIES or (isinstance(error, requests.HTTPError) and error.response.status_code == 404):
                    raise
                time.sleep(RETRY_DELAY * attempt)
        return response.text
