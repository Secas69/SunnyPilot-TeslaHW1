"""Unit tests for static model provisioning and the stock model trigger."""

import json
import tempfile
from pathlib import Path
from unittest import mock

from openpilot.cereal import custom
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.models import static_provisioning as sp
from openpilot.sunnypilot.models import manager as manager_module
from openpilot.sunnypilot.models.manager import ModelManagerSP


def make_bundle(short_name: str, build_time, *, tinygrad_ref: str | None = None,
                file_name: str = "model.pkl") -> dict:
  bundle = {
    "short_name": short_name,
    "models": [{"artifact": {"file_name": file_name, "download_uri": {"url": f"http://example.invalid/{short_name}", "sha256": "0" * 64}}}],
  }
  if build_time is not None:
    bundle["build_time"] = build_time
  if tinygrad_ref is not None:
    bundle["tinygrad_ref"] = tinygrad_ref
  return bundle


def make_manifest(*bundles: dict, tinygrad_ref: str = "pin") -> dict:
  return {"tinygrad_ref": tinygrad_ref, "bundles": list(bundles)}


class FakeResponse:
  def __init__(self, chunks):
    self.chunks = chunks

  def __enter__(self):
    return self

  def __exit__(self, *args):
    return False

  def raise_for_status(self):
    pass

  def iter_content(self, chunk_size):
    yield from self.chunks


class TestBundleForTinygrad(OpenpilotTestCase):
  def test_newest_matching_bundle_wins(self):
    manifest = make_manifest(
      make_bundle("old", "2026-09-30T00:00:00Z", tinygrad_ref="pin"),
      make_bundle("newest", "2026-12-16T02:25:32Z", tinygrad_ref="pin"),
      make_bundle("newer_other_pin", "2026-12-31T00:00:00Z", tinygrad_ref="other"),
      make_bundle("middle", "2026-12-09T20:30:52Z", tinygrad_ref="pin"),
    )
    bundle = sp._bundle_for_tinygrad(manifest, "pin")
    assert bundle is not None
    assert bundle["short_name"] == "newest"

  def test_compares_parsed_build_times_with_offsets(self):
    manifest = make_manifest(
      make_bundle("later_utc", "2026-12-16T02:30:00Z", tinygrad_ref="pin"),
      make_bundle("earlier_with_offset", "2026-12-16T04:00:00+02:00", tinygrad_ref="pin"),  # 02:00 UTC
    )
    bundle = sp._bundle_for_tinygrad(manifest, "pin")
    assert bundle is not None
    assert bundle["short_name"] == "later_utc"

  def test_mixed_and_missing_build_times_do_not_raise(self):
    manifest = make_manifest(
      make_bundle("missing", None, tinygrad_ref="pin"),
      make_bundle("numeric", 1797300000, tinygrad_ref="pin"),
      make_bundle("iso", "2026-12-16T02:25:32Z", tinygrad_ref="pin"),
    )
    bundle = sp._bundle_for_tinygrad(manifest, "pin")
    assert bundle is not None
    assert bundle["short_name"] == "iso"

  def test_equal_build_times_keep_manifest_order(self):
    manifest = make_manifest(
      make_bundle("first", "2026-12-16T02:25:32Z", tinygrad_ref="pin"),
      make_bundle("second", "2026-12-16T02:25:32Z", tinygrad_ref="pin"),
    )
    bundle = sp._bundle_for_tinygrad(manifest, "pin")
    assert bundle is not None
    assert bundle["short_name"] == "first"

  def test_inherits_top_level_tinygrad_ref(self):
    manifest = make_manifest(make_bundle("inherited", "2026-10-01T00:00:00Z"), tinygrad_ref="pin")
    bundle = sp._bundle_for_tinygrad(manifest, "pin")
    assert bundle is not None
    assert bundle["short_name"] == "inherited"

  def test_no_matching_bundle(self):
    manifest = make_manifest(make_bundle("other", "2026-12-16T00:00:00Z", tinygrad_ref="other"), tinygrad_ref="pin")
    assert sp._bundle_for_tinygrad(manifest, "pin") is None


