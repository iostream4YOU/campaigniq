"""Unit tests for the local inference layer. Run: python3 -m unittest discover -s code/tests -t code"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import assets as assetmod  # noqa: E402
from agent.inference import ImageInput, InferenceGateway, InferenceRequest, ModelSpec  # noqa: E402
from agent.inference.ollama import LocalOnlyError, _check_local  # noqa: E402


class LocalOnly(unittest.TestCase):
    def spec(self, **kw):
        base = dict(role="text", provider="agent.inference.ollama:OllamaProvider", model="qwen3-vl:4b-instruct",
                    base_url="http://127.0.0.1:11434")
        base.update(kw)
        return ModelSpec(**base)

    def test_loopback_accepted(self):
        self.assertEqual(_check_local(self.spec()), "http://127.0.0.1:11434")

    def test_remote_host_refused(self):
        with self.assertRaises(LocalOnlyError):
            _check_local(self.spec(base_url="https://ollama.com"))

    def test_cloud_tag_refused(self):
        with self.assertRaises(LocalOnlyError):
            _check_local(self.spec(model="gpt-oss:120b-cloud"))

    def test_credential_refused(self):
        with self.assertRaises(LocalOnlyError):
            _check_local(self.spec(api_key_env="SOME_KEY"))


class CacheScope(unittest.TestCase):
    def setUp(self):
        cfg = {"text": {"provider": "agent.inference.fixture:FixtureProvider", "model": "fixture"},
               "vision": {"provider": "none"}}
        self.gw = InferenceGateway(cfg, cache_dir=Path(tempfile.mkdtemp()))

    def key(self, **kw):
        req = InferenceRequest(task="t", system="s", prompt="p", **kw)
        return self.gw._cache_key(self.gw.specs["text"], req)

    def test_case_scope_separates_cases_and_cutoffs(self):
        a = self.key(case_id="case_1", as_of="2026-01-01")
        self.assertNotEqual(a, self.key(case_id="case_2", as_of="2026-01-01"))
        self.assertNotEqual(a, self.key(case_id="case_1", as_of="2026-02-01"))

    def test_asset_scope_is_shared(self):
        a = self.key(case_id="case_1", as_of="2026-01-01", cache_scope="asset")
        self.assertEqual(a, self.key(case_id="case_2", as_of="2026-02-01", cache_scope="asset"))

    def test_prompt_version_changes_key(self):
        self.assertNotEqual(self.key(prompt_version="a"), self.key(prompt_version="b"))

    def test_fixture_is_not_real_inference(self):
        self.assertFalse(getattr(self.gw.providers["text"], "real_inference", True))


class EvidenceImages(unittest.TestCase):
    def setUp(self):
        self.store = assetmod.AssetStore()

    def test_video_tiles_carry_provenance(self):
        rec = self.store.get("media/barnes-and-noble/calico-critters-cozy-cottage-1540755104503237.mp4")
        imgs = assetmod.evidence_images(rec, 0, 6000, max_tiles=8)
        tiles = [t for i in imgs for t in i["tiles"]]
        self.assertTrue(tiles)
        self.assertEqual([t["tile"] for t in tiles], list(range(1, len(tiles) + 1)))
        for t in tiles:
            self.assertEqual(t["sha256"], rec["sha256"])
            self.assertTrue(0 <= t["t_ms"] <= 6000)
        self.assertTrue(all(Path(i["path"]).exists() for i in imgs))

    def test_crop_tiles_have_boxes(self):
        rec = self.store.get("media/att/bring-your-phone-still-1448495016928983.jpg")
        imgs = assetmod.evidence_images(rec, crop_y_max=0.76)
        parts = {t["part"]: t["crop"] for i in imgs for t in i["tiles"]}
        self.assertEqual(set(parts), {"kept", "removed"})
        self.assertEqual(parts["kept"][3], parts["removed"][1])


if __name__ == "__main__":
    unittest.main()
