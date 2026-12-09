import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QSoundEffect
from PySide6.QtWidgets import QApplication

from app.core import paths
from app.notifications.sound import SoundPlayer, available_sounds, sound_path


class FakeSoundEffect(QObject):
    Status = QSoundEffect.Status
    statusChanged = Signal()
    playingChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._status = self.Status.Null
        self._playing = False
        self._source = None
        self.sources = []
        self.volumes = []
        self.play_count = 0

    def status(self):
        return self._status

    def source(self):
        return self._source

    def setVolume(self, volume):
        self.volumes.append(volume)

    def setSource(self, url):
        self._source = url
        self.sources.append(Path(url.toLocalFile()).name)
        self._status = self.Status.Loading
        self.statusChanged.emit()

    def isPlaying(self):
        return self._playing

    def play(self):
        self.play_count += 1
        self._playing = True
        self.playingChanged.emit()

    def stop(self):
        self._playing = False
        self.playingChanged.emit()

    def ready(self):
        self._status = self.Status.Ready
        self.statusChanged.emit()

    def fail(self):
        self._status = self.Status.Error
        self.statusChanged.emit()

    def finish(self):
        self._playing = False
        self.playingChanged.emit()


class SoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.sound_dir = self.directory / "sounds"
        self.sound_dir.mkdir()
        for filename in ("sound7.wav", "sound1.wav", "CUSTOM.WAV"):
            (self.sound_dir / filename).write_bytes(b"test data")
        patcher = patch.object(paths, "SOUNDS_DIR", self.sound_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        effect_patcher = patch("app.notifications.sound.QSoundEffect", FakeSoundEffect)
        effect_patcher.start()
        self.addCleanup(effect_patcher.stop)

    def test_only_wav_files_inside_sound_directory_are_available(self):
        (self.sound_dir / "ignored.mp3").write_bytes(b"x")
        (self.sound_dir / "directory.wav").mkdir()
        (self.directory / "outside.wav").write_bytes(b"x")
        self.assertEqual(available_sounds(), ["CUSTOM.WAV", "sound1.wav", "sound7.wav"])
        self.assertEqual(sound_path("sound7.wav"), (self.sound_dir / "sound7.wav").resolve())
        for name in ("../outside.wav", "..\\outside.wav", str(self.directory / "outside.wav"),
                     "ignored.mp3", "directory.wav", "missing.wav", "bad\x00.wav", None):
            with self.subTest(name=name):
                self.assertIsNone(sound_path(name))
        with patch.object(paths, "SOUNDS_DIR", self.directory / "missing"):
            self.assertEqual(available_sounds(), [])

    def test_symlink_cannot_select_file_outside_sound_directory(self):
        outside = self.directory / "outside.wav"
        outside.write_bytes(b"x")
        try:
            (self.sound_dir / "linked.wav").symlink_to(outside)
        except OSError:
            self.skipTest("Creating symbolic links is not permitted")
        self.assertIsNone(sound_path("linked.wav"))
        self.assertNotIn("linked.wav", available_sounds())

    def test_plays_each_category_in_sequence_at_its_own_volume(self):
        player = SoundPlayer()
        self.addCleanup(player.stop)
        self.assertTrue(player.play("sound7.wav", 15))
        self.assertTrue(player.play("sound1.wav", 80))
        self.assertTrue(player.play("CUSTOM.WAV", 100))
        effect = player._effect
        self.assertEqual(effect.sources, ["sound7.wav"])
        self.assertEqual(effect.volumes, [0.15])
        effect.ready()
        self.assertEqual(effect.play_count, 1)
        effect.finish()
        self.app.processEvents()
        self.assertEqual(effect.sources, ["sound7.wav", "sound1.wav"])
        self.assertEqual(effect.volumes, [0.15, 0.8])
        effect.ready()
        effect.finish()
        self.app.processEvents()
        self.assertEqual(effect.sources, ["sound7.wav", "sound1.wav", "CUSTOM.WAV"])
        self.assertEqual(effect.volumes, [0.15, 0.8, 1.0])
        effect.ready()
        effect.finish()
        self.app.processEvents()
        self.assertFalse(player._active)
        self.assertEqual(effect.play_count, 3)

    def test_missing_and_invalid_sounds_do_not_prevent_notifications(self):
        player = SoundPlayer()
        self.addCleanup(player.stop)
        self.assertFalse(player.play("../outside.wav", 50))
        self.assertFalse(player.play("missing.wav", 50))
        self.assertIsNone(player._effect)
        self.assertTrue(player.play("sound7.wav", "invalid"))
        self.assertTrue(player.play("sound1.wav", -7))
        effect = player._effect
        failures = []
        player.failed.connect(failures.append)
        self.assertEqual(effect.volumes, [0.7])
        with patch("app.notifications.sound.warning") as warning:
            effect.fail()
            warning.assert_called_once()
        self.assertEqual(failures, ["sound7.wav"])
        self.app.processEvents()
        self.assertEqual(effect.sources, ["sound7.wav", "sound1.wav"])
        self.assertEqual(effect.volumes, [0.7, 0.01])
        effect.ready()
        effect.finish()
        self.app.processEvents()
        self.assertFalse(player._active)

    def test_stop_cancels_current_and_queued_sounds(self):
        player = SoundPlayer()
        self.assertTrue(player.play("sound7.wav", 70))
        self.assertTrue(player.play("sound1.wav", 70))
        effect = player._effect
        effect.ready()
        player.stop()
        effect.finish()
        self.app.processEvents()
        self.assertFalse(effect.isPlaying())
        self.assertFalse(player._active)
        self.assertEqual(effect.sources, ["sound7.wav"])
        self.assertTrue(player.play("sound1.wav", 70))
        self.assertEqual(effect.sources, ["sound7.wav", "sound1.wav"])
        player.stop()


if __name__ == "__main__":
    unittest.main()