class TestDownloadArtifactPlain(OpenpilotTestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.dest = Path(self._tmp.name) / "driving_tinygrad.pkl"
    self.artifact = {"file_name": "driving_tinygrad.pkl",
                     "download_uri": {"url": "http://example.invalid/model.pkl", "sha256": "0" * 64}}

  def assert_no_partial_file(self):
    assert not self.dest.exists()
    assert [p.name for p in Path(self._tmp.name).iterdir()] == []

  def test_hash_mismatch_leaves_no_file(self):
    response = FakeResponse([b"not the model"])
    with mock.patch.object(sp.requests, "get", return_value=response):
      with self.assertRaises(sp.ModelProvisioningError):
        sp._download_artifact(self.artifact, self.dest)
    self.assert_no_partial_file()

  def test_interrupted_transfer_leaves_no_file(self):
    class FailingResponse(FakeResponse):
      def iter_content(self, chunk_size):
        yield b"partial"
        raise OSError("connection reset")

    with mock.patch.object(sp.requests, "get", return_value=FailingResponse([])):
      with self.assertRaises(OSError):
        sp._download_artifact(self.artifact, self.dest)
    self.assert_no_partial_file()


class TestEnsureStockModel(OpenpilotTestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.candidate = self._tmp.name
    self.models_dir = Path(self.candidate, "openpilot/selfdrive/modeld/models")
    self.models_dir.mkdir(parents=True)
    self.pkl_path = self.models_dir / "driving_tinygrad.pkl"
    self.manifest = make_manifest(make_bundle("SCARAB", "2026-12-16T02:25:32Z", tinygrad_ref="pin",
                                             file_name="driving_scarab_tinygrad.pkl"))
    self.artifact = self.manifest["bundles"][0]["models"][0]["artifact"]
    self.enterContext(mock.patch.object(sp, "_tinygrad_commit", return_value="pin"))
    self.enterContext(mock.patch.object(sp, "_fetch_manifest", return_value=self.manifest))

  def test_already_loads_does_not_download(self):
    self.enterContext(mock.patch.object(sp, "_try_load", return_value="ok"))
    download = self.enterContext(mock.patch.object(sp, "_download_artifact"))
    assert sp.ensure_stock_model(self.candidate) == "ok"
    download.assert_not_called()

  def test_hardware_unavailable_does_not_download(self):
    self.enterContext(mock.patch.object(sp, "_try_load", return_value="hardware_unavailable"))
    download = self.enterContext(mock.patch.object(sp, "_download_artifact"))
    assert sp.ensure_stock_model(self.candidate) == "hardware_unavailable"
    download.assert_not_called()

  def test_refreshes_missing_model(self):
    loads = ["failed", "ok"]
    self.enterContext(mock.patch.object(sp, "_try_load", side_effect=lambda *args: loads.pop(0)))
    download = self.enterContext(mock.patch.object(sp, "_download_artifact"))
    assert sp.ensure_stock_model(self.candidate) == "refreshed"
    download.assert_called_once_with(self.artifact, self.pkl_path)

  def test_refresh_that_still_does_not_load_raises(self):
    self.enterContext(mock.patch.object(sp, "_try_load", return_value="failed"))
    self.enterContext(mock.patch.object(sp, "_download_artifact"))
    with self.assertRaises(sp.ModelProvisioningError):
      sp.ensure_stock_model(self.candidate)

  def test_download_error_propagates(self):
    self.enterContext(mock.patch.object(sp, "_try_load", return_value="failed"))
    self.enterContext(mock.patch.object(sp, "_download_artifact", side_effect=OSError("offline")))
    with self.assertRaises(OSError):
      sp.ensure_stock_model(self.candidate)


class VerifyAndRefreshTestBase(OpenpilotTestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.running = Path(self._tmp.name, "running")
    self.candidate = Path(self._tmp.name, "candidate")
    for checkout in (self.running, self.candidate):
      (checkout / "openpilot/selfdrive/modeld/models").mkdir(parents=True)
      (checkout / ".venv/bin").mkdir(parents=True)
      (checkout / ".venv/bin/python3").touch()
    self.enterContext(mock.patch.object(sp, "BASEDIR", str(self.running)))
    self.params = self.enterContext(mock.patch.object(sp, "Params")).return_value
    self.stock_runner_active = False
    self.enterContext(mock.patch.object(sp, "_stock_runner_active", side_effect=lambda: self.stock_runner_active))
    self.enterContext(mock.patch.object(sp, "_tinygrad_commit", return_value="pin"))
    self.manifests = {
      "small": make_manifest(make_bundle("SCARAB", "2026-12-16T02:25:32Z", tinygrad_ref="pin",
                                         file_name="driving_scarab_tinygrad.pkl")),
      "dm": make_manifest(make_bundle("DMMODEL", "2026-12-09T20:31:20Z", tinygrad_ref="pin",
                                      file_name="dmonitoring_model_tinygrad.pkl")),
    }
    self.enterContext(mock.patch.object(sp, "_fetch_manifest", side_effect=lambda kind: self.manifests[kind]))
    self.enterContext(mock.patch.object(sp, "_dm_warps_present", return_value=True))

    self.loadable = set()
    self.download_error: Exception | None = None

    def try_load(checkout_dir, pkl_path, loader):
      return "ok" if (str(checkout_dir), pkl_path.name) in self.loadable else "failed"

    def download(artifact, dest_path):
      if self.download_error is not None:
        raise self.download_error
      Path(dest_path).write_bytes(b"model")
      self.loadable.add((str(Path(dest_path).parents[4]), Path(dest_path).name))

    self.try_load = self.enterContext(mock.patch.object(sp, "_try_load", side_effect=try_load))
    self.download = self.enterContext(mock.patch.object(sp, "_download_artifact", side_effect=download))

  def mark_loadable(self, checkout: Path, name: str):
    path = checkout / "openpilot/selfdrive/modeld/models" / name
    path.write_bytes(b"model")
    self.loadable.add((str(checkout), name))

  def outcomes(self) -> dict:
    self.params.put.assert_called_once()
    key, value = self.params.put.call_args.args[:2]
    assert key == "ModelStaticProvisioningStatus"
    return json.loads(value)["outcomes"]


class TestVerifyAndRefreshStaticModels(VerifyAndRefreshTestBase):
  def test_missing_small_model_is_provisioned_on_bundle_runner_install(self):
    sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes() == {"small": "refreshed", "dm": "refreshed"}
    assert self.download.call_count == 2

  def test_running_small_dm_models_already_ok_need_no_download(self):
    for checkout in (self.running, self.candidate):
      self.mark_loadable(checkout, "driving_tinygrad.pkl")
      self.mark_loadable(checkout, "dmonitoring_model_tinygrad.pkl")
    sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes() == {"small": "ok", "dm": "ok"}
    self.download.assert_not_called()

  def test_small_refresh_failure_does_not_block_when_running_install_never_had_it(self):
    self.download_error = OSError("offline")
    sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes()["small"] == "unavailable"

  def test_small_refresh_failure_does_not_block_for_tinygrad_runner_with_fallback_model(self):
    self.mark_loadable(self.running, "driving_tinygrad.pkl")
    self.stock_runner_active = False
    self.download_error = OSError("offline")
    sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes()["small"] == "unavailable"

  def test_small_refresh_failure_blocks_when_running_stock_runner_had_it(self):
    self.mark_loadable(self.running, "driving_tinygrad.pkl")
    self.stock_runner_active = True
    self.download_error = OSError("offline")
    with self.assertRaises(sp.ModelProvisioningError):
      sp.verify_and_refresh_static_models(str(self.candidate))

  def test_small_refresh_failure_blocks_when_running_model_path_is_unexpected(self):
    original = sp._running_model_path

    def running_path(checkout_dir, pkl_path):
      if pkl_path.name == "driving_tinygrad.pkl":
        return None
      return original(checkout_dir, pkl_path)

    self.enterContext(mock.patch.object(sp, "_running_model_path", side_effect=running_path))
    self.download_error = OSError("offline")
    with self.assertRaises(sp.ModelProvisioningError):
      sp.verify_and_refresh_static_models(str(self.candidate))

  def test_dm_refresh_failure_does_not_block_when_running_install_had_no_dm(self):
    self.download_error = OSError("offline")
    sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes()["dm"] == "unavailable"

  def test_dm_refresh_failure_blocks_when_running_install_had_dm(self):
    self.mark_loadable(self.running, "dmonitoring_model_tinygrad.pkl")
    self.download_error = OSError("offline")
    with self.assertRaises(sp.ModelProvisioningError):
      sp.verify_and_refresh_static_models(str(self.candidate))

  def test_dm_loads_without_warps_does_not_block_when_running_install_had_no_dm(self):
    self.mark_loadable(self.candidate, "driving_tinygrad.pkl")
    self.mark_loadable(self.candidate, "dmonitoring_model_tinygrad.pkl")
    with mock.patch.object(sp, "_dm_warps_present", return_value=False):
      sp.verify_and_refresh_static_models(str(self.candidate))
    assert self.outcomes() == {"small": "ok", "dm": "unavailable"}

  def test_dm_loads_without_warps_blocks_when_running_install_had_dm(self):
    self.mark_loadable(self.candidate, "driving_tinygrad.pkl")
    self.mark_loadable(self.candidate, "dmonitoring_model_tinygrad.pkl")
    with mock.patch.object(sp, "_dm_warps_present", return_value=False), \
         mock.patch.object(sp, "_dm_available", return_value=True):
      with self.assertRaises(sp.ModelProvisioningError):
        sp.verify_and_refresh_static_models(str(self.candidate))


class TestStockModelProvisioningTrigger(OpenpilotTestCase):
  def make_manager(self):
    manager = ModelManagerSP.__new__(ModelManagerSP)
    manager.params = mock.MagicMock()
    manager.params.get.return_value = None
    manager._stock_model_ready = False
    manager._stock_model_retry_at = 0.0
    return manager

  def test_provisions_once_when_stock_runner_is_active(self):
    manager = self.make_manager()
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.stock))
    ensure = self.enterContext(mock.patch.object(manager_module, "ensure_stock_model", return_value="refreshed"))
    with mock.patch.object(manager_module, "BASEDIR", "/data/openpilot"):
      manager._maybe_provision_stock_model()
      manager._maybe_provision_stock_model()
    ensure.assert_called_once_with("/data/openpilot")
    assert manager._stock_model_ready

  def test_inconclusive_outcome_is_not_latched(self):
    manager = self.make_manager()
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.stock))
    self.enterContext(mock.patch.object(manager_module, "ensure_stock_model", return_value="hardware_unavailable"))
    with mock.patch.object(manager_module.time, "monotonic", return_value=100.0):
      manager._maybe_provision_stock_model()
    assert not manager._stock_model_ready
    assert manager._stock_model_retry_at == 100.0 + manager_module.STOCK_MODEL_RETRY_SECONDS

  def test_skips_when_other_runner_is_active(self):
    manager = self.make_manager()
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.tinygrad))
    ensure = self.enterContext(mock.patch.object(manager_module, "ensure_stock_model"))
    manager._maybe_provision_stock_model()
    ensure.assert_not_called()

  def test_skips_while_bundle_download_is_queued(self):
    manager = self.make_manager()
    manager.params.get.return_value = "queued-ref"
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.stock))
    ensure = self.enterContext(mock.patch.object(manager_module, "ensure_stock_model"))
    manager._maybe_provision_stock_model()
    ensure.assert_not_called()

  def test_failure_retries_after_cooldown(self):
    manager = self.make_manager()
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.stock))
    ensure = self.enterContext(mock.patch.object(manager_module, "ensure_stock_model", side_effect=OSError("offline")))
    with mock.patch.object(manager_module.time, "monotonic", return_value=100.0):
      manager._maybe_provision_stock_model()
      manager._maybe_provision_stock_model()
      manager._maybe_provision_stock_model()
    ensure.assert_called_once()
    assert not manager._stock_model_ready
    assert manager._stock_model_retry_at == 100.0 + manager_module.STOCK_MODEL_RETRY_SECONDS

  def test_retry_succeeds_after_cooldown(self):
    manager = self.make_manager()
    self.enterContext(mock.patch.object(manager_module, "get_active_model_runner",
                                        return_value=custom.ModelManagerSP.Runner.stock))
    ensure = self.enterContext(mock.patch.object(manager_module, "ensure_stock_model",
                                                 side_effect=[OSError("offline"), "refreshed"]))
    with mock.patch.object(manager_module.time, "monotonic", return_value=100.0):
      manager._maybe_provision_stock_model()
    with mock.patch.object(manager_module.time, "monotonic",
                           return_value=100.0 + manager_module.STOCK_MODEL_RETRY_SECONDS + 1):
      manager._maybe_provision_stock_model()
    assert ensure.call_count == 2
    assert manager._stock_model_ready
