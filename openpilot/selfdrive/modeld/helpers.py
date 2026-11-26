import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from openpilot.common.file_chunker import get_manifest_path, open_file_chunked
from openpilot.common.hardware import AGNOS
from openpilot.common.hardware.usb import (CHESTNUT_PCIE_READY, CHESTNUT_POWERED_VOLTAGE, CHESTNUT_USB_PRODUCT,
                                            USB_DEVICES_PATH, is_chestnut_usb_id)

MODELS_DIR = Path(__file__).resolve().parent / 'models'


def _model_exists(path) -> bool:
  """A model may be stored as <path>.chunkmanifest + <path>.chunkNNofNN instead of a plain
  <path> (see openpilot/common/file_chunker.py and sunnypilot/models/static_provisioning.py)."""
  return os.path.isfile(path) or os.path.isfile(get_manifest_path(str(path)))


def _materialize_model(path: str) -> tuple[str, str | None]:
  """tinygrad's load_pickle needs a real file, so re-assemble a chunked model into a temporary
  one. The manifest wins over a plain file, mirroring open_file_chunked()."""
  if not os.path.isfile(get_manifest_path(path)):
    return path, None
  tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.pkl')
  try:
    with tmp, open_file_chunked(path) as src:
      shutil.copyfileobj(src, tmp, length=1024 * 1024)
  except Exception:
    if os.path.exists(tmp.name):
      os.unlink(tmp.name)
    raise
  return tmp.name, tmp.name


def modeld_pkl_path(chestnut: bool):
  prefix = 'big_' if chestnut else ''
  return MODELS_DIR / f'{prefix}driving_tinygrad.pkl'

def load_oob(path, chestnut=False):
  from tinygrad import Context
  device = 'USB+AMD:LLVM' if chestnut else 'QCOM' if AGNOS else 'METAL' if sys.platform == 'darwin' else 'CPU:LLVM'
  with Context(DEV=device):
    from tinygrad_repo.examples.openpilot.helpers import load_pickle
    real_path, tmp_path = _materialize_model(str(path))
    try:
      return load_pickle(real_path, out_of_band=True)
    finally:
      if tmp_path is not None:
        os.unlink(tmp_path)

def chestnut_present() -> bool:
  for d in USB_DEVICES_PATH.glob("*"):
    try:
      usb_id = (int((d / "idVendor").read_text(), 16), int((d / "idProduct").read_text(), 16))
      product = (d / "product").read_text().strip()
      if is_chestnut_usb_id(*usb_id) and product == CHESTNUT_USB_PRODUCT:
        return True
    except Exception:
      pass
  return False

def wait_for_chestnut(timeout: float = 10.) -> None:
  # the cable is detected before chestnut enumerates
  st = time.monotonic()
  while not chestnut_present():
    if time.monotonic() - st > timeout:
      raise TimeoutError("chestnut did not enumerate")
    time.sleep(0.1)

def chestnut_ready(state) -> bool:
  return state.supplyVoltage >= CHESTNUT_POWERED_VOLTAGE and not state.supplyFault and state.pcieLtssm == CHESTNUT_PCIE_READY

def chestnut_compiled() -> bool:
  return _model_exists(modeld_pkl_path(chestnut=True)) and all(
    _model_exists(MODELS_DIR / f'big_driving_warp_{size}_tinygrad.pkl') for size in ('1344x760', '1928x1208'))
