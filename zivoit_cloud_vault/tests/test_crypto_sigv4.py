# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import datetime
import io
import os

from odoo.tests import BaseCase, tagged

from ..lib import crypto, sigv4


@tagged('post_install', '-at_install', 'zcv')
class TestCrypto(BaseCase):

    def test_roundtrip_sizes(self):
        key = crypto.generate_key()
        for size in (0, 1, 1000, crypto.CHUNK_SIZE - 1, crypto.CHUNK_SIZE, crypto.CHUNK_SIZE * 2 + 17):
            data = os.urandom(size)
            enc = io.BytesIO()
            crypto.encrypt_stream(key, io.BytesIO(data), enc)
            self.assertTrue(enc.getvalue().startswith(crypto.MAGIC))
            if size >= 64:
                self.assertNotIn(data[:64], enc.getvalue())
            out = io.BytesIO()
            self.assertEqual(crypto.decrypt_stream(key, io.BytesIO(enc.getvalue()), out), size)
            self.assertEqual(out.getvalue(), data)

    def test_tampering_and_wrong_key(self):
        key = crypto.generate_key()
        data = os.urandom(crypto.CHUNK_SIZE + 100)
        enc = io.BytesIO()
        crypto.encrypt_stream(key, io.BytesIO(data), enc)
        blob = bytearray(enc.getvalue())
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt_stream(crypto.generate_key(), io.BytesIO(bytes(blob)), io.BytesIO())
        flipped = bytearray(blob)
        flipped[100] ^= 1
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt_stream(key, io.BytesIO(bytes(flipped)), io.BytesIO())
        # dropping the last chunk must be detected (truncation attack)
        first_len = 4 + 12 + 4 + crypto.CHUNK_SIZE + 16
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt_stream(key, io.BytesIO(bytes(blob[:first_len])), io.BytesIO())
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt_stream(key, io.BytesIO(bytes(blob) + b'x'), io.BytesIO())
        with self.assertRaises(ValueError):
            crypto.encrypt_stream('c2hvcnQ=', io.BytesIO(b'x'), io.BytesIO())


@tagged('post_install', '-at_install', 'zcv')
class TestSigV4(BaseCase):
    """Official examples of the AWS S3 SigV4 documentation."""
    ACCESS = 'AKIAIOSFODNN7EXAMPLE'
    SECRET = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
    NOW = datetime.datetime(2013, 5, 24, tzinfo=datetime.UTC)

    def test_header_get_object(self):
        headers = sigv4.sign_headers('GET', 'https://examplebucket.s3.amazonaws.com/test.txt', [],
                                     {'Range': 'bytes=0-9'}, sigv4.EMPTY_SHA256, self.ACCESS, self.SECRET,
                                     'us-east-1', now=self.NOW)
        self.assertTrue(headers['Authorization'].endswith(
            'Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41'))
        self.assertIn('SignedHeaders=host;range;x-amz-content-sha256;x-amz-date', headers['Authorization'])

    def test_header_put_object(self):
        payload = b'Welcome to Amazon S3.'
        import hashlib  # noqa: PLC0415
        headers = sigv4.sign_headers(
            'PUT', 'https://examplebucket.s3.amazonaws.com/test$file.text', [],
            {'Date': 'Fri, 24 May 2013 00:00:00 GMT', 'x-amz-storage-class': 'REDUCED_REDUNDANCY'},
            hashlib.sha256(payload).hexdigest(), self.ACCESS, self.SECRET, 'us-east-1', now=self.NOW)
        self.assertTrue(headers['Authorization'].endswith(
            'Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd'))

    def test_list_objects_query(self):
        headers = sigv4.sign_headers('GET', 'https://examplebucket.s3.amazonaws.com/',
                                     [('max-keys', '2'), ('prefix', 'J')], {}, sigv4.EMPTY_SHA256,
                                     self.ACCESS, self.SECRET, 'us-east-1', now=self.NOW)
        self.assertTrue(headers['Authorization'].endswith(
            'Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7'))

    def test_presigned_url(self):
        url = sigv4.presign_url('GET', 'https://examplebucket.s3.amazonaws.com/test.txt', self.ACCESS,
                                self.SECRET, 'us-east-1', expires=86400, now=self.NOW)
        self.assertTrue(url.endswith(
            'X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404'))
