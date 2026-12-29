import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

from app.uploads import save_uploaded_video


class FakeUpload:
    def __init__(self, filename: str, content: bytes) -> None:
        self.filename = filename
        self.content_type = "video/mp4"
        self._content = content
        self._offset = 0
        self.closed = False

    async def read(self, size: int = -1) -> bytes:
        if self._offset >= len(self._content):
            return b""
        if size is None or size < 0:
            size = len(self._content) - self._offset
        chunk = self._content[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    async def close(self) -> None:
        self.closed = True


class UploadStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name) / "uploads"

    def tearDown(self) -> None:
        self._temp.cleanup()

    async def test_streams_into_shared_root_with_atomic_name(self) -> None:
        upload = FakeUpload("../../keeper clip.MP4", b"video-bytes")

        stored = await save_uploaded_video(
            upload, upload_dir=str(self.root), max_bytes=1024
        )

        self.assertEqual(stored.filename, "keeper clip.MP4")
        self.assertEqual(stored.size_bytes, len(b"video-bytes"))
        self.assertEqual(stored.path.parent, self.root.resolve())
        self.assertEqual(stored.path.suffix, ".mp4")
        self.assertNotIn("keeper", stored.path.name)
        self.assertEqual(stored.path.read_bytes(), b"video-bytes")
        self.assertEqual(list(self.root.glob("*.part")), [])
        self.assertTrue(upload.closed)

    async def test_rejects_oversized_upload_and_removes_partial_file(self) -> None:
        upload = FakeUpload("clip.mp4", b"0123456789")

        with self.assertRaises(HTTPException) as raised:
            await save_uploaded_video(
                upload, upload_dir=str(self.root), max_bytes=5
            )

        self.assertEqual(raised.exception.status_code, 413)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(upload.closed)

    async def test_rejects_empty_upload(self) -> None:
        upload = FakeUpload("clip.mp4", b"")

        with self.assertRaises(HTTPException) as raised:
            await save_uploaded_video(
                upload, upload_dir=str(self.root), max_bytes=1024
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_rejects_unknown_extension(self) -> None:
        upload = FakeUpload("notes.txt", b"not a video")

        with self.assertRaises(HTTPException) as raised:
            await save_uploaded_video(
                upload, upload_dir=str(self.root), max_bytes=1024
            )

        self.assertEqual(raised.exception.status_code, 415)
        self.assertFalse(self.root.exists())
        self.assertTrue(upload.closed)


if __name__ == "__main__":
    unittest.main()
