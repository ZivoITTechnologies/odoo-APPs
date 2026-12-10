# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
from .azure import AzureBlobProvider
from .base import BaseProvider, ProviderError, RemoteObject
from .dropbox import DropboxProvider
from .gdrive import GoogleDriveProvider
from .local import LocalProvider
from .onedrive import OneDriveProvider
from .s3 import S3Provider
from .webdav import WebDAVProvider

PROVIDERS = {
    'local': LocalProvider,
    's3': S3Provider,
    'webdav': WebDAVProvider,
    'azure': AzureBlobProvider,
    'gdrive': GoogleDriveProvider,
    'onedrive': OneDriveProvider,
    'dropbox': DropboxProvider,
}

__all__ = ['PROVIDERS', 'BaseProvider', 'ProviderError', 'RemoteObject']
