import struct
import time

import usb1

import openpilot.cereal.messaging as messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware.usb import CHESTNUT_USB_PRODUCT, get_usb_state, is_chestnut_usb_id

# Stay off the USB link at most this long for one big model load. modeld clears ChestnutLoading
# itself when its load thread finishes; this bound only exists so a stuck flag can never starve
# the chestnutState publisher (status.py would go blind and stop reporting power/PCIe problems).
MAX_LOAD_SUPPRESSION_S = 300.


def read_chestnut_state(handle, gpu_state=None):
  msg = messaging.new_message('chestnutState')
  if gpu_state is not None:
    msg.chestnutState = gpu_state
  state = msg.chestnutState
  try:
    raw = handle.controlRead(0xC0, 0xC0, 0, 0, 5, timeout=100)
    state.supplyVoltage, state.supplyCurrent, state.supplyFault = struct.unpack('<Hh?', bytes(raw))
    raw = handle.controlRead(0xC0, 0xE4, 0xB450, 0, 1, timeout=100)
    state.pcieLtssm, = struct.unpack('B', bytes(raw))
    msg.valid = True
  except (usb1.USBError, struct.error):
    msg.valid = False
  return msg


def chestnut_state_thread(end_event):
  pm = messaging.PubMaster(['chestnutState'])
  sm = messaging.SubMaster(['chestnutGpuState'])
  params = Params()
  loading_since: float | None = None
  warned = False
  with usb1.USBContext() as context:
    handle = None
    try:
      while not end_event.is_set():
        if handle is None:
          devices = [d for d in get_usb_state() if is_chestnut_usb_id(d['vendorId'], d['productId']) and
                     d['product'] == CHESTNUT_USB_PRODUCT]
          if len(devices) == 1:
            try:
              handle = context.openByVendorIDAndProductID(devices[0]['vendorId'], devices[0]['productId'], skip_on_error=True)
            except usb1.USBError:
              pass
        if handle is not None:
          if params.get_bool("ChestnutLoading"):
            # modeld is loading the big model over the same USB link. Interleaving INA/LTSSM reads
            # with that multi-hundred-MB weight copy-in hangs it, so stay off the link meanwhile.
            loading_since = time.monotonic() if loading_since is None else loading_since
            if time.monotonic() - loading_since < MAX_LOAD_SUPPRESSION_S:
              end_event.wait(1 / SERVICE_LIST['chestnutState'].frequency)
              continue
            if not warned:
              cloudlog.warning(f"ChestnutLoading set for {MAX_LOAD_SUPPRESSION_S:.0f}s, resuming chestnut state reads")
              warned = True
          else:
            loading_since = None
            warned = False
          sm.update(0)
          gpu_valid = sm.alive['chestnutGpuState'] and sm.valid['chestnutGpuState']
          msg = read_chestnut_state(handle, sm['chestnutGpuState'] if gpu_valid else None)
          if not msg.valid:
            handle.close()
            handle = None
          msg.valid &= not sm.seen['chestnutGpuState'] or gpu_valid
          pm.send('chestnutState', msg)
        end_event.wait(1 / SERVICE_LIST['chestnutState'].frequency if handle is not None else 1.)
    finally:
      if handle is not None:
        handle.close()
