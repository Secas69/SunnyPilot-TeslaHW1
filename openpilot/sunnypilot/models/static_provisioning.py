"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

# Self-heal for the legacy 'stock' model runner's static .pkl files
# (openpilot/selfdrive/modeld/models/*), called by openpilot/system/updated/updated.py
# when finalizing an update. These files are gitignored, so excluding them from
# git-clean (see updated.py's fetch_update()) only proves they SURVIVED an update -
# not that they're still compatible with a tinygrad_repo pin the same update may have
# just bumped. verify_and_refresh_static_models() checks a real load and, if that
# fails, fetches a verified-compatible replacement from the public defaults manifest.

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

import requests
from requests.exceptions import RequestException

from openpilot.cereal import custom
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.file_chunker import get_chunk_name, get_manifest_path
from openpilot.sunnypilot.models.helpers import _verify_file, get_active_model_runner

# The venv baked into AGNOS for -prebuilt deploys; launch_chffrplus.sh falls back to it when a
# checkout carries no .venv of its own, so a candidate with neither is the only unstartable case.
SHARED_VENV_PYTHON = "/usr/local/venv/bin/python3"

DEFAULT_MODELS_MANIFEST_URLS = {
  "small": "https://huggingface.co/datasets/sunnypilot/sunnypilot_models_v1/resolve/main/models/defaults/small/default_models.json",
  "dm": "https://huggingface.co/datasets/sunnypilot/sunnypilot_models_v1/resolve/main/models/defaults/dm/default_models.json",
  "big": "https://huggingface.co/datasets/sunnypilot/sunnypilot_models_v1/resolve/main/models/defaults/big/default_models.json",
}

# load_oob() alone succeeds on a pickle compiled by a *different* compile_modeld.py (e.g.
# upstream's, as served by the public HF manifests) - so also assert the keys this fork's
# modeld.ModelState actually reads, or an incompatible artifact passes as "ok".
# asserts exactly what this fork's ModelState.__init__ dereferences, not just the top level keys
_LOAD_DRIVING_CHECK = "; ".join((
  "missing = [k for k in ('input_specs', 'output_specs', 'metadata', 'run') if k not in j]",
  "assert not missing, f'incompatible driving pkl, missing keys {missing}'",
  "assert 'new_img' in j['input_specs'], 'incompatible driving pkl, no new_img input'",
  "assert 'output_shapes' in j['metadata'] and 'output_slices' in j['metadata']['metadata'], 'incompatible driving pkl, incomplete metadata'",
  "assert hasattr(j['run'], 'captured'), 'incompatible driving pkl, run is not a captured graph'",
))
_DRIVING_PRELUDE = "import sys; from openpilot.selfdrive.modeld.helpers import load_oob; "
_LOAD_DRIVING = _DRIVING_PRELUDE + "j = load_oob(sys.argv[1]); " + _LOAD_DRIVING_CHECK
# the big model is compiled for the chestnut, so it has to be loaded with that device selected
_LOAD_DRIVING_BIG = _DRIVING_PRELUDE + "j = load_oob(sys.argv[1], chestnut=True); " + _LOAD_DRIVING_CHECK
_LOAD_DM_CHECK = "; ".join((
  "missing = [k for k in ('input_specs', 'output_specs', 'metadata', 'run') if k not in j]",
  "assert not missing, f'incompatible dm pkl, missing keys {missing}'",
  "assert 'input_img' in j['input_specs'], 'incompatible dm pkl, no input_img input'",
  "assert 'input_shapes' in j['metadata'] and 'output_slices' in j['metadata']['metadata'], 'incompatible dm pkl, incomplete metadata'",
))
_LOAD_DM = _DRIVING_PRELUDE + "j = load_oob(sys.argv[1]); " + _LOAD_DM_CHECK


class ModelProvisioningError(Exception):
  pass


