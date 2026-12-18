import json
import os

from src import config, doctor
from tests.helpers import EnvCase


class ConfigTest(EnvCase):
    def test_env_wins_over_file(self):
        f = self.root / "c.json"
        f.write_text(json.dumps({"workspace_dir": "X", "aviutl2_exe": "C:/a/aviutl2.exe"}), encoding="utf-8")
        os.environ[config.CONFIG_ENV] = str(f)
        self.assertEqual(config.value("workspace_dir"), str(self.ws))
        self.assertEqual(config.value("aviutl2_exe"), "C:/a/aviutl2.exe")

    def test_unset_forms(self):
        for v in ("", "  ", "${user_config.workspace_dir}"):
            self.set_env(workspace_dir=v)
            self.assertIsNone(config.value("workspace_dir"))
            with self.assertRaises(config.ConfigError):
                config.workspace_dir()

    def test_missing_dir(self):
        self.set_env(packs_dir=str(self.root / "nope"))
        with self.assertRaisesRegex(config.ConfigError, "フォルダがありません"):
            config.packs_dir()

    def test_broken_config_file(self):
        f = self.root / "c.json"
        f.write_text("{", encoding="utf-8")
        os.environ[config.CONFIG_ENV] = str(f)
        self.set_env(aviutl2_exe=None)
        with self.assertRaisesRegex(config.ConfigError, "壊れています"):
            config.value("aviutl2_exe")

    def test_packs_only_direct_children_with_pack_json(self):
        self.add_pack("b", {"name": "B"})
        self.add_pack("a", {"name": "A"})
        (self.packs / "c").mkdir()
        self.assertEqual([m["name"] for _, m in config.packs()], ["A", "B"])

    def test_local_voices_optional(self):
        self.assertEqual(config.local_voices(), {})
        self.write_local_voices({"characters": {}})
        self.assertEqual(config.local_voices(), {"characters": {}})


class DoctorTest(EnvCase):
    def test_dirs_ok_and_overlap_warns(self):
        rows, ws, pk = doctor.check_dirs()
        self.assertEqual([r.result for r in rows], [doctor.OK, doctor.OK])
        inner = self.packs / "ws"
        inner.mkdir()
        self.set_env(workspace_dir=str(inner))
        rows, _, _ = doctor.check_dirs()
        self.assertEqual(rows[-1].item, "作業フォルダの置き場所")
        self.assertEqual(rows[-1].result, doctor.WARN)

    def test_unset_dir_is_ng(self):
        self.set_env(workspace_dir=None)
        rows, ws, _ = doctor.check_dirs()
        self.assertIsNone(ws)
        self.assertEqual(rows[0].result, doctor.NG)

    def test_packs(self):
        self.assertEqual(doctor.check_packs(self.packs)[0].result, doctor.WARN)
        self.add_pack("p", {"name": "P"})
        self.assertEqual(doctor.check_packs(self.packs)[0].result, doctor.OK)
        self.assertEqual(doctor.check_packs(None)[0].result, doctor.NG)

    def test_missing_aviutl_exe_is_ng(self):
        self.set_env(aviutl2_exe=str(self.root / "none.exe"))
        os.environ.pop("ProgramFiles", None)
        os.environ.pop("LOCALAPPDATA", None)
        self.assertEqual(doctor.check_aviutl()[0].result, doctor.NG)

    def test_aviutl_version_from_txt(self):
        d = self.root / "AviUtl2"
        d.mkdir()
        (d / "aviutl2.exe").write_bytes(b"")
        (d / "aviutl2.txt").write_text("----\n        AviUtl ExEdit2 version 2.1.18a  by x\n", encoding="utf-8")
        self.set_env(aviutl2_exe=str(d / "aviutl2.exe"))
        row = doctor.check_aviutl()[0]
        self.assertEqual(row.result, doctor.OK)
        self.assertIn("2.1.18a", row.detail)

    def test_render_counts(self):
        text = doctor.render([doctor.Row("a", doctor.NG), doctor.Row("b|c", doctor.WARN)])
        self.assertIn("NG 1 件・注意 1 件", text)
        self.assertIn("b／c", text)
