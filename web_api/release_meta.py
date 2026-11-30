"""Build and runtime metadata shared by the desktop artifacts."""
import json
from pathlib import Path


RELEASE = json.loads(Path(__file__).with_name('release-meta.json').read_text(encoding='utf-8'))
RELEASES = 'https://github.com/startuo/Axis-EVO/releases/'
CONTAINER_VERSION = RELEASE['version'].replace(' ', '-')
INSTALLER_NAME = f'Axis-Evo-{CONTAINER_VERSION}-Setup.exe'
MEMORY_ZIP_NAME = f'Axis-Memory-{CONTAINER_VERSION}-win-x64.zip'