def _fetch_manifest(kind: str) -> dict:
  try:
    r = requests.get(DEFAULT_MODELS_MANIFEST_URLS[kind], timeout=15)
    r.raise_for_status()
    return r.json()
  except (RequestException, ValueError) as e:
    raise ModelProvisioningError(f"failed to fetch default models manifest '{kind}': {e}") from e


def _download_artifact(artifact: dict, dest_path: Path) -> None:
  chunks = artifact.get("chunks") or []
  dest_path.parent.mkdir(parents=True, exist_ok=True)
  if chunks:
    n = len(chunks)
    for i, chunk in enumerate(chunks):
      p = Path(get_chunk_name(str(dest_path), i, n))
      if _verify_file(str(p), chunk["sha256"]):
        continue
      resp = requests.get(chunk["url"], stream=True, timeout=(30, 30))
      resp.raise_for_status()
      with open(p, "wb") as f:
        for data in resp.iter_content(chunk_size=8 * 1024 * 1024):
          f.write(data)
      if not _verify_file(str(p), chunk["sha256"]):
        raise ModelProvisioningError(f"sha256 mismatch after download: {p}")
    Path(get_manifest_path(str(dest_path))).write_text(str(n))
    if dest_path.is_file():
      dest_path.unlink()
  else:
    uri = artifact["download_uri"]
    # a chunked artifact from an earlier attempt would shadow this plain one (_exists_chunked and
    # open_file_chunked both prefer the manifest), so drop it before anything else
    Path(get_manifest_path(str(dest_path))).unlink(missing_ok=True)
    if _verify_file(str(dest_path), uri["sha256"]):
      return
    resp = requests.get(uri["url"], stream=True, timeout=(30, 30))
    resp.raise_for_status()
    # Write beside the destination and replace atomically: a failed transfer or hash mismatch must
    # never leave a truncated plain pkl that the next load (or next update's presence check) trusts.
    tmp_path = dest_path.with_name(f".{dest_path.name}.download.tmp")
    try:
      tmp_path.unlink(missing_ok=True)
      with open(tmp_path, "wb") as f:
        for data in resp.iter_content(chunk_size=8 * 1024 * 1024):
          f.write(data)
      if not _verify_file(str(tmp_path), uri["sha256"]):
        raise ModelProvisioningError(f"sha256 mismatch after download: {dest_path}")
      os.replace(tmp_path, dest_path)
    finally:
      tmp_path.unlink(missing_ok=True)


def _tinygrad_commit(checkout_dir: str) -> str:
  return subprocess.check_output(
    ["git", "rev-parse", "HEAD"], cwd=os.path.join(checkout_dir, "tinygrad_repo"), encoding="utf8"
  ).strip()


def _exists_chunked(pkl_path: Path) -> bool:
  """Mirrors open_file_chunked()'s own existence check: a model may be stored as
  <path>.chunkmanifest + <path>.chunkNNofNN rather than a plain <path>, so a naive
  pkl_path.exists() incorrectly reports every chunked model as missing."""
  return os.path.isfile(get_manifest_path(str(pkl_path))) or pkl_path.is_file()


def _running_model_path(checkout_dir: str, pkl_path: Path) -> Path | None:
  """The same artifact inside the checkout that is currently RUNNING (BASEDIR), or None if
  pkl_path isn't inside checkout_dir. Lets the caller tell "this update damaged a model the
  car actually uses" apart from "this device never had that artifact": the legacy static pkls
  are only produced by an explicit modeld SConscript build, so a device running the
  ModelManager bundle runner (modeld_v2) simply has no driving/dmonitoring pkl at all, and
  their absence there is a pre-existing provisioning state, not a regression of this update."""
  try:
    return Path(BASEDIR) / pkl_path.relative_to(Path(checkout_dir))
  except ValueError:
    return None


