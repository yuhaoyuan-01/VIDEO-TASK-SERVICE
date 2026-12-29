import tempfile
import unittest
from pathlib import Path

from worker.ai.errors import PermanentTaskError
from worker.ai.media import resolve_media


class UploadMediaResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        base = Path(self._temp.name)
        self.media_root = base / "media"
        self.upload_root = base / "uploads"
        self.work_dir = base / "work"
        self.media_root.mkdir()
        self.upload_root.mkdir()
        self.work_dir.mkdir()
        (self.media_root / "sample.mp4").write_bytes(b"local")
        (self.upload_root / "uploaded.mp4").write_bytes(b"uploaded")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_resolves_uploaded_file_through_upload_root(self) -> None:
        path = self.upload_root / "uploaded.mp4"

        media = resolve_media(
            str(path),
            work_dir=self.work_dir,
            local_media_dir=str(self.media_root),
            upload_dir=str(self.upload_root),
        )

        self.assertEqual(media.path, path.resolve())
        self.assertEqual(media.source, "local")
        self.assertTrue(media.video_id.startswith("local-"))

    def test_resolves_relative_media_from_existing_media_root(self) -> None:
        media = resolve_media(
            "sample.mp4",
            work_dir=self.work_dir,
            local_media_dir=str(self.media_root),
            upload_dir=str(self.upload_root),
        )

        self.assertEqual(media.path, (self.media_root / "sample.mp4").resolve())

    def test_rejects_path_outside_both_roots(self) -> None:
        outside = Path(self._temp.name) / "outside.mp4"
        outside.write_bytes(b"outside")

        with self.assertRaisesRegex(PermanentTaskError, "must be inside"):
            resolve_media(
                str(outside),
                work_dir=self.work_dir,
                local_media_dir=str(self.media_root),
                upload_dir=str(self.upload_root),
            )


if __name__ == "__main__":
    unittest.main()
