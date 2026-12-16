"""Check that every sentry parameter is registered in common/params_keys.h."""

import os
import re
import unittest

PARAMS_KEYS_H = os.path.join(os.path.dirname(__file__), "..", "..", "..", "common", "params_keys.h")

REQUIRED = {
  "SentryEnabled": ("PERSISTENT", "BACKUP", "BOOL", "0"),
  "SentrySensitivity": ("PERSISTENT", "BACKUP", "INT", "40"),
  "SentryWarningTenths": ("PERSISTENT", "BACKUP", "INT", "10"),
  "SentryRecordCabin": ("PERSISTENT", "BACKUP", "BOOL", "0"),
  "SentryRecordAudio": ("PERSISTENT", "BACKUP", "BOOL", "0"),
  "SentryKeepMinutes": ("PERSISTENT", "BACKUP", "INT", "10"),
  "SentryUpload": ("PERSISTENT", "BACKUP", "BOOL", "0"),
  "SentryUploadDailyGB": ("PERSISTENT", "BACKUP", "INT", "5"),
  "SentryUploadCursor": ("PERSISTENT", "JSON"),
  "SentryState": ("CLEAR_ON_MANAGER_START", "JSON"),
  "SentryParked": ("CLEAR_ON_MANAGER_START", "BOOL"),
  "SentryApiToken": ("PERSISTENT", "DONT_LOG", "STRING"),
}


def _read_keys() -> str:
  with open(os.path.normpath(PARAMS_KEYS_H), encoding="utf-8") as f:
    return f.read()


class TestParamsKeys(unittest.TestCase):
  def test_all_sentry_params_registered(self):
    content = _read_keys()
    for key, tokens in REQUIRED.items():
      match = re.search(r'\{"' + re.escape(key) + r'",\s*\{([^}]*)\}\}', content)
      self.assertIsNotNone(match, f"missing param {key}")
      assert match is not None
      entry = match.group(1)
      for token in tokens:
        self.assertIn(token, entry, f"{key} missing {token}: {entry}")


if __name__ == "__main__":
  unittest.main()