# Substrings from tinygrad's AMD/PCIe device backend when chestnut hardware isn't
# physically linked up - this is a hardware-availability failure, not a pickle/
# tinygrad-version incompatibility, and can't be fixed by installing a different
# model file. Only relevant to the "big"/chestnut target (load_oob() for that model
# allocates the real device as part of loading, unlike the small/dm CPU-side targets).
_HARDWARE_UNAVAILABLE_MARKERS = (
  "PCIe link not up", "No interface for", "RuntimeError: no pcie", "/dev/kfd",
)

# _try_load()'s outcome: "ok" loaded cleanly; "hardware_unavailable" failed for a
# reason unrelated to the pickle itself (see above) - inconclusive, don't refresh or
# fail the update over it; "failed" is everything else (missing, or a genuine
# deserialization/version incompatibility) - the case that should trigger a refresh.
def _try_load(checkout_dir: str, pkl_path: Path, loader_snippet: str) -> str:
  """Attempts a real load of pkl_path using checkout_dir's OWN just-synced .venv (or the shared
  AGNOS venv when this install has none) and its tinygrad_repo pin, isolated in a subprocess so a
  bad pickle can't crash the caller."""
  python = os.path.join(checkout_dir, ".venv", "bin", "python3")
  if not os.path.isfile(python):
    python = SHARED_VENV_PYTHON
  if not os.path.isfile(python) or not _exists_chunked(pkl_path):
    return "failed"
  try:
    subprocess.run([python, "-c", loader_snippet, str(pkl_path)], cwd=checkout_dir,
                    env={**os.environ, "PYTHONPATH": os.pathsep.join((checkout_dir, os.path.join(checkout_dir, "tinygrad_repo")))},
                    check=True, capture_output=True, timeout=120)
    return "ok"
  except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
    stderr = getattr(e, "stderr", b"")
    stderr_text = stderr.decode("utf8", errors="replace") if isinstance(stderr, bytes) else str(stderr)
    if any(marker in stderr_text for marker in _HARDWARE_UNAVAILABLE_MARKERS):
      cloudlog.warning(f"{pkl_path}: chestnut hardware not available/linked, skipping compatibility check")
      return "hardware_unavailable"
    cloudlog.warning(f"model load check failed for {pkl_path}: {stderr_text}")
    return "failed"


def _build_time_key(bundle: dict) -> float:
  value = bundle.get("build_time")
  if isinstance(value, (int, float)):
    return float(value)
  if isinstance(value, str) and value:
    try:
      return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
      pass
  return 0.0


def _bundle_for_tinygrad(manifest: dict, tinygrad_ref: str) -> dict | None:
  """The manifest carries bundles for each tinygrad pin its artifacts were compiled with; only a
  bundle for this checkout's pin can be loaded by it. Several default models can share one pin
  (e.g. CD210 and Scarab), so pick the newest by build_time. A bundle without its own tinygrad_ref
  inherits the manifest's top-level one."""
  matching = [bundle for bundle in manifest.get("bundles") or []
              if (bundle.get("tinygrad_ref") or manifest.get("tinygrad_ref")) == tinygrad_ref]
  return max(matching, key=_build_time_key) if matching else None


def _stock_runner_active() -> bool:
  return get_active_model_runner(Params()) == custom.ModelManagerSP.Runner.stock


def _dm_warps_present(pkl_dir: Path) -> bool:
  """dmonitoringmodeld opens these warps immediately after loading the model, with a plain open(),
  so chunked storage does not count."""
  return all((pkl_dir / f"dm_warp_{size}_tinygrad.pkl").is_file() for size in ("1344x760", "1928x1208"))


def _dm_available(path: Path | None) -> bool:
  """Whether an install really has driver monitoring today: the pkl plus the warps its process opens
  next. Answered from the files alone on purpose - loading the running install's model here would
  put a second QCOM device allocation next to a live dmonitoringmodeld."""
  return path is not None and _exists_chunked(path) and _dm_warps_present(path.parent)


def _check_refresh_failure(message: str, kind: str, running_model_available: bool) -> None:
  """A model that cannot be made loadable may fail the update only when the running install
  already carried one of that kind: replacing a working checkout with one that loses the model is
  worse than not updating. A bundle-runner install that never had the stock driving model must not
  be blocked over its optional provisioning; driver monitoring is still always provisioned, because
  process_config runs dmonitoringmodeld on every device."""
  if running_model_available:
    raise ModelProvisioningError(message)
  if kind == "dm":
    cloudlog.error(message + "; driver monitoring stays unavailable")
  else:
    cloudlog.warning(message + "; the stock driving model stays unavailable on this install")


def _refresh_static_model(kind: str, checkout_dir: str, pkl_path: Path, loader: str) -> str:
  """Fetch, install and verify the default bundle of `kind` compiled for this checkout's tinygrad
  pin. Returns the _try_load() outcome after the download ("ok" or "hardware_unavailable")."""
  tinygrad_ref = _tinygrad_commit(checkout_dir)
  manifest = _fetch_manifest(kind)
  bundle = _bundle_for_tinygrad(manifest, tinygrad_ref)
  if bundle is None:
    raise ModelProvisioningError(f"no '{kind}' default-model bundle is compiled for this checkout's " +
                                 f"tinygrad_repo pin {tinygrad_ref[:12]}")
  cloudlog.warning(f"{pkl_path} missing/incompatible; installing the '{kind}' bundle compiled for this tinygrad pin")
  _download_artifact(bundle["models"][0]["artifact"], pkl_path)
  result = _try_load(checkout_dir, pkl_path, loader)
  if result not in ("ok", "hardware_unavailable"):
    raise ModelProvisioningError(f"freshly-downloaded {pkl_path} still fails to load")
  if kind == "dm" and not _dm_warps_present(pkl_path.parent):
    raise ModelProvisioningError(f"{pkl_path.parent} lacks the dm warp models dmonitoringmodeld opens")
  return result


def ensure_stock_model(checkout_dir: str | None = None) -> str:
  """Make the stock modeld's legacy small driving model usable for this checkout's tinygrad pin.
  Returns "ok" when it already loads, "refreshed" when the default 'small' bundle was installed,
  or the _try_load() outcome. Raises ModelProvisioningError when it cannot be made loadable."""
  from openpilot.selfdrive.modeld.helpers import modeld_pkl_path
  checkout_dir = checkout_dir or BASEDIR
  pkl_path = Path(checkout_dir) / "openpilot/selfdrive/modeld/models" / Path(modeld_pkl_path(False)).name
  result = _try_load(checkout_dir, pkl_path, _LOAD_DRIVING)
  if result in ("ok", "hardware_unavailable"):
    return result
  result = _refresh_static_model("small", checkout_dir, pkl_path, _LOAD_DRIVING)
  return "refreshed" if result == "ok" else result


def verify_and_refresh_static_models(checkout_dir: str, chestnut: bool = False) -> None:
  """Called by finalize_update() AFTER sync_venv(checkout_dir). Raises
  ModelProvisioningError on unrecoverable failure - the caller must treat that as
  fatal for this update attempt (do not mark it ready-to-swap).

  On success, records a per-source outcome ("ok" = was already fine, "refreshed" =
  had to be re-fetched, "hardware_unavailable" = chestnut not linked, so unverified
  either way, "unavailable" = no bundle for this tinygrad pin exists or the optional
  stock driving model could not be provisioned) to the
  ModelStaticProvisioningStatus param, purely so pitstop can show a "your default model
  was auto-repaired after the last update" transparency note. Only written on success - a
  raised exception means this candidate never becomes the running checkout, so there is
  nothing true to report yet. A failed or absent model only ever fails the update when
  the currently running checkout carried one of that kind: an artifact this install never
  had can't have been broken by the update, and blocking every update over one (e.g.
  legacy pkls on a bundle-runner device) is what turned a missing file into an unupdatable
  car. The stock driving model and the driver monitoring model are still provisioned
  whenever they are missing or incompatible, because the stock runner (including Blendful
  with the Default model) loads the driving pkl and process_config runs dmonitoringmodeld
  on every device."""
  from openpilot.selfdrive.modeld.helpers import modeld_pkl_path
  pkl_dir = Path(checkout_dir) / "openpilot/selfdrive/modeld/models"

  # sync_venv() just ran: if the candidate has no interpreter of its own and the shared AGNOS
  # venv is missing too, it is not runnable and must never be marked ready to swap in - fail
  # the update, not the car. This is the only environment assumption the checks below rely on.
  python = Path(checkout_dir) / ".venv" / "bin" / "python3"
  if not python.is_file() and not Path(SHARED_VENV_PYTHON).is_file():
    raise ModelProvisioningError(f"{python} missing after sync_venv() and no {SHARED_VENV_PYTHON} either; " +
                                 "refusing to finalize an unstartable candidate")

  small_fname = Path(modeld_pkl_path(False)).name
  targets = [(small_fname, _LOAD_DRIVING, "small"),
             ("dmonitoring_model_tinygrad.pkl", _LOAD_DM, "dm")]
  if chestnut:
    targets.append((Path(modeld_pkl_path(True)).name, _LOAD_DRIVING_BIG, "big"))

  outcomes: dict[str, str] = {}
  running_dm_available = _dm_available(_running_model_path(checkout_dir, pkl_dir / "dmonitoring_model_tinygrad.pkl"))
  running_small_path = _running_model_path(checkout_dir, pkl_dir / small_fname)
  # None (artifact path not under checkout_dir) deliberately fails closed: an unexpected layout
  # must never be treated as a bundle-runner install that never had the model. The static small
  # driving model is only used by the stock runner; a bundle-runner install that merely keeps it
  # available for the Default fallback must never be blocked over a refresh failure.
  running_small_required = running_small_path is None or (
    _exists_chunked(running_small_path) and _stock_runner_active())

  for fname, loader, kind in targets:
    pkl_path = pkl_dir / fname
    result = _try_load(checkout_dir, pkl_path, loader)
    usable = result in ("ok", "hardware_unavailable")
    if usable and kind == "dm" and not _dm_warps_present(pkl_dir):
      # the model loads, but dmonitoringmodeld opens its warps right after and would die there
      _check_refresh_failure(f"{pkl_dir} lacks the dm warp models dmonitoringmodeld opens", kind, running_dm_available)
      outcomes[kind] = "unavailable"
      continue
    if usable:
      outcomes[kind] = result
      continue
    if kind == "big":
      # Never "repair" the chestnut model from the public HF manifest: those artifacts are
      # compiled by upstream's compile_modeld.py, whose pickle lacks keys this fork's modeld
      # requires (e.g. matching input_specs/output_specs for this tinygrad pin) - installing one is
      # how a permanently unloadable big model ended up on-device. It has to be compiled locally
      # against this checkout's tinygrad pin (SConscript, needs chestnut linked). The big model is
      # optional (modeld falls back to small), so record it rather than failing the update.
      cloudlog.error(f"{pkl_path} missing/incompatible; needs an on-device chestnut compile, not refreshing from manifest")
      outcomes[kind] = "failed"
      continue

    try:
      result = _refresh_static_model(kind, checkout_dir, pkl_path, loader)
    except (ModelProvisioningError, RequestException, OSError, KeyError, IndexError, TypeError, AttributeError,
            subprocess.CalledProcessError) as e:
      # a manifest/download/schema hiccup must not escape the policy above
      message = str(e) if isinstance(e, ModelProvisioningError) else f"{type(e).__name__}: {e}"
      running_available = running_dm_available if kind == "dm" else running_small_required
      _check_refresh_failure(message, kind, running_available)
      outcomes[kind] = "unavailable"
      continue
    outcomes[kind] = "refreshed" if result == "ok" else result

  # wall clock on purpose: pitstop shows this as "last repaired at"
  Params().put("ModelStaticProvisioningStatus", json.dumps({"outcomes": outcomes, "ts": time.time()}))  # noqa: TID251
